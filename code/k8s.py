"""Kubernetes access layer.

Loads either an in-cluster ServiceAccount config (when running inside a pod) or a
kubeconfig context (for local use), and exposes thin, cached readers for the
Gateway API CRDs plus the core resources we need to resolve backends.

Everything here is read-only: we only ever call `list_*`. The class tolerates
missing CRDs (e.g. a cluster without the Envoy AI Gateway installed) by returning
empty results instead of raising.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import urllib3
from kubernetes import client, config
from kubernetes.client.rest import ApiException

# resourceVersion=0 lets the apiserver answer a LIST from its watch cache instead of a quorum
# read from etcd. Cheaper on large clusters; the data can trail etcd by a moment. Used for
# the dashboard's read LISTs only, never for writes or the read before a replace.
WATCH_CACHE = {"resource_version": "0"}

# After this app has written an object, or the cache was invalidated on request, the next
# reads must show the result. The watch cache gives no such guarantee, so reads are exact
# (quorum) for this many seconds after an invalidation.
EXACT_READS_AFTER_INVALIDATE = 10.0

# Every read carries this timeout: the kubernetes client waits forever otherwise, and the
# per-key singleflight queues every caller for that kind behind one hung call.
READ_TIMEOUT = 30.0

# Writes are bounded tighter than reads. A write that outlives this timeout is NOT reported
# as failed: the apiserver may still have applied the change, so the result on the cluster
# is unknown until the object is read back.
WRITE_TIMEOUT = 15.0


class WriteTimeout(Exception):
    """The apiserver did not answer an apply or delete within WRITE_TIMEOUT. The change may
    still have taken effect: only reading the object tells."""


class _Retry(urllib3.Retry):
    """The retries of the Kubernetes client, except after a read timeout. urllib3 repeats GET,
    PUT and DELETE three times, which makes four times the timeout and repeats a write that
    may have been done."""

    def increment(self, method=None, url=None, response=None, error=None, _pool=None, _stacktrace=None):
        if isinstance(error, urllib3.exceptions.ReadTimeoutError):
            raise error
        return super().increment(method, url, response, error, _pool, _stacktrace)


def _bounded(op, *args, **kwargs):
    """One write to the apiserver, with the timeout; no answer in time becomes WriteTimeout."""
    try:
        return op(*args, _request_timeout=WRITE_TIMEOUT, **kwargs)
    except urllib3.exceptions.ReadTimeoutError as exc:
        raise WriteTimeout(f"no answer within {WRITE_TIMEOUT:.0f}s") from exc


GROUP = "gateway.networking.k8s.io"
AI_GROUP = "aigateway.envoyproxy.io"
ENVOY_GW_GROUP = "gateway.envoyproxy.io"
CERT_MANAGER_GROUP = "cert-manager.io"

# plural -> ordered list of versions to try (newest first). The reader walks the
# list and uses the first version the apiserver actually serves.
GATEWAY_RESOURCES: dict[str, list[str]] = {
    "gatewayclasses": ["v1", "v1beta1"],
    "gateways": ["v1", "v1beta1"],
    "httproutes": ["v1", "v1beta1"],
    "grpcroutes": ["v1", "v1alpha2"],
    # TLS/TCP/UDPRoute graduated to v1 (standard channel) in Gateway API v1.7;
    # older clusters only serve the v1alpha* versions, so probe v1 first.
    "tlsroutes": ["v1", "v1alpha3", "v1alpha2"],
    "tcproutes": ["v1", "v1alpha2"],
    "udproutes": ["v1", "v1alpha2"],
    "referencegrants": ["v1", "v1beta1", "v1alpha2"],
}

AI_RESOURCES: dict[str, list[str]] = {
    "aigatewayroutes": ["v1alpha1"],
    "aiservicebackends": ["v1alpha1"],
}

# Envoy Gateway / AI Gateway policy CRDs (optional — absent on plain Cilium).
# kind -> plural, used for the Policies view and target resolution.
POLICY_KINDS: dict[str, str] = {
    "SecurityPolicy": "securitypolicies",
    "ClientTrafficPolicy": "clienttrafficpolicies",
    "BackendTrafficPolicy": "backendtrafficpolicies",
    "BackendSecurityPolicy": "backendsecuritypolicies",
}

# Central kind registry: kind -> (group, versions newest-first, plural, namespaced).
# Powers list_kind(), the object detail endpoint and related-resource resolution.
KIND_REGISTRY: dict[str, tuple[str, list[str], str, bool]] = {
    "GatewayClass": (GROUP, ["v1", "v1beta1"], "gatewayclasses", False),
    "Gateway": (GROUP, ["v1", "v1beta1"], "gateways", True),
    "HTTPRoute": (GROUP, ["v1", "v1beta1"], "httproutes", True),
    "GRPCRoute": (GROUP, ["v1", "v1alpha2"], "grpcroutes", True),
    "TLSRoute": (GROUP, ["v1", "v1alpha3", "v1alpha2"], "tlsroutes", True),
    "TCPRoute": (GROUP, ["v1", "v1alpha2"], "tcproutes", True),
    "AIGatewayRoute": (AI_GROUP, ["v1alpha1"], "aigatewayroutes", True),
    "SecurityPolicy": (ENVOY_GW_GROUP, ["v1alpha1"], "securitypolicies", True),
    "ClientTrafficPolicy": (ENVOY_GW_GROUP, ["v1alpha1"], "clienttrafficpolicies", True),
    "BackendTrafficPolicy": (ENVOY_GW_GROUP, ["v1alpha1"], "backendtrafficpolicies", True),
    "BackendSecurityPolicy": (AI_GROUP, ["v1alpha1"], "backendsecuritypolicies", True),
}

# Read-only extras shown by /api/capabilities. Deliberately NOT in KIND_REGISTRY, so
# they cannot be applied or deleted through the write endpoints.
CAPABILITY_EXTRA: list[tuple[str, str, list[str], str]] = [
    ("UDPRoute", GROUP, ["v1", "v1alpha2"], "udproutes"),
    ("ReferenceGrant", GROUP, ["v1", "v1beta1", "v1alpha2"], "referencegrants"),
    ("BackendTLSPolicy", GROUP, ["v1", "v1alpha3"], "backendtlspolicies"),
    # Detected only: there is no list or detail view for ListenerSets yet.
    ("ListenerSet", GROUP, ["v1"], "listenersets"),
]

# The upstream Gateway API release the `channel` statements below refer to.
UPSTREAM_RELEASE = "v1.7.0"
BUNDLE_VERSION_ANNOTATION = "gateway.networking.k8s.io/bundle-version"
BUNDLE_CHANNEL_ANNOTATION = "gateway.networking.k8s.io/channel"

# Channel of each Gateway API kind in the current official release (v1.7.0): all of
# them ship in the Standard channel at v1 (config/crd/standard in the release).
# Other API groups are controller-specific.
GATEWAY_API_STANDARD = {"GatewayClass", "Gateway", "HTTPRoute", "GRPCRoute", "TLSRoute",
                        "TCPRoute", "UDPRoute", "ReferenceGrant", "BackendTLSPolicy", "ListenerSet"}

CLUSTER_SCOPED = {"gatewayclasses"}


@dataclass
class _CacheEntry:
    value: Any
    expires: float


# ---------------------------------------------------------------------------
# Access ledger: what each LIST the dashboard makes actually returned
# ---------------------------------------------------------------------------

CORE_GROUP = "core"  # label of the "" API group in resource ids
CLUSTER_WIDE = "*"   # scope of a read across all namespaces (or of a cluster-scoped kind)

# Every resource the dashboard lists: (api group, plural, kind, required). `required` ones are
# expected on every cluster; the others are optional CRDs, so "absent" is normal for them.
DIAG_RESOURCES: list[tuple[str, str, str, bool]] = [
    (GROUP, "gatewayclasses", "GatewayClass", True),
    (GROUP, "gateways", "Gateway", True),
    (GROUP, "httproutes", "HTTPRoute", True),
    (GROUP, "grpcroutes", "GRPCRoute", False),
    (GROUP, "tlsroutes", "TLSRoute", False),
    (GROUP, "tcproutes", "TCPRoute", False),
    (GROUP, "udproutes", "UDPRoute", False),
    (ENVOY_GW_GROUP, "securitypolicies", "SecurityPolicy", False),
    (ENVOY_GW_GROUP, "clienttrafficpolicies", "ClientTrafficPolicy", False),
    (ENVOY_GW_GROUP, "backendtrafficpolicies", "BackendTrafficPolicy", False),
    (AI_GROUP, "backendsecuritypolicies", "BackendSecurityPolicy", False),
    (AI_GROUP, "aigatewayroutes", "AIGatewayRoute", False),
    # Optional: listener certificate expiry is read from these, never from Secrets.
    (CERT_MANAGER_GROUP, "certificates", "Certificate", False),
    ("", "namespaces", "Namespace", True),
    ("", "services", "Service", True),
    ("discovery.k8s.io", "endpointslices", "EndpointSlice", True),
]

# The read rules of the chart's ClusterRole (charts/gateway-api-ui/templates/rbac.yaml and
# deploy/rbac.yaml), as (apiGroup, resources). A test keeps this in step with the chart.
REFERENCE_RBAC: list[tuple[str, list[str]]] = [
    (GROUP, ["gatewayclasses", "gateways", "httproutes", "grpcroutes", "tlsroutes", "tcproutes",
             "udproutes", "referencegrants"]),
    (GROUP, ["backendtlspolicies", "listenersets"]),
    (ENVOY_GW_GROUP, ["securitypolicies", "clienttrafficpolicies", "backendtrafficpolicies"]),
    (AI_GROUP, ["aigatewayroutes", "aiservicebackends", "backendsecuritypolicies"]),
    # cert-manager Certificates only: listener certificate expiry. Never Secrets.
    (CERT_MANAGER_GROUP, ["certificates"]),
    ("", ["namespaces", "services"]),
    ("discovery.k8s.io", ["endpointslices"]),
]
RBAC_VERBS = ["get", "list", "watch"]


def resource_id(group: str, plural: str) -> str:
    return f"{group or CORE_GROUP}/{plural}"


# (group, plural) -> versions to try, for every CRD in DIAG_RESOURCES
_CRD_VERSIONS: dict[tuple[str, str], list[str]] = {
    **{(GROUP, p): v for p, v in GATEWAY_RESOURCES.items()},
    **{(AI_GROUP, p): v for p, v in AI_RESOURCES.items()},
    **{(g, p): v for g, v, p, _ns in KIND_REGISTRY.values()},
    (CERT_MANAGER_GROUP, "certificates"): ["v1"],
}

_CLUSTER_SCOPED_IDS = {resource_id(GROUP, p) for p in CLUSTER_SCOPED} | {resource_id("", "namespaces")}

_DIAG_BY_ID = {resource_id(g, p): (g, p, kind, req) for g, p, kind, req in DIAG_RESOURCES}


def resource_label(rid: str) -> str:
    """Display name (the kind) of a resource id; the id itself when unknown."""
    hit = _DIAG_BY_ID.get(rid)
    return hit[2] if hit else rid


def rbac_rule(group: str, plural: str) -> dict | None:
    """The ClusterRole rule that grants reading one resource, or None when the chart's
    ClusterRole does not cover it (so there is no reference to build from)."""
    for g, resources in REFERENCE_RBAC:
        if g == group and plural in resources:
            return {"apiGroups": [group], "resources": [plural], "verbs": list(RBAC_VERBS)}
    return None


def rbac_yaml(rules: list[dict]) -> str:
    """Paste-ready `rules:` entries, merged per API group, in the chart's flow style."""
    by_group: dict[str, list[str]] = {}
    for r in rules:
        for g in r["apiGroups"]:
            for res in r["resources"]:
                if res not in by_group.setdefault(g, []):
                    by_group[g].append(res)
    out = []
    for g, resources in by_group.items():
        out += [f"- apiGroups: {json.dumps([g])}",
                f"  resources: {json.dumps(resources)}",
                f"  verbs: {json.dumps(RBAC_VERBS)}"]
    return "\n".join(out) + ("\n" if out else "")


def classify_error(exc: BaseException) -> tuple[str, int | None]:
    """(error class, HTTP status) of a failed call. Never the message or body: an apiserver
    error body can name objects or users, and the class is all the operator needs."""
    if isinstance(exc, ApiException):
        status = exc.status
        if status == 401:
            return "unauthorized", status
        if status == 403:
            return "forbidden", status
        if status in (404, 405):
            return "not_found", status
        if status in (408, 504):
            return "timeout", status
        if status == 429:
            return "rate_limited", status
        if isinstance(status, int) and status >= 500:
            return "server_error", status
        return "client_error", status if isinstance(status, int) else None
    if isinstance(exc, urllib3.exceptions.TimeoutError):
        return "timeout", None
    if isinstance(exc, urllib3.exceptions.SSLError):
        return "tls", None
    if isinstance(exc, (urllib3.exceptions.HTTPError, OSError)):
        return "connection", None
    return "other", None


def _iso(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Access:
    """What is known about reading one resource."""

    MAX_SCOPES = 64

    def __init__(self) -> None:
        self.version: str | None = None
        self.last_success: float | None = None
        self.last_error: dict | None = None            # {"class", "status", "at"}
        self.failures: dict[str, int] = {}             # error class -> count since start
        self.scopes: dict[str, tuple] = {}             # scope -> ("ok"|"absent"|"error", class, status)

    def put(self, scope: str, entry: tuple) -> None:
        self.scopes.pop(scope, None)
        self.scopes[scope] = entry
        while len(self.scopes) > self.MAX_SCOPES:   # a namespace filter is caller input: bound it
            oldest = next((s for s in self.scopes if s != CLUSTER_WIDE), None)
            if oldest is None:
                break
            del self.scopes[oldest]

    def failing(self) -> list[tuple[str, str, int | None]]:
        return [(s, e[1], e[2]) for s, e in self.scopes.items() if e[0] == "error"]

    def state(self) -> str:
        failing = self.failing()
        if failing:
            return "forbidden" if any(c == "forbidden" for _, c, _ in failing) else "error"
        kinds = {e[0] for e in self.scopes.values()}
        if "ok" in kinds:
            return "ok"
        return "absent" if "absent" in kinds else "unknown"


class AccessLedger:
    """Outcome of every LIST per resource and scope, kept next to the cache. Holds classes and
    status codes only, never an error body."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._res: dict[str, _Access] = {}

    def _get(self, rid: str) -> _Access:
        return self._res.setdefault(rid, _Access())

    def ok(self, rid: str, scope: str, version: str | None = None) -> None:
        with self._lock:
            a = self._get(rid)
            a.last_success = time.time()
            if version:
                a.version = version
            a.put(scope, ("ok", None, None))

    def absent(self, rid: str, scope: str) -> None:
        with self._lock:
            a = self._get(rid)
            a.version = None
            a.put(scope, ("absent", None, None))

    def fail(self, rid: str, scope: str, cls: str, status: int | None) -> None:
        with self._lock:
            a = self._get(rid)
            a.failures[cls] = a.failures.get(cls, 0) + 1
            a.last_error = {"class": cls, "status": status, "at": time.time()}
            a.put(scope, ("error", cls, status))

    def gaps(self, rids: list[str], namespace: str | None = None) -> list[dict]:
        """The resources among `rids` whose latest read in this scope failed."""
        out = []
        with self._lock:
            for rid in rids:
                a = self._res.get(rid)
                # a cluster-scoped kind is always read, and recorded, cluster-wide
                scope = CLUSTER_WIDE if rid in _CLUSTER_SCOPED_IDS else (namespace or CLUSTER_WIDE)
                e = a.scopes.get(scope) if a else None
                if e and e[0] == "error":
                    out.append({"resource": rid, "label": resource_label(rid),
                                "class": e[1], "status": e[2]})
        return out

    def snapshot(self) -> list[tuple[str, bool, dict[str, int]]]:
        """(resource id, readable, failures by class) for metrics."""
        with self._lock:
            return [(rid, not a.failing(), dict(a.failures)) for rid, a in sorted(self._res.items())]

    def report(self) -> dict:
        items = []
        with self._lock:
            for group, plural, kind, required in DIAG_RESOURCES:
                rid = resource_id(group, plural)
                a = self._res.get(rid) or _Access()
                state = a.state()
                failing = a.failing()
                rule = rbac_rule(group, plural) if state == "forbidden" else None
                items.append({
                    "resource": rid, "group": group, "plural": plural, "kind": kind,
                    "required": required,
                    "state": state,
                    "version": a.version,
                    "listAllowed": {"ok": True, "forbidden": False}.get(state),
                    "lastSuccess": _iso(a.last_success),
                    "lastError": ({**a.last_error, "at": _iso(a.last_error["at"])}
                                  if a.last_error else None),
                    "failingScopes": [s for s, _, _ in failing],
                    "rule": rule,
                    "ruleYaml": rbac_yaml([rule]) if rule else None,
                })
        summary = dict.fromkeys(("ok", "absent", "forbidden", "error", "unknown"), 0)
        for i in items:
            summary[i["state"]] += 1
        missing = [i["rule"] for i in items if i["rule"]]
        return {"items": items, "summary": summary,
                "missingRulesYaml": rbac_yaml(missing) if missing else None}


class KubeClient:
    """Caching, CRD-tolerant reader for Gateway API objects."""

    # Defaults for instances built without __init__ (the tests' make_client uses
    # __new__): such a client behaves as a ttl-mode client with no informers.
    informers = None
    cache_mode = "ttl"

    def __init__(self, cache_ttl: float = 5.0, cache_mode: str = "ttl",
                 watch_seconds: float | None = None,
                 start_informers: bool = True) -> None:
        self._cache_ttl = cache_ttl
        self.cache_mode = cache_mode
        self._cache: dict[str, _CacheEntry] = {}
        self._lock = threading.Lock()
        self._keylocks: dict[str, threading.Lock] = {}  # per-key singleflight locks
        # Remember which (plural -> version) actually works so we don't probe twice.
        self._resolved_version: dict[str, str | None] = {}
        self._exact_until = 0.0  # monotonic time until which reads skip the watch cache
        self.access = AccessLedger()

        self.in_cluster = False
        self.context_name: str | None = None
        self._load_config()
        configuration = client.Configuration.get_default_copy()
        configuration.retries = _Retry(3)
        client.Configuration.set_default(configuration)

        self.core = client.CoreV1Api()
        self.custom = client.CustomObjectsApi()
        self.version_api = client.VersionApi()
        self.apiext = client.ApiextensionsV1Api()
        self.authz = client.AuthorizationV1Api()
        # Watch mode: informers replace the TTL LIST cache (see code/informers.py).
        # Created and started here, at the end: a pod must warm its store without
        # waiting for traffic, or a readiness probe on /readyz would never turn ready.
        # An unreachable cluster does not fail construction: config loading makes no
        # network call, and the informers retry with back-off until the cluster appears.
        self.informers: InformerManager | None = None
        if cache_mode == "watch":
            # imported here: informers.py imports this module's tables
            from informers import InformerManager
            kwargs = {}
            if watch_seconds is not None:
                # a shorter watch is for tests and, one day, for tuning; the
                # production default stays the module's WATCH_SECONDS
                kwargs["watch_seconds"] = watch_seconds
            self.informers = InformerManager(ledger=self.access, read_opts=self._read_opts,
                                             ttl=cache_ttl, custom=self.custom,
                                             core=self.core, **kwargs)
            # a test that must observe the very first sync builds the client with
            # start_informers=False, subscribes, and then calls informers.start()
            if start_informers:
                self.informers.start()

    def stop_informers(self) -> None:
        """End the informer threads (app shutdown). Safe to call twice, and safe when
        the client never ran informers (ttl mode)."""
        if self.informers is not None:
            self.informers.stop()

    # ----- config loading -------------------------------------------------

    def _load_config(self) -> None:
        if os.environ.get("KUBERNETES_SERVICE_HOST"):
            config.load_incluster_config()
            self.in_cluster = True
            self.context_name = os.environ.get("CLUSTER_NAME", "in-cluster")
            return

        kube_context = os.environ.get("KUBE_CONTEXT") or None
        # KUBECONFIG explicitly: the client reads the env only at import time, so a
        # value set later (tests, a re-loaded process) would be silently ignored
        config.load_kube_config(config_file=os.environ.get("KUBECONFIG") or None,
                                context=kube_context)
        try:
            _, active = config.list_kube_config_contexts()
            self.context_name = (active or {}).get("name")
        except Exception:
            self.context_name = kube_context

    # ----- low level cache ------------------------------------------------

    def _cached(self, key: str, producer):
        # Singleflight: on a miss, only one thread runs producer() per key; other
        # threads block on that key's lock and pick up the freshly cached value,
        # instead of all stampeding the apiserver at once when the TTL expires.
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit.expires > now:
                return hit.value
            keylock = self._keylocks.get(key)
            if keylock is None:
                keylock = threading.Lock()
                self._keylocks[key] = keylock
        with keylock:
            now = time.monotonic()
            with self._lock:
                hit = self._cache.get(key)
                if hit and hit.expires > now:
                    return hit.value
            value = producer()
            with self._lock:
                self._cache[key] = _CacheEntry(value, time.monotonic() + self._cache_ttl)
            return value

    def invalidate(self) -> None:
        with self._lock:
            self._cache.clear()
            self._exact_until = time.monotonic() + EXACT_READS_AFTER_INVALIDATE

    def _read_opts(self) -> dict:
        """Keyword arguments for a read LIST: the watch cache, or an exact read shortly
        after an invalidation (see EXACT_READS_AFTER_INVALIDATE), always time-bounded."""
        return {**({} if time.monotonic() < self._exact_until else WATCH_CACHE),
                "_request_timeout": READ_TIMEOUT}

    # ----- generic custom-object reader -----------------------------------

    def _list_custom(self, group: str, versions: list[str], plural: str,
                     namespace: str | None, probe: bool = False) -> list[dict]:
        """List a (possibly absent) CRD, trying versions newest-first.

        Every outcome goes to the access ledger. A 403 answers with an empty list (the
        views report it as incomplete); any other failure is recorded and raised.
        With `probe` the read asks for one item, to check access without a full LIST."""
        cached_version = self._resolved_version.get(plural, "__unset__")
        order = ([cached_version] if cached_version not in (None, "__unset__") else versions)
        rid = resource_id(group, plural)
        namespaced = plural not in CLUSTER_SCOPED and bool(namespace)
        scope = namespace if namespaced else CLUSTER_WIDE
        opts = {"limit": 1, "_request_timeout": READ_TIMEOUT} if probe else self._read_opts()

        for version in order:
            try:
                if namespaced:
                    resp = self.custom.list_namespaced_custom_object(
                        group, version, namespace, plural, **opts)
                else:
                    resp = self.custom.list_cluster_custom_object(group, version, plural, **opts)
            except ApiException as exc:
                if exc.status in (404, 405):
                    continue  # CRD/version not served - try next
                self.access.fail(rid, scope, *classify_error(exc))
                if exc.status == 403:
                    # Not allowed to read this kind: empty, don't cache the version.
                    return []
                raise
            except Exception as exc:
                self.access.fail(rid, scope, *classify_error(exc))
                raise
            self._resolved_version[plural] = version
            self.access.ok(rid, scope, version)
            # a malformed response may carry null for the list: treat it like "empty"
            return resp.get("items") or []
        self._resolved_version[plural] = None
        self.access.absent(rid, scope)
        return []

    def _read_core(self, rid: str, scope: str, call):
        """Run one core/discovery LIST and record the outcome. None when the apiserver
        refused (ApiException); other failures are recorded and raised."""
        try:
            resp = call()
        except ApiException as exc:
            self.access.fail(rid, scope, *classify_error(exc))
            return None
        except Exception as exc:
            self.access.fail(rid, scope, *classify_error(exc))
            raise
        self.access.ok(rid, scope)
        return resp

    def incomplete(self, resources: list[str], namespace: str | None = None) -> list[dict]:
        """Resources (ids from `resource_id`) whose latest read in this scope failed. A view
        that built its data from them carries this as `incomplete`."""
        if self.informers is not None:
            # the informers are the readers now; one cluster-wide informer serves every
            # namespace, so a failed list marks the gap in every scope at once
            # `staleSince`: the last good answer is still shown, and since when it is old
            return [{"resource": rid, "label": resource_label(rid), "class": cls, "status": status,
                     **({"staleSince": since} if since else {})}
                    for rid, cls, status, since in self.informers.gap_rows(resources, namespace)]
        return self.access.gaps(resources, namespace)

    def probe_access(self) -> None:
        """Check, with a one-item read, that every resource the dashboard lists can be read
        cluster-wide. Cached for the cache TTL, so polling is cheap. Not used in watch mode:
        the informers ARE the reads, and their ledger entries are always current."""
        def _do() -> bool:
            for group, plural, _kind, _req in DIAG_RESOURCES:
                rid = resource_id(group, plural)
                try:
                    if group == "":
                        fn = self.core.list_namespace if plural == "namespaces" \
                            else self.core.list_service_for_all_namespaces
                        self._read_core(rid, CLUSTER_WIDE,
                                        lambda fn=fn: fn(limit=1, _preload_content=False,
                                                         _request_timeout=READ_TIMEOUT))
                    elif group == "discovery.k8s.io":
                        self._read_core(rid, CLUSTER_WIDE, lambda: client.DiscoveryV1Api()
                                        .list_endpoint_slice_for_all_namespaces(
                                            limit=1, _preload_content=False,
                                            _request_timeout=READ_TIMEOUT))
                    else:
                        self._list_custom(group, _CRD_VERSIONS[(group, plural)], plural, None,
                                          probe=True)
                except Exception:  # noqa: S110 - already in the ledger
                    pass
            return True
        self._cached("diagnostics:probe", _do)

    def diagnostics(self) -> dict:
        if self.informers is not None:
            # no probe: every answer already sits in the ledger, kept fresh by the
            # informers; the per-informer state shows which resources are watched live
            # and which fell back to timed lists (watch not allowed)
            return {**self.access.report(), "cacheMode": "watch",
                    "informers": self.informers.state_rows()}
        self.probe_access()
        return self.access.report()

    def _watched(self, group: str, plural: str) -> bool:
        """True when this plural is served by the informer store (watch cache mode)."""
        return self.informers is not None and resource_id(group, plural) in self.informers.resources

    def list_gateway(self, plural: str, namespace: str | None = None) -> list[dict]:
        """The store's objects for one Gateway API kind: the same list object until the
        resource changes again (the views memoize work on its identity, as they did on
        the TTL cache's cached lists). Built once per revision, never per request."""
        if self._watched(GROUP, plural):
            return self.informers.snapshot(resource_id(GROUP, plural), namespace)
        versions = GATEWAY_RESOURCES[plural]
        key = f"gw:{plural}:{namespace or '*'}"
        return self._cached(key, lambda: self._list_custom(GROUP, versions, plural, namespace))

    def list_ai(self, plural: str, namespace: str | None = None) -> list[dict]:
        if self._watched(AI_GROUP, plural):
            return self.informers.snapshot(resource_id(AI_GROUP, plural), namespace)
        versions = AI_RESOURCES[plural]
        key = f"ai:{plural}:{namespace or '*'}"
        return self._cached(key, lambda: self._list_custom(AI_GROUP, versions, plural, namespace))

    def list_kind(self, kind: str, namespace: str | None = None) -> list[dict]:
        """List any registered kind (Gateway API / Envoy / policies) by kind name."""
        reg = KIND_REGISTRY.get(kind)
        if not reg:
            return []
        group, versions, plural, namespaced = reg
        ns = namespace if namespaced else None
        if self._watched(group, plural):
            return self.informers.snapshot(resource_id(group, plural), ns)
        key = f"kind:{kind}:{ns or '*'}"
        return self._cached(key, lambda: self._list_custom(group, versions, plural, ns))

    def certificates(self, namespace: str | None = None) -> tuple[list[dict], str]:
        """cert-manager Certificates (read-only, optional CRD) and how the read went:
        "ok", "absent" (the CRD is not installed), "forbidden" or "error". The listener
        certificate view joins these to certificateRefs; Secrets are never read. A failure
        other than a refusal is recorded in the ledger and reported as "error", not raised,
        because certificates are an addition to the views, not what they are built from."""
        rid = resource_id(CERT_MANAGER_GROUP, "certificates")
        if self._watched(CERT_MANAGER_GROUP, "certificates"):
            # "warming" maps to "error": the first sync has not answered yet. The warm-up
            # gate on the list routes makes this state invisible in normal operation.
            state = self.informers.state_of(rid)
            items = self.informers.snapshot(rid, namespace)
            return items, {"ok": "ok", "absent": "absent", "forbidden": "forbidden"}.get(state, "error")
        key = f"cert:{namespace or '*'}"
        try:
            items = self._cached(key, lambda: self._list_custom(
                CERT_MANAGER_GROUP, ["v1"], "certificates", namespace))
        except Exception:  # recorded in the ledger by _list_custom
            return [], "error"
        gaps = self.access.gaps([rid], namespace)
        if gaps:
            return [], "forbidden" if gaps[0]["class"] == "forbidden" else "error"
        if self._resolved_version.get("certificates") is None:
            return [], "absent"
        return items, "ok"

    def policy_available(self, kind: str) -> bool:
        plural = POLICY_KINDS.get(kind)
        if plural is None:
            return False
        if self._watched(KIND_REGISTRY[kind][0], plural):
            # None until the informer's first discovery: absent CRDs and warm-up both
            # read as "not available", like an unresolving probe in ttl mode
            return self.informers.version_of(plural) is not None
        return self._resolved_version.get(plural) is not None

    # ----- write operations (only used when WRITE_ENABLED) ----------------

    def _resolve_write(self, kind: str, api_version: str | None):
        reg = KIND_REGISTRY.get(kind)
        if not reg:
            raise ValueError(f"unsupported kind: {kind!r}")
        group, versions, plural, namespaced = reg
        # honour the manifest's apiVersion if it matches the kind's group
        version = versions[0]
        if api_version and "/" in api_version:
            g, v = api_version.split("/", 1)
            if g != group:
                raise ValueError(f"apiVersion group {g!r} does not match kind {kind!r}")
            version = v
        return group, version, plural, namespaced

    def probe_version(self, group: str, versions: list[str], plural: str) -> str | None:
        """First served version of a CRD (newest first), or None if the CRD is absent
        or not readable. Lists a single item, so it is cheap."""
        for version in versions:
            try:
                # Never the watch cache here: the apiserver ignores limit for resourceVersion=0.
                self.custom.list_cluster_custom_object(group, version, plural, limit=1,
                                                       _request_timeout=READ_TIMEOUT)
                return version
            except ApiException as exc:
                if exc.status in (404, 405):
                    continue
                return None  # 403 and anything else: treat as not usable
            except Exception:
                return None
        return None

    def _read_crd(self, name: str):
        """(status, served_versions, annotations) of one CRD.

        status: "ok", "absent" (404) or "unreadable" (403 or any other failure)."""
        try:
            # the GET sits under the capabilities singleflight key: bound it like every read
            crd = self.apiext.read_custom_resource_definition(name, _request_timeout=READ_TIMEOUT)
        except ApiException as exc:
            return ("absent", [], {}) if exc.status == 404 else ("unreadable", None, {})
        except Exception:
            return "unreadable", None, {}
        served = [v.name for v in (crd.spec.versions or []) if v.served]
        return "ok", served, dict(crd.metadata.annotations or {})

    def capabilities(self) -> dict:
        """What the cluster serves: per-kind versions/channels and the installed bundle.

        Installed information comes from the CRD objects (`get` on exactly the CRDs we
        know, no listing). If a CRD cannot be read the entry falls back to probing and
        reports `servedVersions`/`installedChannel` as null."""
        def _do() -> dict:
            specs = [(kind, group, versions, plural)
                     for kind, (group, versions, plural, _ns) in KIND_REGISTRY.items()]
            specs += CAPABILITY_EXTRA
            resources, bundles = [], []
            for kind, group, versions, plural in specs:
                status, served, ann = self._read_crd(f"{plural}.{group}")
                gateway_api = group == GROUP
                ver, chan = ann.get(BUNDLE_VERSION_ANNOTATION), ann.get(BUNDLE_CHANNEL_ANNOTATION)
                if gateway_api and ver and chan:
                    bundles.append((ver, chan))
                resources.append({
                    "kind": kind, "group": group,
                    "version": None if status == "absent" else self.probe_version(group, versions, plural),
                    "channel": "standard" if kind in GATEWAY_API_STANDARD else "implementation",
                    "installedChannel": chan if (status == "ok" and gateway_api) else None,
                    "servedVersions": served if status != "unreadable" else None,
                })
            bundle = None
            if bundles:
                v, c = max(set(bundles), key=bundles.count)
                bundle = {"version": v, "channel": c}
            return {"upstreamRelease": UPSTREAM_RELEASE, "bundle": bundle, "resources": resources}
        return self._cached("capabilities", _do)

    def _after_write(self, group: str, plural: str, obj: dict | None = None,
                     key: str | None = None) -> None:
        """Make a successful write visible to the next read of this replica.

        Watch mode: the answer goes into the informer store and an exact re-list is
        requested; there is deliberately no resourceVersion comparison (resourceVersions
        are opaque strings — the Kubernetes docs warn against ordering them — so the
        re-list, which by then contains the write, is the authority). TTL mode: the
        cache is invalidated, as before."""
        if self.informers is None or not self.informers.after_write(
                resource_id(group, plural), obj, key):
            self.invalidate()

    def refresh_kind(self, kind: str) -> None:
        """Ask for a fresh answer about one kind after an UNCERTAIN write (a timed-out
        apply or delete: whether it was written is unknown). Watch mode: an exact re-list
        of the kind's informer. TTL mode: the cache is invalidated, as before."""
        if self.informers is None:
            self.invalidate()
            return
        reg = KIND_REGISTRY.get(kind)
        if reg:
            self.informers.kick(resource_id(reg[0], reg[2]))

    def apply_object(self, obj: dict, dry_run: bool = False) -> dict:
        """Create or replace a Gateway API / policy object from a manifest dict.

        With dry_run the apiserver validates the request (dry_run="All") and nothing
        is persisted; the cache is left alone."""
        dr = {"dry_run": "All"} if dry_run else {}
        kind = obj.get("kind")
        meta = obj.get("metadata") or {}
        name = meta.get("name")
        namespace = meta.get("namespace")
        if not kind or not name:
            raise ValueError("manifest must have kind and metadata.name")
        group, version, plural, namespaced = self._resolve_write(kind, obj.get("apiVersion"))
        if namespaced and not namespace:
            raise ValueError(f"{kind} is namespaced — metadata.namespace is required")
        # ensure apiVersion is set/normalised
        obj["apiVersion"] = f"{group}/{version}"

        try:
            if namespaced:
                created = _bounded(self.custom.create_namespaced_custom_object,
                                   group, version, namespace, plural, obj, **dr)
            else:
                created = _bounded(self.custom.create_cluster_custom_object,
                                   group, version, plural, obj, **dr)
            if not dry_run:
                self._after_write(group, plural, obj=created)
            return {"action": "created", "object": created}
        except ApiException as exc:
            if exc.status != 409:  # not an "already exists" conflict
                raise
        # exists -> replace, carrying the current resourceVersion
        if namespaced:
            current = self.custom.get_namespaced_custom_object(
                group, version, namespace, plural, name, _request_timeout=WRITE_TIMEOUT)
        else:
            current = self.custom.get_cluster_custom_object(
                group, version, plural, name, _request_timeout=WRITE_TIMEOUT)
        obj.setdefault("metadata", {})["resourceVersion"] = \
            current.get("metadata", {}).get("resourceVersion")
        if namespaced:
            updated = _bounded(self.custom.replace_namespaced_custom_object,
                               group, version, namespace, plural, name, obj, **dr)
        else:
            updated = _bounded(self.custom.replace_cluster_custom_object,
                               group, version, plural, name, obj, **dr)
        if not dry_run:
            self._after_write(group, plural, obj=updated)
        return {"action": "updated", "object": updated}

    def delete_object(self, kind: str, name: str, namespace: str | None) -> None:
        group, version, plural, namespaced = self._resolve_write(kind, None)
        if namespaced:
            if not namespace:
                raise ValueError(f"{kind} is namespaced — namespace is required")
            _bounded(self.custom.delete_namespaced_custom_object,
                     group, version, namespace, plural, name)
        else:
            _bounded(self.custom.delete_cluster_custom_object, group, version, plural, name)
        self._after_write(group, plural, key=f"{namespace}/{name}" if namespaced else name)

    # ----- core resources -------------------------------------------------

    def list_namespaces(self) -> list[str]:
        if self.informers is not None:
            # forbidden or not-yet-synced: [], like the refused read below (the gap is
            # in the ledger either way)
            if self.informers.state_of(resource_id("", "namespaces")) in ("forbidden", "error"):
                return []
            return sorted(o["name"] for o in
                          self.informers.snapshot(resource_id("", "namespaces")))
        def _do() -> list[str]:
            resp = self._read_core(
                resource_id("", "namespaces"), CLUSTER_WIDE,
                lambda: self.core.list_namespace(**self._read_opts()))
            if resp is None:
                # In-cluster SA may not be allowed to list namespaces cluster-wide (recorded in
                # the ledger); fall back to whatever shows up on the objects themselves.
                return []
            return sorted(ns.metadata.name for ns in resp.items)
        return self._cached("namespaces", _do)

    def namespace_labels(self) -> dict[str, dict[str, str]] | None:
        """{namespace: labels} for the `allowedRoutes` selector check, or None when the
        namespaces cannot be listed (no RBAC): callers must not treat None as "no labels"."""
        if self.informers is not None:
            # warming or refused: labels stay unknown (None), never an empty "no labels"
            if self.informers.state_of(resource_id("", "namespaces")) != "ok":
                return None
            return self.informers.label_map(resource_id("", "namespaces"))
        def _do() -> dict[str, dict[str, str]] | None:
            try:
                items = self.core.list_namespace(_request_timeout=READ_TIMEOUT).items
            except Exception:  # RBAC refusal or a failed connection: labels stay unknown
                return None
            return {ns.metadata.name: dict(ns.metadata.labels or {}) for ns in items}
        return self._cached("namespace-labels", _do)

    def list_services(self, namespace: str | None = None) -> dict[str, dict]:
        """Return {"<ns>/<name>": service_dict} for backend resolution.

        Parsed from raw JSON to avoid the typed client choking on optional fields
        that some objects legitimately omit.
        """
        if self.informers is not None:
            rid = resource_id("", "services")
            if self.informers.state_of(rid) in ("forbidden", "error"):
                return {}
            return self.informers.service_map(rid, namespace)
        def _do() -> dict[str, dict]:
            out: dict[str, dict] = {}

            def call():
                if namespace:
                    return self.core.list_namespaced_service(
                        namespace, _preload_content=False, **self._read_opts())
                return self.core.list_service_for_all_namespaces(
                    _preload_content=False, **self._read_opts())
            resp = self._read_core(resource_id("", "services"), namespace or CLUSTER_WIDE, call)
            if resp is None:
                return out
            # parsed from raw JSON because the typed client rejects legitimate nulls;
            # entries without identity cannot be a backend
            for svc in json.loads(resp.data).get("items") or []:
                md = svc.get("metadata") or {}
                if not (md.get("name") and md.get("namespace")):
                    continue
                spec = svc.get("spec") or {}
                ports = [
                    {"name": p.get("name"), "port": p.get("port"),
                     "protocol": p.get("protocol"), "targetPort": str(p.get("targetPort"))}
                    for p in (spec.get("ports") or [])
                ]
                key = f"{md.get('namespace')}/{md.get('name')}"
                out[key] = {"type": spec.get("type"), "clusterIP": spec.get("clusterIP"),
                            "ports": ports}
            return out
        return self._cached(f"svc:{namespace or '*'}", _do)

    def endpoint_counts(self, namespace: str | None = None) -> dict[str, int]:
        """Return {"<ns>/<name>": ready_address_count} from EndpointSlices.

        Parsed from raw JSON: a slice with no endpoints serializes as `endpoints:
        null`, which the typed v1_endpoint_slice model rejects with a ValueError.
        """
        if self.informers is not None:
            rid = resource_id("discovery.k8s.io", "endpointslices")
            if self.informers.state_of(rid) in ("forbidden", "error"):
                return {}
            return self.informers.ready_counts(rid, namespace)
        def _do() -> dict[str, int]:
            counts: dict[str, int] = {}
            disc = client.DiscoveryV1Api()

            def call():
                if namespace:
                    return disc.list_namespaced_endpoint_slice(
                        namespace, _preload_content=False, **self._read_opts())
                return disc.list_endpoint_slice_for_all_namespaces(
                    _preload_content=False, **self._read_opts())
            resp = self._read_core(resource_id("discovery.k8s.io", "endpointslices"),
                                   namespace or CLUSTER_WIDE, call)
            if resp is None:
                return counts
            for sl in json.loads(resp.data).get("items") or []:
                md = sl.get("metadata") or {}
                svc = (md.get("labels") or {}).get("kubernetes.io/service-name")
                if not svc:
                    continue
                key = f"{md.get('namespace')}/{svc}"
                ready = 0
                for ep in (sl.get("endpoints") or []):
                    cond = ep.get("conditions") or {}
                    if cond.get("ready") in (None, True):
                        ready += len(ep.get("addresses") or [])
                counts[key] = counts.get(key, 0) + ready
            return counts
        return self._cached(f"eps:{namespace or '*'}", _do)

    def server_version(self) -> str:
        def _do() -> str:
            try:
                v = self.version_api.get_code(_request_timeout=READ_TIMEOUT)
                return f"{v.major}.{v.minor}".replace("+", "")
            except Exception:
                return "unknown"
        return self._cached("version", _do)

    # ----- authorization (SubjectAccessReview) ----------------------------

    def create_subject_access_review(self, spec: dict) -> bool:
        """Run one SubjectAccessReview and answer whether it was allowed.

        Any transport or authority error raises, so callers can fail closed; the answer
        itself is never cached, because a permission change must show up on the next
        check. Used by the per-user visibility decision (see visibility.Resolver)."""
        resp = self.authz.create_subject_access_review(body=spec, _request_timeout=READ_TIMEOUT)
        status = getattr(resp, "status", None)
        return bool(status is not None and status.allowed)
