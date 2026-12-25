"""Prometheus metrics for Gateway API UI.

Two kinds of metrics:

* HTTP metrics for the UI's own API (request count + latency), via middleware.
* Domain metrics — the actual Gateway API state (gateways / routes / policies by
  health) — emitted by a custom collector that reads the *cached* kube client at
  scrape time. This lets Prometheus alert on "a route went unhealthy" without the
  UI being open.

The collector degrades gracefully: if the apiserver is unreachable it just emits
`gatewayapi_scrape_ok 0` and no domain series, never raising during a scrape.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import certs
import model
from fastapi.routing import APIRoute
from k8s import POLICY_KINDS
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from prometheus_client.core import REGISTRY, CounterMetricFamily, GaugeMetricFamily

HTTP_REQUESTS = Counter(
    "gatewayapi_ui_http_requests_total",
    "HTTP requests handled by the UI backend.",
    ["method", "path", "status"],
)
HTTP_LATENCY = Histogram(
    "gatewayapi_ui_http_request_duration_seconds",
    "HTTP request latency for the UI backend.",
    ["method", "path"],
)

_HEALTHS = ("ok", "warn", "error", "unknown")


_KNOWN_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
OTHER = "other"


def path_label(scope, status: int) -> str:
    """Bounded `path` label: the matched route template, never the raw request path.

    * a matched API route -> its template (e.g. `/api/object`);
    * a static file that was actually served -> `/static`;
    * anything else, including unknown `/api/<x>` paths -> `other`.
    Clients control the raw path, so using it would let anyone create unlimited
    label values (memory growth in this process and in Prometheus).
    """
    route = scope.get("route")
    if isinstance(route, APIRoute):
        return route.path
    raw = scope.get("path", "")
    if not raw.startswith("/api/") and status in (200, 206, 304):
        return "/static"  # only existing files in the static directory answer with these
    return OTHER


def method_label(method: str) -> str:
    return method if method in _KNOWN_METHODS else OTHER


class MetricsMiddleware:
    """Pure ASGI middleware recording request count and latency."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = method_label(scope.get("method", ""))
        start = time.perf_counter()
        status = 500
        label = OTHER

        async def send_wrapper(message):
            nonlocal status, label
            if message["type"] == "http.response.start":
                status = message["status"]
                # The router has set scope["route"] by the time a response starts.
                label = path_label(scope, status)
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            HTTP_LATENCY.labels(method, label).observe(time.perf_counter() - start)
            HTTP_REQUESTS.labels(method, label, str(status)).inc()


class GatewayApiCollector:
    """Custom collector that turns live Gateway API state into gauges."""

    def __init__(self, kube_provider: Callable):
        # kube_provider() returns the (cached) KubeClient, or raises if unconfigured.
        self._kube = kube_provider

    def describe(self):
        # Empty describe(): prometheus_client otherwise calls collect() once at
        # registration, which would hit the apiserver while the app is starting.
        return []

    def collect(self):
        ok = GaugeMetricFamily(
            "gatewayapi_scrape_ok", "1 if the apiserver was reachable on this scrape.")
        try:
            k = self._kube()
        except Exception:
            ok.add_metric([], 0.0)
            yield ok
            return
        informers = getattr(k, "informers", None)
        if informers is not None:
            # watch mode: the scrape reads the store and never calls the apiserver, so
            # reachability here means "the informers have answers and none is failing"
            healthy = all(res.synced and res.failures == 0
                          for res in informers.resources.values() if res.spec.required)
            ok.add_metric([], 1.0 if healthy else 0.0)
        else:
            ok.add_metric([], 1.0)
        yield ok

        try:
            classes = [model.gatewayclass_view(o) for o in k.list_gateway("gatewayclasses")]
            gateways = [model.gateway_view(o) for o in k.list_gateway("gateways")]
            routes = []
            for t in model.ROUTE_KINDS:
                routes.extend(model.route_view(o, t) for o in k.list_gateway(model.ROUTE_KINDS[t]))
            policies = []
            for pk in POLICY_KINDS:
                policies.extend(model.policy_view(o, pk) for o in k.list_kind(pk))
        except Exception:
            yield from self._informer_families(k)
            yield from self._access_families(k)   # what failed is what the operator wants to see
            return  # transient apiserver issue — skip domain series this scrape

        g_classes = GaugeMetricFamily(
            "gatewayapi_gatewayclasses", "GatewayClasses by health.", labels=["health"])
        g_gw = GaugeMetricFamily(
            "gatewayapi_gateways", "Gateways by health.", labels=["health"])
        g_routes = GaugeMetricFamily(
            "gatewayapi_routes", "Routes by type and health.", labels=["type", "health"])
        g_pol = GaugeMetricFamily(
            "gatewayapi_policies", "Policies by kind and health.", labels=["kind", "health"])
        g_listeners = GaugeMetricFamily(
            "gatewayapi_listeners_total", "Total Gateway listeners.")
        g_attached = GaugeMetricFamily(
            "gatewayapi_attached_routes_total", "Total routes attached across all listeners.")

        for h in _HEALTHS:
            g_classes.add_metric([h], sum(1 for c in classes if c["health"] == h))
            g_gw.add_metric([h], sum(1 for g in gateways if g["health"] == h))

        for t in model.ROUTE_KINDS:
            for h in _HEALTHS:
                g_routes.add_metric([t, h], sum(
                    1 for r in routes if r["routeType"] == t and r["health"] == h))

        for pk in POLICY_KINDS:
            for h in _HEALTHS:
                g_pol.add_metric([pk, h], sum(
                    1 for p in policies if p["kind"] == pk and p["health"] == h))

        g_listeners.add_metric([], sum(len(g["listeners"]) for g in gateways))
        g_attached.add_metric([], sum(g["attachedRoutes"] for g in gateways))

        yield from (g_classes, g_gw, g_routes, g_pol, g_listeners, g_attached)
        yield self._certificate_family(k, gateways)
        yield from self._informer_families(k)
        yield from self._access_families(k)

    @staticmethod
    def _certificate_family(k, gateways):
        """Seconds until each listener certificate's notAfter (negative once expired), for the
        certificates cert-manager reports. A listener whose certificate is unknown (cert-manager
        absent, no Certificate for the Secret, not allowed) has no series: absent means "not
        known", never a number."""
        fam = GaugeMetricFamily(
            "gatewayapi_listener_certificate_expiry_seconds",
            "Seconds until the cert-manager Certificate behind a listener certificateRef expires "
            "(negative when expired). Only listeners whose Certificate was found.",
            labels=["namespace", "gateway", "listener", "secret"])
        soonest: dict[tuple[str, str, str, str], float] = {}
        try:
            if any(certs.terminating_listeners(g) for g in gateways):
                items, state = k.certificates()
                index = certs.index_certificates(items)
                now = certs.utcnow()
                for g in gateways:
                    certs.annotate_gateway(g, index, state, now, certs.DEFAULT_WARN_DAYS)
                    for ls in g["listeners"]:
                        for e in ls.get("certificates") or []:
                            if e["secondsLeft"] is not None:
                                key = (g["namespace"], g["name"], e["listener"], e["secret"]["name"])
                                left = float(e["secondsLeft"])
                                soonest[key] = min(left, soonest.get(key, left))
                # One listener can name a Secret twice, or two of one name in two namespaces: their
                # entries share the labels, and Prometheus rejects a scrape with a duplicate series
                # as a whole. One series, for the certificate that expires first.
                for key, left in soonest.items():
                    fam.add_metric(list(key), left)
        except Exception:  # noqa: S110 - an unreadable Certificate must not break the scrape
            pass
        return fam

    @staticmethod
    def _informer_families(k):
        """Per-informer state in watch cache mode. Labels come only from the module's
        fixed resource list (build_specs order), never from object names, so the label
        cardinality cannot grow with the cluster."""
        informers = getattr(k, "informers", None)
        if informers is None:
            return
        synced = GaugeMetricFamily(
            "gateway_api_ui_informer_synced",
            "1 if the informer has a first answer for the resource, else 0.",
            labels=["resource"])
        objects = GaugeMetricFamily(
            "gateway_api_ui_informer_objects",
            "Objects of the resource in the informer store (whole cluster).",
            labels=["resource"])
        restarts = CounterMetricFamily(
            "gateway_api_ui_informer_restarts_total",
            "Watch streams re-opened after a failure.",
            labels=["resource"])
        last_sync = GaugeMetricFamily(
            "gateway_api_ui_informer_last_sync_timestamp_seconds",
            "Unix time of the last full list or event the informer applied.",
            labels=["resource"])
        for rid, is_synced, count, restarts_count, last in informers.metric_rows():
            labels = [rid]
            synced.add_metric(labels, 1.0 if is_synced else 0.0)
            objects.add_metric(labels, float(count))
            restarts.add_metric(labels, float(restarts_count))
            if last > 0.0:
                last_sync.add_metric(labels, float(last))
        yield synced
        yield objects
        yield restarts
        yield last_sync

    @staticmethod
    def _access_families(k):
        """How each LIST fared (from the client's access ledger): whether the resource is
        readable now, and the failures by class since start. Class and resource only."""
        ledger = getattr(k, "access", None)
        if ledger is None:
            return
        readable = GaugeMetricFamily(
            "gatewayapi_resource_readable",
            "1 if the latest LIST of the resource succeeded (or the CRD is absent), 0 if it failed.",
            labels=["resource"])
        failures = CounterMetricFamily(
            "gatewayapi_list_failures",
            "Failed LIST calls by resource and error class (forbidden, server_error, timeout, ...).",
            labels=["resource", "class"])
        for rid, ok_now, by_class in ledger.snapshot():
            readable.add_metric([rid], 1.0 if ok_now else 0.0)
            for cls, n in sorted(by_class.items()):
                failures.add_metric([rid, cls], float(n))
        yield readable
        yield failures


_collector: GatewayApiCollector | None = None


def register(kube_provider: Callable) -> None:
    """Register the domain collector once; later calls only swap the provider
    (a process normally has a single app, tests build several)."""
    global _collector
    if _collector is None:
        _collector = GatewayApiCollector(kube_provider)
        REGISTRY.register(_collector)
    else:
        _collector._kube = kube_provider


def render() -> tuple[bytes, str]:
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
