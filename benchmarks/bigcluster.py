"""A cluster-sized fake KubeClient for the benchmark harness (no cluster needed).

Sizes follow the brief: 300 namespaces, 200 Gateways, 5,000 HTTPRoutes with 3 rules
each, 5,000 Services and 2,000 policies (500 of each Envoy/AI policy kind). The class
implements the part of the KubeClient surface that app.py, visibility.py and the
resolver use, including the TTL list cache: a cold read produces a fresh list (new
identity, like a fresh apiserver answer), a warm read returns the cached list, and
invalidate() drops everything.

Not simulated: apiserver latency and JSON deserialization cost. The numbers measured
against this fake are therefore the dashboard's own cost per request.

50 benchmark users exist: user-00 .. user-49. User i may see the 30 namespaces
ns-{(6*i + d) % 300} (d = 0..29); the same window decides both the static group map
(groups team-00 .. team-49) and the SubjectAccessReview answers.
"""

from __future__ import annotations

import threading
import time

GROUP = "gateway.networking.k8s.io"
ENVOY_GROUP = "gateway.envoyproxy.io"

NAMESPACES = 300
GATEWAYS = 200
ROUTES = 5_000
SERVICES = 5_000
POLICIES = 2_000
POLICY_KINDS = ("SecurityPolicy", "ClientTrafficPolicy",
                "BackendTrafficPolicy", "BackendSecurityPolicy")
USER_COUNT = 50
WINDOW = 30          # namespaces visible to one user
CONTROLLER = "gateway.envoyproxy.io/gatewayclass-controller"

POLICY_GROUP = {"SecurityPolicy": ENVOY_GROUP, "ClientTrafficPolicy": ENVOY_GROUP,
                "BackendTrafficPolicy": ENVOY_GROUP, "BackendSecurityPolicy": "aigateway.envoyproxy.io"}


def ns_name(i: int) -> str:
    return f"ns-{i % NAMESPACES:03d}"


def user_window(i: int) -> frozenset[str]:
    """The namespaces user-i may see."""
    return frozenset(ns_name(6 * i + d) for d in range(WINDOW))


def static_groups_env() -> str:
    """AUTH_VISIBILITY_STATIC_GROUPS value: one group per benchmark user."""
    import json
    return json.dumps({f"team-{i:02d}": sorted(user_window(i)) for i in range(USER_COUNT)})


def _gateway(i: int) -> dict:
    routes_here = ROUTES // GATEWAYS
    return {
        "apiVersion": f"{GROUP}/v1", "kind": "Gateway",
        "metadata": {"name": f"gw-{i}", "namespace": ns_name(i), "uid": f"ug-{i}",
                     "resourceVersion": str(100 + i), "labels": {"app": "gateway"},
                     "creationTimestamp": "2026-12-01T10:00:00Z"},
        "spec": {"gatewayClassName": "eg", "listeners": [
            {"name": "http", "port": 80, "protocol": "HTTP", "allowedRoutes": {"namespaces": {"from": "Same"}}},
            {"name": "https", "port": 443, "protocol": "HTTPS",
             "certificateRefs": [{"group": GROUP, "kind": "Secret", "name": f"tls-{i}"}],
             "allowedRoutes": {"namespaces": {"from": "Same"}}},
        ]},
        "status": {
            "conditions": [{"type": "Accepted", "status": "True", "reason": "Accepted",
                            "observedGeneration": 1},
                           {"type": "Programmed", "status": "True", "reason": "Programmed",
                            "observedGeneration": 1}],
            "listeners": [
                {"name": "http", "attachedRoutes": routes_here,
                 "conditions": [{"type": "Programmed", "status": "True", "reason": "Programmed"}]},
                {"name": "https", "attachedRoutes": routes_here,
                 "conditions": [{"type": "Programmed", "status": "True", "reason": "Programmed"}]},
            ],
        },
    }


def _route(j: int) -> dict:
    ns = ns_name(j)
    gw_ns = ns_name(j % GATEWAYS)
    return {
        "apiVersion": f"{GROUP}/v1", "kind": "HTTPRoute",
        "metadata": {"name": f"route-{j}", "namespace": ns, "uid": f"ur-{j}",
                     "resourceVersion": str(10_000 + j), "labels": {"app": f"app-{j % 50}"},
                     "creationTimestamp": "2026-12-02T10:00:00Z"},
        "spec": {
            "parentRefs": [{"name": f"gw-{j % GATEWAYS}", "namespace": gw_ns}],
            "hostnames": [f"app{j % 50}.team{j % NAMESPACES}.example"],
            "rules": [
                {"matches": [{"path": {"type": "PathPrefix", "value": f"/svc-{j}/r{ri}"}}],
                 "filters": ([{"type": "RequestHeaderModifier",
                               "requestHeaderModifier": {"set": [{"name": "x-bench", "value": "1"}]}}]
                             if ri == 0 else []),
                 "backendRefs": [{"name": f"svc-{j}", "port": 80, "weight": 1}]}
                for ri in range(3)
            ],
        },
        "status": {"parents": [{
            "controllerName": CONTROLLER,
            "conditions": [{"type": "Accepted", "status": "True", "reason": "Accepted",
                            "observedGeneration": 1},
                           {"type": "Programmed", "status": "True", "reason": "Programmed",
                           "observedGeneration": 1}],
        }]},
    }


def _policy(p: int, kind: str) -> dict:
    target = p % ROUTES
    return {
        "apiVersion": f"{POLICY_GROUP[kind]}/v1alpha1", "kind": kind,
        "metadata": {"name": f"pol-{p}", "namespace": ns_name(p), "uid": f"up-{p}",
                     "resourceVersion": str(50_000 + p),
                     "creationTimestamp": "2026-12-03T10:00:00Z"},
        "spec": {"targetRefs": [{"group": GROUP, "kind": "HTTPRoute",
                                 "name": f"route-{target}", "namespace": ns_name(target)}]},
        "status": {"conditions": [{"type": "Accepted", "status": "True", "reason": "Accepted",
                                   "observedGeneration": 1}]},
    }


def _class(name: str, controller: str) -> dict:
    return {
        "apiVersion": f"{GROUP}/v1", "kind": "GatewayClass",
        "metadata": {"name": name, "uid": f"uc-{name}"},
        "spec": {"controllerName": controller},
        "status": {"conditions": [{"type": "Accepted", "status": "True", "reason": "Accepted"}],
                   "supportedFeatures": [{"name": "HTTPRoute"}, {"name": "HTTPSRoute"},
                                         {"name": "Gateway"}]},
    }


class BigKube:
    """KubeClient stand-in over the sized cluster, with a TTL list cache like the real one."""

    in_cluster = False
    context_name = "bench"

    def __init__(self, cache_ttl: float = 5.0, review_latency: float = 0.0) -> None:
        self._ttl = cache_ttl
        self._review_latency = review_latency
        self._cache: dict[str, tuple[float, object]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._lock = threading.Lock()
        self._resolved_version: dict[str, str | None] = {"aigatewayroutes": None}
        self.sar_calls: list[dict] = []

        self._gws = [_gateway(i) for i in range(GATEWAYS)]
        self._routes = [_route(j) for j in range(ROUTES)]
        self._classes = [_class("eg", CONTROLLER), _class("cilium", "io.cilium/gateway-controller")]
        self._policies = {k: [_policy(p, k) for p in range(POLICIES // len(POLICY_KINDS))]
                          for k in POLICY_KINDS}
        self._services = {f"{ns_name(j)}/svc-{j}": {
            "type": "ClusterIP", "clusterIP": f"10.{(j >> 16) & 255}.{(j >> 8) & 255}.{j & 255}",
            "ports": [{"name": "http", "port": 80, "protocol": "TCP", "targetPort": "8080"}]}
            for j in range(SERVICES)}
        self._endpoints = dict.fromkeys(self._services, 2)
        self._labels = {ns_name(i): {"kubernetes.io/metadata.name": ns_name(i),
                                     "bench/ns": ns_name(i)} for i in range(NAMESPACES)}
        self._ns_names = sorted(self._labels)
        self._lists = {"gateways": self._gws, "httproutes": self._routes,
                       "gatewayclasses": self._classes}

    # ----- cache ----------------------------------------------------------

    def invalidate(self) -> None:
        with self._lock:
            self._cache.clear()

    def _cached(self, key: str, producer):
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit[0] > now:
                return hit[1]
            klock = self._locks.get(key)
            if klock is None:
                klock = self._locks.setdefault(key, threading.Lock())
        with klock:
            now = time.monotonic()
            with self._lock:
                hit = self._cache.get(key)
                if hit and hit[0] > now:
                    return hit[1]
            value = producer()
            with self._lock:
                self._cache[key] = (time.monotonic() + self._ttl, value)
            return value

    # ----- listings (fresh containers on a cold read, shared on a hit) ----

    def list_gateway(self, plural: str, namespace: str | None = None) -> list[dict]:
        def produce() -> list[dict]:
            items = self._lists.get(plural, [])
            return [o for o in items if namespace in (None, (o.get("metadata") or {}).get("namespace"))]
        return self._cached(f"gw:{plural}:{namespace or '*'}", produce)

    def list_kind(self, kind: str, namespace: str | None = None) -> list[dict]:
        def produce() -> list[dict]:
            if kind == "Gateway":
                items = self._gws
            elif kind == "HTTPRoute":
                items = self._routes
            elif kind == "GatewayClass":
                return list(self._classes)      # cluster-scoped: no namespace filter
            else:
                items = self._policies.get(kind, [])
            return [o for o in items if namespace in (None, (o.get("metadata") or {}).get("namespace"))]
        return self._cached(f"kind:{kind}:{namespace or '*'}", produce)

    def list_ai(self, plural: str, namespace: str | None = None) -> list[dict]:
        return []

    def list_namespaces(self) -> list[str]:
        return self._cached("namespaces", lambda: list(self._ns_names))

    def namespace_labels(self) -> dict[str, dict[str, str]]:
        return self._cached("namespace-labels", lambda: {k: dict(v) for k, v in self._labels.items()})

    def list_services(self, namespace: str | None = None) -> dict[str, dict]:
        def produce() -> dict[str, dict]:
            return {k: dict(v) for k, v in self._services.items()
                    if namespace in (None, k.split("/", 1)[0])}
        return self._cached(f"svc:{namespace or '*'}", produce)

    def endpoint_counts(self, namespace: str | None = None) -> dict[str, int]:
        def produce() -> dict[str, int]:
            return {k: v for k, v in self._endpoints.items()
                    if namespace in (None, k.split("/", 1)[0])}
        return self._cached(f"eps:{namespace or '*'}", produce)

    def certificates(self, namespace: str | None = None) -> tuple[list[dict], str]:
        return [], "absent"

    def policy_available(self, kind: str) -> bool:
        return kind in POLICY_KINDS

    def capabilities(self) -> dict:
        return {"upstreamRelease": "v1.7.0",
                "resources": [{"kind": k, "group": GROUP, "version": "v1",
                               "channel": "standard", "installedChannel": "standard",
                               "servedVersions": ["v1"]} for k in
                              ("Gateway", "HTTPRoute", "GRPCRoute")]}

    def diagnostics(self) -> dict:
        return {"items": [], "summary": dict.fromkeys(("ok", "absent", "forbidden", "error",
                                                       "unknown"), 0),
                "missingRulesYaml": None}

    def incomplete(self, resources, namespace=None) -> list[dict]:
        return []          # every read succeeded: nothing is incomplete

    def server_version(self) -> str:
        return "1.31"

    # ----- reviews (the visibility decision's cost) ------------------------

    def create_subject_access_review(self, spec: dict) -> bool:
        self.sar_calls.append(spec)
        if self._review_latency:
            time.sleep(self._review_latency)
        attrs = (spec.get("spec") or {}).get("resourceAttributes") or {}
        ns = attrs.get("namespace")
        if not ns:
            return False          # no cluster-wide list right: per-namespace reviews follow
        user = (spec.get("spec") or {}).get("user") or ""
        if not user.startswith("user-"):
            return False
        return ns in user_window(int(user[5:]))

    # ----- writes (unused in the benchmarked configuration) -----------------

    def apply_object(self, obj, dry_run=False) -> dict:
        raise NotImplementedError("the benchmark runs with writes disabled")

    def delete_object(self, kind, name, namespace) -> None:
        raise NotImplementedError("the benchmark runs with writes disabled")
