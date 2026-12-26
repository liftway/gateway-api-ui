"""Gateway API UI - FastAPI backend.

Serves a JSON API over the Kubernetes Gateway API and the static SPA. Read-only by
default; write mode (create/replace/delete) is opt-in and needs authentication plus
membership in AUTH_WRITE_GROUPS. Runs from a kubeconfig context locally, or from the
pod ServiceAccount in-cluster.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs

import auth
import bundle
import bundle_source
import certs
import conflicts
import metrics
import metrics_server
import model
import prom
import request_decision
import request_tester
import security
import visibility
import yaml
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from k8s import GROUP, KIND_REGISTRY, POLICY_KINDS, WRITE_TIMEOUT, KubeClient, WriteTimeout, resource_id
from model import ROUTE_KINDS
from settings import Settings
from starlette.datastructures import Headers

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("gateway-api-ui")
audit_log = logging.getLogger("gateway-api-ui.audit")

STATIC_DIR = Path(__file__).parent / "static"
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"

# Kubernetes names are lowercase DNS names; a metrics key is "<ns>/<name>" and a
# keys list is comma-separated. Reject anything else so user input can never break
# out of the Prometheus label selector (PromQL injection) or reach the apiserver
# as a path segment.
_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9.\-]*[a-z0-9])?$")
_KIND_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,62}$")
_KEYS_RE = re.compile(r"^[a-z0-9][a-z0-9.\-/,]*$")


AUDIT_MAX_GROUPS = 50
_FWD_MAX_ENTRIES = 5
_FWD_MAX_LEN = 64


def _forwarded_for(request: Request) -> list[str]:
    """Entries of X-Forwarded-For, left to right: printable only, bounded, no empties."""
    entries = []
    for line in request.headers.getlist("x-forwarded-for"):
        for part in line.split(","):
            e = "".join(ch for ch in part if ch.isprintable()).strip()[:_FWD_MAX_LEN]
            if e:
                entries.append(e)
    return entries[:_FWD_MAX_ENTRIES]


class ApiError(HTTPException):
    """HTTP error with a stable machine-readable `code` (and optional extra fields)."""

    def __init__(self, status_code: int, detail: str, code: str, **extra) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.code = code
        self.extra = extra


def _invalid(what: str) -> ApiError:
    return ApiError(400, f"invalid {what}", "invalid_parameter")


def valid_name(value: str | None, what: str = "name", max_len: int = 253) -> str:
    if not value or len(value) > max_len or not _NAME_RE.match(value):
        raise _invalid(what)
    return value


def ns_param(namespace: str | None = Query(default=None)) -> str | None:
    """Optional namespace filter: empty / "all" / a valid namespace name."""
    if namespace in (None, "", "all"):
        return namespace
    return valid_name(namespace, "namespace", 63)


def kind_param(kind: str = Query(...)) -> str:
    if not _KIND_RE.match(kind):
        raise _invalid("kind")
    return kind


def name_param(name: str = Query(...)) -> str:
    return valid_name(name, "name")


def _valid_keys(value: str | None) -> str | None:
    if not value:
        return value
    if len(value) > 8000 or not _KEYS_RE.match(value):
        raise _invalid("keys parameter")
    return value


def _ns(namespace: str | None) -> str | None:
    return None if not namespace or namespace == "all" else namespace


def _api_status(exc: Exception) -> tuple[str | None, str | None]:
    """(reason, message) from a kubernetes ApiException body (a Status object)."""
    try:
        body = json.loads(getattr(exc, "body", None) or "")
    except (TypeError, ValueError):
        return None, None
    if not isinstance(body, dict):
        return None, None
    reason, message = body.get("reason"), body.get("message")
    return (reason[:100] if isinstance(reason, str) else None,
            message[:500] if isinstance(message, str) else None)


def _scan_manifest(raw: str, max_docs: int) -> None:
    """Cheap structural checks on YAML text *before* it is loaded.

    Rejects aliases/anchors (a few KiB of nested aliases expand to gigabytes when
    loaded - "billion laughs") and enforces the document limit.
    """
    docs = 0
    try:
        for event in yaml.parse(raw):
            if isinstance(event, yaml.AliasEvent):
                raise ApiError(400, "YAML aliases are not supported", "invalid_manifest")
            if isinstance(event, yaml.DocumentStartEvent):
                docs += 1
                if docs > max_docs:
                    raise ApiError(400, f"too many documents (max {max_docs})", "too_many_documents")
    except yaml.YAMLError as exc:
        raise ApiError(400, "invalid YAML", "invalid_manifest") from exc


# Resource ids (see k8s.resource_id) of what each view reads, to report what could not be listed.
RID_CLASSES = resource_id(GROUP, "gatewayclasses")
RID_GATEWAYS = resource_id(GROUP, "gateways")
RID_ROUTES = [resource_id(GROUP, plural) for plural in ROUTE_KINDS.values()]
RID_POLICIES = [resource_id(KIND_REGISTRY[pk][0], KIND_REGISTRY[pk][2]) for pk in POLICY_KINDS]
RID_AI_ROUTES = resource_id("aigateway.envoyproxy.io", "aigatewayroutes")
RID_NAMESPACES = resource_id("", "namespaces")
RID_SERVICES = resource_id("", "services")
RID_SLICES = resource_id("discovery.k8s.io", "endpointslices")

HEALTHS = ("error", "warn", "unknown", "ok")
_HEALTH_RANK = {h: i for i, h in enumerate(HEALTHS)}
SORT_KEYS = ("name", "namespace", "status", "age")


@dataclass(frozen=True)
class ListQuery:
    status: tuple[str, ...] = ()
    sort: str | None = None
    order: str = "asc"


def list_query(status: list[str] = Query(default=[], max_length=16),
               sort: str | None = Query(default=None, max_length=16),
               order: str = Query(default="asc", max_length=8)) -> ListQuery:
    """Shared `status`, `sort` and `order` parameters of the list endpoints.

    `status` may be repeated and/or comma-separated: ?status=error&status=warn,unknown.
    """
    wanted: list[str] = []
    for chunk in status:
        for part in chunk.split(","):
            part = part.strip().lower()
            if not part:
                continue
            if part not in HEALTHS:
                raise _invalid("status")
            if part not in wanted:
                wanted.append(part)
    if sort is not None and sort not in SORT_KEYS:
        raise _invalid("sort")
    if order not in ("asc", "desc"):
        raise _invalid("order")
    return ListQuery(tuple(wanted), sort, order)


def _name_matches(item: dict, ql: str) -> bool:
    return ql in f"{item.get('name') or ''} {item.get('namespace') or ''}".lower()


def _sorted(items: list[dict], sort: str, order: str) -> list[dict]:
    """Stable sort. Ties (and the secondary order) fall back to namespace, then name.

    `age` ascending is youngest first (newest `createdAt` first); descending is oldest
    first. Items without a creation time always come last.
    """
    base = sorted(items, key=lambda i: ((i.get("namespace") or ""), i.get("name") or ""))
    desc = order == "desc"
    if sort == "name":
        return sorted(base, key=lambda i: i.get("name") or "", reverse=desc)
    if sort == "namespace":
        return sorted(base, key=lambda i: i.get("namespace") or "", reverse=desc)
    if sort == "status":
        return sorted(base, key=lambda i: _HEALTH_RANK.get(i.get("health"), len(HEALTHS)), reverse=desc)
    dated = [i for i in base if i.get("createdAt")]
    undated = [i for i in base if not i.get("createdAt")]
    return sorted(dated, key=lambda i: i["createdAt"], reverse=not desc) + undated


def shape_list(items: list[dict], lq: ListQuery, q: str | None = None,
               limit: int | None = None, offset: int = 0, default_sort=None) -> dict:
    """Search, count, status-filter, sort and paginate an already cached list.

    `counts` are computed after the search/scope filters but BEFORE the status filter,
    so filter chips can show how many items of each health exist.
    """
    if q and q.strip():
        ql = q.strip().lower()
        items = [i for i in items if _name_matches(i, ql)]
    counts = {"all": len(items), **dict.fromkeys(HEALTHS, 0)}
    for i in items:
        counts[i.get("health") if i.get("health") in _HEALTH_RANK else "unknown"] += 1
    if lq.status:
        items = [i for i in items if i.get("health") in lq.status]
    if lq.sort:
        items = _sorted(items, lq.sort, lq.order)
    elif default_sort:
        items = default_sort(items)
    out = {"counts": counts, "total": len(items)}
    if limit is not None:
        out.update(offset=offset, limit=limit, hasMore=offset + limit < len(items))
        items = items[offset:offset + limit]
    out["items"] = items
    return out


def create_app(settings: Settings | None = None,
               kube_factory: Callable[[], KubeClient] | None = None,
               jwks_fetcher: Callable[[str, float], dict] | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    # Opening a bundle happens before anything else: a bad file stops the start with
    # one sentence (the module-level wrapper turns the error into the exit).
    bundle_data = bundle_source.load_bundle(settings.bundle_file) if settings.bundle_file else None
    authn = auth.build_authenticator(settings.auth, jwks_fetcher)
    for warning in settings.startup_warnings():
        log.warning(warning)

    docs = settings.api_docs_enabled
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if settings.cache_mode == "watch":
            # start the informers now, not on the first request: /readyz must be able to
            # report the warm-up truthfully, and a pod with no traffic must still warm.
            # A cluster that is not reachable yet does not stop the app: the informers
            # keep retrying with back-off and connect when it appears.
            try:
                raw_kube()
            except Exception:  # logged in raw_kube(); the app stays up
                log.warning("starting without a reachable cluster; the cache will keep "
                            "trying to connect in the background")
        server = None
        if settings.metrics_port:
            server = metrics_server.MetricsServer(settings.metrics_port)
            server.start()
            log.info("serving /metrics and /healthz on port %d; /metrics is not served on the "
                     "main port", settings.metrics_port)
        try:
            yield
        finally:
            # a bundle and a client in ttl mode run no informers
            if getattr(holder["kube"], "informers", None) is not None:
                holder["kube"].stop_informers()
            if server:
                server.stop()

    app = FastAPI(title="Gateway API UI", lifespan=lifespan,
                  docs_url="/api/docs" if docs else None,
                  redoc_url=None,
                  openapi_url="/api/openapi.json" if docs else None)
    app.state.settings = settings

    # ----- kube client (created lazily so the app starts without a cluster) -----
    # Defined before the middleware block: the warming gate reads this holder.
    holder: dict = {"kube": None}

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status_code,
                            content={"detail": exc.detail, "code": exc.code, **exc.extra})

    # Middleware order: the LAST one added is the OUTERMOST.
    # request -> request id -> security headers -> allowed hosts -> metrics -> guard -> warming -> router
    # The request id is outermost so that every response, including the guard's 403/401
    # and the 500 fallback of the security-headers layer, carries X-Request-Id.
    # Every decision below uses the ASGI scope path (never a URL rebuilt from the Host
    # or X-Forwarded-Host headers), so a forged Host cannot change what is authorized.
    # The warming gate is the innermost layer: authentication and authorization are
    # decided first, and only an authorized caller learns whether the cache is warm.
    app.add_middleware(WarmingGate, holder=holder)
    app.add_middleware(GuardMiddleware, settings=settings, authenticator=authn)
    app.add_middleware(metrics.MetricsMiddleware)
    if settings.allowed_hosts:
        app.add_middleware(security.AllowedHostsMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(security.SecurityHeadersMiddleware, csp=settings.csp)
    app.add_middleware(security.RequestIdMiddleware)

    # In bundle mode the bundle is the only source: the factory answers from the opened
    # file and KubeClient (kubeconfig or in-cluster load) is never constructed, even
    # when a caller passed a factory - a bundle is read with no cluster, ever.
    factory = (lambda: bundle_source.BundleKube(bundle_data)) if bundle_data is not None else (
        kube_factory or (lambda: KubeClient(cache_ttl=settings.cache_ttl, cache_mode=settings.cache_mode)))

    def raw_kube() -> KubeClient:
        if holder["kube"] is None:
            try:
                holder["kube"] = factory()
            except Exception as exc:
                log.error("failed to initialize kube client: %s: %s", type(exc).__name__, exc)
                raise ApiError(503, "cannot connect to the Kubernetes API",
                               "kube_unavailable") from exc
        return holder["kube"]

    # Per-user namespace visibility (issue #23). The decision per principal is computed
    # from the RAW client (its listings must stay unfiltered); endpoints get the wrapper
    # from kube() instead. /metrics and the metrics-server thread keep the raw client.
    resolver = None
    reviewer = None
    if settings.visibility.per_user:
        def _warming(rids: list[str]) -> bool:
            """True while any of these informed resources has no first answer. An empty
            store then means "unknown", not "no objects" — a decision built from it
            would be cached as a complete "nothing" for a whole cache window."""
            k = raw_kube()
            informers = getattr(k, "informers", None)
            return (informers is not None
                    and any(informers.state_of(rid) == "warming" for rid in rids))

        def _candidates() -> tuple[str, ...] | None:
            """Namespaces that hold dashboard objects: the set access-review mode reviews
            one by one. None when the underlying lists fail or have no first answer yet,
            so the decision fails closed."""
            kinds = ("gateways", *ROUTE_KINDS.values())
            try:
                if _warming([resource_id(GROUP, p) for p in kinds]):
                    return None
                k = raw_kube()
                lists = [k.list_gateway(p) for p in kinds]
            except Exception:
                return None
            return tuple(sorted({ns for lst in lists for o in lst
                                 if (ns := (o.get("metadata") or {}).get("namespace"))}))

        sources = visibility.Sources(
            candidates=_candidates,
            namespace_labels=lambda: raw_kube().namespace_labels(),
            namespace_names=lambda: (None if _warming([resource_id("", "namespaces")])
                                     else tuple(raw_kube().list_namespaces())))
        if settings.visibility.mode == visibility.VISIBILITY_ACCESS_REVIEW:
            def reviewer(spec: dict) -> bool:
                return raw_kube().create_subject_access_review(spec)
        resolver = visibility.Resolver(settings.visibility, sources, reviewer)

    scoped: dict = {"client": None}
    # One decision per request: ScopedKube and the endpoints ask this instead of the
    # resolver directly, so the claims are mapped once, not once per object ask.
    scoped_decision = request_decision.RequestDecision(resolver) if resolver is not None else None

    def kube() -> KubeClient:
        base = raw_kube()
        if resolver is None:
            return base
        if scoped["client"] is None:
            scoped["client"] = visibility.ScopedKube(base, scoped_decision)
        return scoped["client"]

    def decision() -> visibility.Decision:
        """What the caller of the running request may see."""
        if resolver is None:
            return visibility.VISIBLE
        p = visibility.current_principal()
        if p is None:
            return visibility.HIDDEN
        return scoped_decision.visible(p)

    def can_see(namespace: str | None) -> bool:
        return decision().allows(namespace)

    def limited() -> bool:
        return decision().limited

    # Expose live Gateway API state as Prometheus gauges (read at scrape time).
    metrics.register(raw_kube)

    def principal_of(request: Request) -> auth.Principal:
        return getattr(request.state, "principal", None) or auth.Principal()

    def can_write(p: auth.Principal) -> bool:
        return (settings.write_effective and auth.is_allowed(settings.auth, p)
                and auth.has_write_group(settings.auth, p))

    if not settings.metrics_port:      # with METRICS_PORT it moves to the second listener
        @app.get("/metrics")
        def prometheus_metrics():
            data, content_type = metrics.render()
            return Response(content=data, media_type=content_type)

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz():
        return "ok"

    # ---------------------------------------------------------------------
    # meta / health
    # ---------------------------------------------------------------------

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/me")
    def me(request: Request):
        """Current identity, whether they may use the app, and whether they may write."""
        p = principal_of(request)
        view = auth.identity_view(settings.auth, p, can_write(p))
        # What this user may see: the mode, plus the namespace list when visibility is
        # per-user and limited (null = the whole cluster). Same cached decision the
        # listings are filtered with, so the menu cannot promise more than the app shows.
        view["visibilityMode"] = settings.visibility.mode
        view["visibleNamespaces"] = None
        if resolver is not None and p.authenticated:
            d = scoped_decision.visible(p)
            if d.namespaces is not None:
                view["visibleNamespaces"] = sorted(d.namespaces)
        return view

    @app.get("/readyz", response_class=PlainTextResponse)
    def readyz():
        """Readiness for the chart's probe: 200 once every required resource has had a
        first answer from the informers. No auth, no detail (probe endpoints answer
        infrastructure, not people). ttl mode has no warm-up and is always ready."""
        k = holder["kube"]   # never create the client from a probe
        if k is None or getattr(k, "informers", None) is None:
            return PlainTextResponse("ok")
        if k.informers.ready():
            return PlainTextResponse("ok")
        return PlainTextResponse("warming", status_code=503)

    @app.get("/api/context")
    def context():
        try:
            k = kube()
        except ApiError as exc:
            return JSONResponse(status_code=503, content={
                "connected": False, "error": exc.detail, "code": exc.code})
        # A bundle is a fixed picture of one past moment: still "connected" (the SPA
        # boots on it), but never metrics and never live data.
        out = {
            "connected": True,
            "inCluster": k.in_cluster,
            "context": k.context_name,
            "serverVersion": k.server_version(),
            # how listings are served ("ttl", "watch", "bundle"): the SPA shows it
            # and the warm-up behaviour follows from it
            "cacheMode": k.cache_mode,
            # Effective write state (WRITE_ENABLED and its authentication gate),
            # not merely what the environment asked for.
            "readOnly": not settings.write_effective,
            "writeEnabled": settings.write_effective,
            "metricsEnabled": prom.enabled() and bundle_data is None,
        }
        if bundle_data is not None:
            m = bundle_data.manifest
            out["bundle"] = {
                "scope": m.get("scope"),
                "exportedAt": m.get("generatedAt"),
                "dashboardVersion": m.get("dashboardVersion"),
                "redacted": m.get("redacted"),
                "skipped": len(bundle_data.skipped),
            }
        informers = getattr(raw_kube(), "informers", None)
        if informers is not None:
            # warm-up state (None once warm) and the short per-informer state table
            out["warming"] = informers.warming()
            if not limited():     # the counts and times cover the whole cluster
                out["informers"] = informers.state_rows()
        return out

    # ---------------------------------------------------------------------
    # namespaces
    # ---------------------------------------------------------------------

    @app.get("/api/namespaces")
    def namespaces():
        """Only namespaces that actually hold Gateway API objects.

        We deliberately do NOT list every cluster namespace: on Rancher-managed
        clusters that is a huge, noisy list. The picker should show what's relevant.
        """
        k = kube()
        derived: set[str] = set()

        def collect(items):
            for o in items:
                ns = o.get("metadata", {}).get("namespace")
                if ns:
                    derived.add(ns)

        for plural in ("gateways", "httproutes", "grpcroutes", "tlsroutes",
                       "tcproutes", "udproutes"):
            collect(k.list_gateway(plural))
        for pk in POLICY_KINDS:
            collect(k.list_kind(pk))
        collect(k.list_ai("aigatewayroutes"))
        rids = [RID_GATEWAYS, *RID_ROUTES, resource_id(GROUP, "udproutes"), *RID_POLICIES, RID_AI_ROUTES]
        return {"namespaces": sorted(derived), "incomplete": k.incomplete(rids)}

    @app.get("/api/namespaces/all")
    def namespaces_all():
        """Every namespace (for the create form's namespace picker)."""
        k = kube()
        items = k.list_namespaces()
        return {"namespaces": items, "incomplete": k.incomplete([RID_NAMESPACES])}

    @app.get("/api/services")
    def services(namespace: str = Query(...)):
        """Services in a namespace, with their ports - powers the backend picker."""
        valid_name(namespace, "namespace", 63)
        k = kube()
        out = []
        for key, svc in k.list_services(namespace).items():
            ns, name = key.split("/", 1)
            if ns != namespace:
                continue
            ports = [p["port"] for p in (svc.get("ports") or []) if p.get("port")]
            out.append({"name": name, "ports": ports})
        return {"items": sorted(out, key=lambda x: x["name"]),
                "incomplete": k.incomplete([RID_SERVICES], namespace)}

    # ---------------------------------------------------------------------
    # resource listings, overview, topology
    # ---------------------------------------------------------------------

    @app.get("/api/gatewayclasses")
    def gatewayclasses(lq: ListQuery = Depends(list_query),
                       q: str | None = Query(default=None, max_length=200),
                       limit: int | None = Query(default=None, ge=1, le=1000),
                       offset: int = Query(default=0, ge=0)):
        k = kube()
        items = [model.gatewayclass_view(o) for o in k.list_gateway("gatewayclasses")]
        return {**shape_list(items, lq, q, limit, offset), "incomplete": k.incomplete([RID_CLASSES])}


    def with_certificates(k: KubeClient, views: list[dict], namespace: str | None) -> list[dict]:
        """Add the certificate state of every TLS-terminating listener to gateway views. The
        Certificates are listed only when some listener has a certificateRef."""
        items, state = ([], certs.READ_OK)
        if any(certs.terminating_listeners(g) for g in views):
            items, state = k.certificates(namespace)
        index = certs.index_certificates(items)
        # A bundle carries the health of its export moment; its own timestamp stands in
        # for "now" so certificate validity is judged as it was then.
        now = getattr(k, "export_time", None) or certs.utcnow()
        for g in views:
            certs.annotate_gateway(g, index, state, now, settings.cert_warn_days)
        return views

    @app.get("/api/gateways")
    def gateways(namespace: str | None = Depends(ns_param), lq: ListQuery = Depends(list_query),
                 q: str | None = Query(default=None, max_length=200),
                 limit: int | None = Query(default=None, ge=1, le=1000),
                 offset: int = Query(default=0, ge=0)):
        k = kube()
        items = with_certificates(
            k, [model.gateway_view(o) for o in k.list_gateway("gateways", _ns(namespace))],
            _ns(namespace))
        return {**shape_list(items, lq, q, limit, offset),
                "incomplete": k.incomplete([RID_GATEWAYS], _ns(namespace))}


    def _all_routes(k: KubeClient, namespace: str | None,
                    rtype: str | None = None) -> list[dict]:
        out = []
        types = [rtype] if rtype and rtype in ROUTE_KINDS else list(ROUTE_KINDS)
        for t in types:
            for o in k.list_gateway(ROUTE_KINDS[t], namespace):
                out.append(model.route_view(o, t))
        return out


    # Conflict findings span the whole cluster (a namespace filter only narrows what is shown).
    # The analysis is memoised on the identity of the cached lists, which the kube client
    # replaces when its cache expires; holding the lists keeps their ids from being reused.
    # The compute lock keeps a cache expiry from being analysed once per waiting browser:
    # the first requester analyses, the others wait and are served the same value (a fresh
    # expiry hands every requester the same list objects, so their keys match).
    cx: dict = {"memo": None, "compute": threading.Lock()}     # replaced as one

    def _conflicts() -> dict:
        # Analysed from the unfiltered lists, also for a user who sees only some namespaces:
        # a visible route that loses to a hidden one must still be reported as losing.
        k = raw_kube()
        gws_raw = k.list_gateway("gateways")
        raw = [k.list_gateway(ROUTE_KINDS[t]) for t in ("http", "grpc")]
        labels = k.namespace_labels()
        key = (id(gws_raw), id(raw[0]), id(raw[1]), id(labels))
        memo = cx["memo"]
        if memo is not None and memo[0] == key:
            value = memo[2]
        else:
            with cx["compute"]:
                memo = cx["memo"]          # another request may have analysed while we waited
                if memo is not None and memo[0] == key:
                    value = memo[2]
                else:
                    gws = [model.gateway_view(o) for o in gws_raw]
                    rts = [model.route_view(o, t) for t, items in zip(("http", "grpc"), raw, strict=True) for o in items]
                    value = conflicts.analyze(gws, rts, labels)
                    value["byObject"] = conflicts.by_object(conflicts.problems_only(value["findings"]))  # badges, Problems
                    value["byObjectAll"] = conflicts.by_object(value["findings"])                         # detail panel
                    cx["memo"] = (key, (gws_raw, raw, labels), value)
        if not limited():
            return value
        # The analysis is shared between users; each limited one gets their own cut of it.
        out = conflicts.for_viewer(value, can_see)
        out["byObject"] = conflicts.by_object(conflicts.problems_only(out["findings"]))
        out["byObjectAll"] = conflicts.by_object(out["findings"])
        return out


    def _route_matches(r: dict, ql: str) -> bool:
        hay = " ".join([
            r.get("name") or "", r.get("namespace") or "",
            " ".join(r.get("hostnames") or []),
            " ".join(p.get("name") or "" for p in r.get("parentRefs") or []),
            " ".join(b.get("name") or "" for b in r.get("backends") or []),
        ]).lower()
        return ql in hay


    @app.get("/api/routes")
    def routes(namespace: str | None = Depends(ns_param),
               type: str | None = Query(default=None, max_length=32),
               q: str | None = Query(default=None, max_length=200),
               lq: ListQuery = Depends(list_query),
               limit: int = Query(default=100, ge=1, le=1000),
               offset: int = Query(default=0, ge=0)):
        """Paginated, slim, server-side filterable and sortable route list.

        Filtering (`q`, `status`), `counts` and sorting all run on the cached list; only
        one page of slim summaries crosses the wire. Full per-rule detail is loaded
        lazily via /api/object. Without `sort` the order is namespace, name.
        """
        k = kube()
        ns = _ns(namespace)
        types = [type] if type and type in ROUTE_KINDS else list(ROUTE_KINDS)
        items = [model.route_summary(o, t)
                 for t in types for o in k.list_gateway(ROUTE_KINDS[t], ns)]
        if q and q.strip():
            ql = q.strip().lower()
            items = [r for r in items if _route_matches(r, ql)]
        by_obj = _conflicts()["byObject"]
        for r in items:
            r["conflicts"] = len(by_obj.get(f"{r['kind']}/{r['namespace']}/{r['name']}", ()))
        shaped = shape_list(items, lq, None, limit, offset, default_sort=lambda xs: sorted(
            xs, key=lambda r: ((r.get("namespace") or ""), r.get("name") or "")))
        return {**shaped, "incomplete": k.incomplete(
            [resource_id(GROUP, ROUTE_KINDS[t]) for t in types], ns)}


    # ---------------------------------------------------------------------------
    # overview
    # ---------------------------------------------------------------------------

    @app.get("/api/overview")
    def overview(namespace: str | None = Depends(ns_param)):
        k = kube()
        ns = _ns(namespace)
        classes = [model.gatewayclass_view(o) for o in k.list_gateway("gatewayclasses")]
        gws = with_certificates(
            k, [model.gateway_view(o) for o in k.list_gateway("gateways", ns)], ns)
        rts = _all_routes(k, ns)

        def tally(items):
            t = {"ok": 0, "warn": 0, "error": 0, "unknown": 0}
            for i in items:
                t[i.get("health", "unknown")] += 1
            return t

        rank = {"error": 0, "warn": 1, "unknown": 2}
        problems = []
        for item in gws + rts + classes:
            if item.get("health") in rank:
                reasons, details = model.problem_entry(item)
                problems.append({
                    "kind": item["kind"], "name": item["name"],
                    "namespace": item.get("namespace"), "health": item["health"],
                    "reasons": reasons[:3],
                    # additive: full condition detail (incl. message and listener)
                    "details": details[:5],
                })
        _add_certificate_problems(problems, gws)
        cfx = _conflicts()
        by_key = {f"{p['kind']}/{p.get('namespace')}/{p['name']}": p for p in problems}
        for okey, found in sorted(cfx["byObject"].items()):
            kind, pns, pname = okey.split("/", 2)
            if ns and pns != ns:
                continue
            details = conflicts.problem_details(found, okey)
            have = by_key.get(okey)
            if have is None:
                have = by_key[okey] = {"kind": kind, "name": pname, "namespace": pns, "health": "warn",
                                       "reasons": [], "details": []}
                problems.append(have)
            have["reasons"] = (have["reasons"] + [model.problem_reason(d) for d in details])[:3]
            have["details"] = have["details"] + details[:5]
            have["details"] = have["details"][:8]
        problems.sort(key=lambda p: rank[p["health"]])  # stable: error, warn, unknown

        route_by_type: dict[str, int] = {}
        for r in rts:
            route_by_type[r["routeType"]] = route_by_type.get(r["routeType"], 0) + 1

        return {
            "counts": {
                "gatewayClasses": len(classes),
                "gateways": len(gws),
                "routes": len(rts),
                "listeners": sum(len(g["listeners"]) for g in gws),
                "attachedRoutes": sum(g["attachedRoutes"] for g in gws),
            },
            "routesByType": route_by_type,
            "health": {"gateways": tally(gws), "routes": tally(rts)},
            "problems": problems[:50],
            "incomplete": k.incomplete([RID_CLASSES, RID_GATEWAYS, *RID_ROUTES], ns),
            "conflicts": {**conflicts.summarize(conflicts.problems_only(cfx["findings"])),
                          "info": cfx["counts"]["bySeverity"]["info"], "truncated": cfx["truncated"]},
        }


    def _add_certificate_problems(problems: list[dict], gws: list[dict]) -> None:
        """Certificate problems (expired or not ready: error; expiring or the wrong hostname:
        warn) join the entry of their Gateway, or open one. The entry takes the worse health."""
        rank = {"error": 0, "warn": 1, "unknown": 2}
        for g in gws:
            details = certs.gateway_cert_details(g)
            if not details:
                continue
            worst = min((d["severity"] for d in details), key=rank.__getitem__)
            entry = next((p for p in problems if p["kind"] == "Gateway" and p["name"] == g["name"]
                          and p["namespace"] == g.get("namespace")), None)
            if entry is None:
                entry = {"kind": "Gateway", "name": g["name"], "namespace": g.get("namespace"),
                         "health": worst, "reasons": [], "details": []}
                problems.append(entry)
            elif rank[worst] < rank[entry["health"]]:
                entry["health"] = worst
            entry["reasons"] += [model.problem_reason(d) for d in details][:3]
            entry["details"] += details[:5]    # each row keeps its own `severity` (error or warn)

    # ---------------------------------------------------------------------------
    # topology graph
    # ---------------------------------------------------------------------------

    @app.get("/api/graph")
    def graph(namespace: str | None = Depends(ns_param)):
        k = kube()
        ns = _ns(namespace)
        classes = [model.gatewayclass_view(o) for o in k.list_gateway("gatewayclasses")]
        gws = [model.gateway_view(o) for o in k.list_gateway("gateways", ns)]
        if ns is None and limited():
            gws += [model.gateway_view(o) for o in k.referenced_gateways()]
        rts = _all_routes(k, ns)
        services = k.list_services(ns)
        endpoints = k.endpoint_counts(ns)
        # "Service not found" is an error on the route; "Services could not be listed" is
        # unknown. The ledger says which of the two this is.
        gaps = k.incomplete([RID_CLASSES, RID_GATEWAYS, *RID_ROUTES, RID_SERVICES, RID_SLICES], ns)
        unlisted = {g["resource"] for g in gaps}
        return {**model.build_graph(classes, gws, rts, services, endpoints,
                                    services_known=RID_SERVICES not in unlisted,
                                    endpoints_known=RID_SLICES not in unlisted, scope_ns=ns,
                                    can_see=can_see),
                "incomplete": gaps}


    # ---------------------------------------------------------------------
    # request tester: judges a described request, sends nothing
    # ---------------------------------------------------------------------

    @app.get("/api/trace")
    def trace_request(host: str = Query(default=""), path: str = Query(default="/"),
                      method: str = Query(default="GET"), scheme: str = Query(default="http"),
                      port: str | None = Query(default=None), header: list[str] = Query(default=[])):
        """Which listener, route, rule and backend would answer this request (no traffic is sent).

        Same validation and authorization as the other endpoints (`400 invalid_parameter`
        names the parameter). Judged over the whole cluster from the cached lists;
        the UI's namespace filter does not apply.
        """
        try:
            req = request_tester.parse_request(host, path, method, scheme, port, header)
        except request_tester.RequestError as exc:
            raise _invalid(exc.param) from exc
        k = kube()
        gws = [model.gateway_view(o) for o in k.list_gateway("gateways")]
        rts = _all_routes(k, None)
        pols = []
        for pk in POLICY_KINDS:
            pols.extend(model.policy_view(o, pk) for o in k.list_kind(pk))
        out = request_tester.trace(req, gws, rts, namespace_labels=k.namespace_labels(),
                           services=k.list_services(), endpoints=k.endpoint_counts(), policies=pols,
                           ports_known=bundle_data is None, can_see=can_see)
        if limited():
            # Without this the verdict would claim more than it knows: a hidden route on the
            # same listener may win, and a shared Gateway may live in a hidden namespace.
            out["limited"] = True
            out["notes"] = ["Judged only over the namespaces you can see. Gateways elsewhere were left out, "
                            "and a route in a namespace you cannot see may take this request.", *out["notes"]]
        return out

    # ---------------------------------------------------------------------
    # conflicting and shadowed routes (code/conflicts.py)
    # ---------------------------------------------------------------------

    @app.get("/api/conflicts")
    def route_conflicts(namespace: str | None = Depends(ns_param),
                        type: str | None = Query(default=None, max_length=40)):
        """Findings across the routes of each listener: identical matches, shadowed rules,
        hostnames claimed by several namespaces, overlapping listeners, listeners too big to check.

        Analysed over the whole cluster; `namespace` and `type` only narrow what is returned
        (a finding is kept when it names an object of that namespace).
        """
        if type is not None and type not in conflicts.TYPES:
            raise _invalid("type")
        ns = _ns(namespace)
        res = _conflicts()
        found = [f for f in res["findings"]
                 if (type is None or f["type"] == type)
                 and (ns is None or any(o["namespace"] == ns for o in f["objects"]))]
        return {"findings": found, "counts": conflicts.summarize(found),
                "truncated": res["truncated"], "skippedListeners": res["skippedListeners"],
                "limits": res["limits"], "types": list(conflicts.TYPES)}

    # ---------------------------------------------------------------------
    # detail (raw object + yaml)
    # ---------------------------------------------------------------------

    @app.get("/api/object")
    def object_detail(kind: str = Depends(kind_param), name: str = Depends(name_param),
                      namespace: str | None = Depends(ns_param)):
        k = kube()
        if kind not in KIND_REGISTRY:
            raise ApiError(400, "unsupported kind", "unsupported_kind")
        for o in k.list_kind(kind, _ns(namespace)):
            m = o.get("metadata", {})
            if m.get("name") == name and (namespace in (None, "all")
                                          or m.get("namespace") == namespace):
                # Work on a copy (the list is cached and shared) and drop what is noisy
                # (managedFields) or can embed a full previous copy of the object
                # (the last-applied-configuration annotation).
                meta = dict(m)
                meta.pop("managedFields", None)
                annotations = {a: v for a, v in (meta.get("annotations") or {}).items()
                               if a != LAST_APPLIED}
                if annotations:
                    meta["annotations"] = annotations
                else:
                    meta.pop("annotations", None)
                view = {**o, "metadata": meta}
                extra = {}
                if kind == "Gateway":
                    gv = with_certificates(k, [model.gateway_view(o)], m.get("namespace"))[0]
                    extra["certificates"] = {ls["name"]: ls["certificates"]
                                             for ls in gv["listeners"] if ls["certificates"]}
                okey = f"{kind}/{m.get('namespace')}/{name}"
                found = (_conflicts()["byObjectAll"].get(okey, ())
                         if kind in ("Gateway", "HTTPRoute", "GRPCRoute") else ())
                return {"raw": view, "yaml": yaml.safe_dump(view, sort_keys=False, allow_unicode=True),
                    "conflicts": [conflicts.slim(f, okey) for f in found],
                    **model.object_health(kind, o), **extra}
        reg = KIND_REGISTRY[kind]
        gaps = k.incomplete([resource_id(reg[0], reg[2])], _ns(namespace))
        if gaps:  # not found, or not readable: do not claim the object does not exist
            raise ApiError(404, f"object not found; {gaps[0]['label']} objects could not be listed",
                           "not_found", incomplete=gaps)
        raise ApiError(404, "object not found", "not_found")


    # ---------------------------------------------------------------------
    # route traffic metrics (optional, Prometheus)
    # ---------------------------------------------------------------------

    @app.get("/api/metrics/check")
    def metrics_check():
        """Diagnostics for the Prometheus integration (reachability + sample labels)."""
        if bundle_data is not None:
            return {"enabled": False}  # a bundle has no live metrics to diagnose
        if limited() and prom.enabled():
            # The answer quotes label values, which are the names of other teams' routes.
            raise ApiError(403, "the metrics check needs access to every namespace", "forbidden")
        return prom.diagnose()


    @app.get("/api/metrics/route")
    def metrics_route(namespace: str = Query(...), name: str = Query(...),
                      window: int = Query(default=30, ge=5, le=1440)):
        """Time series (rps / p95 / error-rate) for one route - powers the drawer charts."""
        valid_name(namespace, "namespace", 63)
        valid_name(name, "name")
        if not prom.enabled() or bundle_data is not None:
            return {"enabled": False}
        if not can_see(namespace):
            raise ApiError(404, "object not found", "not_found")
        # step: keep ~60-120 points across the window
        step = max(15, (window * 60) // 90)
        try:
            return prom.route_timeseries(f"{namespace}/{name}", window, step)
        except Exception as exc:
            log.warning("prometheus timeseries failed: %s", type(exc).__name__)
            return {"enabled": True, "error": "metrics query failed", "code": "metrics_unavailable",
                    "rps": [], "p95Ms": [], "errorRate": []}


    @app.get("/api/metrics/routes")
    def metrics_routes(namespace: str | None = Depends(ns_param),
                       keys: str | None = Query(default=None)):
        """Per-route RPS / p95 / error-rate + sparkline, keyed by '<ns>/<name>'.

        Pass `keys=ns/name,ns/name,...` (the visible page) to scope the Prometheus
        queries to just those routes. Returns {"enabled": false} when unconfigured.
        """
        _valid_keys(keys)
        if not prom.enabled() or bundle_data is not None:
            return {"enabled": False, "items": {}}
        key_list = [x for x in (keys.split(",") if keys else []) if x.strip()]
        see = decision()
        if key_list:
            # not even asked: the time an answer takes would tell that a route exists
            key_list = [x for x in key_list if see.allows(x.strip().split("/", 1)[0])]
            if not key_list:
                return {"enabled": True, "items": {}}
        try:
            data = prom.route_metrics(key_list or None)
        except Exception as exc:
            log.warning("prometheus query failed: %s", type(exc).__name__)
            return {"enabled": True, "items": {}, "error": "metrics query failed",
                    "code": "metrics_unavailable"}
        if not key_list and namespace and namespace != "all":
            data = {k: v for k, v in data.items() if k.startswith(f"{namespace}/")}
        data = {k: v for k, v in data.items() if see.allows(k.split("/", 1)[0])}
        return {"enabled": True, "items": data}


    # ---------------------------------------------------------------------
    # write operations (opt-in) - create / replace / delete
    # ---------------------------------------------------------------------

    def audit(request: Request, verb: str, kind, namespace, name, result: str) -> None:
        """One structured line per write attempt. Never includes manifest contents.

        `subject` is the verified token `sub` (jwt mode; null in headers mode).
        `client.peer` is the address the connection came from (the proxy, when there is
        one). `client.forwardedFor` is X-Forwarded-For as sent by the caller or proxy:
        the app does not verify it, so treat it as a claim, not a fact.
        """
        p = principal_of(request)
        peer = request.scope.get("client")
        audit_log.info("audit %s", json.dumps({
            "actor": p.actor, "verb": verb, "kind": kind,
            "namespace": namespace, "name": name, "result": result,
            "time": datetime.now(UTC).isoformat(timespec="milliseconds")
                    .replace("+00:00", "Z"),
            "subject": p.subject,
            "groups": sorted(p.groups)[:AUDIT_MAX_GROUPS],
            "client": {"peer": peer[0] if peer else None,
                       "forwardedFor": _forwarded_for(request)},
            "requestId": security.request_id_of(request.scope),
        }, sort_keys=True, default=str))


    def require_write(request: Request, verb: str, kind=None, namespace=None, name=None) -> None:
        if not settings.write_enabled:
            raise ApiError(403, "write mode is disabled", "write_disabled")
        if not settings.write_effective:
            audit(request, verb, kind, namespace, name, "denied:auth_disabled")
            raise ApiError(403, "write mode requires authentication", "write_requires_auth")
        if not can_write(principal_of(request)):
            audit(request, verb, kind, namespace, name, "denied:not_in_write_groups")
            raise ApiError(403, "not authorized to modify objects", "write_forbidden")


    def check_write_review(request: Request, audit_verb: str, verb: str, kind, ns, name) -> None:
        """The fresh per-write permission review (access-review visibility mode only).

        Asks the apiserver the REAL verb before the dashboard touches the cluster, so a
        user cannot write into a namespace their (cached) read decision still shows.
        apply is reviewed as create AND update, because the apiserver applies
        create-or-replace and the dashboard cannot know whether the object exists.
        Static mode has no reviewer: there the cached decision decides (checked again by
        the client wrapper), and cluster-scoped objects are refused, because a namespace
        map cannot answer for them. A review that errors refuses the write (fail
        closed). Why a write was refused is an audit-trail fact, never an answer body.
        """
        if reviewer is None:
            return
        reg = KIND_REGISTRY.get(kind) if isinstance(kind, str) else None
        if reg is None:
            return                      # unsupported kinds get their own 400 + audit line
        group, _versions, plural, namespaced = reg
        if namespaced and not ns:
            return                      # nothing to review; the client wrapper refuses
        p = principal_of(request)
        spec = visibility.write_review_spec(resolver.identity_of(p), group, plural, verb,
                                            ns if namespaced else None)
        try:
            allowed = reviewer(spec)
        except Exception as exc:
            log.warning("write review failed for %s %s/%s: %s: %s", kind, ns, name,
                        type(exc).__name__, exc)
            audit(request, audit_verb, kind, ns, name, "denied:review_failed")
            raise ApiError(403, "not authorized to modify objects", "write_forbidden") from exc
        if not allowed:
            audit(request, audit_verb, kind, ns, name, "denied:access_review")
            raise ApiError(403, "not authorized to modify objects", "write_forbidden")


    def _apply_error(request: Request, verb: str, kind, namespace, name, exc: Exception,
                     label: str, **extra) -> ApiError:
        status = getattr(exc, "status", None)
        reason, message = _api_status(exc)
        audit(request, verb, kind, namespace, name, f"error:{status or type(exc).__name__}")
        log.warning("%s failed for %s %s/%s: %s (request id %s)", label, kind, namespace, name,
                    f"{status} {reason}" if status else type(exc).__name__,
                    security.request_id_of(request.scope))
        detail = f"{label} failed" + (f": {message}" if message else "")
        fields = dict(extra)
        if reason:
            fields["reason"] = reason
        return ApiError(422, detail, f"{label}_failed", **fields)


    async def _read_json_body(request: Request, limit: int) -> dict:
        if "application/json" not in (request.headers.get("content-type") or "").lower():
            raise ApiError(415, "Content-Type must be application/json", "unsupported_media_type")
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise ApiError(413, "request body too large", "payload_too_large")
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise ApiError(413, "request body too large", "payload_too_large")
            chunks.append(chunk)
        try:
            body = json.loads(b"".join(chunks) or b"null")
        except ValueError as exc:
            raise ApiError(400, "invalid JSON body", "invalid_body") from exc
        if not isinstance(body, dict):
            raise ApiError(400, "JSON body must be an object", "invalid_body")
        return body


    @app.post("/api/apply")
    async def apply_manifest(request: Request, dryRun: bool = Query(default=False)):
        """Create or replace one or more objects from a YAML manifest (write mode).

        `?dryRun=true` has the apiserver validate every document (server-side dry run,
        create and replace paths) without persisting anything."""
        require_write(request, "apply (dry-run)" if dryRun else "apply")
        # JSON envelope overhead (escaping) allows some slack over the manifest limit.
        body = await _read_json_body(request, settings.max_manifest_bytes * 2 + 4096)
        raw = body.get("yaml")
        if not isinstance(raw, str) or not raw.strip():
            raise ApiError(400, "empty manifest", "invalid_manifest")
        if len(raw.encode("utf-8")) > settings.max_manifest_bytes:
            raise ApiError(413, f"manifest too large (max {settings.max_manifest_bytes // 1024} KiB)",
                           "payload_too_large")
        _scan_manifest(raw, settings.max_manifest_docs)
        try:
            docs = [d for d in yaml.safe_load_all(raw) if d]
        except yaml.YAMLError as exc:
            raise ApiError(400, "invalid YAML", "invalid_manifest") from exc
        if not docs:
            raise ApiError(400, "no objects in manifest", "invalid_manifest")
        if any(not isinstance(d, dict) for d in docs):
            raise ApiError(400, "every YAML document must be a mapping", "invalid_manifest")
        k = kube()
        return await run_in_threadpool(_apply_docs, request, k, docs, dryRun)


    def _apply_docs(request: Request, k: KubeClient, docs: list[dict], dry_run: bool = False) -> dict:
        suffix = " (dry-run)" if dry_run else ""
        results = []
        for doc in docs:
            meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
            kind, name, ns = doc.get("kind"), meta.get("name"), meta.get("namespace")
            # fresh reviews BEFORE anything is written; outside the try so a refusal is
            # not reshaped into the invalid-manifest 400 of the apply errors below
            for verb in ("create", "update"):
                check_write_review(request, "apply" + suffix, verb, kind, ns, name)
            try:
                if not isinstance(kind, str) or not isinstance(name, str):
                    raise ValueError("manifest must have kind and metadata.name")
                valid_name(name, "metadata.name")
                if ns is not None:
                    valid_name(ns, "metadata.namespace", 63)
                res = k.apply_object(doc, dry_run=True) if dry_run else k.apply_object(doc)
            except ApiError as exc:
                audit(request, "apply" + suffix, kind, ns, name, "error:invalid")
                raise ApiError(400, exc.detail, "invalid_manifest", applied=results) from exc
            except ValueError as exc:
                audit(request, "apply" + suffix, kind, ns, name, "error:invalid")
                raise ApiError(400, str(exc), "invalid_manifest", applied=results) from exc
            except WriteTimeout as exc:
                kube().refresh_kind(kind)  # "check the object" must not show the state of before
                if dry_run:
                    # a dry run cannot change the cluster, so the result is never unknown
                    audit(request, "apply" + suffix, kind, ns, name, "error:timeout")
                    raise ApiError(422, f"apply (dry-run) failed: the apiserver did not answer "
                                        f"within {WRITE_TIMEOUT:.0f}s; nothing was written",
                                   "apply_failed", applied=results) from exc
                audit(request, "apply" + suffix, kind, ns, name, "unknown:timeout")
                log.warning("apply of %s %s/%s timed out; whether it was written is unknown "
                            "(request id %s)", kind, ns, name,
                            security.request_id_of(request.scope))
                raise ApiError(504, "The Kubernetes API did not answer in time. The object may have "
                                    "been written: look at it before you try again.",
                               "result_unknown", applied=results,
                               kind=kind, name=name, namespace=ns) from exc
            except visibility.WriteNotAllowed as exc:
                # refusal of the visibility wrapper (defence in depth behind the fresh
                # reviews); the reason lives in the audit trail, not in the answer
                audit(request, "apply" + suffix, kind, ns, name, "denied:not_visible")
                raise ApiError(403, "not authorized to modify objects", "write_forbidden") from exc
            except Exception as exc:
                raise _apply_error(request, "apply" + suffix, kind, ns, name, exc, "apply",
                                   applied=results) from exc
            audit(request, ("create" if res["action"] == "created" else "update") + suffix,
                  kind, ns, name, "ok")
            results.append({"kind": kind, "name": name, "namespace": ns, "action": res["action"]})
        return {"results": results, "dryRun": dry_run}


    @app.delete("/api/object")
    def delete_object(request: Request, kind: str = Depends(kind_param),
                      name: str = Depends(name_param), namespace: str | None = Depends(ns_param)):
        require_write(request, "delete", kind, namespace, name)
        k = kube()
        if kind not in KIND_REGISTRY:
            # Every write attempt is audit-logged (README); apply records an
            # unsupported kind the same way, so delete must not stay silent.
            audit(request, "delete", kind, namespace, name, "error:invalid")
            raise ApiError(400, "unsupported kind", "unsupported_kind")
        # the fresh delete review runs before the client call (see check_write_review)
        check_write_review(request, "delete", "delete", kind, _ns(namespace), name)
        try:
            k.delete_object(kind, name, _ns(namespace))
        except ValueError as exc:
            audit(request, "delete", kind, namespace, name, "error:invalid")
            raise ApiError(400, str(exc), "invalid_request") from exc
        except WriteTimeout as exc:
            kube().refresh_kind(kind)
            audit(request, "delete", kind, namespace, name, "unknown:timeout")
            log.warning("delete of %s %s/%s timed out; whether it was removed is unknown "
                        "(request id %s)", kind, namespace, name,
                        security.request_id_of(request.scope))
            raise ApiError(504, "The Kubernetes API did not answer in time. The object may have been "
                                "deleted: look for it before you try again.",
                           "result_unknown", kind=kind, name=name, namespace=namespace) from exc
        except visibility.WriteNotAllowed as exc:
            # refusal of the visibility wrapper; the reason lives in the audit trail only
            audit(request, "delete", kind, namespace, name, "denied:not_visible")
            raise ApiError(403, "not authorized to modify objects", "write_forbidden") from exc
        except Exception as exc:
            raise _apply_error(request, "delete", kind, namespace, name, exc, "delete") from exc
        audit(request, "delete", kind, namespace, name, "ok")
        return {"deleted": {"kind": kind, "name": name, "namespace": namespace}}


    # ---------------------------------------------------------------------------
    # policies (Envoy Gateway + AI Gateway, optional CRDs)
    # ---------------------------------------------------------------------------

    @app.get("/api/policies")
    def policies(namespace: str | None = Depends(ns_param), lq: ListQuery = Depends(list_query),
                 q: str | None = Query(default=None, max_length=200),
                 limit: int | None = Query(default=None, ge=1, le=1000),
                 offset: int = Query(default=0, ge=0)):
        k = kube()
        ns = _ns(namespace)
        items, available = [], {}
        for kind in POLICY_KINDS:
            objs = k.list_kind(kind, ns)
            available[kind] = k.policy_available(kind)
            items.extend(model.policy_view(o, kind) for o in objs)
        return {**shape_list(items, lq, q, limit, offset), "available": available,
                "anyAvailable": any(available.values()),
                "incomplete": k.incomplete(RID_POLICIES, ns)}


    # ---------------------------------------------------------------------------
    # related resources (clickable graph of neighbours + their status)
    # ---------------------------------------------------------------------------

    @app.get("/api/related")
    def related(kind: str = Depends(kind_param), name: str = Depends(name_param),
                namespace: str | None = Depends(ns_param)):
        k = kube()
        items = _related(k, kind, name, namespace if namespace != "all" else None)
        rids = [RID_GATEWAYS, *RID_ROUTES, *RID_POLICIES]
        if kind in ("Gateway", "GatewayClass"):
            rids.append(RID_CLASSES)
        if kind in _ROUTE_BACKEND_KINDS:
            rids += [RID_SERVICES, RID_SLICES]
        return {"items": items, "incomplete": k.incomplete(rids)}


    _ROUTE_BACKEND_KINDS = {"HTTPRoute", "GRPCRoute", "TLSRoute", "TCPRoute"}

    def _related(k: KubeClient, kind: str, name: str, namespace: str | None) -> list[dict]:
        out: list[dict] = []
        seen: set[tuple] = set()

        def add(rkind: str, nm: str | None, rns: str | None, health: str, relation: str,
                note: str | None = None):
            if not nm:
                return
            key = (rkind, rns, nm)
            if key in seen:
                return
            seen.add(key)
            out.append({"kind": rkind, "name": nm, "namespace": rns,
                        "health": health, "relation": relation,
                        **({"note": note} if note else {})})

        gateways = [model.gateway_view(o) for o in k.list_gateway("gateways")]
        gw_by = {(g["namespace"], g["name"]): g for g in gateways}
        routes = []
        for t in ROUTE_KINDS:
            routes.extend(model.route_view(o, t) for o in k.list_gateway(ROUTE_KINDS[t]))
        pols = []
        for pk in POLICY_KINDS:
            pols.extend(model.policy_view(o, pk) for o in k.list_kind(pk))

        def policies_targeting(target_kind: str, target_name: str, target_ns: str | None):
            for p in pols:
                for t in p["targetRefs"]:
                    if t["kind"] == target_kind and t["name"] == target_name and \
                            (target_ns is None or t["namespace"] == target_ns):
                        add(p["kind"], p["name"], p["namespace"], p["health"], "policy")

        if kind == "Gateway":
            g = gw_by.get((namespace, name))
            if g and g.get("gatewayClassName"):
                cls = next((model.gatewayclass_view(o) for o in k.list_gateway("gatewayclasses")
                            if o.get("metadata", {}).get("name") == g["gatewayClassName"]), None)
                add("GatewayClass", g["gatewayClassName"], None,
                    cls["health"] if cls else "unknown", "class")
            for r in routes:
                for p in model.gateway_parent_refs(r["parentRefs"]):
                    if p["name"] == name and p["namespace"] == namespace:
                        add(r["kind"], r["name"], r["namespace"], r["health"], "route")
            policies_targeting("Gateway", name, namespace)

        elif kind in _ROUTE_BACKEND_KINDS:
            r = next((x for x in routes if x["kind"] == kind and x["name"] == name
                      and x["namespace"] == namespace), None)
            if r:
                for p in model.gateway_parent_refs(r["parentRefs"]):
                    g = gw_by.get((p["namespace"], p["name"]))
                    add("Gateway", p["name"], p["namespace"],
                        g["health"] if g else "unknown", "parent")
                services = k.list_services()
                endpoints = k.endpoint_counts()
                unlisted = {g["resource"] for g in k.incomplete([RID_SERVICES, RID_SLICES])}
                for rule in r["rules"]:
                    for b in rule["backendRefs"]:
                        bkey = f"{b['namespace']}/{b['name']}"
                        ready = endpoints.get(bkey)
                        note = None
                        if not can_see(b["namespace"]):
                            bh, note = "unknown", "In a namespace you cannot see"
                        elif RID_SERVICES in unlisted:
                            bh, note = "unknown", "Services could not be listed"
                        elif services.get(bkey) is None:
                            bh, note = "error", "Service not found"
                        elif RID_SLICES in unlisted:
                            bh, note = "unknown", "EndpointSlices could not be listed"
                        elif ready == 0:
                            bh = "error"
                        elif ready is None:
                            bh = "warn"
                        else:
                            bh = "ok"
                        add(b.get("kind", "Service"), b["name"], b["namespace"], bh, "backend", note)
            policies_targeting(kind, name, namespace)

        elif kind == "GatewayClass":
            for g in gateways:
                if g.get("gatewayClassName") == name:
                    add("Gateway", g["name"], g["namespace"], g["health"], "gateway")

        elif kind in POLICY_KINDS:
            p = next((x for x in pols if x["kind"] == kind and x["name"] == name
                      and x["namespace"] == namespace), None)
            if p:
                for t in p["targetRefs"]:
                    tns = t["namespace"]
                    health = "unknown"
                    if t["kind"] == "Gateway":
                        g = gw_by.get((tns, t["name"]))
                        health = g["health"] if g else "unknown"
                    else:
                        rr = next((x for x in routes if x["kind"] == t["kind"]
                                   and x["name"] == t["name"] and x["namespace"] == tns), None)
                        health = rr["health"] if rr else "unknown"
                    add(t["kind"], t["name"], tns, health,
                        "target" + (f" · {t['sectionName']}" if t.get("sectionName") else ""))

        return out


    # ---------------------------------------------------------------------------
    # AI gateway (optional CRD)
    # ---------------------------------------------------------------------------

    @app.get("/api/ai/routes")
    def ai_routes(namespace: str | None = Depends(ns_param)):
        k = kube()
        items = [model.ai_route_view(o) for o in k.list_ai("aigatewayroutes", _ns(namespace))]
        return {"items": items, "available": bool(items) or
                k._resolved_version.get("aigatewayroutes") is not None,
                "incomplete": k.incomplete([RID_AI_ROUTES], _ns(namespace))}


    @app.get("/api/providers")
    def providers():
        """Distinct gateway controllers in the cluster, with class/gateway counts.

        There can be several (e.g. Cilium + Envoy), so this is a list — a single
        sidebar logo would be misleading.
        """
        k = kube()
        classes = [model.gatewayclass_view(o) for o in k.list_gateway("gatewayclasses")]
        gws = [model.gateway_view(o) for o in k.list_gateway("gateways")]
        class_provider = {c["name"]: model.provider_of(c.get("controller")) for c in classes}

        agg: dict[str, dict] = {}
        members: dict[str, list[str]] = {}   # provider key -> health of its classes and gateways

        def entry(p: dict) -> dict:
            members.setdefault(p["key"], [])
            return agg.setdefault(p["key"], {
                **p, "classes": 0, "gateways": 0, "controllers": set(),
                "counts": dict.fromkeys(("error", "warn", "unknown", "ok"), 0)})

        for c in classes:
            e = entry(model.provider_of(c.get("controller")))
            e["classes"] += 1
            e["controllers"].add(c.get("controller"))
            members[e["key"]].append(c["health"])
        for g in gws:
            p = class_provider.get(g.get("gatewayClassName"))
            if not p:
                continue
            e = entry(p)
            e["gateways"] += 1
            e["counts"][g["health"] if g["health"] in e["counts"] else "unknown"] += 1
            members[e["key"]].append(g["health"])

        out = []
        for key, e in agg.items():
            e["controllers"] = sorted(x for x in e["controllers"] if x)
            e["health"] = model.worst_health(members[key])
            out.append(e)
        out.sort(key=lambda x: (-x["gateways"], x["name"]))
        return {"items": out, "incomplete": k.incomplete([RID_CLASSES, RID_GATEWAYS])}


    @app.get("/api/index")
    def index_all(namespace: str | None = Depends(ns_param)):
        """Flat, lightweight index of every object — powers the ⌘K command palette."""
        k = kube()
        ns = _ns(namespace)
        out = []
        for o in k.list_gateway("gatewayclasses"):
            v = model.gatewayclass_view(o)
            out.append({"kind": "GatewayClass", "name": v["name"], "namespace": None, "health": v["health"]})
        for o in k.list_gateway("gateways", ns):
            v = model.gateway_view(o)
            out.append({"kind": "Gateway", "name": v["name"], "namespace": v["namespace"], "health": v["health"]})
        for t in ROUTE_KINDS:
            for o in k.list_gateway(ROUTE_KINDS[t], ns):
                v = model.route_summary(o, t)   # slim view: the index wants 4 fields per route
                out.append({"kind": v["kind"], "name": v["name"], "namespace": v["namespace"], "health": v["health"]})
        for pk in POLICY_KINDS:
            for o in k.list_kind(pk, ns):
                v = model.policy_view(o, pk)
                out.append({"kind": pk, "name": v["name"], "namespace": v["namespace"], "health": v["health"]})
        return {"items": out, "incomplete": k.incomplete(
            [RID_CLASSES, RID_GATEWAYS, *RID_ROUTES, *RID_POLICIES], ns)}


    # ---------------------------------------------------------------------
    # capabilities: which Gateway API kinds the cluster serves, and what each
    # GatewayClass supports
    # ---------------------------------------------------------------------

    @app.get("/api/capabilities")
    def capabilities():
        k = kube()
        classes = [{"name": o.get("metadata", {}).get("name"),
                    "controller": (o.get("spec") or {}).get("controllerName"),
                    "supportedFeatures": model.supported_features(o)}
                   for o in k.list_gateway("gatewayclasses")]
        return {**k.capabilities(), "classes": classes}

    # ---------------------------------------------------------------------
    # diagnostics: what each LIST the dashboard makes returned
    # ---------------------------------------------------------------------

    @app.get("/api/diagnostics")
    def diagnostics(request: Request,
                    namespace: str | None = Query(default=None),
                    gateway: str | None = Query(default=None),
                    redact: bool = Query(default=True)):
        """Per resource the dashboard reads: served version, whether LIST is allowed, the
        last success and the last error class, plus the ClusterRole rule that is missing for
        a forbidden one. No error bodies. Same access as every other read endpoint: anyone
        allowed to use the dashboard may see it (it names permissions, not cluster data).

        With exactly one of `namespace` or `gateway` the same path returns a diagnostics
        bundle instead: one ZIP with every object in scope (see bundle.py). It carries
        cluster data, so an export is audited like a write.
        """
        if bundle_data is not None and (namespace is not None or gateway is not None):
            raise ApiError(400, "This dashboard is showing a diagnostics bundle; "
                                "exporting needs a live cluster.", "bundle_read_only")
        if namespace is None and gateway is None:
            return kube().diagnostics()
        if namespace is not None and gateway is not None:
            raise ApiError(400, "pass namespace or gateway, not both", "ambiguous_scope")
        gw_name = None
        if gateway is not None:
            gw_ns, _, gw_name = gateway.partition("/")
            valid_name(gw_ns, "namespace", 63)
            valid_name(gw_name, "name")
        else:
            gw_ns = valid_name(namespace, "namespace", 63)
            if gw_ns == "all":  # what the console calls "every namespace"
                raise ApiError(400, "name one namespace or one gateway", "scope_required")
        switches = {"writeMode": settings.write_enabled,
                    "authentication": settings.auth.enabled,
                    "authMode": settings.auth.mode,
                    "prometheus": prom.enabled(),
                    "metricsEndpoint": settings.metrics_port != 0,
                    "apiDocs": settings.api_docs_enabled}
        try:
            data, count, stem = bundle.build(kube(), namespace=gw_ns, gateway=gw_name,
                                             redact=redact, switches=switches)
        except bundle.GatewayNotFound as exc:
            raise ApiError(404, str(exc), "not_found") from None
        except bundle.BundleTooLarge as exc:
            audit(request, "export", "diagnostics", gw_ns, gw_name, "denied:too_large")
            raise ApiError(413, str(exc), "bundle_too_large") from None
        audit(request, "export", "diagnostics", gw_ns, gw_name,
              f"ok objects={count} bytes={len(data)} redacted={'true' if redact else 'false'}")
        # the file name goes with the file: `stem` is redacted like the content
        return Response(content=data, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="gateway-diagnostics-{stem}.zip"',
            "Cache-Control": "no-store"})

    # ---------------------------------------------------------------------
    # cache refresh (rate limited: one effective invalidation per interval)
    # ---------------------------------------------------------------------

    refresh_state = {"last": float("-inf")}
    refresh_lock = threading.Lock()
    # How often ONE user may drop their own visibility decision (a fresh re-ask costs one
    # SubjectAccessReview per candidate namespace, so it must not be spammable).
    REFRESH_DECISION_INTERVAL = 5.0
    MAX_REFRESH_KEYS = 512
    refresh_seen: dict[str, float] = {}

    @app.post("/api/refresh")
    def refresh(request: Request):
        now = time.monotonic()
        with refresh_lock:
            due = now - refresh_state["last"] >= settings.refresh_min_interval
            if due:
                refresh_state["last"] = now
        if due:
            # raw_kube: the scoped client of a limited user does not offer the informers
            informers = getattr(raw_kube(), "informers", None)
            if informers is not None:
                # watch mode: nothing to invalidate — the watches already carry every
                # change. A refresh only ends an ongoing back-off early, so a resource
                # that failed (RBAC fixed, cluster back) recovers at once. Bounded by
                # the same rate limit as the invalidation.
                informers.wake_backoff()
            else:
                raw_kube().invalidate()
        p = principal_of(request)
        if resolver is not None and p.authenticated:
            with refresh_lock:
                last = refresh_seen.get(p.username or "", float("-inf"))
                decision_due = now - last >= REFRESH_DECISION_INTERVAL
                if decision_due:
                    if len(refresh_seen) >= MAX_REFRESH_KEYS:
                        refresh_seen.pop(next(iter(refresh_seen)))   # drop the oldest
                    refresh_seen[p.username or ""] = now
            if decision_due:
                resolver.refresh(p)
                scoped_decision.forget(p)      # the next ask in this request recomputes
        return {"status": "ok", "invalidated": due}


    # ---------------------------------------------------------------------
    # static SPA (mounted last so /api/* wins)
    # ---------------------------------------------------------------------

    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
    return app


class WarmingGate:
    """503 `warming_up` on the data routes until the informers know every required resource.

    Watch cache mode only: ttl mode has no warm-up and passes everything through. The gate
    sits INSIDE the guard (see the middleware order above), so an unauthorized caller gets
    the guard's answer, never the cache's state. It answers from the live informer state,
    with `Retry-After`, and does not create the kube client itself.
    """

    # The data routes that read the store (prefixes; /api/namespaces covers /all too).
    # Meta routes (/api/health, /api/me, /api/context, /api/diagnostics, /api/capabilities)
    # answer from other sources and stay up during warm-up. /api/diagnostics is one of
    # those meta routes, but its export form (?namespace=/?gateway=) builds a bundle
    # from the store, so it warms with the data routes (see EXPORT_PARAMS).
    PATHS = ("/api/namespaces", "/api/services", "/api/gatewayclasses", "/api/gateways",
             "/api/routes", "/api/overview", "/api/graph", "/api/trace", "/api/conflicts",
             "/api/object", "/api/metrics/", "/api/policies", "/api/related",
             "/api/ai/routes", "/api/providers", "/api/index")

    # The query parameters that turn GET /api/diagnostics into a store-reading export.
    EXPORT_PARAMS = ("namespace", "gateway")

    def _is_export(self, scope) -> bool:
        """True for GET /api/diagnostics with an export scope in the query string."""
        if scope.get("path") != "/api/diagnostics":
            return False
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        return any(p in query for p in self.EXPORT_PARAMS)

    def __init__(self, app, holder: dict, retry_after: int = 2) -> None:
        self.app = app
        self.holder = holder
        self.retry_after = retry_after

    async def __call__(self, scope, receive, send):
        if (scope["type"] == "http" and scope.get("method") == "GET"
                and (scope.get("path", "").startswith(self.PATHS)
                     or self._is_export(scope))):
            k = self.holder.get("kube")
            informers = getattr(k, "informers", None) if k is not None else None
            body = informers.warming() if informers is not None else None
            if body is not None:
                resp = JSONResponse(status_code=503, content=body,
                                    headers={"Retry-After": str(self.retry_after)})
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


class GuardMiddleware:
    """Cross-site check, authentication and group authorization for /api/*.

    Pure ASGI. Everything outside /api/ (probes, /metrics, the static SPA) stays
    open; /api/me always answers so the SPA can render its "access denied" screen.
    """

    def __init__(self, app, settings: Settings, authenticator) -> None:
        self.app = app
        self.settings = settings
        self.authn = authenticator

    async def _reject(self, scope, receive, send, status: int, detail: str, code: str,
                      headers: dict | None = None) -> None:
        resp = JSONResponse(status_code=status, content={"detail": detail, "code": code},
                            headers=headers)
        await resp(scope, receive, send)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        s = self.settings

        if scope["method"] not in security.SAFE_METHODS:
            reason = security.csrf_violation(headers, s.trusted_origins)
            if reason:
                # the path is caller-controlled and ASGI delivers it percent-decoded:
                # flatten it so a %0A cannot forge log lines that imitate audit entries
                log.warning("blocked %s %s: %s (request id %s)", scope["method"],
                            " ".join(str(path).split()), reason,
                            security.request_id_of(scope))
                await self._reject(scope, receive, send, 403, "cross-site request blocked",
                                   "csrf_blocked")
                return

        principal = await run_in_threadpool(self.authn.authenticate, headers)
        scope.setdefault("state", {})["principal"] = principal
        # ScopedKube resolves the per-user visibility decision from this principal; reset
        # in a finally so it cannot leak into the next request on the same worker thread.
        token = visibility.set_principal(principal)
        try:
            if s.auth.enabled and path != "/api/me":
                if not principal.authenticated:
                    err = principal.error or auth.AuthError(401, "not_authenticated", "not authenticated")
                    hdrs = {"WWW-Authenticate": "Bearer"} if s.auth.mode == auth.MODE_JWT else None
                    await self._reject(scope, receive, send, err.status, err.message, err.code, hdrs)
                    return
                if not auth.is_allowed(s.auth, principal):
                    # Deliberately no echo of the caller's groups.
                    await self._reject(scope, receive, send, 403, "not authorized", "forbidden")
                    return
            await self.app(scope, receive, send)
        finally:
            visibility.reset_principal(token)


def _app_or_exit():
    """Module entry: on a bad bundle or a bad setting print one sentence and exit 1,
    never a traceback."""
    try:
        return create_app()
    except (bundle_source.BundleError, auth.ConfigError) as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(1) from None


app = _app_or_exit()
