"""The request tester (code/request_tester.py): a pure matcher over the view models."""

from __future__ import annotations

import model
import pytest
import request_tester as rt

NO_REGEX = lambda jobs: {}  # noqa: E731 - engine stub: nothing evaluated


# ---------------------------------------------------------------------------
# builders: raw Gateway API objects -> the real view models
# ---------------------------------------------------------------------------

def gateway(name="gw", ns="infra", listeners=None, labels=None):
    return model.gateway_view({
        "metadata": {"name": name, "namespace": ns, "creationTimestamp": "2026-01-01T00:00:00Z"},
        "spec": {"gatewayClassName": "eg",
                 "listeners": listeners or [{"name": "http", "port": 80, "protocol": "HTTP",
                                             "allowedRoutes": {"namespaces": {"from": "All"}}}]},
    })


def listener(name="http", port=80, protocol="HTTP", hostname=None, frm="All", selector=None, kinds=None):
    ls = {"name": name, "port": port, "protocol": protocol,
          "allowedRoutes": {"namespaces": {"from": frm, **({"selector": selector} if selector else {})}}}
    if hostname:
        ls["hostname"] = hostname
    if kinds is not None:
        ls["allowedRoutes"]["kinds"] = kinds
    return ls


def http_route(name, rules=None, ns="infra", hostnames=None, created="2026-02-01T00:00:00Z", parent="gw",
               section=None, port=None, parent_ns=None):
    pref = {"name": parent, "namespace": parent_ns or "infra"}
    if section:
        pref["sectionName"] = section
    if port:
        pref["port"] = port
    return model.route_view({
        "metadata": {"name": name, "namespace": ns, "creationTimestamp": created},
        "spec": {"parentRefs": [pref], "hostnames": hostnames or [],
                 "rules": rules if rules is not None else [rule("/")]},
    }, "http")


def grpc_route(name, rules, ns="infra", hostnames=None, created="2026-02-01T00:00:00Z", parent="gw"):
    return model.route_view({
        "metadata": {"name": name, "namespace": ns, "creationTimestamp": created},
        "spec": {"parentRefs": [{"name": parent}], "hostnames": hostnames or [], "rules": rules},
    }, "grpc")


def rule(path="/", ptype="PathPrefix", backend="svc", method=None, headers=None, queries=None, **extra):
    m: dict = {}
    if path is not None:
        m["path"] = {"type": ptype, "value": path}
    if method:
        m["method"] = method
    if headers:
        m["headers"] = headers
    if queries:
        m["queryParams"] = queries
    return {"matches": [m], "backendRefs": [{"name": backend, "port": 80}], **extra}


def req(host="app.example.com", path="/", **kw):
    return rt.parse_request(host, path, **kw)


def run(request, gws=None, routes=(), **kw):
    kw.setdefault("engine", NO_REGEX)
    return rt.trace(request, gws if gws is not None else [gateway()], list(routes), **kw)


def winner_name(out):
    w = out["gateways"][0]["winner"]
    return w and (w["route"]["name"], w["ruleIndex"])


def route_entry(out, name, gw=0):
    return next(r for r in out["gateways"][gw]["routes"] if r["name"] == name)


# ---------------------------------------------------------------------------
# hostnames
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("pattern,host,expected", [
    (None, "anything.example", True),
    ("", "anything.example", True),
    ("app.example.com", "app.example.com", True),
    ("APP.example.com", "app.example.com", True),
    ("app.example.com", "other.example.com", False),
    ("*.example.com", "app.example.com", True),
    ("*.example.com", "a.b.example.com", True),   # suffix match on one or more labels
    ("*.example.com", "example.com", False),      # the bare domain is not matched
    ("*.example.com", "badexample.com", False),
    ("*.example.com", "app.example.org", False),
    ("*.b.example.com", "a.example.com", False),
    ("*.example.com", ".example.com", False),     # the extra label must be non-empty
])
def test_host_matches_wildcard_rules(pattern, host, expected):
    assert rt.host_matches(pattern, host) is expected


@pytest.mark.parametrize("a,b,expected", [
    (None, None, "*"),
    (None, "x.example.com", "x.example.com"),
    ("x.example.com", None, "x.example.com"),
    ("test.example.com", "test.example.com", "test.example.com"),
    ("test.example.com", "*.example.com", "test.example.com"),   # specification example
    ("*.example.com", "test.example.com", "test.example.com"),
    ("*.example.com", "foo.test.example.com", "foo.test.example.com"),
    ("*.example.com", "example.com", None),
    ("*.example.com", "test.example.net", None),
    ("*.example.com", "*.example.com", "*.example.com"),
    ("*.example.com", "*.foo.example.com", "*.foo.example.com"),
    ("*.foo.example.com", "*.example.com", "*.foo.example.com"),
    ("*.example.com", "*.example.net", None),
    ("a.example.com", "b.example.com", None),
])
def test_hostname_intersection(a, b, expected):
    assert rt.hostname_intersection(a, b) == expected


def test_host_score_prefers_non_wildcard_characters():
    assert rt.host_score("app.example.com") == (15, 15)
    assert rt.host_score("*.example.com") == (0, 13)
    assert rt.host_score(None) == (0, 0)


# ---------------------------------------------------------------------------
# request parsing
# ---------------------------------------------------------------------------

def test_parse_request_normalises():
    r = rt.parse_request("App.Example.COM.:8080", "/a/b?x=1&x=2&y=", "post", "HTTPS", "443",
                         ["X-Env: prod", "x-env: dev"])
    assert (r.host, r.path, r.method, r.scheme, r.port) == ("app.example.com", "/a/b", "POST", "https", 443)
    assert r.query_map == {"x": "1", "y": ""}              # first value of a repeated param
    assert r.header_map == {"x-env": "prod, dev"}


@pytest.mark.parametrize("kwargs,param", [
    ({"host": ""}, "host"), ({"host": "bad host"}, "host"), ({"host": "-x.example"}, "host"),
    ({"host": "a" * 300}, "host"), ({"host": "*.example.com"}, "host"),
    ({"path": "no-slash"}, "path"), ({"path": "/a b"}, "path"), ({"path": "/" + "a" * 2048}, "path"),
    ({"path": "/a#frag"}, "path"), ({"path": "/\x00"}, "path"),
    ({"method": "BREW"}, "method"), ({"scheme": "ftp"}, "scheme"),
    ({"port": "0"}, "port"), ({"port": "65536"}, "port"), ({"port": "x"}, "port"),
    ({"headers": ["no-colon"]}, "header"), ({"headers": ["bad name: v"]}, "header"),
    ({"headers": ["X: " + "v" * 1025]}, "header"), ({"headers": ["X: \x01"]}, "header"),
    ({"headers": [f"H{i}: v" for i in range(21)]}, "header"),
    ({"path": "/?" + "&".join(f"a{i}=1" for i in range(101))}, "path"),
])
def test_parse_request_rejects(kwargs, param):
    base = {"host": "app.example.com", "path": "/", "method": "GET", "scheme": "http", "port": None, "headers": []}
    with pytest.raises(rt.RequestError) as e:
        rt.parse_request(**{**base, **kwargs})
    assert e.value.param == param


def test_grpc_request_is_recognised_by_content_type():
    assert req(headers=["Content-Type: application/grpc+proto"]).is_grpc
    assert not req(headers=["Content-Type: application/json"]).is_grpc


# ---------------------------------------------------------------------------
# listener selection
# ---------------------------------------------------------------------------

def listeners_of(out, gw=0):
    return {ls["name"]: ls for ls in out["gateways"][gw]["listeners"]}


def multi_gateway():
    return gateway(listeners=[
        listener("http", 80), listener("https", 443, "HTTPS", "*.example.com"),
        listener("tcp", 9000, "TCP"), listener("alt", 8080, "HTTP", "alt.example.com"),
        listener("exact", 443, "HTTPS", "app.example.com")])


def test_listener_selection_by_protocol_port_and_hostname():
    out = run(req(scheme="https", port=443), [multi_gateway()])
    ls = listeners_of(out)
    assert ls["https"]["verdict"] == "candidate" and ls["exact"]["verdict"] == "candidate"
    assert ls["http"]["code"] == "protocol" and ls["tcp"]["code"] == "protocol"
    # most specific hostname first among candidates
    assert [x["name"] for x in out["gateways"][0]["listeners"][:2]] == ["exact", "https"]


def test_listener_port_mismatch_and_port_omitted():
    assert listeners_of(run(req(port=8080), [multi_gateway()]))["http"]["code"] == "port"
    # without a port every HTTP listener is a candidate (alt only by hostname)
    ls = listeners_of(run(req(), [multi_gateway()]))
    assert ls["http"]["verdict"] == "candidate" and ls["alt"]["code"] == "hostname"


def test_listener_wildcard_hostname_does_not_match_bare_domain():
    ls = listeners_of(run(req(host="example.com", scheme="https"), [multi_gateway()]))
    assert ls["https"]["code"] == "hostname"


def test_no_listener_outcome():
    out = run(req(scheme="https", port=9999), [multi_gateway()])
    assert out["outcome"] == "no_listener" and out["gateways"][0]["outcome"] == "no_listener"
    assert "accepts" in out["summary"]


def test_no_gateways_at_all():
    out = run(req(), [])
    assert out["outcome"] == "no_gateway"


def test_listener_condition_warnings_are_reported():
    g = model.gateway_view({
        "metadata": {"name": "gw", "namespace": "infra"},
        "spec": {"listeners": [{"name": "http", "port": 80, "protocol": "HTTP"}]},
        "status": {"listeners": [{"name": "http", "conditions": [
            {"type": "Programmed", "status": "False", "reason": "Invalid"}]}]}})
    assert listeners_of(run(req(), [g]))["http"]["warnings"] == ["Programmed=False (Invalid)"]


# ---------------------------------------------------------------------------
# hostname intersection, parentRefs, allowedRoutes
# ---------------------------------------------------------------------------

def test_route_hostname_must_intersect_listener():
    g = gateway(listeners=[listener(hostname="*.example.com")])
    r = http_route("web", hostnames=["www.example.net"])
    out = run(req(host="app.example.com"), [g], [r])
    e = route_entry(out, "web")
    assert e["code"] == "no_hostname_intersection" and "not Accepted" in e["reason"]


def test_route_hostnames_that_do_not_match_the_request_host():
    r = http_route("web", hostnames=["www.example.com"])
    out = run(req(host="app.example.com"), routes=[r])
    assert route_entry(out, "web")["code"] == "host_not_matching"
    assert out["outcome"] == "no_route"


def test_route_without_hostnames_takes_the_listener_hostname():
    g = gateway(listeners=[listener(hostname="*.example.com")])
    out = run(req(host="app.example.com"), [g], [http_route("web")])
    assert winner_name(out) == ("web", 0)
    out = run(req(host="app.example.org"), [g], [http_route("web")])
    assert out["outcome"] == "no_listener"


def test_route_hostnames_not_matching_listener_are_ignored():
    g = gateway(listeners=[listener(hostname="*.example.com")])
    r = http_route("web", hostnames=["test.example.com", "test.example.net"])
    assert winner_name(run(req(host="test.example.com"), [g], [r])) == ("web", 0)
    assert run(req(host="test.example.net"), [g], [r])["outcome"] == "no_listener"


def test_section_name_and_parent_port_select_the_listener():
    g = gateway(listeners=[listener("a", 80), listener("b", 8080)])
    r = http_route("web", section="b")
    out = run(req(port=80), [g], [r])
    assert route_entry(out, "web")["code"] == "section_mismatch" and out["outcome"] == "no_route"
    out = run(req(), [g, gateway("gw2", listeners=[listener("a", 80), listener("b", 80)])], [http_route("w2", section="b", parent="gw2")])
    sec = route_entry(out, "w2", gw=1)
    assert sec["verdict"] == "winner" and out["gateways"][1]["winner"]["listener"]["name"] == "b"
    out = run(req(), [gateway("gw2", listeners=[listener("a", 80)])], [http_route("w3", section="b", parent="gw2")])
    assert route_entry(out, "w3")["code"] == "section_mismatch"
    out = run(req(port=8080), [g], [r])
    assert winner_name(out) == ("web", 0) and out["gateways"][0]["winner"]["listener"]["name"] == "b"
    r2 = http_route("p", port=8080)
    assert route_entry(run(req(port=80), [g], [r2]), "p")["code"] == "port_mismatch"
    assert route_entry(run(req(port=9), [g], [r2]), "p")["code"] == "listener_rejected"
    only80 = gateway(listeners=[listener("a", 80)])
    assert route_entry(run(req(), [only80], [r2]), "p")["code"] == "port_mismatch"


def test_route_for_unknown_gateway_and_without_gateway_parent():
    unknown = http_route("lost", parent="nope")
    no_parent = model.route_view({"metadata": {"name": "np", "namespace": "infra"},
                                  "spec": {"parentRefs": [{"name": "svc", "kind": "Service"}]}}, "http")
    out = run(req(), routes=[unknown, no_parent])
    codes = {o["name"]: o["code"] for o in out["otherRoutes"]}
    assert codes == {"lost": "gateway_not_found", "np": "no_gateway_parent"}


def test_parent_ref_to_a_foreign_group_is_not_a_gateway_parent():
    # ParentRef.group defaults to gateway.networking.k8s.io; an explicit other group
    # names a "Gateway" of another API group, which is not this Gateway.
    foreign = model.route_view({
        "metadata": {"name": "fg", "namespace": "infra"},
        "spec": {"parentRefs": [{"name": "gw", "namespace": "infra", "group": "example.com"}],
                 "hostnames": [], "rules": [rule("/")]},
    }, "http")
    out = run(req(), routes=[foreign])
    assert out["gateways"][0]["winner"] is None
    assert {o["name"]: o["code"] for o in out["otherRoutes"]} == {"fg": "no_gateway_parent"}
    core = model.route_view({
        "metadata": {"name": "core", "namespace": "infra"},
        "spec": {"parentRefs": [{"name": "gw", "namespace": "infra",
                                 "group": "gateway.networking.k8s.io"}],
                 "hostnames": [], "rules": [rule("/")]},
    }, "http")
    assert winner_name(run(req(), routes=[core])) == ("core", 0)


def test_allowed_routes_same_is_the_default():
    g = gateway(listeners=[{"name": "http", "port": 80, "protocol": "HTTP"}])   # no allowedRoutes
    assert winner_name(run(req(), [g], [http_route("same", ns="infra")])) == ("same", 0)
    out = run(req(), [g], [http_route("other", ns="team-a")])
    e = route_entry(out, "other")
    assert e["code"] == "namespace_not_allowed" and "infra" in e["reason"] and "team-a" in e["reason"]


def test_allowed_routes_all_and_none():
    g_all = gateway(listeners=[listener(frm="All")])
    assert winner_name(run(req(), [g_all], [http_route("r", ns="team-a")])) == ("r", 0)
    g_none = gateway(listeners=[listener(frm="None")])
    out = run(req(), [g_none], [http_route("r", ns="infra")])
    assert route_entry(out, "r")["code"] == "namespace_not_allowed" and "no routes" in route_entry(out, "r")["reason"]


def test_allowed_routes_selector_with_labels():
    sel = {"matchLabels": {"env": "prod"}, "matchExpressions": [
        {"key": "tier", "operator": "In", "values": ["web", "api"]},
        {"key": "legacy", "operator": "DoesNotExist"}]}
    g = gateway(listeners=[listener(frm="Selector", selector=sel)])
    labels = {"good": {"env": "prod", "tier": "web"},
              "bad-env": {"env": "dev", "tier": "web"},
              "bad-tier": {"env": "prod", "tier": "db"},
              "bad-legacy": {"env": "prod", "tier": "api", "legacy": "1"}}
    routes = [http_route(n, ns=n) for n in labels]
    out = run(req(), [g], routes, namespace_labels=labels)
    assert winner_name(out) == ("good", 0)
    for n in ("bad-env", "bad-tier", "bad-legacy"):
        assert route_entry(out, n)["code"] == "namespace_not_allowed"
        assert not route_entry(out, n)["approximate"]


@pytest.mark.parametrize("sel,labels,ok", [
    (None, {}, True),
    ({"matchExpressions": [{"key": "a", "operator": "NotIn", "values": ["x"]}]}, {}, True),
    ({"matchExpressions": [{"key": "a", "operator": "NotIn", "values": ["x"]}]}, {"a": "x"}, False),
    ({"matchExpressions": [{"key": "a", "operator": "Exists"}]}, {"a": ""}, True),
    ({"matchExpressions": [{"key": "a", "operator": "Exists"}]}, {}, False),
    ({"matchExpressions": [{"key": "a", "operator": "Bogus"}]}, {"a": "1"}, False),
])
def test_selector_matches(sel, labels, ok):
    assert rt.selector_matches(sel, labels) is ok


def test_selector_with_unreadable_namespace_labels_is_approximate():
    sel = {"matchLabels": {"kubernetes.io/metadata.name": "team-a"}}
    g = gateway(listeners=[listener(frm="Selector", selector=sel)])
    out = run(req(), [g], [http_route("r", ns="team-a")], namespace_labels=None)
    assert winner_name(out) == ("r", 0) and out["approximate"] is True
    assert any("not readable" in n for n in out["notes"])
    sel2 = {"matchLabels": {"env": "prod"}}
    g2 = gateway(listeners=[listener(frm="Selector", selector=sel2)])
    e = route_entry(run(req(), [g2], [http_route("r", ns="team-a")], namespace_labels=None), "r")
    assert e["code"] == "namespace_not_allowed" and e["approximate"] and "not readable" in e["reason"]


def test_allowed_kinds_default_and_explicit():
    g_grpc_only = gateway(listeners=[listener(kinds=[{"kind": "GRPCRoute"}])])
    out = run(req(), [g_grpc_only], [http_route("h")])
    assert route_entry(out, "h")["code"] == "kind_not_allowed"
    g_tcp = gateway(listeners=[listener("tcp", 80, "HTTP", kinds=[{"group": "other.io", "kind": "HTTPRoute"}])])
    assert route_entry(run(req(), [g_tcp], [http_route("h")]), "h")["code"] == "kind_not_allowed"
    assert winner_name(run(req(), [gateway()], [http_route("h")])) == ("h", 0)   # default: HTTPRoute allowed


# ---------------------------------------------------------------------------
# rule matching and precedence (HTTPRouteRule, Gateway API v1.7.0)
# ---------------------------------------------------------------------------

def test_no_matches_means_prefix_slash():
    r = http_route("r", rules=[{"backendRefs": [{"name": "svc", "port": 80}]}])
    assert winner_name(run(req(path="/anything/at/all"), routes=[r])) == ("r", 0)


def test_no_rule_matches_outcome_and_reasons():
    r = http_route("r", rules=[rule("/api", method="POST", headers=[{"name": "X-A", "value": "1"}])])
    out = run(req(path="/other"), routes=[r])
    assert out["outcome"] == "no_rule" and "404" in out["summary"]
    checks = route_entry(out, "r")["rules"][0]["matches"][0]["checks"]
    assert {c["what"]: c["ok"] for c in checks} == {"path": False, "method": False, "header": False}


def test_exact_path_beats_any_prefix():
    r = http_route("r", rules=[rule("/api/users", "PathPrefix", "long-prefix"),
                               rule("/api/users", "Exact", "exact")])
    out = run(req(path="/api/users"), routes=[r])
    assert winner_name(out) == ("r", 1)
    other = http_route("o", rules=[rule("/api/users", "PathPrefix")], created="2026-01-01T00:00:00Z")
    out = run(req(path="/api/users"), routes=[r, other])           # older route, still loses to Exact
    assert winner_name(out) == ("r", 1)
    assert "path match type Exact beats PathPrefix" in route_entry(out, "o")["reason"]


def test_longest_prefix_wins():
    a = http_route("a", rules=[rule("/api")])
    b = http_route("b", rules=[rule("/api/users")])
    out = run(req(path="/api/users/7"), routes=[a, b])
    assert winner_name(out) == ("b", 0)
    assert "path length 4 beats" not in route_entry(out, "a")["reason"]
    assert "path length 10 beats 4" in route_entry(out, "a")["reason"]


def test_prefix_matches_element_by_element_and_ignores_trailing_slash():
    r = http_route("r", rules=[rule("/abc/")])
    for path, ok in [("/abc", True), ("/abc/", True), ("/abc/def", True), ("/abcd", False), ("/ABC", False)]:
        assert (run(req(path=path), routes=[r])["outcome"] == "matched") is ok, path
    assert winner_name(run(req(path="/anything"), routes=[http_route("root", rules=[rule("/")])])) == ("root", 0)


def test_exact_is_case_sensitive_and_ignores_the_query_string():
    r = http_route("r", rules=[rule("/abc", "Exact")])
    assert run(req(path="/abc?x=1"), routes=[r])["outcome"] == "matched"
    assert run(req(path="/abc/"), routes=[r])["outcome"] == "no_rule"
    assert run(req(path="/Abc"), routes=[r])["outcome"] == "no_rule"


def test_method_match_breaks_a_path_tie():
    a = http_route("a", rules=[rule("/x")])
    b = http_route("b", rules=[rule("/x", method="POST")], created="2026-03-01T00:00:00Z")
    assert winner_name(run(req(path="/x", method="POST"), routes=[a, b])) == ("b", 0)
    out = run(req(path="/x", method="GET"), routes=[a, b])
    assert winner_name(out) == ("a", 0)                              # method does not match: b is out
    assert "method POST does not match the request method GET" in str(route_entry(out, "b")["rules"])


def test_more_header_matches_win():
    two = rule("/x", headers=[{"name": "A", "value": "1"}, {"name": "B", "value": "2"}])
    one = rule("/x", headers=[{"name": "A", "value": "1"}])
    r = http_route("r", rules=[one, two])
    assert winner_name(run(req(path="/x", headers=["a: 1", "b: 2"]), routes=[r])) == ("r", 1)
    assert winner_name(run(req(path="/x", headers=["a: 1"]), routes=[r])) == ("r", 0)


def test_header_names_are_case_insensitive_and_first_duplicate_counts():
    r = http_route("r", rules=[rule("/x", headers=[{"name": "X-Env", "value": "prod"},
                                                    {"name": "x-env", "value": "dev"}])])
    assert run(req(path="/x", headers=["x-ENV: prod"]), routes=[r])["outcome"] == "matched"
    assert run(req(path="/x", headers=["x-env: dev"]), routes=[r])["outcome"] == "no_rule"
    assert run(req(path="/x", headers=["x-env: PROD"]), routes=[r])["outcome"] == "no_rule"   # values are exact


def test_more_query_param_matches_win_and_names_are_exact():
    two = rule("/x", queries=[{"name": "a", "value": "1"}, {"name": "b", "value": "2"}])
    one = rule("/x", queries=[{"name": "a", "value": "1"}])
    r = http_route("r", rules=[one, two])
    assert winner_name(run(req(path="/x?a=1&b=2"), routes=[r])) == ("r", 1)
    assert winner_name(run(req(path="/x?a=1"), routes=[r])) == ("r", 0)
    assert run(req(path="/x?A=1"), routes=[r])["outcome"] == "no_rule"
    first = http_route("f", rules=[rule("/x", queries=[{"name": "a", "value": "1"}])])
    assert run(req(path="/x?a=1&a=2"), routes=[first])["outcome"] == "matched"      # first value
    assert run(req(path="/x?a=2&a=1"), routes=[first])["outcome"] == "no_rule"


def test_precedence_order_path_before_method_before_headers_before_query():
    # a longer prefix beats a method match; a method match beats headers; headers beat query params
    r = http_route("r", rules=[
        rule("/a", method="GET", headers=[{"name": "H", "value": "1"}], queries=[{"name": "q", "value": "1"}]),
        rule("/a/b"),
    ])
    assert winner_name(run(req(path="/a/b", headers=["h: 1"]), routes=[r])) == ("r", 1)
    r2 = http_route("r2", rules=[rule("/a", headers=[{"name": "H", "value": "1"}]), rule("/a", method="GET")])
    assert winner_name(run(req(path="/a", headers=["h: 1"]), routes=[r2])) == ("r2", 1)
    r3 = http_route("r3", rules=[rule("/a", queries=[{"name": "q", "value": "1"}]),
                                 rule("/a", headers=[{"name": "H", "value": "1"}])])
    assert winner_name(run(req(path="/a?q=1", headers=["h: 1"]), routes=[r3])) == ("r3", 1)


def test_oldest_route_wins_a_tie_then_namespace_name():
    new = http_route("aaa", created="2026-05-01T00:00:00Z")
    old = http_route("zzz", created="2026-01-01T00:00:00Z")
    out = run(req(), routes=[new, old])
    assert winner_name(out) == ("zzz", 0)
    assert "it is older" in route_entry(out, "aaa")["reason"]
    same_a = http_route("b-route", created="2026-01-01T00:00:00Z")
    same_b = http_route("a-route", created="2026-01-01T00:00:00Z")
    out = run(req(), routes=[same_a, same_b])
    assert winner_name(out) == ("a-route", 0)
    assert "alphabetically" in route_entry(out, "b-route")["reason"]
    ns_a, ns_b = http_route("r", ns="b-ns", created="2026-01-01T00:00:00Z"), http_route("r", ns="a-ns", created="2026-01-01T00:00:00Z")
    out = run(req(), routes=[ns_a, ns_b])
    assert out["gateways"][0]["winner"]["route"]["namespace"] == "a-ns"


def test_first_matching_rule_wins_within_a_route():
    r = http_route("r", rules=[rule("/x", backend="first"), rule("/x", backend="second")])
    out = run(req(path="/x"), routes=[r])
    assert winner_name(out) == ("r", 0)
    assert out["gateways"][0]["winner"]["backends"][0]["name"] == "first"


def test_route_without_creation_time_ranks_newest():
    undated = http_route("a", created=None)
    dated = http_route("z", created="2026-01-01T00:00:00Z")
    assert winner_name(run(req(), routes=[undated, dated])) == ("z", 0)


def test_hostname_specificity_beats_a_longer_path():
    wild = http_route("wild", hostnames=["*.example.com"], rules=[rule("/api/users")])
    exact = http_route("exact", hostnames=["app.example.com"], rules=[rule("/")])
    out = run(req(path="/api/users"), routes=[wild, exact])
    assert winner_name(out) == ("exact", 0)
    assert "hostname (non-wildcard characters)" in route_entry(out, "wild")["reason"]


def test_less_specific_hostname_is_used_when_the_specific_route_has_no_matching_rule_and_says_so():
    wild = http_route("wild", hostnames=["*.example.com"], rules=[rule("/")])
    exact = http_route("exact", hostnames=["app.example.com"], rules=[rule("/only-here")])
    out = run(req(path="/other"), routes=[wild, exact])
    assert winner_name(out) == ("wild", 0)
    assert any("more specific hostname but no matching rule" in n for n in out["notes"])


def test_multiple_matches_in_one_rule_are_ored():
    r = http_route("r", rules=[{"matches": [{"path": {"type": "Exact", "value": "/a"}},
                                            {"path": {"type": "PathPrefix", "value": "/b"}}],
                                "backendRefs": [{"name": "s", "port": 80}]}])
    for p in ("/a", "/b/c"):
        out = run(req(path=p), routes=[r])
        assert out["outcome"] == "matched"
    assert out["gateways"][0]["winner"]["matchIndex"] == 1


def test_precedence_explanation_lists_components_of_the_winner():
    r = http_route("r", rules=[rule("/api", method="GET", headers=[{"name": "A", "value": "1"}])])
    w = run(req(path="/api", headers=["a: 1"]), routes=[r])["gateways"][0]["winner"]
    values = {p["label"]: p["value"] for p in w["precedence"]}
    assert values["path match type"] == "PathPrefix" and values["path length"] == "4"
    assert values["method match"] == "yes" and values["number of header matches"] == "1"


def test_two_gateways_are_evaluated_separately():
    g1, g2 = gateway("one"), gateway("two")
    r1, r2 = http_route("r1", parent="one"), http_route("r2", parent="two")
    out = run(req(), [g1, g2], [r1, r2])
    assert [g["winner"]["route"]["name"] for g in out["gateways"]] == ["r1", "r2"]
    assert any("More than one Gateway" in n for n in out["notes"])


# ---------------------------------------------------------------------------
# RegularExpression (approximate) and the bounded engine
# ---------------------------------------------------------------------------

def test_regular_expression_path_is_approximate_and_ranks_between_exact_and_prefix():
    rx = http_route("rx", rules=[rule(r"/v[0-9]+/users", "RegularExpression")])
    pre = http_route("pre", rules=[rule("/v1/users/extra-long-prefix-value")], created="2026-01-01T00:00:00Z")
    out = rt.trace(req(path="/v1/users"), [gateway()], [rx], engine=rt.evaluate_regexes)
    assert winner_name(out) == ("rx", 0) and out["approximate"] is True
    assert out["gateways"][0]["winner"]["approximate"] is True
    both = rt.trace(req(path="/v1/users/extra-long-prefix-value"), [gateway()], [rx, pre], engine=rt.evaluate_regexes)
    assert winner_name(both) == ("pre", 0) and both["approximate"] is True      # rx does not full-match here
    both = rt.trace(req(path="/v1/users"), [gateway()], [rx, pre], engine=rt.evaluate_regexes)
    assert winner_name(both) == ("rx", 0)


def test_regex_is_a_full_match():
    r = http_route("r", rules=[rule(r"/api", "RegularExpression")])
    assert rt.trace(req(path="/api/x"), [gateway()], [r], engine=rt.evaluate_regexes)["outcome"] == "no_rule"
    assert rt.trace(req(path="/api"), [gateway()], [r], engine=rt.evaluate_regexes)["outcome"] == "matched"


def test_regex_header_and_query_values():
    r = http_route("r", rules=[rule("/x", headers=[{"name": "ua", "type": "RegularExpression", "value": "curl/.*"}],
                                    queries=[{"name": "id", "type": "RegularExpression", "value": "[0-9]+"}])])
    ok = rt.trace(req(path="/x?id=42", headers=["User-Agent: curl/8", "ua: curl/8"]), [gateway()], [r],
                  engine=rt.evaluate_regexes)
    assert ok["outcome"] == "matched" and ok["approximate"]
    bad = rt.trace(req(path="/x?id=abc", headers=["ua: curl/8"]), [gateway()], [r], engine=rt.evaluate_regexes)
    assert bad["outcome"] == "no_rule"
    assert "does not match regular expression" in str(route_entry(bad, "r")["rules"])


def test_catastrophic_regex_is_cut_off_and_reported_unevaluated():
    evil = http_route("evil", rules=[rule(r"/(a+)+$", "RegularExpression")])
    import time
    t0 = time.monotonic()
    out = rt.trace(req(path="/" + "a" * 40 + "b"), [gateway()], [evil], engine=rt.evaluate_regexes)
    assert time.monotonic() - t0 < rt.REGEX_TOTAL_TIMEOUT + 1.5
    assert out["outcome"] == "no_rule" and out["approximate"] is True
    assert "could not be evaluated" in str(route_entry(out, "evil")["rules"])


def test_engine_limits_and_errors():
    out = rt.evaluate_regexes([("(", "x"), ("a" * (rt.MAX_REGEX_PATTERN + 1), "a"), ("a", "a" * (rt.MAX_PATH + 1)),
                               ("a|b", "b")])
    assert out[("(", "x")] is None                       # invalid pattern
    assert out[("a" * (rt.MAX_REGEX_PATTERN + 1), "a")] is None
    assert out[("a", "a" * (rt.MAX_PATH + 1))] is None
    assert out[("a|b", "b")] is True


def test_engine_job_cap(monkeypatch):
    monkeypatch.setattr(rt, "MAX_REGEX_JOBS", 3)
    out = rt.evaluate_regexes([(f"x{i}", f"x{i}") for i in range(5)])
    assert [out[(f"x{i}", f"x{i}")] for i in range(5)] == [True, True, True, None, None]


def test_engine_survives_a_broken_interpreter(monkeypatch):
    monkeypatch.setattr(rt.sys, "executable", "/nonexistent/python")
    assert rt.evaluate_regexes([("a", "a")]) == {("a", "a"): None}


def test_the_engine_is_called_once_and_only_for_attached_routes():
    calls = []

    def spy(jobs):
        calls.append(list(jobs))
        return dict.fromkeys(jobs, True)
    attached = http_route("a", rules=[rule(r"/x.*", "RegularExpression")])
    stranger = http_route("b", rules=[rule(r"/y.*", "RegularExpression")], parent="elsewhere")
    run(req(path="/xyz"), routes=[attached, stranger], engine=spy)
    assert calls == [[(r"/x.*", "/xyz")]]


# ---------------------------------------------------------------------------
# GRPCRoute
# ---------------------------------------------------------------------------

def grpc_rule(service=None, method=None, mtype="Exact", headers=None, backend="grpc-svc"):
    m: dict = {}
    if service or method:
        m["method"] = {"type": mtype, **({"service": service} if service else {}), **({"method": method} if method else {})}
    if headers:
        m["headers"] = headers
    return {"matches": [m] if m else [], "backendRefs": [{"name": backend, "port": 9000}]}


GRPC = ["content-type: application/grpc"]


def test_grpc_request_matches_service_and_method():
    r = grpc_route("g", [grpc_rule("pkg.Echo", "Say")])
    out = run(req(path="/pkg.Echo/Say", method="POST", headers=GRPC), routes=[r])
    assert winner_name(out) == ("g", 0)
    assert run(req(path="/pkg.Echo/Other", method="POST", headers=GRPC), routes=[r])["outcome"] == "no_rule"
    assert run(req(path="/not-grpc", method="POST", headers=GRPC), routes=[r])["outcome"] == "no_rule"


def test_grpc_service_only_method_only_and_no_matches():
    svc_only = grpc_route("svc", [grpc_rule("pkg.Echo")])
    meth_only = grpc_route("meth", [grpc_rule(method="Say")])
    everything = grpc_route("all", [grpc_rule()])
    path = "/pkg.Echo/Say"
    assert winner_name(run(req(path=path, headers=GRPC), routes=[svc_only])) == ("svc", 0)
    assert winner_name(run(req(path=path, headers=GRPC), routes=[meth_only])) == ("meth", 0)
    assert winner_name(run(req(path="/a.B/C", headers=GRPC), routes=[everything])) == ("all", 0)


def test_grpc_precedence_service_then_method_then_headers():
    short = grpc_route("short", [grpc_rule("pkg.Echo")], created="2026-01-01T00:00:00Z")
    long = grpc_route("long", [grpc_rule("pkg.Echo", "Say")], created="2026-03-01T00:00:00Z")
    out = run(req(path="/pkg.Echo/Say", headers=GRPC), routes=[short, long])
    assert winner_name(out) == ("long", 0) and "method characters" in route_entry(out, "short")["reason"]
    hdr = grpc_route("hdr", [grpc_rule("pkg.Echo", "Say", headers=[{"name": "x", "value": "1"}])], created="2026-04-01T00:00:00Z")
    out = run(req(path="/pkg.Echo/Say", headers=[*GRPC, "x: 1"]), routes=[long, hdr])
    assert winner_name(out) == ("hdr", 0)
    longer_service = grpc_route("ls", [grpc_rule("pkg.Echo.V2")], created="2026-05-01T00:00:00Z")
    out = run(req(path="/pkg.Echo.V2/Say", headers=GRPC), routes=[longer_service, grpc_route("p", [grpc_rule("pkg.Echo.V2", "Say")])])
    assert winner_name(out) == ("p", 0)


def test_grpc_regular_expression_is_approximate():
    r = grpc_route("rx", [grpc_rule("pkg\\..*", "S.*", mtype="RegularExpression")])
    out = rt.trace(req(path="/pkg.Echo/Say", headers=GRPC), [gateway()], [r], engine=rt.evaluate_regexes)
    assert winner_name(out) == ("rx", 0) and out["approximate"] is True
    out = rt.trace(req(path="/other.Echo/Say", headers=GRPC), [gateway()], [r], engine=rt.evaluate_regexes)
    assert out["outcome"] == "no_rule"


def test_grpc_and_http_routes_are_not_merged():
    h = http_route("h", rules=[rule("/pkg.Echo/Say")])
    g = grpc_route("g", [grpc_rule("pkg.Echo", "Say")])
    out = run(req(path="/pkg.Echo/Say", method="POST", headers=GRPC), routes=[h, g])
    assert winner_name(out) == ("g", 0)
    assert route_entry(out, "h")["verdict"] == "not_evaluated" and "not merged" in route_entry(out, "h")["reason"]
    out = run(req(path="/pkg.Echo/Say", method="POST"), routes=[h, g])
    assert winner_name(out) == ("h", 0)
    assert route_entry(out, "g")["verdict"] == "not_evaluated" and "not gRPC" in route_entry(out, "g")["reason"]


def test_tls_and_tcp_routes_are_not_evaluated():
    tcp = model.route_view({"metadata": {"name": "t", "namespace": "infra"},
                            "spec": {"parentRefs": [{"name": "gw"}], "rules": []}}, "tcp")
    out = run(req(), routes=[tcp, http_route("h")])
    assert any("1 TCPRoute" in n for n in out["notes"]) and winner_name(out) == ("h", 0)


# ---------------------------------------------------------------------------
# outcome details: backends, filters, policies
# ---------------------------------------------------------------------------

def test_backends_report_weights_shares_and_ready_endpoints():
    r = http_route("r", rules=[{"matches": [], "backendRefs": [
        {"name": "v1", "port": 80, "weight": 90}, {"name": "v2", "port": 80, "weight": 10},
        {"name": "off", "port": 80, "weight": 0}, {"name": "gone", "port": 80},
        {"name": "dead", "port": 80}, {"name": "wrongport", "port": 99},
        {"name": "x", "namespace": "other", "port": 80}]}])
    svc = {"ports": [{"port": 80}]}
    services = {"infra/v1": svc, "infra/v2": svc, "infra/off": svc, "infra/dead": svc,
                "infra/wrongport": svc, "other/x": svc}
    eps = {"infra/v1": 3, "infra/v2": 1, "infra/off": 1, "infra/dead": 0, "infra/wrongport": 2}
    b = {x["name"]: x for x in run(req(), routes=[r], services=services, endpoints=eps)["gateways"][0]["winner"]["backends"]}
    assert (b["v1"]["share"], b["v1"]["readyEndpoints"], b["v1"]["health"]) == (platform_share(90, 104), 3, "ok")
    assert b["off"]["share"] == 0 and "weight 0: receives no traffic" in b["off"]["notes"]
    assert b["gone"]["health"] == "error" and "Service not found" in b["gone"]["notes"]
    assert b["dead"]["health"] == "error" and "no ready endpoints" in b["dead"]["notes"]
    assert b["wrongport"]["health"] == "error" and "does not expose port 99" in b["wrongport"]["notes"][0]
    assert b["x"]["health"] == "warn" and any("ReferenceGrant" in n for n in b["x"]["notes"])


def platform_share(w, total):
    return round(100 * w / total, 1)


def test_rule_without_backends_and_filters():
    r = http_route("r", rules=[{"matches": [], "filters": [{"type": "RequestRedirect"}]}])
    w = run(req(), routes=[r])["gateways"][0]["winner"]
    assert w["backends"] == [] and w["filters"] == ["RequestRedirect"] and "500" in w["backendNote"]


def test_policies_in_effect_by_target():
    gw = gateway()
    r = http_route("r", rules=[{**rule("/"), "name": "main"}, rule("/other")])
    pol = lambda kind, name, targets, ns="infra": model.policy_view(  # noqa: E731
        {"metadata": {"name": name, "namespace": ns}, "spec": {"targetRefs": targets}}, kind)
    policies = [
        pol("SecurityPolicy", "gw-wide", [{"kind": "Gateway", "name": "gw"}]),
        pol("ClientTrafficPolicy", "other-listener", [{"kind": "Gateway", "name": "gw", "sectionName": "nope"}]),
        pol("BackendTrafficPolicy", "route-wide", [{"kind": "HTTPRoute", "name": "r"}]),
        pol("BackendTrafficPolicy", "main-rule", [{"kind": "HTTPRoute", "name": "r", "sectionName": "main"}]),
        pol("BackendTrafficPolicy", "other-rule", [{"kind": "HTTPRoute", "name": "r", "sectionName": "zzz"}]),
        pol("BackendSecurityPolicy", "svc-pol", [{"kind": "Service", "name": "svc"}]),
        pol("SecurityPolicy", "unrelated", [{"kind": "HTTPRoute", "name": "different"}]),
    ]
    w = run(req(), [gw], [r], policies=policies)["gateways"][0]["winner"]
    assert {(p["name"], p["scope"]) for p in w["policies"]} == {
        ("gw-wide", "gateway"), ("route-wide", "route"), ("main-rule", "route"), ("svc-pol", "backend")}


# ---------------------------------------------------------------------------
# no route / no rule
# ---------------------------------------------------------------------------

def test_no_route_attached_outcome():
    out = run(req(), routes=[])
    assert out["outcome"] == "no_route" and out["gateways"][0]["winner"] is None


def test_route_listing_is_capped(monkeypatch):
    monkeypatch.setattr(rt, "MAX_ROUTES_PER_GATEWAY", 2)
    routes = [http_route(f"r{i}", rules=[rule("/x")]) for i in range(5)]
    out = run(req(path="/nothing"), routes=routes)
    assert len(out["gateways"][0]["routes"]) == 2 and out["gateways"][0]["routesTruncated"] == 3


def test_result_is_json_serialisable():
    import json
    r = http_route("r", rules=[rule("/x", headers=[{"name": "A", "value": "1"}])])
    json.dumps(run(req(path="/x", headers=["a: 1"]), routes=[r, http_route("o", rules=[rule("/y")])]))
