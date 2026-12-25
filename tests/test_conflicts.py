"""Conflicting and shadowed routes (code/conflicts.py): a pure finder over the view models."""

from __future__ import annotations

import time

import conflicts as cf
import model
import pytest
import request_tester as rt
from test_request_tester import NO_REGEX, gateway, http_route, listener, rule

OLD, NEW = "2026-01-01T00:00:00Z", "2026-03-01T00:00:00Z"


def gw_raw(listeners, statuses=None, name="gw", ns="infra"):
    """A Gateway view whose listeners carry controller-reported conditions."""
    return model.gateway_view({
        "metadata": {"name": name, "namespace": ns},
        "spec": {"gatewayClassName": "eg", "listeners": listeners},
        "status": {"listeners": [{"name": n, "attachedRoutes": 0, "conditions": c} for n, c in (statuses or {}).items()]},
    })


def route_multi(name, matches_list, ns="infra", hostnames=None, created=OLD, parent="gw", backend="svc"):
    """A route with one rule per entry; each entry is the list of `matches` of that rule."""
    rules = [{"matches": ms, "backendRefs": [{"name": backend, "port": 80}]} for ms in matches_list]
    return model.route_view({
        "metadata": {"name": name, "namespace": ns, "creationTimestamp": created},
        "spec": {"parentRefs": [{"name": parent, "namespace": "infra"}], "hostnames": hostnames or [], "rules": rules},
    }, "http")


def types(out, t=None):
    return [f["type"] for f in out["findings"] if t is None or f["type"] == t]


def find(out, t):
    return [f for f in out["findings"] if f["type"] == t]


def analyze(routes, gws=None, **kw):
    return cf.analyze(gws if gws is not None else [gateway()], list(routes), **kw)


HOST = ["app.example.com"]


# ---------------------------------------------------------------------------
# identical matches
# ---------------------------------------------------------------------------

def test_identical_match_names_both_rules_and_the_older_route_wins():
    old = http_route("old", [rule("/api")], hostnames=HOST, created=OLD)
    new = http_route("new", [rule("/api")], hostnames=HOST, created=NEW)
    out = analyze([new, old])
    (f,) = find(out, "identical_match")
    roles = {o["role"]: o["name"] for o in f["objects"]}
    assert roles == {"winner": "old", "loser": "new"}
    assert f["severity"] == "warn" and f["listeners"] == ["http"] and f["hostnames"] == ["app.example.com"]
    assert "older" in f["tieBreak"] and OLD in f["tieBreak"]
    assert types(out) == ["identical_match"]  # the single-match loser is not reported a second time as shadowed


def test_same_age_falls_back_to_namespace_name():
    a = http_route("a", [rule("/x")], ns="infra", hostnames=HOST, created=OLD)
    b = http_route("b", [rule("/x")], ns="infra", hostnames=HOST, created=OLD)
    (f,) = find(analyze([b, a]), "identical_match")
    assert {o["role"]: o["name"] for o in f["objects"]} == {"winner": "a", "loser": "b"}
    assert "alphabetically" in f["tieBreak"]


def test_inside_one_route_the_first_rule_wins():
    r = http_route("r", [rule("/x", backend="one"), rule("/x", backend="two")], hostnames=HOST)
    (f,) = find(analyze([r]), "identical_match")
    win = next(o for o in f["objects"] if o["role"] == "winner")
    lose = next(o for o in f["objects"] if o["role"] == "loser")
    assert (win["rule"], lose["rule"]) == (0, 1) and win["name"] == lose["name"] == "r"
    assert "first matching rule" in f["tieBreak"]


def test_tie_break_order_age_then_name_then_rule_index():
    # age beats name: "z" is older than "a", so z wins
    z = http_route("z", [rule("/x")], hostnames=HOST, created=OLD)
    a = http_route("a", [rule("/x")], hostnames=HOST, created=NEW)
    (f,) = find(analyze([a, z]), "identical_match")
    assert next(o for o in f["objects"] if o["role"] == "winner")["name"] == "z"
    # an older route wins over an earlier rule of a newer route
    new = http_route("n", [rule("/x"), rule("/x")], hostnames=HOST, created=NEW)
    out = find(analyze([new, z]), "identical_match")
    assert {next(o for o in f["objects"] if o["role"] == "winner")["name"] for f in out} == {"z"}
    assert len(out) == 2   # both rules of the newer route lose to z


def test_identity_ignores_trailing_slash_header_case_and_list_order():
    a = http_route("a", [rule("/api/", headers=[{"name": "X-Team", "value": "a"}, {"name": "x-b", "value": "b"}],
                               queries=[{"name": "q", "value": "1"}])], hostnames=HOST, created=OLD)
    b = http_route("b", [rule("/api", headers=[{"name": "x-b", "value": "b"}, {"name": "x-team", "value": "a"}],
                               queries=[{"name": "q", "value": "1"}])], hostnames=HOST, created=NEW)
    assert len(find(analyze([a, b]), "identical_match")) == 1


@pytest.mark.parametrize("other", [
    rule("/api", method="GET"),                                         # extra method
    rule("/api", headers=[{"name": "x", "value": "1"}]),                # extra header
    rule("/api", queries=[{"name": "q", "value": "1"}]),                # extra query
    rule("/api/v1"),                                                    # longer prefix
    rule("/api", ptype="Exact"),                                        # different path type
    rule("/api", headers=[{"name": "x", "value": "1", "type": "RegularExpression"}]),
])
def test_partial_overlap_and_broader_narrower_pairs_are_not_reported(other):
    base = http_route("a", [rule("/api")], hostnames=HOST, created=OLD)
    out = analyze([base, http_route("b", [other], hostnames=HOST, created=NEW)])
    assert out["findings"] == []


def test_query_value_case_matters_but_header_name_case_does_not():
    a = http_route("a", [rule("/", queries=[{"name": "Q", "value": "1"}])], hostnames=HOST)
    b = http_route("b", [rule("/", queries=[{"name": "q", "value": "1"}])], hostnames=HOST)
    assert analyze([a, b])["findings"] == []


def test_different_hostnames_never_collide():
    a = http_route("a", [rule("/x")], hostnames=["a.example.com"], created=OLD)
    b = http_route("b", [rule("/x")], hostnames=["b.example.com"], created=NEW)
    w = http_route("w", [rule("/x")], hostnames=["*.example.com"], created=NEW)   # wildcard: the exact host wins first
    none = http_route("n", [rule("/x")], created=NEW)                              # no hostnames: another group
    assert analyze([a, b, w, none])["findings"] == []


def test_same_wildcard_hostname_collides():
    a = http_route("a", [rule("/x")], hostnames=["*.example.com"], created=OLD)
    b = http_route("b", [rule("/x")], hostnames=["*.example.com"], created=NEW)
    assert len(find(analyze([a, b]), "identical_match")) == 1


def test_routes_without_hostnames_collide_with_each_other():
    a = http_route("a", [rule("/x")], created=OLD)
    b = http_route("b", [rule("/x")], created=NEW)
    (f,) = find(analyze([a, b]), "identical_match")
    assert f["hostnames"] == ["*"]


def test_different_listeners_do_not_collide():
    gws = [gateway(listeners=[listener("one", 80, "HTTP"), listener("two", 8080, "HTTP")])]
    a = http_route("a", [rule("/x")], hostnames=HOST, created=OLD, section="one")
    b = http_route("b", [rule("/x")], hostnames=HOST, created=NEW, section="two")
    assert analyze([a, b], gws)["findings"] == []


def test_route_attached_to_two_listeners_is_reported_once_with_both():
    gws = [gateway(listeners=[listener("one", 80, "HTTP"), listener("two", 8080, "HTTP")])]
    a = http_route("a", [rule("/x")], hostnames=HOST, created=OLD)
    b = http_route("b", [rule("/x")], hostnames=HOST, created=NEW)
    (f,) = find(analyze([a, b], gws), "identical_match")
    assert f["listeners"] == ["one", "two"]


def test_routes_not_attached_are_ignored():
    gws = [gateway(listeners=[listener("http", 80, "HTTP", frm="Same")])]   # only namespace infra
    a = http_route("a", [rule("/x")], hostnames=HOST, created=OLD, ns="other")
    b = http_route("b", [rule("/x")], hostnames=HOST, created=NEW, ns="other")
    wrong_parent = http_route("c", [rule("/x")], hostnames=HOST, parent="nope")
    assert analyze([a, b, wrong_parent], gws)["findings"] == []


def test_route_of_a_foreign_parent_group_is_not_attached():
    # ParentRef.group defaults to gateway.networking.k8s.io; an explicit other group names
    # a "Gateway" of a different API group, which is not this Gateway, so the route must
    # not take part in the checks of this listener.
    def with_group(name, group, created):
        pref = {"name": "gw", "namespace": "infra"}
        if group is not None:
            pref["group"] = group
        return model.route_view({
            "metadata": {"name": name, "namespace": "infra", "creationTimestamp": created},
            "spec": {"parentRefs": [pref], "hostnames": HOST,
                     "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": "/x"}}],
                                "backendRefs": [{"name": "svc", "port": 80}]}]},
        }, "http")

    foreign = with_group("a", "example.com", OLD)
    core = with_group("b", "gateway.networking.k8s.io", NEW)
    assert analyze([foreign, core])["findings"] == []
    (f,) = find(analyze([with_group("c", "gateway.networking.k8s.io", OLD),
                         with_group("d", "gateway.networking.k8s.io", NEW)]), "identical_match")
    assert {o["role"]: o["name"] for o in f["objects"]} == {"winner": "c", "loser": "d"}


def test_regex_identical_text_is_reported_flagged_approximate_but_never_shadowed():
    rx = rule("/a.*", ptype="RegularExpression")
    a = http_route("a", [rx], hostnames=HOST, created=OLD)
    b = http_route("b", [rx], hostnames=HOST, created=NEW)
    out = analyze([a, b])
    assert types(out) == ["identical_match"] and out["findings"][0]["approximate"] is True
    assert out["findings"][0]["tester"] is None   # no easy sample request for a regular expression
    # different regular expressions are different matches
    c = http_route("c", [rule("/b.*", ptype="RegularExpression")], hostnames=HOST, created=NEW)
    assert analyze([a, c])["findings"] == []


def test_id_is_stable_and_independent_of_input_order():
    a = http_route("a", [rule("/x")], hostnames=HOST, created=OLD)
    b = http_route("b", [rule("/x")], hostnames=HOST, created=NEW)
    first = analyze([a, b])["findings"][0]["id"]
    assert analyze([b, a])["findings"][0]["id"] == first
    assert first.startswith("identical-match-")
    c = http_route("c", [rule("/x")], hostnames=HOST, created=NEW)
    assert analyze([a, c])["findings"][0]["id"] != first


def test_grpc_identical_methods():
    def g(name, created):
        return model.route_view({"metadata": {"name": name, "namespace": "infra", "creationTimestamp": created},
                                 "spec": {"parentRefs": [{"name": "gw", "namespace": "infra"}], "hostnames": HOST,
                                          "rules": [{"matches": [{"method": {"service": "pkg.Svc", "method": "Do"}}],
                                                     "backendRefs": [{"name": "svc", "port": 80}]}]}}, "grpc")
    out = analyze([g("a", OLD), g("b", NEW)])
    (f,) = find(out, "identical_match")
    assert f["tester"]["path"] == "/pkg.Svc/Do" and ["content-type:application/grpc"] == f["tester"]["headers"]


# ---------------------------------------------------------------------------
# shadowed rules
# ---------------------------------------------------------------------------

def test_rule_with_every_match_lost_to_other_rules_is_shadowed():
    exact = lambda p: {"path": {"type": "Exact", "value": p}}  # noqa: E731
    win1 = http_route("win1", [rule("/a", ptype="Exact")], hostnames=HOST, created=OLD)
    win2 = http_route("win2", [rule("/b", ptype="Exact")], hostnames=HOST, created=OLD)
    both = route_multi("both", [[exact("/a"), exact("/b")]], hostnames=HOST, created=NEW)
    out = analyze([win1, win2, both])
    (f,) = find(out, "shadowed_rule")
    assert {o["name"] for o in f["objects"] if o["role"] == "shadowing"} == {"win1", "win2"}
    assert next(o for o in f["objects"] if o["role"] == "shadowed")["name"] == "both"
    assert len(find(out, "identical_match")) == 2   # each lost match is also an identical match


def test_rule_that_loses_only_some_matches_is_not_shadowed():
    exact = lambda p: {"path": {"type": "Exact", "value": p}}  # noqa: E731
    win = http_route("win", [rule("/a", ptype="Exact")], hostnames=HOST, created=OLD)
    part = route_multi("part", [[exact("/a"), exact("/b")]], hostnames=HOST, created=NEW)
    out = analyze([win, part])
    assert "shadowed_rule" not in types(out) and types(out) == ["identical_match"]


def test_shadowing_must_hold_under_every_hostname_of_the_route():
    exact = lambda p: {"path": {"type": "Exact", "value": p}}  # noqa: E731
    win = http_route("win", [rule("/a", ptype="Exact")], hostnames=["a.example.com"], created=OLD)
    both = route_multi("both", [[exact("/a"), exact("/a2")]], hostnames=["a.example.com", "b.example.com"], created=NEW)
    assert "shadowed_rule" not in types(analyze([win, both]))


def test_broader_rule_never_shadows_a_narrower_one():
    """A catch-all with weaker constraints ranks lower: the narrower rule still wins its requests."""
    catch = http_route("catch", [rule("/")], hostnames=HOST, created=OLD)
    narrow = [http_route(f"n{i}", [r], hostnames=HOST, created=NEW) for i, r in enumerate([
        rule("/api", ptype="Exact"), rule("/api"), rule("/", method="GET"),
        rule("/", headers=[{"name": "x", "value": "1"}]), rule("/", queries=[{"name": "q", "value": "1"}]),
    ])]
    assert analyze([catch, *narrow])["findings"] == []


def test_regex_rules_are_never_reported_as_shadowed():
    rx = {"path": {"type": "RegularExpression", "value": "/a.*"}}
    win = http_route("win", [rule("/a.*", ptype="RegularExpression")], hostnames=HOST, created=OLD)
    both = route_multi("both", [[rx, rx]], hostnames=HOST, created=NEW)
    assert "shadowed_rule" not in types(analyze([win, both]))


def test_rule_without_matches_is_the_default_prefix_slash():
    plain = lambda n, c: model.route_view({"metadata": {"name": n, "namespace": "infra", "creationTimestamp": c},  # noqa: E731
                                           "spec": {"parentRefs": [{"name": "gw", "namespace": "infra"}], "hostnames": HOST,
                                                    "rules": [{"backendRefs": [{"name": "svc", "port": 80}]}]}}, "http")
    explicit = http_route("explicit", [rule("/")], hostnames=HOST, created=NEW)
    (f,) = find(analyze([plain("plain", OLD), explicit]), "identical_match")
    assert next(o for o in f["objects"] if o["role"] == "loser")["name"] == "explicit"


# ---------------------------------------------------------------------------
# cross-namespace hostnames
# ---------------------------------------------------------------------------

def test_hostname_claimed_by_two_namespaces():
    a = http_route("a", [rule("/a")], ns="team-a", hostnames=HOST)
    b = http_route("b", [rule("/b")], ns="team-b", hostnames=HOST)
    c = http_route("c", [rule("/c")], ns="team-b", hostnames=["other.example.com"])
    out = analyze([a, b, c], [gateway(listeners=[listener(frm="All")])])
    (f,) = out["findings"]
    assert f["type"] == "cross_namespace_hostname" and f["namespaces"] == ["team-a", "team-b"]
    assert [o["name"] for o in f["objects"]] == ["a", "b"] and f["tester"]["host"] == "app.example.com"


def test_same_namespace_or_other_hostnames_are_not_cross_namespace():
    a = http_route("a", [rule("/a")], ns="team-a", hostnames=HOST)
    b = http_route("b", [rule("/b")], ns="team-a", hostnames=HOST)
    c = http_route("c", [rule("/c")], ns="team-b", hostnames=["other.example.com"])
    assert analyze([a, b, c], [gateway(listeners=[listener(frm="All")])])["findings"] == []


def test_routes_without_hostnames_in_two_namespaces_claim_the_catch_all():
    a = http_route("a", [rule("/a")], ns="team-a")
    b = http_route("b", [rule("/b")], ns="team-b")
    (f,) = analyze([a, b], [gateway(listeners=[listener(frm="All")])])["findings"]
    assert f["type"] == "cross_namespace_hostname" and f["hostnames"] == ["*"]


def test_cross_namespace_lists_a_bounded_number_of_routes():
    routes = [http_route(f"r{i}", [rule(f"/{i}")], ns=f"ns{i}", hostnames=HOST) for i in range(25)]
    (f,) = analyze(routes, [gateway(listeners=[listener(frm="All")])])["findings"]
    assert len(f["objects"]) == cf.MAX_OBJECTS_SHOWN and f["moreObjects"] == 15 and len(f["namespaces"]) == 25


# ---------------------------------------------------------------------------
# listener overlap and the controller's Conflicted condition
# ---------------------------------------------------------------------------

def conflicted(status, reason="HostnameConflict"):
    return [{"type": "Conflicted", "status": status, "reason": reason}]


def test_identical_listeners_conflict_and_the_controller_agrees():
    g = gw_raw([listener("a", 80, "HTTP", "x.example.com"), listener("b", 80, "HTTP", "x.example.com")],
               {"a": conflicted("True"), "b": conflicted("True")})
    (f,) = find(cf.analyze([g], []), "listener_overlap")
    assert f["conflict"] is True and f["reason"] == "HostnameConflict" and f["severity"] == "warn"
    assert f["controller"]["agreement"] == "agree" and "controller agrees" in f["message"]
    assert [o["listener"] for o in f["objects"]] == ["a", "b"]


def test_dashboard_sees_a_conflict_the_controller_does_not_report():
    g = gw_raw([listener("a", 80, "HTTP", "x.example.com"), listener("b", 80, "HTTP", "x.example.com")],
               {"a": conflicted("False"), "b": []})
    (f,) = find(cf.analyze([g], []), "listener_overlap")
    assert f["controller"]["agreement"] == "dashboard_only"
    assert f["controller"]["listeners"] == {"a": "Conflicted=False", "b": "not reported"}


def test_protocol_conflict_on_one_port():
    g = gw_raw([listener("a", 80, "HTTP"), listener("b", 80, "TCP")], {"a": conflicted("True", "ProtocolConflict")})
    (f,) = find(cf.analyze([g], []), "listener_overlap")
    assert f["reason"] == "ProtocolConflict" and f["conflict"] is True and f["controller"]["agreement"] == "dashboard_only"


def test_https_and_tls_may_share_a_port():
    g = gw_raw([listener("a", 443, "HTTPS", "a.example.com"), listener("b", 443, "TLS", "b.example.com")])
    assert cf.analyze([g], [])["findings"] == []


def test_l4_listeners_on_one_port_conflict_even_with_distinct_hostnames():
    # TCP/UDP listeners have no hostname: the port alone must be unique on a Gateway
    g = gw_raw([listener("a", 9000, "TCP", "a.example.com"), listener("b", 9000, "TCP", "b.example.com")])
    (f,) = find(cf.analyze([g], []), "listener_overlap")
    assert f["conflict"] is True and f["reason"] == "HostnameConflict"


def test_overlapping_hostnames_are_an_overlap_not_a_conflict():
    g = gw_raw([listener("wild", 80, "HTTP", "*.example.com"), listener("exact", 80, "HTTP", "app.example.com"),
                listener("any", 80, "HTTP")], {})
    out = find(cf.analyze([g], []), "listener_overlap")
    assert len(out) == 3 and all(f["conflict"] is False and f["reason"] == "Overlap" for f in out)
    assert all(f["controller"]["agreement"] == "agree" and f["severity"] == "info" for f in out)


def test_overlap_the_controller_calls_a_conflict_is_a_disagreement():
    g = gw_raw([listener("wild", 80, "HTTP", "*.example.com"), listener("exact", 80, "HTTP", "app.example.com")],
               {"exact": conflicted("True", "HostnameConflict")})
    (f,) = find(cf.analyze([g], []), "listener_overlap")
    assert f["controller"]["agreement"] == "controller_only" and "allows this overlap" in f["message"]
    assert f["severity"] == "warn"   # the controller disagrees with the specification


def test_controller_conflict_without_a_pair_is_reported_alone():
    g = gw_raw([listener("a", 80, "HTTP", "a.example.com"), listener("b", 8080, "HTTP")], {"a": conflicted("True")})
    (f,) = find(cf.analyze([g], []), "listener_overlap")
    assert f["reason"] == "ControllerOnly" and f["listeners"] == ["a"] and f["controller"]["agreement"] == "controller_only"


def test_listeners_on_different_ports_or_disjoint_hostnames_do_not_overlap():
    g = gw_raw([listener("a", 80, "HTTP", "a.example.com"), listener("b", 80, "HTTP", "b.example.com"),
                listener("c", 81, "HTTP", "a.example.com"), listener("d", 80, "HTTP", "*.other.com")], {})
    assert cf.analyze([g], [])["findings"] == []


# ---------------------------------------------------------------------------
# cap and performance
# ---------------------------------------------------------------------------

def test_listener_above_the_cap_gets_one_finding_and_no_route_checks(monkeypatch):
    monkeypatch.setattr(cf, "MAX_ROUTES_PER_LISTENER", 3)
    routes = [http_route(f"r{i}", [rule("/x")], hostnames=HOST, created=OLD) for i in range(4)]
    out = analyze(routes)
    assert types(out) == ["too_many_routes"] and out["skippedListeners"] == [
        {"gateway": "infra/gw", "listener": "http", "routes": 4}]
    assert "too many routes to check fully" in out["findings"][0]["title"] and out["findings"][0]["routes"] == 4


def test_exactly_at_the_cap_is_checked_fully(monkeypatch):
    monkeypatch.setattr(cf, "MAX_ROUTES_PER_LISTENER", 3)
    routes = [http_route(f"r{i}", [rule("/x")], hostnames=HOST, created=OLD) for i in range(3)]
    assert "identical_match" in types(analyze(routes))


def test_findings_are_capped_and_the_rest_counted(monkeypatch):
    monkeypatch.setattr(cf, "MAX_FINDINGS", 5)
    routes = [http_route(f"r{i}", [rule("/x")], hostnames=HOST, created=f"2026-01-{i + 1:02d}T00:00:00Z") for i in range(12)]
    out = analyze(routes)
    assert len(out["findings"]) == 5 and out["truncated"] == 6 and out["counts"]["total"] == 5


def test_performance_on_2000_routes_one_listener():
    n = cf.MAX_ROUTES_PER_LISTENER
    routes = []
    for i in range(n):
        host = [f"h{i % 40}.example.com"]
        routes.append(http_route(f"r{i}", [rule(f"/p{i % 700}"), rule("/", method="GET")], ns=f"ns{i % 9}",
                                 hostnames=host, created=f"2026-01-01T00:{i % 60:02d}:00Z"))
    gws = [gateway(listeners=[listener(frm="All")])]
    t0 = time.perf_counter()
    out = cf.analyze(gws, routes)
    elapsed = time.perf_counter() - t0
    print(f"analyze {n} routes on one listener: {elapsed:.3f}s, {out['counts']['total']} findings")  # recorded in the report
    assert "too_many_routes" not in types(out) and out["counts"]["total"] > 0
    assert elapsed < 5.0


def test_performance_with_everything_colliding():
    routes = [http_route(f"r{i}", [rule("/same")], ns=f"ns{i % 5}", hostnames=HOST,
                         created=f"2026-01-01T00:00:{i % 60:02d}Z") for i in range(500)]
    t0 = time.perf_counter()
    out = cf.analyze([gateway(listeners=[listener(frm="All")])], routes)
    assert time.perf_counter() - t0 < 5.0
    assert len(find(out, "identical_match")) == 499   # one finding per loser against the single winner


# ---------------------------------------------------------------------------
# anti-drift with the request tester and helpers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("spec,path,headers", [
    ({"path": {"type": "Exact", "value": "/a"}, "method": "GET"}, "/a", ()),
    ({"path": {"type": "PathPrefix", "value": "/a/"}, "headers": [{"name": "X", "value": "1", "type": "Exact"},
                                                                      {"name": "x", "value": "2", "type": "Exact"}]}, "/a/b", (("X", "1"),)),
    ({"queryParams": [{"name": "q", "value": "1", "type": "Exact"}]}, "/", ()),
    ({}, "/", ()),
])
def test_static_rank_equals_the_rank_the_matcher_gives(spec, path, headers):
    query = (("q", "1"),) if spec.get("queryParams") else ()
    request = rt.Request("a.example.com", path, "GET", "http", None, headers, query)
    res = rt.match_http(spec, request, rt._Rx())
    assert res.ok and res.rank == rt.static_rank(spec)


def test_static_rank_grpc_equals_the_matcher():
    spec = {"method": {"type": "Exact", "service": "pkg.Svc", "method": "Do"}, "headers": [{"name": "x", "value": "1", "type": "Exact"}]}
    request = rt.Request("a.example.com", "/pkg.Svc/Do", "POST", "http", None, (("x", "1"),), ())
    res = rt.match_grpc(spec, request, rt._Rx())
    assert res.ok and res.rank == rt.static_rank(spec, True)


def test_the_tester_agrees_with_the_finder_about_the_winner():
    old = http_route("old", [rule("/api")], hostnames=HOST, created=OLD)
    new = http_route("new", [rule("/api")], hostnames=HOST, created=NEW)
    (f,) = find(analyze([old, new]), "identical_match")
    q = f["tester"]
    out = rt.trace(rt.parse_request(q["host"], q["path"], q["method"], q["scheme"], q["port"], q["headers"]),
                   [gateway()], [old, new], engine=NO_REGEX)
    assert out["gateways"][0]["winner"]["route"]["name"] == "old"


def test_sample_requests_are_valid_or_absent():
    lst = {"port": 8443, "protocol": "HTTPS", "hostname": None}
    s = cf.sample_request(lst, "*.example.com", {"path": {"type": "Exact", "value": "/a"}, "method": "post",
                                                 "headers": [{"name": "X-A", "value": "1"}],
                                                 "queryParams": [{"name": "q", "value": "2"}]}, False)
    assert s == {"host": "test.example.com", "path": "/a?q=2", "method": "POST", "scheme": "https", "port": 8443,
                 "headers": ["X-A:1"]}
    assert cf.sample_request(lst, "", {"headers": [{"name": "x", "value": "a", "type": "RegularExpression"}]}, False) is None
    assert cf.sample_request(lst, "", {"path": {"type": "Exact", "value": "/bad path"}}, False) is None
    assert cf.sample_request({"port": 80, "protocol": "HTTP"}, "", {}, False)["host"] == "example.test"


def test_by_object_and_slim_views():
    old = http_route("old", [rule("/api")], hostnames=HOST, created=OLD)
    new = http_route("new", [rule("/api")], hostnames=HOST, created=NEW)
    out = analyze([old, new])
    idx = cf.by_object(out["findings"])
    assert sorted(idx) == ["HTTPRoute/infra/new", "HTTPRoute/infra/old"]
    s = cf.slim(out["findings"][0], "HTTPRoute/infra/new")
    assert s["self"][0]["role"] == "loser" and s["others"][0]["name"] == "old"
    det = cf.problem_details(out["findings"], "HTTPRoute/infra/new")
    assert det[0]["reason"] == "IdenticalMatch" and det[0]["type"] == "Conflict" and det[0]["findingId"] == out["findings"][0]["id"]
