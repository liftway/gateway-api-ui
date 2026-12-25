"""Normalize raw Gateway API objects into compact view models + a topology graph.

The frontend stays dumb: it renders whatever shape we produce here. All the
Gateway API spec knowledge (parentRefs, listener attachment, backendRefs,
condition reasons) lives in this module.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

ROUTE_KINDS = {
    "http": "httproutes",
    "grpc": "grpcroutes",
    "tls": "tlsroutes",
    "tcp": "tcproutes",
}


def _meta(obj: dict) -> dict:
    # a malformed object may carry null where a dict belongs; treat it like "absent"
    m = obj.get("metadata") or {}
    return {
        "name": m.get("name"),
        "namespace": m.get("namespace"),
        "uid": m.get("uid"),
        "created": m.get("creationTimestamp"),
        "createdAt": m.get("creationTimestamp"),  # RFC 3339, same value as `created`
        "labels": m.get("labels", {}),
    }


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _conditions(obj: dict) -> list[dict]:
    conds = (obj.get("status") or {}).get("conditions") or []
    return [
        {
            "type": c.get("type"),
            "status": c.get("status"),
            "reason": c.get("reason"),
            "message": c.get("message"),
            "observedGeneration": _int(c.get("observedGeneration")),
        }
        for c in conds
    ]


_RELEVANT = ("Accepted", "Programmed", "ResolvedRefs")

# Negative-polarity condition types: `True` is the problem and `False` is healthy (they are normally
# only present when they are true). Taken from the Gateway API v1.7.0 `apis/v1` types and GEP-3567;
# every other type the specification defines for GatewayClass, Gateway, listeners and routes
# (Accepted, Programmed, Ready, ResolvedRefs, SupportedVersion, ...) is positive.
#   Conflicted           listener (ListenerConditionConflicted): the listener conflicts with another
#   Detached             listener (ListenerConditionDetached, deprecated): the listener is not attached
#   OverlappingTLSConfig Gateway/listener (GEP-3567): TLS configuration overlaps across listeners
#   PartiallyInvalid     route (RouteConditionPartiallyInvalid): parts of the route are invalid
NEGATIVE_CONDITIONS = frozenset({"Conflicted", "Detached", "OverlappingTLSConfig", "PartiallyInvalid"})


def condition_is_bad(c: dict) -> bool:
    """A condition that reports a problem: `False` for normal types, `True` for negative-polarity ones."""
    if c.get("type") in NEGATIVE_CONDITIONS:
        return c.get("status") == "True"
    return c.get("status") == "False"


def _health_from_conditions(conds: list[dict], required: tuple[str, ...] = ()) -> str:
    """Roll a set of conditions into ok | warn | error | unknown.

    `ok` needs positive evidence: at least one relevant condition (Accepted,
    Programmed, ResolvedRefs), every relevant condition explicitly `True`, and every
    type in `required` present. A relevant condition that is `Unknown` (e.g. "Waiting
    for controller"), or a missing required one, rolls up to `unknown`, never `ok`.
    Precedence: error (a relevant condition is False) > warn (another condition is
    False, e.g. BackendsAvailable) > unknown > ok.
    """
    if not conds:
        return "unknown"
    if any(c.get("status") == "False" and c.get("type") in _RELEVANT for c in conds):
        return "error"
    if any(condition_is_bad(c) for c in conds):
        return "warn"
    relevant = [c for c in conds if c.get("type") in _RELEVANT]
    present = {c.get("type") for c in conds}
    if not relevant or any(c.get("status") != "True" for c in relevant) \
            or any(t not in present for t in required):
        return "unknown"
    return "ok"


def _generation(obj: dict) -> int | None:
    """metadata.generation when it is an integer."""
    return _int((obj.get("metadata") or {}).get("generation"))


def _is_stale(conds: list[dict], generation: int | None) -> bool:
    """True when a relevant condition was written for an older generation than the spec.

    Conditions without an integer observedGeneration are not judged: older controllers
    do not set it.
    """
    if generation is None:
        return False
    return any(c.get("type") in _RELEVANT and _int(c.get("observedGeneration")) is not None
               and c["observedGeneration"] < generation for c in conds)


def _observed(conds: list[dict]) -> int | None:
    """Lowest observedGeneration among the relevant conditions, or None."""
    seen = [_int(c.get("observedGeneration")) for c in conds if c.get("type") in _RELEVANT]
    seen = [g for g in seen if g is not None]
    return min(seen) if seen else None


def _freshness(conds: list[dict], obj: dict) -> dict:
    gen = _generation(obj)
    return {"generation": gen, "observedGeneration": _observed(conds), "stale": _is_stale(conds, gen)}


def _view_health(conds: list[dict], required: tuple[str, ...], stale: bool, unreported: bool = False) -> str:
    """`_health_from_conditions`, but `ok` needs fresh status and every parent reporting.

    error and warn keep their level; a stale or incomplete `ok` has no positive
    evidence for the current spec, so it becomes `unknown`.
    """
    h = _health_from_conditions(conds, required)
    return "unknown" if h == "ok" and (stale or unreported) else h


def listener_conditions(listeners: list[dict]) -> list[dict]:
    """Flatten per-listener conditions, each tagged with its listener name."""
    return [{**c, "listener": ls.get("name")} for ls in listeners for c in ls["conditions"]]


def problem_details(item: dict) -> list[dict]:
    """Conditions explaining a warn/error/unknown item, listener-aware.

    Top-level conditions that are not `True` plus failing listener conditions
    (`listener` names the listener). Used for the overview's problem reasons.
    """
    out = []
    for c in list(item.get("conditions") or []) + list(item.get("listenerConditions") or []):
        ok_status = "False" if c.get("type") in NEGATIVE_CONDITIONS else "True"
        if c.get("status") != ok_status:
            out.append({"listener": c.get("listener"), "type": c.get("type"),
                        "status": c.get("status"), "reason": c.get("reason"),
                        "message": c.get("message")})
    return out


def problem_reason(d: dict) -> str:
    prefix = f"listener {d['listener']} \u00b7 " if d.get("listener") else ""
    if d.get("type") is None:  # synthetic entry (no status / missing condition)
        return d.get("reason") or ""
    text = f"{prefix}{d.get('type')}: {d.get('status') if d.get('status') == 'Unknown' else d.get('reason')}"
    if d.get("status") == "Unknown" and d.get("reason"):
        text += f" ({d['reason']})"
    return text


_REQUIRED = {"GatewayClass": ("Accepted",), "Gateway": ("Accepted", "Programmed")}


def _synthetic(reason: str, message: str | None = None) -> dict:
    return {"listener": None, "type": None, "status": "Unknown", "reason": reason, "message": message}


def problem_entry(item: dict) -> tuple[list[str], list[dict]]:
    """(reasons, details) explaining why an item is warn / error / unknown.

    Non-True conditions first. When an `unknown` item has none to show, say why:
    no status at all, a route parent that never reported, or a missing required
    condition. A stale status and unreported parents are appended after the conditions.
    """
    details = problem_details(item)
    extras = []
    if item.get("stale"):
        extras.append(_synthetic(
            f"Stale status: the controller has not processed generation {item.get('generation')} "
            f"(status is for generation {item.get('observedGeneration')})"))
    for p in item.get("unreportedParents") or []:
        kind = p.get("kind") or "Gateway"
        extras.append(_synthetic(f"No parent status: {kind.lower() if kind != 'Gateway' else 'gateway'} "
                                 f"{p['namespace']}/{p['name']} has not reported"))
    if not details and item.get("health") == "unknown":
        conds = list(item.get("conditions") or [])
        if not conds:
            details = [_synthetic(f"No parent status: gateway {p['namespace']}/{p['name']} has not reported")
                       for p in item.get("parentRefs") or []]
        else:
            have = {c.get("type") for c in conds}
            details = [_synthetic(f"Missing condition: {t}")
                       for t in _REQUIRED.get(item["kind"], ()) if t not in have]
        if not details and not extras:
            details = [_synthetic("No status reported by a controller")]
    details = details + extras
    return [problem_reason(d) for d in details], details


# ---------------------------------------------------------------------------
# GatewayClass
# ---------------------------------------------------------------------------

def supported_features(obj: dict) -> list[str]:
    """Names from GatewayClass.status.supportedFeatures, sorted.

    Recent Gateway API versions report a list of `{name: ...}` objects, older ones a
    list of plain strings.
    """
    out = set()
    for f in (obj.get("status") or {}).get("supportedFeatures") or []:
        name = f.get("name") if isinstance(f, dict) else f
        if isinstance(name, str) and name:
            out.add(name)
    return sorted(out)


def gatewayclass_view(obj: dict) -> dict:
    spec = obj.get("spec") or {}   # null spec (malformed object) behaves like an empty one
    conds = _conditions(obj)
    fresh = _freshness(conds, obj)
    return {
        "kind": "GatewayClass",
        **_meta(obj),
        "controller": spec.get("controllerName"),
        "description": spec.get("description"),
        "supportedFeatures": supported_features(obj),
        "conditions": conds,
        **fresh,
        "health": _view_health(conds, ("Accepted",), fresh["stale"]),
    }


# ---------------------------------------------------------------------------
# Gateway
# ---------------------------------------------------------------------------

def gateway_view(obj: dict) -> dict:
    spec = obj.get("spec") or {}   # null spec (malformed object) behaves like an empty one
    status = obj.get("status") or {}
    listeners = []
    # status.listeners carries attachedRoutes + per-listener conditions
    status_listeners = {ls.get("name"): ls for ls in (status.get("listeners") or [])}
    for ls in spec.get("listeners") or []:   # null behaves like "no listeners"
        sl = status_listeners.get(ls.get("name"), {})
        lconds = [
            {"type": c.get("type"), "status": c.get("status"),
             "reason": c.get("reason"), "message": c.get("message"),
             "observedGeneration": _int(c.get("observedGeneration"))}
            for c in (sl.get("conditions") or [])
        ]
        tls = ls.get("tls") or {}
        listeners.append({
            "name": ls.get("name"),
            "hostname": ls.get("hostname"),
            "port": ls.get("port"),
            "protocol": ls.get("protocol"),
            "tlsMode": tls.get("mode"),
            "tlsRefs": [r.get("name") for r in (tls.get("certificateRefs") or [])],
            # Secret references of a listener that terminates TLS (see certs.py)
            "certificateRefs": [{"group": r.get("group") or "", "kind": r.get("kind") or "Secret",
                                 "name": r.get("name"), "namespace": r.get("namespace")}
                                for r in (tls.get("certificateRefs") or []) if r.get("name")],
            "allowedRoutes": (ls.get("allowedRoutes") or {}).get("namespaces", {}),
            # additive: allowedRoutes.kinds as {group, kind} (empty = decided by the protocol)
            "allowedKinds": [{"group": k.get("group") or "gateway.networking.k8s.io", "kind": k.get("kind")}
                             for k in ((ls.get("allowedRoutes") or {}).get("kinds") or [])],
            "attachedRoutes": sl.get("attachedRoutes", 0),
            "conditions": lconds,
            "health": _health_from_conditions(lconds),
        })

    addresses = [a.get("value") for a in (status.get("addresses") or spec.get("addresses") or [])]
    conds = _conditions(obj)
    lconds = listener_conditions(listeners)
    fresh = _freshness(conds + lconds, obj)
    return {
        "kind": "Gateway",
        **_meta(obj),
        "gatewayClassName": spec.get("gatewayClassName"),
        "addresses": addresses,
        "listeners": listeners,
        "conditions": conds,
        # additive: listener conditions, each tagged with its listener name
        "listenerConditions": lconds,
        **fresh,
        "health": _view_health(conds + lconds, ("Accepted", "Programmed"), fresh["stale"]),
        "attachedRoutes": sum(ls["attachedRoutes"] for ls in listeners),
        # additive: the raw object was served by the visibility wrapper in reduced form
        # (a Gateway in a namespace the user cannot read, kept only so the topology
        # stays connected); absent for ordinary, fully visible Gateways
        **({"reduced": True} if obj.get("_reduced") else {}),
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def _backend_refs(rule: dict, route_ns: str) -> list[dict]:
    out = []
    for b in (rule.get("backendRefs") or []):
        out.append({
            "name": b.get("name"),
            "namespace": b.get("namespace") or route_ns,
            "port": b.get("port"),
            "weight": b.get("weight", 1),
            "kind": b.get("kind", "Service"),
            "group": b.get("group", ""),
        })
    return out


def _http_matches(rule: dict) -> list[dict]:
    out = []
    for m in (rule.get("matches") or []):
        path = m.get("path") or {}
        out.append({
            "path": f"{path.get('type', 'PathPrefix')}:{path.get('value', '/')}",
            "method": m.get("method"),
            "headers": [f"{h.get('name')}={h.get('value')}" for h in (m.get("headers") or [])],
            "queryParams": [f"{q.get('name')}={q.get('value')}" for q in (m.get("queryParams") or [])],
        })
    return out or [{"path": "PathPrefix:/", "method": None, "headers": [], "queryParams": []}]


def _match_specs(rule: dict, rtype: str) -> list[dict]:
    """Structured copy of `rule.matches` for the request tester (see trace.py).

    The display fields of `_http_matches` flatten types away; this keeps them, with the
    API defaults applied (PathPrefix "/", header and query type Exact). An empty list
    means the rule has no `matches` (it matches every request).
    """
    def _typed(items) -> list[dict]:
        return [{"type": i.get("type") or "Exact", "name": i.get("name"), "value": i.get("value")}
                for i in (items or [])]

    out = []
    for m in (rule.get("matches") or []):
        if rtype == "grpc":
            meth = m.get("method")
            out.append({
                "method": ({"type": meth.get("type") or "Exact", "service": meth.get("service"),
                            "method": meth.get("method")} if meth else None),
                "headers": _typed(m.get("headers")),
            })
        else:
            path = m.get("path")
            out.append({
                "path": {"type": path.get("type") or "PathPrefix", "value": path.get("value") or "/"}
                if path else None,
                "method": m.get("method"),
                "headers": _typed(m.get("headers")),
                "queryParams": _typed(m.get("queryParams")),
            })
    return out


def _http_filters(rule: dict) -> list[str]:
    out = []
    for f in (rule.get("filters") or []):
        out.append(f.get("type", "Filter"))
    return out


def gateway_parent_refs(refs: list[dict] | None) -> list[dict]:
    """The parentRefs that name a Gateway of this API group.

    ParentRef.group and ParentRef.kind default to gateway.networking.k8s.io and Gateway, so
    an explicit other group or kind names a "Gateway" of a different resource type, which is
    not this Gateway. Works on raw refs and on the stamped refs of `route_view`, where the
    defaults are already applied.
    """
    return [p for p in refs or []
            if (p.get("kind") or "Gateway") == "Gateway"
            and (p.get("group") or "gateway.networking.k8s.io") == "gateway.networking.k8s.io"]


def _parent_refs(spec: dict, route_ns: str) -> list[dict]:
    out = []
    for p in (spec.get("parentRefs") or []):
        out.append({
            "name": p.get("name"),
            "namespace": p.get("namespace") or route_ns,
            "sectionName": p.get("sectionName"),
            "port": p.get("port"),
            "kind": p.get("kind", "Gateway"),
            # the API default group; a parentRef of another group names a "Gateway"
            # of a different resource type, which is not this Gateway
            "group": p.get("group") or "gateway.networking.k8s.io",
        })
    return out


def _unreported_parents(spec: dict, status_parents: list[dict], route_ns: str) -> list[dict]:
    """Spec parentRefs that no entry of status.parents answers for.

    Only judged once the route has some parent status; with none, the existing
    "No parent status" path applies. Not judged either when a status entry has no
    parentRef.name (malformed, cannot be matched).
    """
    if not status_parents:
        return []
    if any(not (p.get("parentRef") or {}).get("name") for p in status_parents):
        return []  # an entry that names no parent cannot be attributed: do not judge

    def matches(s: dict, p: dict) -> bool:
        return (p.get("name") == s["name"]
                and (p.get("namespace") or route_ns) == s["namespace"]
                and (p.get("kind") or "Gateway") == s["kind"]
                and (s["sectionName"] is None or p.get("sectionName") is None
                     or p.get("sectionName") == s["sectionName"])
                and (s["port"] is None or p.get("port") is None or p.get("port") == s["port"]))

    reported = [p.get("parentRef") or {} for p in status_parents]
    return [s for s in _parent_refs(spec, route_ns) if not any(matches(s, p) for p in reported)]


def route_view(obj: dict, rtype: str) -> dict:
    spec = obj.get("spec") or {}   # null spec (malformed object) behaves like an empty one
    meta = _meta(obj)
    ns = meta["namespace"]
    rules = []
    for r in (spec.get("rules") or []):
        rule: dict[str, Any] = {"backendRefs": _backend_refs(r, ns)}
        if rtype in ("http", "grpc"):
            rule["matches"] = _http_matches(r)
            rule["filters"] = _http_filters(r)
            rule["name"] = r.get("name")
            rule["matchSpecs"] = _match_specs(r, rtype)
        rules.append(rule)

    # Route status conditions are nested per-parent under status.parents[].conditions
    status_parents = (obj.get("status") or {}).get("parents") or []
    parent_conditions = []
    for p in status_parents:
        for c in (p.get("conditions") or []):
            parent_conditions.append({
                "type": c.get("type"), "status": c.get("status"),
                "reason": c.get("reason"), "message": c.get("message"),
                "observedGeneration": _int(c.get("observedGeneration")),
                "controller": p.get("controllerName"),
            })
    fresh = _freshness(parent_conditions, obj)
    unreported = _unreported_parents(spec, status_parents, ns)

    return {
        "kind": {"http": "HTTPRoute", "grpc": "GRPCRoute",
                 "tls": "TLSRoute", "tcp": "TCPRoute"}[rtype],
        "routeType": rtype,
        **meta,
        "hostnames": spec.get("hostnames", []),
        "parentRefs": _parent_refs(spec, ns),
        "rules": rules,
        "conditions": parent_conditions,
        **fresh,
        "unreportedParents": unreported,
        "health": _view_health(parent_conditions, ("Accepted",), fresh["stale"], bool(unreported)),
        "backendCount": sum(len(r["backendRefs"]) for r in rules),
    }


_ROUTE_KIND = {"http": "HTTPRoute", "grpc": "GRPCRoute", "tls": "TLSRoute", "tcp": "TCPRoute"}


def route_summary(obj: dict, rtype: str) -> dict:
    """Slim route view for the (paginated) list.

    Carries a *compact* per-rule breakdown (path -> backends + filter types) so
    the card shows which URL routes to which service, but omits the heavy parts
    (header/query matches, backend weights, full filter configs). Full detail is
    loaded on demand via /api/object when a route is opened in the drawer.
    """
    spec = obj.get("spec") or {}   # null spec (malformed object) behaves like an empty one
    meta = _meta(obj)
    meta.pop("labels", None)
    ns = meta["namespace"]
    rules = []
    all_backends = []
    for r in (spec.get("rules") or []):
        matches = r.get("matches") or []
        m0 = matches[0] if matches else {}
        p = m0.get("path") or {}
        path = f"{p.get('type', 'PathPrefix')}:{p.get('value', '/')}" if p else None
        rbackends = [{"name": b.get("name"), "port": b.get("port")}
                     for b in (r.get("backendRefs") or [])]
        all_backends.extend(rbackends)
        rules.append({
            "path": path,
            "method": m0.get("method"),
            "backends": rbackends,
            "filters": [f.get("type") for f in (r.get("filters") or [])],
        })
    status_parents = (obj.get("status") or {}).get("parents") or []
    pconds = [{**c, "observedGeneration": _int(c.get("observedGeneration"))}
              for p in status_parents for c in (p.get("conditions") or [])]
    fresh = _freshness(pconds, obj)
    unreported = _unreported_parents(spec, status_parents, ns)
    return {
        "kind": _ROUTE_KIND[rtype],
        "routeType": rtype,
        **meta,
        "hostnames": spec.get("hostnames", []),
        "parentRefs": _parent_refs(spec, ns),
        "rules": rules,
        "ruleCount": len(rules),
        "backendCount": len(all_backends),
        "backends": all_backends[:6],
        **fresh,
        "unreportedParents": unreported,
        "health": _view_health(pconds, ("Accepted",), fresh["stale"], bool(unreported)),
    }


# ---------------------------------------------------------------------------
# Controller / provider identification (Cilium, Envoy, NGINX, …)
# ---------------------------------------------------------------------------

# substring(controllerName) -> (key, display name, brand colour). First match wins,
# so order matters where names overlap. `key` doubles as the logo filename:
# drop static/vendor/logos/<key>.svg to show a real logo instead of the monogram.
_PROVIDER_TABLE = [
    ("cilium", "Cilium", "#16a34a"),
    ("envoyproxy", "Envoy Gateway", "#ac6199"),
    ("envoy", "Envoy", "#ac6199"),
    ("nginx", "NGINX", "#009639"),
    ("istio", "Istio", "#466bb0"),
    ("traefik", "Traefik", "#24a1c1"),
    ("kong", "Kong", "#1b4d9b"),
    ("haproxy", "HAProxy", "#106da4"),
    ("contour", "Contour", "#6f42c1"),
    ("gke", "GKE Gateway", "#4285f4"),
    ("aws", "AWS Gateway", "#ff9900"),
]


def worst_health(healths) -> str:
    """Worst of several health values: error > warn > unknown > ok.

    `ok` needs at least one `ok` and nothing worse; no members at all is `unknown`.
    """
    seen = set(healths)
    for h in ("error", "warn", "unknown"):
        if h in seen:
            return h
    return "ok" if "ok" in seen else "unknown"


def provider_of(controller: str | None) -> dict:
    c = (controller or "").lower()
    for key, name, color in _PROVIDER_TABLE:
        if key in c:
            return {"key": key, "name": name, "color": color}
    short = controller.split("/")[-1] if controller else "unknown"
    return {"key": "generic", "name": short, "color": "#64748b"}


# ---------------------------------------------------------------------------
# Policies (Envoy Gateway: Security/ClientTraffic/BackendTraffic; AI: BackendSecurity)
# ---------------------------------------------------------------------------

def _target_refs(spec: dict, ns: str) -> list[dict]:
    raw = spec.get("targetRefs")
    if raw is None and spec.get("targetRef"):
        raw = [spec["targetRef"]]
    out = []
    for t in (raw or []):
        out.append({
            "group": t.get("group", ""),
            "kind": t.get("kind"),
            "name": t.get("name"),
            "namespace": t.get("namespace") or ns,
            "sectionName": t.get("sectionName"),
        })
    return out


def _policy_conditions(obj: dict) -> list[dict]:
    """Policies report status either flat (status.conditions) or per-ancestor."""
    status = obj.get("status") or {}
    out = []
    for c in (status.get("conditions") or []):
        out.append({"type": c.get("type"), "status": c.get("status"),
                    "reason": c.get("reason"), "message": c.get("message"),
                    "observedGeneration": _int(c.get("observedGeneration"))})
    for a in (status.get("ancestors") or []):
        for c in (a.get("conditions") or []):
            out.append({"type": c.get("type"), "status": c.get("status"),
                        "reason": c.get("reason"), "message": c.get("message"),
                        "observedGeneration": _int(c.get("observedGeneration"))})
    return out


def policy_view(obj: dict, kind: str) -> dict:
    spec = obj.get("spec") or {}   # null spec (malformed object) behaves like an empty one
    meta = _meta(obj)
    conds = _policy_conditions(obj)
    fresh = _freshness(conds, obj)
    return {
        "kind": kind,
        "isPolicy": True,
        **meta,
        "targetRefs": _target_refs(spec, meta["namespace"]),
        "conditions": conds,
        **fresh,
        "health": _view_health(conds, ("Accepted",), fresh["stale"]),
    }


# ---------------------------------------------------------------------------
# Topology graph
# ---------------------------------------------------------------------------

def build_graph(gatewayclasses: list[dict], gateways: list[dict],
                routes: list[dict], services: dict[str, dict],
                endpoints: dict[str, int], services_known: bool = True,
                endpoints_known: bool = True, scope_ns: str | None = None,
                can_see: Callable[[str | None], bool] = lambda ns: True) -> dict:
    """Produce {nodes, edges} for the topology view.

    Columns: gatewayclass -> gateway -> route -> backend.

    A backend whose Service is not in `services` is "not found" (an error) only when the
    Services were listed (`services_known`) and cover the backend's namespace (`scope_ns` is
    the namespace filter, if any). Otherwise its state is unknown. The same holds for
    `endpoints_known`. With per-user visibility a backend in a namespace the user cannot see
    (`can_see`) is "hidden", and a Gateway there arrives in reduced form.
    """
    nodes: list[dict] = []
    edges: list[dict] = []
    seen: set[str] = set()

    def add_node(node: dict) -> None:
        if node["id"] not in seen:
            seen.add(node["id"])
            nodes.append(node)


    for gc in gatewayclasses:
        add_node({"id": f"gatewayclass/{gc['name']}", "type": "gatewayclass",
                  "label": gc["name"], "sub": gc.get("controller", ""),
                  "health": gc["health"], "ref": {"kind": "GatewayClass", "name": gc["name"]}})

    for g in gateways:
        gid = f"gateway/{g['namespace']}/{g['name']}"
        listeners = ", ".join(
            f"{ls['protocol']}:{ls['port']}" for ls in g["listeners"]) or "—"
        add_node({"id": gid, "type": "gateway", "label": g["name"],
                  "sub": f"{g['namespace']} · {listeners}", "health": g["health"],
                  **({"reduced": True} if g.get("reduced") else {}),
                  "ref": {"kind": "Gateway", "name": g["name"], "namespace": g["namespace"]}})
        if g.get("gatewayClassName"):
            cid = f"gatewayclass/{g['gatewayClassName']}"
            if cid not in seen:
                add_node({"id": cid, "type": "gatewayclass", "label": g["gatewayClassName"],
                          "sub": "", "health": "unknown",
                          "ref": {"kind": "GatewayClass", "name": g["gatewayClassName"]}})
            edges.append({"source": cid, "target": gid})

    for rt in routes:
        rid = f"route/{rt['namespace']}/{rt['name']}"
        hosts = ", ".join(rt.get("hostnames") or []) or "*"
        add_node({"id": rid, "type": "route", "label": rt["name"],
                  "sub": f"{rt['kind']} · {hosts}", "health": rt["health"],
                  "ref": {"kind": rt["kind"], "name": rt["name"],
                          "namespace": rt["namespace"], "routeType": rt["routeType"]}})
        # attach to gateways via parentRefs
        for p in gateway_parent_refs(rt["parentRefs"]):
            target = f"gateway/{p['namespace']}/{p['name']}"
            if target in seen:
                edges.append({"source": target, "target": rid,
                              "label": p.get("sectionName") or ""})
        # backends
        for rule in rt["rules"]:
            for b in rule["backendRefs"]:
                key = f"{b['namespace']}/{b['name']}"
                bid = f"backend/{key}:{b.get('port')}"
                svc = services.get(key)
                ready = endpoints.get(key) if endpoints_known else None
                in_scope = scope_ns is None or b["namespace"] == scope_ns
                if not can_see(b["namespace"]):
                    state = "hidden"
                elif not services_known or not in_scope:
                    state = "unknown"      # could not be listed (or not covered by the filter)
                elif svc is None:
                    state = "missing"      # listed, and not there
                else:
                    state = "found"
                if state == "missing":
                    bhealth = "error"
                elif state in ("unknown", "hidden") or not endpoints_known:
                    bhealth = "unknown"
                elif ready is None:
                    bhealth = "warn"
                elif ready == 0:
                    bhealth = "error"
                else:
                    bhealth = "ok"
                add_node({"id": bid, "type": "backend", "label": b["name"],
                          "sub": f"{b['namespace']}:{b.get('port')} · "
                                 f"{'?' if ready is None else ready} eps",
                          "health": bhealth,
                          "missing": state == "missing",
                          "serviceState": state,
                          "ref": {"kind": b.get("kind", "Service"), "name": b["name"],
                                  "namespace": b["namespace"]}})
                edges.append({"source": rid, "target": bid,
                              "label": f"w{b.get('weight', 1)}"})

    return {"nodes": nodes, "edges": edges}


# ---------------------------------------------------------------------------
# AI Gateway (optional)
# ---------------------------------------------------------------------------

def ai_route_view(obj: dict) -> dict:
    spec = obj.get("spec") or {}   # null spec (malformed object) behaves like an empty one
    meta = _meta(obj)
    rules = []
    for r in (spec.get("rules") or []):
        matches = []
        for m in (r.get("matches") or []):
            matches.append([f"{h.get('name')}={h.get('value')}" for h in (m.get("headers") or [])])
        backends = [{"name": b.get("name"), "weight": b.get("weight", 1)}
                    for b in (r.get("backendRefs") or [])]
        rules.append({"matches": matches, "backendRefs": backends})
    costs = [{"key": c.get("metadataKey"), "type": c.get("type")}
             for c in (spec.get("llmRequestCosts") or [])]
    return {
        "kind": "AIGatewayRoute",
        **meta,
        "parentRefs": _parent_refs(spec, meta["namespace"]),
        "llmRequestCosts": costs,
        "rules": rules,
    }


_ROUTE_TYPE_OF_KIND = {v: k for k, v in _ROUTE_KIND.items()}


def object_health(kind: str, obj: dict) -> dict:
    """Rolled-up health of one raw object, computed like the list views do.

    Returns {"health": ...} plus `stale`, `generation` and `observedGeneration`
    (GatewayClass, Gateway, routes, policies), `listenerConditions` for Gateways and
    `unreportedParents` for routes.
    """
    def fresh(v: dict) -> dict:
        return {"health": v["health"], "stale": v["stale"], "generation": v["generation"],
                "observedGeneration": v["observedGeneration"]}

    if kind == "GatewayClass":
        return fresh(gatewayclass_view(obj))
    if kind == "Gateway":
        v = gateway_view(obj)
        return {**fresh(v), "listenerConditions": v["listenerConditions"]}
    if kind in _ROUTE_TYPE_OF_KIND:
        v = route_view(obj, _ROUTE_TYPE_OF_KIND[kind])
        return {**fresh(v), "unreportedParents": v["unreportedParents"]}
    if kind in POLICY_KIND_NAMES:
        return fresh(policy_view(obj, kind))
    # AIGatewayRoute and anything else: top-level plus per-parent conditions
    parents = [c for p in (obj.get("status") or {}).get("parents") or []
               for c in p.get("conditions") or []]
    return {"health": _health_from_conditions(_conditions(obj) + [
        {"type": c.get("type"), "status": c.get("status")} for c in parents])}


POLICY_KIND_NAMES = ("SecurityPolicy", "ClientTrafficPolicy", "BackendTrafficPolicy",
                     "BackendSecurityPolicy")
