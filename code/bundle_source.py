"""Opening a diagnostics bundle from disk: hardened reading plus the KubeClient stand-in.

This is the read twin of bundle.py: a supporter starts the dashboard with
`BUNDLE_FILE=/path/bundle.zip` and sees the views of the exported bundle without a
cluster. Two parts live here:

- `load_bundle` turns the file into a `Bundle`. Every limit is applied BEFORE
  anything is unpacked: the file size is checked with `os.stat`, the entry count
  against the directory, and the per-entry and total sizes while streaming, so a
  zip bomb never grows in memory. Entry names must match the export layout
  exactly; encrypted entries, links, directories, duplicate names and YAML
  aliases are refused. Every failure raises `BundleError` whose message is one
  plain sentence - the process prints it and exits, without a traceback.
- `BundleKube` answers the read calls of `KubeClient` from the opened bundle. It
  is plugged in through the same `kube_factory` seam as the real client, so no
  Kubernetes client is ever built in bundle mode. What a bundle cannot know is
  reported as unknown, never as "broken": a backend Service that is not in the
  bundle stays unnamed rather than "not found".
"""

from __future__ import annotations

import json
import os
import re
import zipfile
import zlib
from dataclasses import dataclass, field

import certs
import yaml
from k8s import DIAG_RESOURCES, KIND_REGISTRY, POLICY_KINDS, rbac_rule, rbac_yaml, resource_id

# Limits, enforced before anything is unpacked. They mirror the export limits in
# bundle.py (MAX_BUNDLE_OBJECTS / MAX_BUNDLE_BYTES) with a margin for the JSON files
# that ride along with the objects.
MAX_BUNDLE_FILE_BYTES = 32 * 1024 * 1024   # the ZIP file on disk
MAX_BUNDLE_ENTRIES = 500                   # export caps objects at 400, plus the 5 JSON files
MAX_ENTRY_BYTES = 16 * 1024 * 1024         # one entry, unpacked
MAX_TOTAL_BYTES = 24 * 1024 * 1024         # all entries together, unpacked
MAX_COMPRESSION_RATIO = 200                # YAML deflates ~5-10x; far more means a zip bomb

# The format version this dashboard writes and opens. Bundles without the field are
# version 1 (the format before the field existed) and stay readable.
FORMAT_VERSION = 1

_CERTIFICATE = "Certificate"
# plural -> the one kind that may sit under it. The export writes one file per object
# under objects/<plural>/<namespace?>/<name>.yaml.
_PLURAL_KINDS: dict[str, str] = {reg[2]: kind for kind, reg in KIND_REGISTRY.items()}
_PLURAL_KINDS["certificates"] = _CERTIFICATE

_JSON_ENTRIES = ("manifest.json", "health.json", "services.json", "capabilities.json",
                 "config.json")
# Object names are RFC 1123 subdomains (lowercase, digits, dots, dashes) and namespaces
# are RFC 1123 labels; redacted names are placeholders of the same shape.
_OBJECT_NAME = r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?"
_NAMESPACE = r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?"
_ENTRY_RE = re.compile(
    rf"^(?P<json>(?:{'|'.join(re.escape(n) for n in _JSON_ENTRIES)}))$"
    rf"|^objects/(?P<plural>[a-z][a-z-]*)/(?:(?P<ns>{_NAMESPACE})/)?(?P<name>{_OBJECT_NAME})\.yaml$", re.ASCII)


class _Loader(yaml.SafeLoader):
    """Kubernetes objects are JSON: a date stays the text it is and never becomes a Python object. The parser is the
    Python one on purpose: endless nesting ends in an exception there, not in a crash of the C library."""


_Loader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()}


def _dicts(value) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


class BundleError(Exception):
    """The bundle cannot be opened; the message is one plain sentence."""


@dataclass
class Bundle:
    """Everything one bundle file holds, with what was skipped and why."""

    path: str
    manifest: dict
    objects: list[tuple[str, dict]]          # (plural, object) as stored per zip entry
    health: list = field(default_factory=list)
    services: list = field(default_factory=list)
    capabilities: dict = field(default_factory=dict)
    config: dict = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)   # objects not shown, with the reason


def _fail(message: str) -> BundleError:
    return BundleError(message)


def _read_entry(zf: zipfile.ZipFile, info: zipfile.ZipInfo, total: int) -> bytes:
    """One entry, read in chunks so the size caps hold no matter what the header claims."""
    data = bytearray()
    try:
        with zf.open(info) as fh:
            while True:
                chunk = fh.read(64 * 1024)
                if not chunk:
                    break
                data += chunk
                if len(data) > MAX_ENTRY_BYTES:
                    raise _fail(f"The bundle entry {info.filename!r} is larger than "
                                f"{MAX_ENTRY_BYTES // (1024 * 1024)} MiB, the most one entry may hold.")
                if total + len(data) > MAX_TOTAL_BYTES:
                    raise _fail(f"The bundle expands to more than {MAX_TOTAL_BYTES // (1024 * 1024)} "
                                "MiB, the most a bundle may hold.")
                if info.compress_size and len(data) > max(info.compress_size, 4096) * MAX_COMPRESSION_RATIO:
                    raise _fail(f"The bundle entry {info.filename!r} expands far beyond its compressed "
                                "size; the bundle looks like a zip bomb.")
    except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
        raise _fail(f"The bundle is damaged: {info.filename!r} does not match its checksum.") from exc
    return bytes(data)


def _load_yaml_object(name: str, raw: bytes, skipped: list[str]) -> tuple[str, dict] | None:
    """One objects/<plural>/... entry: validated YAML, one document, no aliases.

    Objects this dashboard does not know are skipped and counted, so a bundle made by
    another version still opens with everything else.
    """
    text = raw.decode("utf-8", errors="replace")
    docs = 0
    try:
        for event in yaml.parse(text):
            if isinstance(event, yaml.AliasEvent):
                raise _fail(f"The bundle object {name!r} uses YAML aliases; "
                            "bundles never contain them.")
            if isinstance(event, yaml.DocumentStartEvent):
                docs += 1
                if docs > 1:
                    raise _fail(f"The bundle object {name!r} holds more than one YAML document.")
    except (yaml.YAMLError, RecursionError):
        raise _fail(f"The bundle object {name!r} is not valid YAML.") from None
    try:
        obj = yaml.load(text, _Loader)  # noqa: S506 - a subclass of the safe loader
    except (yaml.YAMLError, ValueError, RecursionError):  # also a number no program can hold, or endless nesting
        raise _fail(f"The bundle object {name!r} is not valid YAML.") from None
    plural_m = _ENTRY_RE.match(name)
    plural = plural_m["plural"] if plural_m else ""
    known_kind = _PLURAL_KINDS.get(plural)
    meta = obj.get("metadata") if isinstance(obj, dict) else None
    if not isinstance(obj, dict) or not isinstance(meta, dict) or not isinstance(meta.get("name"), str):
        skipped.append(f"{name} (no object name)")
        return None
    if known_kind is None:
        skipped.append(f"{name} (unknown resource type {plural!r})")
        return None
    # the zip path decides the kind; a written kind only guards against a mixed-up bundle
    if obj.get("kind") not in (None, known_kind):
        skipped.append(f"{name} (not a {known_kind})")
        return None
    return plural, obj


def load_bundle(path: str) -> Bundle:
    """Open a bundle file with every limit applied before anything is unpacked."""
    try:
        if os.stat(path).st_size > MAX_BUNDLE_FILE_BYTES:
            raise _fail(f"The bundle file is larger than {MAX_BUNDLE_FILE_BYTES // (1024 * 1024)} "
                        "MiB, the most a bundle may hold.")
    except OSError:
        raise _fail("The bundle file does not exist or cannot be read.") from None

    entries: dict[str, bytes] = {}
    objects: list[tuple[str, dict]] = []
    skipped: list[str] = []
    total = 0
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_BUNDLE_ENTRIES:
                raise _fail(f"The bundle holds more than {MAX_BUNDLE_ENTRIES} entries; "
                            "it is not a diagnostics bundle.")
            seen: set[str] = set()
            for info in infos:
                name = info.filename
                if name in seen:
                    raise _fail(f"The bundle entry {name!r} appears twice.")
                seen.add(name)
                if info.flag_bits & 0x1:
                    raise _fail(f"The bundle entry {name!r} is encrypted; "
                                "diagnostics bundles are never encrypted.")
                if info.is_dir() or name.endswith("/") or (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise _fail(f"The bundle entry {name!r} is a folder or a link; "
                                "bundles hold regular files only.")
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise _fail(f"The bundle entry {name!r} is packed with a method the export never uses.")
                if not _ENTRY_RE.fullmatch(name):
                    raise _fail(f"The bundle entry {name!r} is not part of a diagnostics bundle.")
                data = _read_entry(zf, info, total)
                total += len(data)
                entries[name] = data
    except zipfile.BadZipFile:
        raise _fail("The bundle is not a valid zip archive.") from None
    except OSError:
        raise _fail("The bundle file cannot be read.") from None

    if "manifest.json" not in entries:
        raise _fail("The bundle holds no manifest.json; it is not a diagnostics bundle.")
    try:
        manifest = json.loads(entries["manifest.json"])
    except (ValueError, RecursionError):
        raise _fail("The bundle manifest is not valid JSON.") from None
    if not isinstance(manifest, dict):
        raise _fail("The bundle manifest is not a JSON object.")
    version = manifest.get("formatVersion", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise _fail("The bundle manifest has no format version this dashboard understands.")
    if version > FORMAT_VERSION:
        raise _fail(f"The bundle was made by a newer version of this dashboard "
                    f"(format version {version}); update the dashboard to open it.")

    for name, data in entries.items():
        if name.endswith(".yaml"):
            got = _load_yaml_object(name, data, skipped)
            if got:
                objects.append(got)

    def _json_list(name: str) -> list:
        try:
            parsed = json.loads(entries[name]) if name in entries else []
        except (ValueError, RecursionError):
            raise _fail(f"The bundle file {name!r} is not valid JSON.") from None
        return parsed if isinstance(parsed, list) else []

    def _json_dict(name: str) -> dict:
        try:
            parsed = json.loads(entries[name]) if name in entries else {}
        except (ValueError, RecursionError):
            raise _fail(f"The bundle file {name!r} is not valid JSON.") from None
        return parsed if isinstance(parsed, dict) else {}

    return Bundle(path=path, manifest=manifest, objects=objects,
                  health=_json_list("health.json"), services=_json_list("services.json"),
                  capabilities=_json_dict("capabilities.json"), config=_json_dict("config.json"),
                  skipped=skipped)


# ---------------------------------------------------------------------------
# BundleKube: the read half of KubeClient, answered from a bundle
# ---------------------------------------------------------------------------


class BundleKube:
    """Answers the read calls app.py makes, from an opened `Bundle`.

    Mirrors the read surface of `KubeClient` (see the parity test); writes are
    refused. Everything the bundle does not record is reported as unknown or
    empty - never as an error, because no cluster was asked.
    """

    in_cluster = False
    context_name = "diagnostics bundle"
    # the informer machinery exists only on the live client: a bundle holds no
    # live streams to stop or refresh, and /api/context reports the bundle mode
    informers = None
    cache_mode = "bundle"

    def __init__(self, data: Bundle) -> None:
        self.data = data
        m = data.manifest
        self.manifest = m
        # the moment the bundle was exported stands in for "now" everywhere
        when, scope = m.get("generatedAt"), m.get("scope")
        self.export_time = certs.parse_time(when) if isinstance(when, str) else None
        self._unreadable = [g for g in _dicts(m.get("unreadable")) if isinstance(g.get("resource"), str)]
        self._scope_ns = scope.get("namespace") if isinstance(scope, dict) else None
        self._by_plural: dict[str, list[dict]] = {}
        for plural, obj in data.objects:
            self._by_plural.setdefault(plural, []).append(obj)
        cap = data.capabilities if isinstance(data.capabilities, dict) else {}
        self._capabilities = {k: v for k, v in cap.items() if k != "classes"}
        self._capabilities["resources"] = [r for r in _dicts(cap.get("resources")) if isinstance(r.get("kind"), str)]
        # /api/ai/routes reads the resolved CRD versions; the bundle knows them as of
        # the export, from the capability report.
        self._resolved_version: dict[str, str | None] = {}
        for r in self._capabilities["resources"]:
            plural = KIND_REGISTRY.get(r.get("kind"), (None, None, None, None))[2]
            if plural:
                self._resolved_version[plural] = r.get("version")
        # The export stores services as {"namespace", "name", "readyEndpoints"} only;
        # Service specs (type, clusterIP, ports) are not part of a bundle, so they
        # stay unknown instead of pretending to be empty.
        self._services: dict[str, dict] = {}
        self._endpoints: dict[str, int] = {}
        for svc in data.services:
            if not isinstance(svc, dict):
                continue
            ns, name = svc.get("namespace"), svc.get("name")
            if isinstance(ns, str) and ns and isinstance(name, str) and name:
                self._services[f"{ns}/{name}"] = {"type": None, "clusterIP": None, "ports": []}
                ready = svc.get("readyEndpoints")
                if isinstance(ready, int) and not isinstance(ready, bool):
                    self._endpoints[f"{ns}/{name}"] = ready

    # ----- identity -------------------------------------------------------

    def server_version(self) -> str | None:
        version = self.manifest.get("kubernetesVersion")
        return version if isinstance(version, str) and version else None

    def invalidate(self) -> None:
        pass  # a bundle never changes while it is open

    def capabilities(self) -> dict:
        # the stored report minus `classes`: the app re-derives classes from the
        # GatewayClass objects, exactly as it does for a live cluster
        return dict(self._capabilities)

    # ----- what could not be read at export time --------------------------

    def incomplete(self, resources: list[str], namespace: str | None = None) -> list[dict]:
        # The manifest stores the gaps of the whole export scope; a narrower namespace
        # filter cannot be reconstructed and would only hide them.
        return [g for g in self._unreadable if g.get("resource") in resources]

    def diagnostics(self) -> dict:
        """The access ledger as it was at export time.

        A bundle carries no live RBAC truth: each resource was readable at export
        (lastSuccess = export time), or the manifest says how its read failed.
        """
        unread = {g.get("resource"): g for g in self._unreadable}
        cap_by_rid: dict[str, dict] = {}
        for r in self._capabilities["resources"]:
            reg = KIND_REGISTRY.get(r.get("kind"))
            if reg:
                cap_by_rid[resource_id(reg[0], reg[2])] = r
        when = (self.export_time.isoformat(timespec="seconds").replace("+00:00", "Z")
                if self.export_time else None)
        items = []
        for group, plural, kind, required in DIAG_RESOURCES:
            rid = resource_id(group, plural)
            gap = unread.get(rid)
            res = cap_by_rid.get(rid)
            if gap:
                state = gap.get("class") if gap.get("class") in ("forbidden", "error") else "error"
                version = None
            elif res is not None:
                version = res.get("version")
                state = "absent" if version is None and not res.get("servedVersions") else "ok"
            else:
                state, version = "unknown", None
            rule = rbac_rule(group, plural) if state == "forbidden" else None
            items.append({
                "resource": rid, "group": group, "plural": plural, "kind": kind,
                "required": required, "state": state, "version": version,
                "listAllowed": {"ok": True, "forbidden": False}.get(state),
                # the bundle proves a successful list as of the export; nothing else is known
                "lastSuccess": when if state == "ok" else None,
                "lastError": ({"class": gap.get("class"), "status": gap.get("status"), "at": when}
                              if gap else None),
                "failingScopes": [],
                "rule": rule,
                "ruleYaml": rbac_yaml([rule]) if rule else None,
            })
        summary = dict.fromkeys(("ok", "absent", "forbidden", "error", "unknown"), 0)
        for i in items:
            summary[i["state"]] += 1
        missing = [i["rule"] for i in items if i["rule"]]
        return {"items": items, "summary": summary,
                "missingRulesYaml": rbac_yaml(missing) if missing else None}

    # ----- listings -------------------------------------------------------

    def _in(self, plural: str, namespace: str | None) -> list[dict]:
        return [o for o in self._by_plural.get(plural, [])
                if namespace in (None, (o.get("metadata") or {}).get("namespace"))]

    def list_gateway(self, plural: str, namespace: str | None = None) -> list[dict]:
        return self._in(plural, namespace)

    def list_ai(self, plural: str, namespace: str | None = None) -> list[dict]:
        return self._in(plural, namespace)

    def list_kind(self, kind: str, namespace: str | None = None) -> list[dict]:
        plural = KIND_REGISTRY.get(kind, (None, None, None, False))[2] if kind in KIND_REGISTRY \
            else "certificates" if kind == _CERTIFICATE else None
        return self._in(plural, namespace) if plural else []

    def certificates(self, namespace: str | None = None) -> tuple[list[dict], str]:
        state = self.manifest.get("certificatesRead")
        if state not in ("ok", "absent", "forbidden", "error"):
            state = "error"  # a state this dashboard does not know: say so, do not guess
        if state != "ok":
            return [], state
        return self._in("certificates", namespace), "ok"

    def policy_available(self, kind: str) -> bool:
        """Whether the policy CRD existed at export time, from the capability report.

        Deliberately not "objects of this kind are in the bundle": a policy CRD can be
        installed while the scope holds no policy of that kind. Like KubeClient, only
        policy kinds are ever reported available.
        """
        if kind not in POLICY_KINDS:
            return False
        for r in self._capabilities["resources"]:
            if r.get("kind") == kind:
                return r.get("version") is not None or bool(r.get("servedVersions"))
        return False

    def list_namespaces(self) -> list[str]:
        found = {ns for objs in self._by_plural.values() for o in objs
                 if isinstance(ns := (o.get("metadata") or {}).get("namespace"), str) and ns}
        if isinstance(self._scope_ns, str) and self._scope_ns:
            found.add(self._scope_ns)
        return sorted(found)

    def namespace_labels(self) -> dict[str, dict[str, str]] | None:
        return None  # namespace labels are not part of a bundle; callers treat None as unknown

    def list_services(self, namespace: str | None = None) -> dict[str, dict]:
        return {k: v for k, v in self._services.items() if namespace in (None, k.split("/", 1)[0])}

    def endpoint_counts(self, namespace: str | None = None) -> dict[str, int]:
        return {k: v for k, v in self._endpoints.items() if namespace in (None, k.split("/", 1)[0])}

    # ----- writes: refused ------------------------------------------------

    def apply_object(self, obj: dict, dry_run: bool = False) -> dict:
        raise ValueError("This dashboard is showing a diagnostics bundle; "
                         "nothing can be created or changed from it.")

    def delete_object(self, kind: str, name: str, namespace: str | None) -> None:
        raise ValueError("This dashboard is showing a diagnostics bundle; "
                         "nothing can be deleted from it.")

    # ----- informer machinery: harmless no-ops -----------------------------

    def refresh_kind(self, kind: str) -> None:
        """A bundle is a fixed picture of one past moment: nothing to re-list."""

    def stop_informers(self) -> None:
        """A bundle never ran informers; app shutdown calls this harmlessly."""
