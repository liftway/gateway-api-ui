"""Conflicting and shadowed routes (issue #18): findings across the routes of one listener.

A pure module over the view models of `model.py` (Gateways from `gateway_view`, routes from
`route_view`). It performs no I/O. It builds on the matcher of `request_tester.py`: hostname
intersection, request-independent attachment (`attach_static`) and match ranking
(`static_rank`), so the dashboard and the Request tester cannot disagree about what attaches
or what outranks what.

What is reported (every finding is `warn`, carries a stable `id` and links both objects):

* `identical_match`: two rules attached to the same listener, with the same route hostname
  and the same match (path type and value, method, headers, query params). The specification
  breaks the tie: oldest route (creationTimestamp), then `{namespace}/{name}`, and inside one
  route the first rule. The loser is never selected for those requests.
* `shadowed_rule`: a rule that is never selected because EVERY one of its matches is lost to
  a match of another rule. See "Why shadowing is narrow" below.
* `cross_namespace_hostname`: one route hostname claimed by routes of different namespaces on
  the same listener (the routes then compete for it; often intended, always worth knowing).
* `listener_overlap`: listeners of one Gateway on the same port that conflict by the
  specification (same protocol and hostname, or incompatible protocols) or merely overlap
  (same protocol, intersecting hostnames; the most specific listener wins). Cross-checked
  with the `Conflicted` condition the controller reports on each listener.
* `too_many_routes`: a listener with more than `MAX_ROUTES_PER_LISTENER` attached routes is
  not checked at the route level.

Grouping and cost. Routes are bucketed per listener, then per (route type, route hostname):
precedence between routes starts with hostname specificity, so rules under different hostnames
never compete and are never compared. Inside a group each match is reduced to a canonical key
and keys are looked up in a dictionary, so the work is linear in the number of matches plus a
sort of each colliding key (no pairwise scan).

Why shadowing is narrow (Gateway API v1.7.0, HTTPRouteRule precedence): the order is Exact
path, longest Prefix, method, most header matches, most query param matches, then oldest
route, then name, then first rule. A match A covers every request of a match B only when A's
path covers B's and A's method, header and query constraints are equal or WEAKER than B's; but
weaker constraints rank LOWER, so B outranks A. A covering match outranks the covered one only
when both are the same set of requests (equal rank, then age and name decide). So a rule can be
proven never selected only when each of its matches has an equivalent match in another rule that
wins. A broader rule (Prefix "/" next to Exact "/x", fewer headers, no method) never shadows a
narrower one, and the finder says nothing about it. `RegularExpression` matches are
implementation-specific: they are compared only by identical text and never reported as shadowed.

Choices (search for "Choice:"): routes that omit hostnames are grouped apart from routes that
name the listener's hostname; wildcard and exact hostnames are different groups (the specific
hostname wins before any match is looked at); the listener hostname is not used to group.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

import request_tester as rt
from model import gateway_parent_refs

# ---------------------------------------------------------------------------
# Limits (documented in the README)
# ---------------------------------------------------------------------------
MAX_ROUTES_PER_LISTENER = 2000   # more attached routes than this: one "too many routes" finding, no route checks
MAX_FINDINGS = 1000              # findings returned; the rest is only counted (`truncated`)
MAX_OBJECTS_SHOWN = 10           # routes named in a hostname-claim finding; the rest is only counted
MAX_SHADOWING_SHOWN = 5          # rules named as the cause of a shadowed rule

TYPES = ("listener_overlap", "identical_match", "shadowed_rule", "cross_namespace_hostname", "too_many_routes")
REASON_CODE = {  # the key of the explanation in static/reasons.js
    "identical_match": "IdenticalMatch", "shadowed_rule": "ShadowedRule",
    "cross_namespace_hostname": "SharedHostname", "too_many_routes": "TooManyRoutes",
}
_ANY = "*"  # display name of "no hostname"
_L4 = ("TCP", "UDP")
_COMPATIBLE = (frozenset({"HTTPS", "TLS"}),)


def _okey(o: dict) -> str:
    return f"{o.get('kind')}/{o.get('namespace')}/{o.get('name')}"


def _nsname(route: dict) -> str:
    return f"{route.get('namespace')}/{route.get('name')}"


def _gw_key(g: dict) -> str:
    return f"{g.get('namespace')}/{g.get('name')}"


def _rule_label(route: dict, ri: int) -> str:
    name = ((route.get("rules") or [])[ri] or {}).get("name") if ri < len(route.get("rules") or []) else None
    return f"rule {ri + 1}" + (f" ({name})" if name else "")


def _ref(route: dict, ri: int, mi: int | None, role: str) -> dict:
    rules = route.get("rules") or []
    return {"kind": route.get("kind"), "namespace": route.get("namespace"), "name": route.get("name"),
            "rule": ri, "ruleName": (rules[ri] or {}).get("name") if ri < len(rules) else None,
            "match": mi, "role": role}


def _fid(ftype: str, gateway: str, objects: list[dict], extra: str = "") -> str:
    parts = sorted(f"{o.get('kind')}/{o.get('namespace')}/{o.get('name')}#{o.get('listener') or ''}"
                   f"#{o.get('rule')}#{o.get('match')}#{o.get('role')}" for o in objects)
    digest = hashlib.sha256("|".join([ftype, gateway, extra, *parts]).encode()).hexdigest()[:10]
    return f"{ftype.replace('_', '-')}-{digest}"


# ---------------------------------------------------------------------------
# Canonical match keys
# ---------------------------------------------------------------------------

def _first_per_name(items: list[dict] | None, fold: bool) -> tuple:
    """Header / query constraints that count: the first entry per name (later ones are ignored)."""
    seen: dict[str, tuple] = {}
    for i in items or []:
        name = i.get("name") or ""
        key = name.lower() if fold else name
        seen.setdefault(key, (key, i.get("type") or "Exact", i.get("value") or ""))
    return tuple(sorted(seen.values()))


def _has_regex(spec: dict) -> bool:
    path = spec.get("path") or {}
    meth = spec.get("method")
    return (path.get("type") == "RegularExpression"
            or (isinstance(meth, dict) and meth.get("type") == "RegularExpression")
            or any(i.get("type") == "RegularExpression"
                   for i in (spec.get("headers") or []) + (spec.get("queryParams") or [])))


def match_key(spec: dict, grpc: bool) -> tuple:
    """Canonical form of a match: two matches with equal keys match exactly the same requests.

    A PathPrefix ignores a trailing "/" (the specification matches element by element), header
    names are case-insensitive, and only the first entry per name counts.
    """
    if grpc:
        m = spec.get("method")
        mk = (m.get("type") or "Exact", m.get("service") or "", m.get("method") or "") if m else None
        return ("grpc", mk, _first_per_name(spec.get("headers"), True))
    path = spec.get("path") or {"type": "PathPrefix", "value": "/"}
    ptype, pval = path.get("type") or "PathPrefix", path.get("value") or "/"
    if ptype == "PathPrefix":
        pval = pval.rstrip("/")
    method = (spec.get("method") or "").upper() or None
    return ("http", ptype, pval, method, _first_per_name(spec.get("headers"), True),
            _first_per_name(spec.get("queryParams"), False))


# ---------------------------------------------------------------------------
# Sample requests for the Request tester link
# ---------------------------------------------------------------------------

def _sample_host(hostkey: str, listener: dict) -> str:
    h = hostkey if hostkey and hostkey != _ANY else (listener.get("hostname") or "")
    if h.startswith("*."):
        return "test." + h[2:]
    return h or "example.test"


def sample_request(listener: dict, hostkey: str, spec: dict, grpc: bool) -> dict | None:
    """Query parameters of `/api/trace` for a request that matches `spec`, or None when none is easy
    to build (regular expressions, partial gRPC methods, values the tester refuses)."""
    host = _sample_host(hostkey, listener)
    scheme = "https" if (listener.get("protocol") or "").upper() == "HTTPS" else "http"
    headers: list[str] = []
    for h in spec.get("headers") or []:
        if (h.get("type") or "Exact") != "Exact":
            return None
        headers.append(f"{h.get('name')}:{h.get('value')}")
    if grpc:
        m = spec.get("method")
        if m is None or (m.get("type") or "Exact") != "Exact" or not (m.get("service") and m.get("method")):
            return None
        path, method = f"/{m['service']}/{m['method']}", "POST"
        headers.append("content-type:application/grpc")
    else:
        p = spec.get("path") or {"type": "PathPrefix", "value": "/"}
        if (p.get("type") or "PathPrefix") == "RegularExpression":
            return None
        path = p.get("value") or "/"
        query = []
        for q in spec.get("queryParams") or []:
            if (q.get("type") or "Exact") != "Exact":
                return None
            query.append(f"{q.get('name')}={q.get('value')}")
        if query:
            path += "?" + "&".join(query)
        method = (spec.get("method") or "GET").upper()
    out = {"host": host, "path": path, "method": method, "scheme": scheme,
           "port": listener.get("port"), "headers": headers}
    try:  # the tester must accept it, or the link would open on an error
        rt.parse_request(host, path, method, scheme, out["port"], headers)
    except rt.RequestError:
        return None
    return out


# ---------------------------------------------------------------------------
# Per-listener route buckets
# ---------------------------------------------------------------------------

@dataclass
class _Entry:
    route: dict
    hostnames: list[str]   # route hostnames that intersect the listener; [""] when the route has none
    approximate: bool


def _buckets(gateways: list[dict], routes: list[dict],
             ns_labels: dict[str, dict[str, str]] | None) -> dict[tuple[str, str], list[_Entry]]:
    """(gateway key, listener name) -> attached HTTP/GRPC routes (each route once per listener)."""
    gw_by = {_gw_key(g): g for g in gateways}
    out: dict[tuple[str, str], dict[str, _Entry]] = {}
    for route in routes:
        if route.get("routeType") not in ("http", "grpc"):
            continue
        for pref in gateway_parent_refs(route.get("parentRefs")):
            g = gw_by.get(f"{pref.get('namespace')}/{pref.get('name')}")
            if g is None:
                continue
            for lst in g.get("listeners") or []:
                a = rt.attach_static(g, lst, route, pref, ns_labels)
                if a.rank != 7:
                    continue
                slot = out.setdefault((_gw_key(g), lst.get("name")), {})
                slot.setdefault(_nsname(route) + "/" + (route.get("kind") or ""),
                                _Entry(route, [rt.norm_host(h) or "" for h in a.hostnames] or [""], a.approximate))
    return {k: list(v.values()) for k, v in out.items()}


def _created(route: dict) -> str:
    return route.get("createdAt") or "unknown time"


def _why_wins(win: tuple, lose: tuple) -> str:
    """Sentence naming the step of the tie-break that decided. Tuples are (route, rule, match)."""
    wr, lr = win[0], lose[0]
    if wr is lr or (_nsname(wr) == _nsname(lr) and wr.get("kind") == lr.get("kind")):
        return (f"both rules are in the same route; inside one route the first matching rule wins, "
                f"and {_rule_label(wr, win[1])} comes before {_rule_label(lr, lose[1])}")
    ew, el = rt._epoch(wr.get("createdAt")), rt._epoch(lr.get("createdAt"))
    if ew != el:
        return (f"{_nsname(wr)} is older ({_created(wr)}) than {_nsname(lr)} ({_created(lr)}); "
                "the specification gives the match to the oldest route")
    return (f"both routes were created at the same time ({_created(wr)}); {_nsname(wr)} sorts before "
            f"{_nsname(lr)} alphabetically by namespace/name, which the specification uses next")


def _sort_key(item: tuple, rank: tuple) -> tuple:
    route, ri, mi = item
    return (tuple(-x for x in rank), rt._epoch(route.get("createdAt")), _nsname(route), ri, mi)


def _scan_listener(g: dict, lst: dict, entries: list[_Entry]) -> list[dict]:
    gk, ln = _gw_key(g), lst.get("name")
    findings: list[dict] = []
    # ---- hostname claims across namespaces (one finding per hostname) ----
    claims: dict[str, dict[str, dict]] = defaultdict(dict)
    for e in entries:
        for h in e.hostnames:
            claims[h][f"{e.route.get('kind')}/{_nsname(e.route)}"] = e.route
    for h, rs in claims.items():
        spaces = sorted({r.get("namespace") for r in rs.values()})
        if len(spaces) < 2:
            continue
        ordered = sorted(rs.values(), key=lambda r: (r.get("namespace") or "", r.get("name") or ""))
        shown = [_ref(r, 0, None, "claims") for r in ordered[:MAX_OBJECTS_SHOWN]]
        for o in shown:
            o["rule"] = None
            o["ruleName"] = None
        more = len(ordered) - len(shown)
        what = f"hostname {h}" if h else "no hostname (they take every host the listener accepts)"
        msg = (f"Routes in {len(spaces)} namespaces ({', '.join(spaces[:6])}{', ...' if len(spaces) > 6 else ''}) claim {what} "
               "on the same listener. Requests for it are split between them by path, method, header and query "
               "matches, then by route age; a rule in one team's namespace can take over or hide another team's traffic.")
        findings.append({
            "type": "cross_namespace_hostname", "gateway": gk, "listeners": [ln], "hostnames": [h or _ANY],
            "objects": shown, "moreObjects": more, "namespaces": spaces, "message": msg,
            "title": f"{h or 'catch-all'} is claimed by {len(spaces)} namespaces", "approximate": False,
            "tester": {"host": _sample_host(h, lst), "path": "/", "method": "GET",
                       "scheme": "https" if (lst.get("protocol") or "").upper() == "HTTPS" else "http",
                       "port": lst.get("port"), "headers": []},
            "_idextra": h, "_claims": [dict(shown[0], kind=r.get("kind"), namespace=r.get("namespace"), name=r.get("name"))
                                       for r in ordered],
        })

    # ---- identical and dominated matches inside (route type, hostname) groups ----
    groups: dict[tuple[str, str], list[_Entry]] = defaultdict(list)
    for e in entries:
        for h in e.hostnames:
            groups[(e.route.get("routeType"), h)].append(e)
    lost: dict[tuple[str, int, str], dict[int, tuple]] = defaultdict(dict)   # (route id, rule, hostname) -> match -> (winner, ...)
    route_by_id: dict[str, dict] = {}
    route_hosts: dict[str, set[str]] = defaultdict(set)
    for (rtype, h), group in groups.items():
        grpc = rtype == "grpc"
        by_key: dict[tuple, list[tuple]] = defaultdict(list)
        for e in group:
            route = e.route
            rid = f"{route.get('kind')}/{_nsname(route)}"
            route_by_id[rid] = route
            route_hosts[rid].add(h)
            for ri, rule in enumerate(route.get("rules") or []):
                for mi, spec in enumerate(rt._rule_matches(rule)):
                    by_key[match_key(spec, grpc)].append((route, ri, mi, spec))
        for items in by_key.values():
            if len({(id(i[0]), i[1]) for i in items}) < 2:
                continue
            ranked = sorted(((i, rt.static_rank(i[3], grpc)) for i in items), key=lambda x: _sort_key(x[0][:3], x[1]))
            (win, wrank) = ranked[0]
            for item, rank in ranked[1:]:
                if item[0] is win[0] and item[1] == win[1]:
                    continue  # another match of the winning rule
                rid = f"{item[0].get('kind')}/{_nsname(item[0])}"
                tied = rank == wrank
                lost[(rid, item[1], h)].setdefault(item[2], (win, "identical" if tied else "rank", rank, wrank))
                if not tied:
                    continue
                spec, regex = item[3], _has_regex(item[3])
                why = _why_wins(win[:3], item[:3])
                objs = [_ref(win[0], win[1], win[2], "winner"), _ref(item[0], item[1], item[2], "loser")]
                msg = (f"{_nsname(item[0])} {_rule_label(item[0], item[1])} has the same match as "
                       f"{_nsname(win[0])} {_rule_label(win[0], win[1])} for hostname {h or 'any (the routes have no hostnames)'} "
                       f"on the same listener. {_nsname(win[0])} wins: {why}. The other rule is never selected for "
                       "these requests, although its route may still report Accepted.")
                findings.append({
                    "type": "identical_match", "gateway": gk, "listeners": [ln], "hostnames": [h or _ANY],
                    "objects": objs, "message": msg, "tieBreak": why, "approximate": regex,
                    "title": f"{_nsname(item[0])} {_rule_label(item[0], item[1])} is ignored in favour of {_nsname(win[0])}",
                    "tester": sample_request(lst, h, spec, grpc),
                })

    # ---- rules that lost every match to other rules, under every hostname they sit in ----
    by_rule: dict[tuple[str, int], dict[str, dict[int, tuple]]] = defaultdict(dict)
    for (rid, ri, h), losses in lost.items():
        by_rule[(rid, ri)][h] = losses
    for (rid, ri), per_host in by_rule.items():
        route = route_by_id[rid]
        specs = rt._rule_matches((route.get("rules") or [])[ri])
        hosts = route_hosts[rid]
        if set(per_host) != hosts or any(len(ls) != len(specs) for ls in per_host.values()) \
                or any(_has_regex(s) for s in specs):
            continue
        first = next(iter(per_host.values()))
        if len(specs) == 1 and len(hosts) == 1 and next(iter(first.values()))[1] == "identical":
            continue  # the identical_match finding already says it
        doms: list[tuple] = []
        for losses in per_host.values():
            for win, _via, _r, _w in losses.values():
                if not any(d[0] is win[0] and d[1] == win[1] for d in doms):
                    doms.append(win)
        objs = [_ref(route, ri, None, "shadowed")] + [_ref(d[0], d[1], d[2], "shadowing") for d in doms[:MAX_SHADOWING_SHOWN]]
        names = ", ".join(f"{_nsname(d[0])} {_rule_label(d[0], d[1])}" for d in doms[:MAX_SHADOWING_SHOWN])
        msg = (f"{_nsname(route)} {_rule_label(route, ri)} is never selected: each of its "
               f"{len(specs)} match{'es is' if len(specs) != 1 else ' is'} also matched, with the same or higher precedence, by {names}. "
               "Its backends receive no traffic.")
        findings.append({
            "type": "shadowed_rule", "gateway": gk, "listeners": [ln], "hostnames": sorted(h or _ANY for h in hosts),
            "objects": objs, "moreObjects": max(len(doms) - MAX_SHADOWING_SHOWN, 0), "message": msg,
            "title": f"{_nsname(route)} {_rule_label(route, ri)} is never selected", "approximate": False,
            "tester": sample_request(lst, sorted(hosts)[0], specs[0], route.get("routeType") == "grpc"),
        })
    return findings


# ---------------------------------------------------------------------------
# Listener overlap and the controller's Conflicted condition
# ---------------------------------------------------------------------------

def _conflicted(lst: dict) -> dict | None:
    for c in lst.get("conditions") or []:
        if c.get("type") == "Conflicted":
            return c
    return None


def _controller_view(lst: dict) -> str:
    c = _conflicted(lst)
    if not c or c.get("status") not in ("True", "False"):
        return "not reported"
    return f"Conflicted={c['status']}" + (f" ({c['reason']})" if c.get("reason") and c["status"] == "True" else "")


def _controller_says_conflict(lst: dict) -> bool:
    c = _conflicted(lst)
    return bool(c and c.get("status") == "True")


def _pair_verdict(a: dict, b: dict) -> tuple[bool, str] | None:
    """(spec conflict?, reason) for two listeners on the same port, or None when they coexist cleanly."""
    pa, pb = (a.get("protocol") or "").upper(), (b.get("protocol") or "").upper()
    if pa != pb and frozenset({pa, pb}) not in _COMPATIBLE:
        return True, "ProtocolConflict"
    if pa in _L4 or pb in _L4:
        return True, "HostnameConflict"   # TCP and UDP listeners have no hostname: the port alone must be unique
    ha, hb = rt.norm_host(a.get("hostname")), rt.norm_host(b.get("hostname"))
    if ha == hb:
        return True, "HostnameConflict"
    if rt.hostname_intersection(ha, hb):
        return False, "Overlap"
    return None


def listener_findings(g: dict) -> list[dict]:
    gk = _gw_key(g)
    listeners = g.get("listeners") or []
    by_port: dict[int, list[dict]] = defaultdict(list)
    for lst in listeners:
        by_port[lst.get("port")].append(lst)
    findings, paired = [], set()
    for port, group in by_port.items():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                verdict = _pair_verdict(a, b)
                if verdict is None:
                    continue
                conflict, reason = verdict
                paired.update((a.get("name"), b.get("name")))
                ca, cb = _controller_says_conflict(a), _controller_says_conflict(b)
                if conflict:
                    agree = "agree" if ca and cb else "dashboard_only"
                else:
                    agree = "controller_only" if (ca or cb) else "agree"
                view = f"{a.get('name')}: {_controller_view(a)}; {b.get('name')}: {_controller_view(b)}"
                if conflict:
                    what = ("The specification forbids two listeners with the same port, protocol and hostname"
                            if reason == "HostnameConflict" and a.get("protocol") == b.get("protocol")
                            else "The specification does not allow these protocols on one port")
                    note = {"agree": "The controller agrees.",
                            "dashboard_only": "The controller does not report Conflicted=True for both listeners, "
                                              "so it may be serving one of them silently or applying its own rule."}[agree]
                else:
                    what = ("The listeners overlap (same port and protocol, intersecting hostnames). This is allowed: "
                            "the listener with the most specific hostname takes a request, so the broader one only "
                            "receives what the narrower does not")
                    note = ("The controller agrees." if agree == "agree" else
                            "The controller reports Conflicted=True although the specification allows this overlap.")
                msg = (f"Listeners {a.get('name')} ({a.get('hostname') or _ANY}) and {b.get('name')} "
                       f"({b.get('hostname') or _ANY}) of Gateway {gk} share port {port}. {what}. "
                       f"Controller: {view}. {note}")
                objs = [{"kind": "Gateway", "namespace": g.get("namespace"), "name": g.get("name"), "listener": x.get("name"),
                         "rule": None, "ruleName": None, "match": None, "role": "listener"} for x in (a, b)]
                findings.append({
                    "type": "listener_overlap", "gateway": gk, "listeners": [a.get("name"), b.get("name")],
                    "hostnames": [a.get("hostname") or _ANY, b.get("hostname") or _ANY], "objects": objs,
                    "message": msg, "approximate": False, "tester": None,
                    "title": f"Listeners {a.get('name')} and {b.get('name')} " + ("conflict" if conflict else "overlap"),
                    "conflict": conflict, "reason": reason, "controller": {"agreement": agree, "listeners": {
                        x.get("name"): _controller_view(x) for x in (a, b)}},
                })
    for lst in listeners:   # the controller reports a conflict the dashboard cannot explain
        if lst.get("name") in paired or not _controller_says_conflict(lst):
            continue
        c = _conflicted(lst)
        msg = (f"The controller reports Conflicted=True ({c.get('reason') or 'no reason'}) for listener {lst.get('name')} "
               f"of Gateway {gk}, but no other listener of the Gateway shares port {lst.get('port')} in a way the "
               "dashboard considers a conflict. Read the condition message; the cause may be outside this Gateway.")
        findings.append({
            "type": "listener_overlap", "gateway": gk, "listeners": [lst.get("name")], "hostnames": [lst.get("hostname") or _ANY],
            "objects": [{"kind": "Gateway", "namespace": g.get("namespace"), "name": g.get("name"), "listener": lst.get("name"),
                         "rule": None, "ruleName": None, "match": None, "role": "listener"}],
            "message": msg, "approximate": False, "tester": None, "conflict": False, "reason": "ControllerOnly",
            "title": f"Controller reports a conflict on listener {lst.get('name')}",
            "controller": {"agreement": "controller_only", "listeners": {lst.get("name"): _controller_view(lst)}},
        })
    return findings


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def analyze(gateways: list[dict], routes: list[dict], namespace_labels: dict[str, dict[str, str]] | None = None) -> dict:
    """Find conflicting and shadowed routes in the whole cluster. Never touches the network."""
    raw: list[dict] = []
    skipped: list[dict] = []
    gw_by = {_gw_key(g): g for g in gateways}
    for g in gateways:
        raw.extend(listener_findings(g))
    buckets = _buckets(gateways, routes, namespace_labels)
    for (gk, ln), entries in sorted(buckets.items()):
        g = gw_by[gk]
        lst = next(x for x in g.get("listeners") or [] if x.get("name") == ln)
        if len(entries) > MAX_ROUTES_PER_LISTENER:
            skipped.append({"gateway": gk, "listener": ln, "routes": len(entries)})
            raw.append({
                "type": "too_many_routes", "gateway": gk, "listeners": [ln], "hostnames": [lst.get("hostname") or _ANY],
                "objects": [{"kind": "Gateway", "namespace": g.get("namespace"), "name": g.get("name"), "listener": ln,
                             "rule": None, "ruleName": None, "match": None, "role": "listener"}],
                "message": (f"Listener {ln} of Gateway {gk} has {len(entries)} attached routes, more than the {MAX_ROUTES_PER_LISTENER} "
                            "the dashboard checks for conflicts. Its routes were not checked; split the listener's hostnames "
                            "across listeners or Gateways, or check them with the Request tester."),
                "title": f"Listener {ln} has too many routes to check fully", "approximate": False, "tester": None,
                "routes": len(entries),
            })
            continue
        raw.extend(_scan_listener(g, lst, entries))

    merged: dict[str, dict] = {}
    claims: dict[str, list[dict]] = {}   # finding id -> every claiming route; the finding itself shows the first few
    for f in raw:
        every = f.pop("_claims", None)
        f["id"] = _fid(f["type"], f["gateway"], f["objects"], f.pop("_idextra", "") if f["type"] == "cross_namespace_hostname" else
                       ("|".join(f["listeners"]) if f["type"] in ("listener_overlap", "too_many_routes") else ""))
        # An overlap the specification allows (and the controller does not call a conflict) is only
        # information: it is not a problem, so Problems and the badges leave it out.
        allowed_overlap = (f["type"] == "listener_overlap" and f.get("conflict") is False
                           and (f.get("controller") or {}).get("agreement") == "agree")
        f["severity"] = "info" if allowed_overlap else "warn"
        if every:
            known = claims.setdefault(f["id"], [])
            known += [o for o in every if o not in known]
        have = merged.get(f["id"])
        if have is None:
            merged[f["id"]] = f
        else:  # the same pair of rules seen on several listeners or hostnames
            for key in ("listeners", "hostnames"):
                have[key] = sorted(set(have[key]) | set(f[key]))
    order = {t: i for i, t in enumerate(TYPES)}
    out = sorted(merged.values(), key=lambda f: (order[f["type"]], f["gateway"], _okey(f["objects"][0]), f["id"]))
    # The cap cuts across the whole cluster. The per-gateway counts let a limited
    # user's view report only the cuts on Gateways they may see: the cluster-wide
    # number would count conflict activity in namespaces they cannot see.
    cut_by_gw: dict[str, int] = {}
    for f in out[MAX_FINDINGS:]:
        cut_by_gw[f["gateway"]] = cut_by_gw.get(f["gateway"], 0) + 1
    truncated = max(len(out) - MAX_FINDINGS, 0)
    out = out[:MAX_FINDINGS]
    return {"findings": out, "counts": summarize(out), "truncated": truncated,
            "cutByGateway": cut_by_gw, "skippedListeners": skipped, "claims": claims,
            "limits": {"maxRoutesPerListener": MAX_ROUTES_PER_LISTENER, "maxFindings": MAX_FINDINGS}}


# ---------------------------------------------------------------------------
# Views of the result
# ---------------------------------------------------------------------------

def summarize(findings: list[dict]) -> dict:
    by_type: dict[str, int] = {}
    by_sev = {"warn": 0, "info": 0}
    for f in findings:
        by_type[f["type"]] = by_type.get(f["type"], 0) + 1
        by_sev[f["severity"]] += 1
    return {"total": len(findings), "byType": by_type, "bySeverity": by_sev}


def problems_only(findings: list[dict]) -> list[dict]:
    """The findings that count as problems (severity warn); `info` ones are shown only in /api/conflicts."""
    return [f for f in findings if f["severity"] == "warn"]


def involved(finding: dict) -> list[str]:
    """`Kind/namespace/name` of every object a finding names."""
    return sorted({_okey(o) for o in finding["objects"]})


def by_object(findings: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for f in findings:
        for k in involved(f):
            out[k].append(f)
    return out


def slim(finding: dict, key: str) -> dict:
    """The finding as seen from the object `key` (Kind/namespace/name): the same record plus `others`,
    the objects that are not `key`, and `self`, the roles `key` plays. Used by the detail panel."""
    me = [o for o in finding["objects"] if _okey(o) == key]
    others = [o for o in finding["objects"] if _okey(o) != key]
    return {**finding, "self": me, "others": others}


def problem_details(findings: list[dict], key: str) -> list[dict]:
    """Rows for the Problems list of the object `key`, shaped like `model.problem_details`."""
    out = []
    for f in findings:
        listener = f["listeners"][0] if f["type"] in ("listener_overlap", "too_many_routes") and len(f["listeners"]) == 1 else None
        code = REASON_CODE.get(f["type"]) or ("ListenerConflict" if f.get("conflict") else "ListenerOverlap")
        if f["type"] == "listener_overlap" and f.get("reason") == "ControllerOnly":
            code = "ListenerConflict"
        out.append({"listener": listener, "type": "Conflict", "status": "True", "reason": code,
                    "message": f["message"], "findingId": f["id"]})
    return out


# ---------------------------------------------------------------------------
# The result as a user sees it who may see only some namespaces
# ---------------------------------------------------------------------------

HIDDEN_ROUTE = "a route in a namespace you cannot see"


def for_viewer(value: dict, can_see: Callable[[str | None], bool]) -> dict:
    """The analysis cut down to what a user with limited visibility may know.

    A finding that names no visible object is dropped. One with a hidden side keeps its
    visible objects, and its texts are written again from those: the original sentences
    carry names, rule names and ages of the hidden routes, and searching a sentence for
    what to blank out is a promise that breaks with the next sentence. `value` is shared
    between users and stays as it is. `truncated` is reduced the same way as
    `skippedListeners`: the raw number counts cuts in the whole cluster, which would
    tell a limited user how many findings hide outside their namespaces.
    """
    found = []
    for f in value["findings"]:
        seen = [o for o in value["claims"].get(f["id"], f["objects"]) if can_see(o.get("namespace"))][:MAX_OBJECTS_SHOWN]
        if not seen:
            continue
        spaces = f.get("namespaces") or []
        if any(not can_see(ns) for ns in (*spaces, *(o.get("namespace") for o in f["objects"]))):
            f = _partly_hidden(f, seen, [ns for ns in spaces if can_see(ns)])
        if not can_see(f["gateway"].split("/", 1)[0]):
            f = {**f, "tester": None}   # it names a port of a Gateway the tester would not find
        found.append(f)
    cut = {gk: n for gk, n in value.get("cutByGateway", {}).items() if can_see(gk.split("/", 1)[0])}
    out = {**value, "findings": found, "counts": summarize(found),
           "truncated": sum(cut.values()),
           "skippedListeners": [s for s in value["skippedListeners"] if can_see(s["gateway"].split("/", 1)[0])]}
    out.pop("cutByGateway", None)   # internal accounting; responses carry only `truncated`
    return out


def _ref_text(o: dict) -> str:
    rule = "" if o.get("rule") is None else f" rule {o['rule'] + 1}" + (f" ({o['ruleName']})" if o.get("ruleName") else "")
    return f"{_nsname(o)}{rule}"


def _partly_hidden(f: dict, seen: list[dict], spaces: list[str]) -> dict:
    host = f["hostnames"][0]
    host = "any (the routes have no hostnames)" if host == _ANY else host
    by_role: dict[str, list[str]] = defaultdict(list)
    for o in seen:
        by_role[o["role"]].append(_ref_text(o))
    out = {**f, "objects": seen, "partlyHidden": True}
    out.pop("moreObjects", None)
    if f["type"] == "cross_namespace_hostname":
        out["namespaces"] = spaces
        out["title"] = f"{'catch-all' if f['hostnames'][0] == _ANY else host} is also claimed in namespaces you cannot see"
        out["message"] = (f"{', '.join(by_role['claims'])} and routes in namespaces you cannot see claim the hostname {host} on "
                          "the same listener. Requests for it are split between them by path, method, header and query "
                          "matches, then by route age; a rule in one team's namespace can take over or hide another team's traffic.")
    elif f["type"] == "identical_match":
        win, lose = (by_role["winner"] or [HIDDEN_ROUTE])[0], (by_role["loser"] or [HIDDEN_ROUTE])[0]
        why = "the specification gives the match to the oldest route, then to the first by namespace/name"
        out["title"] = f"{lose[0].upper() + lose[1:] if lose == HIDDEN_ROUTE else lose} is ignored in favour of {win}"
        out["tieBreak"] = why
        out["message"] = (f"{lose[0].upper() + lose[1:] if lose == HIDDEN_ROUTE else lose} has the same match as {win} for hostname "
                          f"{host} on the same listener, and the second one wins: {why}. The other rule is never selected for "
                          "these requests, although its route may still report Accepted.")
    else:   # shadowed_rule; findings about listeners name one Gateway and are never partly hidden
        lost = (by_role["shadowed"] or ["A rule of " + HIDDEN_ROUTE])[0]
        others = [*by_role["shadowing"], "routes in namespaces you cannot see"]
        out["title"] = f"{lost} is never selected"
        out["message"] = (f"{lost} is never selected: each of its matches is also matched, with the same or higher precedence, "
                          f"by {' and '.join([', '.join(others[:-1]), others[-1]]) if len(others) > 1 else others[0]}. "
                          "Its backends receive no traffic.")
    return out
