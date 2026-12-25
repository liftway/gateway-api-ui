"""Diagnostics bundle export: the objects in scope as one downloadable ZIP.

The bundle is the export twin of the detail view: one YAML file per object, plus
computed health, ready endpoints per service, capabilities and the dashboard's own
switch settings. Two steps stand between the cluster and the archive:

- `clean` runs on every export. It removes what must not leave the cluster in any
  case: managed fields, unlisted labels and annotations, Secret payloads and values
  that are credentials by their name or shape.
- `Redactor` runs unless the caller turned it off. It replaces hostnames, addresses,
  mail addresses and namespaces with placeholders that are the same in every file.
  The mapping lives for one request and is never written anywhere.

The limits keep one request from holding a whole cluster in memory; the endpoint turns
`BundleTooLarge` into a 413 whose sentence says how to narrow the scope.
"""

from __future__ import annotations

import io
import ipaddress
import json
import re
import zipfile
from collections import Counter
from datetime import UTC, datetime

import model
import yaml
from k8s import KIND_REGISTRY, resource_id
from version import DASHBOARD_VERSION

MAX_BUNDLE_OBJECTS = 400
MAX_BUNDLE_BYTES = 16 * 1024 * 1024

# Label and annotation keys that may enter the bundle. Everything else is dropped and
# counted: third-party keys carry values nobody here can predict.
_KEY_ALLOW_PREFIXES = (
    "app.kubernetes.io/",
    "gateway.networking.k8s.io/",
    "gateway.envoyproxy.io/",
    "cert-manager.io/",
)
_NAMESPACE_LABEL = "kubernetes.io/metadata.name"
_LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"

# API groups and controller names are written like hostnames, and a bundle without them
# is useless. These domains and their subdomains are kept; so are the reserved example
# domains, which cannot name a real host.
_KEPT_DOMAINS = (
    "k8s.io", "kubernetes.io", "envoyproxy.io", "cert-manager.io", "istio.io", "io.cilium",
    "traefik.io", "nginx.org", "konghq.com", "projectcontour.io", "haproxy.org", "kgateway.dev",
    "k8s.aws", "gke.io", "example.com", "example.net", "example.org", "example",
)

# A dot as it stands in plain text, in a regex (`\.`), in a doubly escaped one or in a class.
_DOT = r"(?:\\{0,2}\.|\[\.\])"
_LABEL = r"[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?"
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_MAIL = rf"[a-z0-9._%+-]+@(?:{_LABEL}{_DOT})+[a-z][a-z0-9-]*[a-z0-9]"
_HOST = rf"(?<![a-z0-9_-])(?:{_LABEL}{_DOT})+(?:xn--[a-z0-9-]*[a-z0-9]|[a-z]{{2,63}})(?![a-z0-9_-])"
_IPV4 = rf"(?<![0-9.])(?:{_OCTET}{_DOT}){{3}}{_OCTET}(?![0-9])"
# A run of hex digits and colons, with an optional IPv4 tail. Clock times look the same:
# `_ipv6_length` asks the ipaddress module.
_IPV6 = rf"(?<![0-9a-z:.])[0-9a-f]*:[0-9a-f:]*(?:(?<=:)(?:{_OCTET}\.){{3}}{_OCTET})?(?![0-9a-z]|\.\d)"

_CREDENTIAL_NAME = re.compile(
    r"authorization|cookie|token|secret|passw(?:or)?d|api[-_]?key|access[-_]?key|private[-_]?key"
    r"|credential|signature|session", re.IGNORECASE)
_CREDENTIAL_KEYS = frozenset((
    "password", "passwd", "token", "secret", "apikey", "clientsecret", "accesskey", "secretkey",
    "privatekey", "accesstoken", "refreshtoken"))
_URL_USERINFO = re.compile(r"(?<=://)[^/?#\s@]+@")
_AUTH_SCHEME = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
_QUERY_CREDENTIAL = re.compile(
    r"([?&][^=&\s]*(?:token|secret|passw(?:or)?d|key|signature)[^=&\s]*=)[^&\s\"']+", re.IGNORECASE)
_REMOVED = "removed"


class BundleTooLarge(Exception):
    """The scope does not fit into one bundle; the message is a plain sentence."""


class GatewayNotFound(Exception):
    """The Gateway named as the scope is not among those the dashboard can read."""


# ----------------------------------------------------------------- redaction


def _kept(host: str) -> bool:
    return any(host == d or host.endswith("." + d) for d in _KEPT_DOMAINS)


def _ipv6_length(text: str) -> int:
    """How many leading characters of `text` are an IPv6 address; 0 for a clock time or
    another look-alike. A sentence may put a colon right behind an address."""
    for candidate in (text, text[:-1] if text.endswith(":") else ""):
        if candidate.strip(":"):
            try:
                ipaddress.IPv6Address(candidate)
            except ValueError:
                continue
            return len(candidate)
    return 0


class Redactor:
    """Replaces hostnames, addresses, mail addresses and namespaces with placeholders.

    One instance per bundle: a value gets its placeholder when it is first seen and keeps
    it in every file. One pattern finds all of them in a single pass, so the result of one
    rule is never the input of another, and a namespace called `cert-manager` does not
    damage the API group `cert-manager.io`. Namespaces are plain words: only the names
    declared before the first `apply` are known.
    """

    def __init__(self, namespaces: set[str]) -> None:
        self.replacements = 0
        self._table: dict[tuple[str, str], str] = {}
        self._count: Counter = Counter()
        words = "|".join(re.escape(n) for n in sorted(namespaces, key=lambda n: (-len(n), n)))
        # the standard namespace label is a field name: it must match first and be
        # kept whole, or the host rule would mangle `metadata.name` behind the slash
        nslabel = rf"(?P<nslabel>(?<![a-z0-9_-]){re.escape(_NAMESPACE_LABEL)}(?![a-z0-9_-]))"
        base = rf"{nslabel}|(?P<mail>{_MAIL})|(?P<host>{_HOST})|(?P<v4>{_IPV4})|(?P<v6>{_IPV6})"
        self._keys = re.compile(base, re.IGNORECASE)
        # namespaces are lower case; `Gateway` is a kind even when a namespace is `gateway`
        self._values = re.compile(
            base + (rf"|(?P<ns>(?<![A-Za-z0-9-])(?-i:{words})(?![A-Za-z0-9-]))" if words else ""),
            re.IGNORECASE)

    def values(self) -> int:
        """Distinct values that were replaced."""
        return len(self._table)

    def apply(self, node):
        """A copy of `node` with every known value replaced."""
        if isinstance(node, str):
            return self._values.sub(self._replace, node)
        if isinstance(node, dict):
            # keys are field names, or label keys: a field `default` is not the namespace
            return {self._keys.sub(self._replace, k) if isinstance(k, str) else k: self.apply(v)
                    for k, v in node.items()}
        if isinstance(node, list):
            return [self.apply(v) for v in node]
        return node

    def _replace(self, m: re.Match) -> str:
        family, text, rest = m.lastgroup, m.group(0), ""
        if family == "nslabel":    # a field name, not a host: keep it as it is
            return text
        if family == "v6":
            length = _ipv6_length(text)
            if not length:
                return text
            text, rest = text[:length], text[length:]
            value = str(ipaddress.IPv6Address(text))
        else:
            value = text.replace("[.]", ".").replace("\\", "").lower()
        if family == "host" and _kept(value) and not re.fullmatch(r"host-\d+\.example", value):
            return text
        self.replacements += 1
        placeholder = self._table.get((family, value))
        if placeholder is None:
            self._count[family] += 1
            placeholder = self._table[family, value] = _placeholder(family, self._count[family])
        if "\\." in text or "[.]" in text:  # stays a valid, equally strict regex
            placeholder = placeholder.replace(".", "\\.")
        return placeholder + rest


def _placeholder(family: str, n: int) -> str:
    if family == "v4":
        # the documentation range first, then the benchmark range: both are never routed
        return f"192.0.2.{n}" if n < 255 else str(ipaddress.IPv4Address("198.18.0.0") + n)
    return {"host": f"host-{n}.example", "mail": f"user-{n}@mail.example",
            "v6": f"2001:db8::{n:x}", "ns": f"namespace-{n}"}[family]


# ------------------------------------------------------------------ cleaning


def _clean_text(text: str, counts: Counter) -> str:
    for pattern, repl in ((_URL_USERINFO, f"{_REMOVED}@"), (_AUTH_SCHEME, rf"\1 {_REMOVED}"),
                          (_QUERY_CREDENTIAL, rf"\1{_REMOVED}")):
        text, n = pattern.subn(repl, text)
        if n:
            counts["credential-like values"] += n
    return text


def _clean_value(node, counts: Counter):
    if isinstance(node, str):
        return _clean_text(node, counts)
    if isinstance(node, list):
        return [_clean_value(v, counts) for v in node]
    if not isinstance(node, dict):
        return node
    out = {}
    # a header, a query parameter or a cookie: {name: Authorization, value: …}
    named = isinstance(node.get("name"), str) and _CREDENTIAL_NAME.search(node["name"])
    for k, v in node.items():
        if k in ("env", "envFrom") and isinstance(v, list):
            counts["environment variables"] += 1
        elif isinstance(v, str) and v and (
                (k == "value" and named) or str(k).replace("-", "").replace("_", "").lower() in _CREDENTIAL_KEYS):
            counts["credential-like values"] += 1
            out[k] = _REMOVED
        else:
            out[k] = _clean_value(v, counts)
    return out


def clean(obj: dict, counts: Counter) -> dict:
    """A copy of `obj` without everything that must not leave the cluster."""
    o = dict(obj)
    if isinstance(o.get("metadata"), dict):
        md = o["metadata"] = dict(o["metadata"])
        if md.pop("managedFields", None) is not None:
            counts["managedFields"] += 1
        # Server bookkeeping the dashboard never shows: uid and resourceVersion name
        # the object inside its own cluster only, finalizers are controller-internal
        # names, and an ownerReference's uid repeats the owner's bookkeeping. The
        # owner's apiVersion, kind and name stay, so the relation is still readable.
        for field in ("uid", "resourceVersion", "finalizers"):
            if md.pop(field, None) is not None:
                counts["server bookkeeping"] += 1
        owners = md.get("ownerReferences")
        if isinstance(owners, list):
            # a fresh dict per owner: the input object must not be touched
            stripped = [{k: v for k, v in owner.items() if k != "uid"}
                        if isinstance(owner, dict) else owner for owner in owners]
            dropped = sum(len(owner) - len(new) for owner, new in zip(owners, stripped,
                                                                      strict=True)
                          if isinstance(owner, dict))
            if dropped:
                counts["server bookkeeping"] += dropped
                md["ownerReferences"] = stripped
        for field, one in (("annotations", "annotation"), ("labels", "label")):
            found = md.pop(field, None)
            if not isinstance(found, dict):
                continue
            kept = {k: v for k, v in found.items()
                    if k == _NAMESPACE_LABEL or k.startswith(_KEY_ALLOW_PREFIXES)}
            if _LAST_APPLIED in found:
                counts["last-applied annotation"] += 1
            dropped = len(found) - len(kept) - (_LAST_APPLIED in found)
            if dropped:
                counts[f"{one} outside the allow-list"] += dropped
            if kept:
                md[field] = kept
    if o.get("kind") == "Secret":  # not read today; its name may stay, its payload never
        for k in ("data", "stringData"):
            if o.pop(k, None) is not None:
                counts["Secret data"] += 1
    return _clean_value(o, counts)


# --------------------------------------------------------------------- scope


def _meta(obj: dict) -> tuple[str | None, str | None]:
    md = obj.get("metadata") or {}
    return md.get("namespace"), md.get("name")


def _in_scope(kube, namespace: str, gateway: str | None) -> list[tuple[str, dict]]:
    """(kind, object) pairs of a namespace, or of one Gateway with the routes attached to
    it from any namespace, the policies on them and the certificates of its listeners."""
    where = None if gateway else namespace
    listed = {kind: [o for o in kube.list_kind(kind, where) if where in (None, _meta(o)[0])]
              for kind, (_g, _v, _p, namespaced) in KIND_REGISTRY.items() if namespaced}
    if gateway:
        own = [o for o in listed["Gateway"] if _meta(o) == (namespace, gateway)]
        if not own:
            raise GatewayNotFound(f"gateway {namespace}/{gateway} was not found")
        listed["Gateway"] = own
        targets = {("Gateway", namespace, gateway)}
        for kind in listed:
            if kind == "Gateway" or kind in model.POLICY_KIND_NAMES:
                continue
            listed[kind] = [o for o in listed[kind] if _attached(o, namespace, gateway)]
            targets |= {(kind, *_meta(o)) for o in listed[kind]}
        for kind in model.POLICY_KIND_NAMES:
            listed[kind] = [o for o in listed[kind] if _targets(o, kind, targets)]
    classes = {(o.get("spec") or {}).get("gatewayClassName") for o in listed["Gateway"]}
    out = [("GatewayClass", o) for o in kube.list_kind("GatewayClass") if _meta(o)[1] in classes]
    return out + [(kind, o) for kind, objs in listed.items() for o in objs]


def _attached(route: dict, namespace: str, gateway: str) -> bool:
    refs = model.gateway_parent_refs((route.get("spec") or {}).get("parentRefs"))
    return any(p.get("name") == gateway and (p.get("namespace") or _meta(route)[0]) == namespace for p in refs)


def _targets(policy: dict, kind: str, targets: set[tuple]) -> bool:
    refs = model.policy_view(policy, kind)["targetRefs"]
    if refs and all(t["kind"] in KIND_REGISTRY for t in refs):
        return any((t["kind"], t["namespace"], t["name"]) in targets for t in refs)
    # selected by label or attached to a backend: only its namespace says it may matter
    return _meta(policy)[0] in {ns for _kind, ns, _name in targets}


def _certificates(kube, found: list[tuple[str, dict]], namespace: str,
                  gateway: str | None) -> tuple[list[dict], str]:
    if not gateway:
        return kube.certificates(namespace)
    wanted: dict[str, set[str]] = {}
    for kind, o in found:
        for listener in (o.get("spec") or {}).get("listeners") or [] if kind == "Gateway" else []:
            for ref in (listener.get("tls") or {}).get("certificateRefs") or []:
                wanted.setdefault(ref.get("namespace") or namespace, set()).add(ref.get("name"))
    out, states = [], []
    for ns, secrets in sorted(wanted.items()):
        certs, state = kube.certificates(ns)
        states.append(state)
        out += [c for c in certs if (c.get("spec") or {}).get("secretName") in secrets]
    return out, next((s for s in states if s != "ok"), "ok") if states else "not needed"


def _services(kube, found: list[tuple[str, dict]], namespace: str, gateway: str | None) -> list[dict]:
    """Ready endpoints of the services in scope: those of the namespace, and every service a
    route names. `null` means that no EndpointSlice was seen, often a missing service."""
    names: set[tuple[str, str]] = set()
    for _kind, o in found:
        for rule in (o.get("spec") or {}).get("rules") or []:
            for b in rule.get("backendRefs") or []:
                if b.get("kind", "Service") == "Service" and b.get("name"):
                    names.add((b.get("namespace") or _meta(o)[0] or namespace, b["name"]))
    counts: dict[str, int] = {}
    for ns in {ns for ns, _name in names} | ({namespace} if not gateway else set()):
        counts.update(kube.endpoint_counts(ns))
    if not gateway:
        names |= {tuple(key.split("/", 1)) for key in counts if key.startswith(namespace + "/")}
    return [{"namespace": ns, "name": name, "readyEndpoints": counts.get(f"{ns}/{name}")}
            for ns, name in sorted(names)]


def _health(cleaned: list[tuple[str, dict]]) -> list[dict]:
    """Computed health per object, with the conditions that carry the reasons."""
    rows = []
    for kind, o in cleaned:
        ns, name = _meta(o)
        status = o.get("status") or {}
        nested = [c for p in (status.get("parents") or []) + (status.get("ancestors") or [])
                  for c in p.get("conditions") or []]
        rows.append({"kind": kind, "namespace": ns, "name": name, **model.object_health(kind, o),
                     "reasons": [{k: c.get(k) for k in ("type", "status", "reason", "message")}
                                 for c in (status.get("conditions") or []) + nested]})
    return rows


def _namespaces(kube, node, known: set[str]) -> set[str]:
    """Every namespace name in sight: those of the cluster, when it lets us list them, and
    those the objects themselves name."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("namespace", _NAMESPACE_LABEL) and isinstance(v, str) and v:
                known.add(v)
            _namespaces(kube, v, known)
        if node.get("key") == _NAMESPACE_LABEL:  # a matchExpressions entry
            known |= {v for v in node.get("values") or [] if isinstance(v, str) and v}
    elif isinstance(node, list):
        for v in node:
            _namespaces(kube, v, known)
    return known


# --------------------------------------------------------------------- build


def _json_bytes(data) -> bytes:
    return (json.dumps(data, indent=2, default=str) + "\n").encode()


def _too_large(what: str, gateway: str | None) -> BundleTooLarge:
    return BundleTooLarge(f"This scope holds {what}. " + (
        "Open the objects you need one by one and copy their YAML instead." if gateway
        else "Narrow the scope: export one gateway instead of the namespace."))


def build(kube, *, namespace: str, gateway: str | None = None, redact: bool = True,
          switches: dict | None = None) -> tuple[bytes, int, str]:
    """Build the archive in memory: (zip bytes, object count, name of the scope for the file).

    Raises BundleTooLarge and GatewayNotFound; both messages are sentences for the user.
    """
    found = _in_scope(kube, namespace, gateway)
    certs, cert_state = _certificates(kube, found, namespace, gateway)
    found += [("Certificate", c) for c in certs]
    if len(found) > MAX_BUNDLE_OBJECTS:
        raise _too_large(f"{len(found)} objects and a bundle may hold {MAX_BUNDLE_OBJECTS}", gateway)

    counts: Counter = Counter()
    cleaned = [(kind, clean(o, counts)) for kind, o in found]
    health, services = _health(cleaned), _services(kube, found, namespace, gateway)
    rids = [resource_id(group, plural) for group, _v, plural, _n in KIND_REGISTRY.values()]
    rids += [resource_id("", "services"), resource_id("discovery.k8s.io", "endpointslices")]
    unreadable = kube.incomplete(rids, None if gateway else namespace)
    classes = [{"name": _meta(o)[1], "controller": (o.get("spec") or {}).get("controllerName"),
                "supportedFeatures": model.supported_features(o)}
               for kind, o in cleaned if kind == "GatewayClass"]
    scope = {"type": "gateway" if gateway else "namespace", "namespace": namespace,
             **({"gateway": gateway} if gateway else {})}

    known = _namespaces(kube, [[o for _k, o in cleaned], services], {namespace})
    red = Redactor(known | set(kube.list_namespaces()) if redact else set())

    def out(node):
        return red.apply(node) if redact else node

    files: list[tuple[str, bytes]] = []
    size = 0
    for kind, o in cleaned:
        plural = KIND_REGISTRY[kind][2] if kind in KIND_REGISTRY else "certificates"
        path = "/".join(out(part) for part in _meta(o) if part)
        # apiVersion and kind are not data; an unknown group must stay readable
        body = {**out(o), **{k: o[k] for k in ("apiVersion", "kind") if k in o}}
        files.append((f"objects/{plural}/{path}.yaml",
                      yaml.safe_dump(body, sort_keys=False, allow_unicode=True).encode()))
        size += len(files[-1][1])
        if size > MAX_BUNDLE_BYTES:
            raise _too_large(f"more than {MAX_BUNDLE_BYTES // (1024 * 1024)} MiB, the most a bundle "
                             "may hold", gateway)
    files += [("health.json", _json_bytes(out(health))),
              ("services.json", _json_bytes(out(services))),
              ("capabilities.json", _json_bytes({**kube.capabilities(), "classes": out(classes)})),
              ("config.json", _json_bytes(switches or {}))]
    scope = {**out(scope), "type": scope["type"]}
    per_kind = Counter(kind for kind, _o in cleaned)
    manifest = {
        "kind": "gateway-api-ui diagnostics bundle",
        "formatVersion": 1,
        "dashboardVersion": DASHBOARD_VERSION,
        "kubernetesVersion": kube.server_version(),
        "generatedAt": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "scope": scope,
        "redacted": redact,
        "objectCounts": {kind: per_kind.get(kind, 0) for kind in (*KIND_REGISTRY, "Certificate")},
        "removed": dict(sorted(counts.items())),
        "unreadable": unreadable,
        "certificatesRead": cert_state,
        "redaction": {"values": red.values(), "replacements": red.replacements},
        "limits": {"objects": MAX_BUNDLE_OBJECTS, "bytes": MAX_BUNDLE_BYTES},
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in [("manifest.json", _json_bytes(manifest)), *files]:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))  # comparable bundles
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)
    return buf.getvalue(), len(cleaned), "-".join(filter(None, (scope["namespace"], scope.get("gateway"))))
