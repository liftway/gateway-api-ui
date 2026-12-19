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
from typing import Any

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

GROUP = "gateway.networking.k8s.io"
AI_GROUP = "aigateway.envoyproxy.io"
ENVOY_GW_GROUP = "gateway.envoyproxy.io"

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


class KubeClient:
    """Caching, CRD-tolerant reader for Gateway API objects."""

    def __init__(self, cache_ttl: float = 5.0) -> None:
        self._cache_ttl = cache_ttl
        self._cache: dict[str, _CacheEntry] = {}
        self._lock = threading.Lock()
        self._keylocks: dict[str, threading.Lock] = {}  # per-key singleflight locks
        # Remember which (plural -> version) actually works so we don't probe twice.
        self._resolved_version: dict[str, str | None] = {}
        self._exact_until = 0.0  # monotonic time until which reads skip the watch cache

        self.in_cluster = False
        self.context_name: str | None = None
        self._load_config()

        self.core = client.CoreV1Api()
        self.custom = client.CustomObjectsApi()
        self.version_api = client.VersionApi()
        self.apiext = client.ApiextensionsV1Api()

    # ----- config loading -------------------------------------------------

    def _load_config(self) -> None:
        if os.environ.get("KUBERNETES_SERVICE_HOST"):
            config.load_incluster_config()
            self.in_cluster = True
            self.context_name = os.environ.get("CLUSTER_NAME", "in-cluster")
            return

        kube_context = os.environ.get("KUBE_CONTEXT") or None
        config.load_kube_config(context=kube_context)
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
        after an invalidation (see EXACT_READS_AFTER_INVALIDATE)."""
        return {} if time.monotonic() < self._exact_until else WATCH_CACHE

    # ----- generic custom-object reader -----------------------------------

    def _list_custom(self, group: str, versions: list[str], plural: str,
                     namespace: str | None) -> list[dict]:
        """List a (possibly absent) CRD, trying versions newest-first."""
        cached_version = self._resolved_version.get(plural, "__unset__")
        order = ([cached_version] if cached_version not in (None, "__unset__") else versions)

        for version in order:
            try:
                if plural in CLUSTER_SCOPED:
                    resp = self.custom.list_cluster_custom_object(
                        group, version, plural, **self._read_opts())
                elif namespace:
                    resp = self.custom.list_namespaced_custom_object(
                        group, version, namespace, plural, **self._read_opts())
                else:
                    resp = self.custom.list_cluster_custom_object(
                        group, version, plural, **self._read_opts())
                self._resolved_version[plural] = version
                return resp.get("items", [])
            except ApiException as exc:
                if exc.status in (404, 405):
                    continue  # CRD/version not served — try next
                if exc.status in (403,):
                    # Not allowed to read this kind; treat as empty but don't cache version.
                    return []
                raise
        self._resolved_version[plural] = None
        return []

    def list_gateway(self, plural: str, namespace: str | None = None) -> list[dict]:
        versions = GATEWAY_RESOURCES[plural]
        key = f"gw:{plural}:{namespace or '*'}"
        return self._cached(key, lambda: self._list_custom(GROUP, versions, plural, namespace))

    def list_ai(self, plural: str, namespace: str | None = None) -> list[dict]:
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
        key = f"kind:{kind}:{ns or '*'}"
        return self._cached(key, lambda: self._list_custom(group, versions, plural, ns))

    def policy_available(self, kind: str) -> bool:
        plural = POLICY_KINDS.get(kind)
        return plural is not None and self._resolved_version.get(plural) is not None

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
                self.custom.list_cluster_custom_object(group, version, plural, limit=1)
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
            crd = self.apiext.read_custom_resource_definition(name)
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
                created = self.custom.create_namespaced_custom_object(
                    group, version, namespace, plural, obj, **dr)
            else:
                created = self.custom.create_cluster_custom_object(group, version, plural, obj, **dr)
            if not dry_run:
                self.invalidate()
            return {"action": "created", "object": created}
        except ApiException as exc:
            if exc.status != 409:  # not an "already exists" conflict
                raise
        # exists -> replace, carrying the current resourceVersion
        if namespaced:
            current = self.custom.get_namespaced_custom_object(group, version, namespace, plural, name)
        else:
            current = self.custom.get_cluster_custom_object(group, version, plural, name)
        obj.setdefault("metadata", {})["resourceVersion"] = \
            current.get("metadata", {}).get("resourceVersion")
        if namespaced:
            updated = self.custom.replace_namespaced_custom_object(
                group, version, namespace, plural, name, obj, **dr)
        else:
            updated = self.custom.replace_cluster_custom_object(group, version, plural, name, obj, **dr)
        if not dry_run:
            self.invalidate()
        return {"action": "updated", "object": updated}

    def delete_object(self, kind: str, name: str, namespace: str | None) -> None:
        group, version, plural, namespaced = self._resolve_write(kind, None)
        if namespaced:
            if not namespace:
                raise ValueError(f"{kind} is namespaced — namespace is required")
            self.custom.delete_namespaced_custom_object(group, version, namespace, plural, name)
        else:
            self.custom.delete_cluster_custom_object(group, version, plural, name)
        self.invalidate()

    # ----- core resources -------------------------------------------------

    def list_namespaces(self) -> list[str]:
        def _do() -> list[str]:
            try:
                items = self.core.list_namespace(**self._read_opts()).items
                return sorted(ns.metadata.name for ns in items)
            except ApiException:
                # In-cluster SA may not be allowed to list namespaces cluster-wide;
                # fall back to whatever shows up on the objects themselves.
                return []
        return self._cached("namespaces", _do)

    def namespace_labels(self) -> dict[str, dict[str, str]] | None:
        """{namespace: labels} for the `allowedRoutes` selector check, or None when the
        namespaces cannot be listed (no RBAC): callers must not treat None as "no labels"."""
        def _do() -> dict[str, dict[str, str]] | None:
            try:
                items = self.core.list_namespace().items
            except ApiException:
                return None
            return {ns.metadata.name: dict(ns.metadata.labels or {}) for ns in items}
        return self._cached("namespace-labels", _do)

    def list_services(self, namespace: str | None = None) -> dict[str, dict]:
        """Return {"<ns>/<name>": service_dict} for backend resolution.

        Parsed from raw JSON to avoid the typed client choking on optional fields
        that some objects legitimately omit.
        """
        def _do() -> dict[str, dict]:
            out: dict[str, dict] = {}
            try:
                if namespace:
                    resp = self.core.list_namespaced_service(
                        namespace, _preload_content=False, **self._read_opts())
                else:
                    resp = self.core.list_service_for_all_namespaces(
                        _preload_content=False, **self._read_opts())
            except ApiException:
                return out
            for svc in json.loads(resp.data).get("items", []):
                md = svc.get("metadata", {})
                spec = svc.get("spec", {})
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
        def _do() -> dict[str, int]:
            counts: dict[str, int] = {}
            disc = client.DiscoveryV1Api()
            try:
                if namespace:
                    resp = disc.list_namespaced_endpoint_slice(
                        namespace, _preload_content=False, **self._read_opts())
                else:
                    resp = disc.list_endpoint_slice_for_all_namespaces(
                        _preload_content=False, **self._read_opts())
            except ApiException:
                return counts
            for sl in json.loads(resp.data).get("items", []):
                md = sl.get("metadata", {})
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
                v = self.version_api.get_code()
                return f"{v.major}.{v.minor}".replace("+", "")
            except Exception:
                return "unknown"
        return self._cached("version", _do)
