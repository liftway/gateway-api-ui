"""The per-user visibility wrapper wired into the app (issue #23).

A signed-in user whose decision allows only team-a sees team-a objects in every
listing, gets the same 404 for foreign objects as for missing ones, and never sees
the hidden namespace's name — not in findings, not in the graph, not in /api/me.
/metrics keeps the raw client (it serves Prometheus, not a browser session).
"""

import json

import pytest
from conftest import JWT_ENV, bearer
from fakes import FakeJwks, FakeKube


def allow(spec) -> bool:
    """SAR answer: list permission in team-a only (cluster-wide is refused)."""
    return spec["spec"]["resourceAttributes"].get("namespace") == "team-a"


def allow_both(spec) -> bool:
    ra = spec["spec"]["resourceAttributes"]
    return ra.get("namespace") in ("team-a", "team-b")


def allow_cluster_wide(spec) -> bool:
    """Cluster-wide list permission (the first review the resolver asks)."""
    return "namespace" not in spec["spec"]["resourceAttributes"] or allow_both(spec)


ENV = {**JWT_ENV, "AUTH_ALLOWED_GROUPS": "readers", "AUTH_VISIBILITY": "access-review"}
ENV_STATIC = {**JWT_ENV, "AUTH_ALLOWED_GROUPS": "readers", "AUTH_VISIBILITY": "static",
              "AUTH_VISIBILITY_STATIC_GROUPS": json.dumps({"/readers": ["team-a"]})}


def gw(name, ns):
    return {"metadata": {"name": name, "namespace": ns, "uid": f"u-{name}"},
            "spec": {"gatewayClassName": "eg",
                     "listeners": [{"name": "http", "port": 80, "protocol": "HTTP",
                                    "allowedRoutes": {"namespaces": {"from": "All"}}}]},
            "status": {"conditions": [{"type": "Accepted", "status": "True"}],
                       "addresses": [{"type": "IPAddress", "value": "10.0.0.9"}]}}


def route(name, ns, parent, hostnames=("shop.example",), section=None):
    ref = {"name": parent}
    if section:
        ref["sectionName"] = section
    if "/" in parent:
        ref["namespace"], ref["name"] = parent.split("/", 1)
    return {"metadata": {"name": name, "namespace": ns},
            "spec": {"parentRefs": [ref], "hostnames": list(hostnames),
                     "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": "/"}}],
                                "backendRefs": [{"name": "svc", "port": 80}]}]},
            "status": {"parents": []}}


def two_tenants() -> FakeKube:
    """The same objects in team-a and team-b, no references between the tenants."""
    kube = FakeKube()
    kube.gateways = [gw("gw-a", "team-a"), gw("gw-b", "team-b")]
    kube.routes = [route("web-a", "team-a", "gw-a"), route("web-b", "team-b", "gw-b")]
    kube.list_namespaces = lambda: ["team-a", "team-b"]
    kube.namespace_labels = lambda: {
        "team-a": {"kubernetes.io/metadata.name": "team-a"},
        "team-b": {"kubernetes.io/metadata.name": "team-b"}}
    return kube


def vis_client(make, rsa_signer, kube, env=ENV, sar=allow):
    make.jwks = FakeJwks(rsa_signer)
    make.kube = kube
    kube.sar_decide = sar
    return make.client(env)


def alice(signer, **claims):
    return bearer(signer.token(claims or {"sub": "alice"}))


# ---------------------------------------------------------------------------
# listings
# ---------------------------------------------------------------------------

def test_user_sees_only_their_namespace_in_the_listings(make, rsa_signer):
    c = vis_client(make, rsa_signer, two_tenants())
    h = alice(rsa_signer)
    assert [g["namespace"] for g in c.get("/api/gateways", headers=h).json()["items"]] == ["team-a"]
    assert [r["namespace"] for r in c.get("/api/routes", headers=h).json()["items"]] == ["team-a"]
    assert c.get("/api/namespaces", headers=h).json()["namespaces"] == ["team-a"]
    assert c.get("/api/namespaces/all", headers=h).json()["namespaces"] == ["team-a"]
    classes = c.get("/api/gatewayclasses", headers=h).json()["items"]
    assert [x["name"] for x in classes] == ["eg"]      # cluster-scoped: still visible
    ov = c.get("/api/overview", headers=h).json()
    assert "team-b" not in json.dumps(ov)


def test_no_get_endpoint_leaks_the_hidden_namespace(make, rsa_signer):
    """Every read endpoint answers without the hidden namespace's name."""
    c = vis_client(make, rsa_signer, two_tenants())
    h = alice(rsa_signer)
    endpoints = [
        "/api/ai/routes", "/api/capabilities", "/api/conflicts", "/api/context",
        "/api/diagnostics", "/api/gatewayclasses", "/api/gateways", "/api/graph",
        "/api/health", "/api/index", "/api/me", "/api/namespaces", "/api/namespaces/all",
        "/api/object?kind=Gateway&name=gw-a&namespace=team-a",
        "/api/object?kind=HTTPRoute&name=web-a&namespace=team-a",
        "/api/overview", "/api/policies", "/api/providers", "/api/routes",
        "/api/services?namespace=team-a", "/api/trace?host=shop.example&path=/",
        "/api/metrics/check", "/api/metrics/routes",
    ]
    for path in endpoints:
        r = c.get(path, headers=h)
        assert r.status_code == 200, f"{path} -> {r.status_code}"
        assert "team-b" not in r.text, f"{path} leaks the hidden namespace: {r.text[:400]}"


def test_metrics_keeps_the_raw_client(make, rsa_signer):
    """/metrics counts the whole cluster (Prometheus is scraped by the operator,
    not by the browser user); /api/gateways counts only the user's share."""
    kube = two_tenants()
    c = vis_client(make, rsa_signer, kube)
    h = alice(rsa_signer)
    body = c.get("/metrics").text
    line = [ln for ln in body.splitlines() if ln.startswith("gatewayapi_gateways{")
            or ln.startswith("gatewayapi_gateways ")]
    assert line and sum(float(ln.rsplit(" ", 1)[1]) for ln in line) == 2.0
    assert len(c.get("/api/gateways", headers=h).json()["items"]) == 1


def test_all_mode_shows_everything(make):
    """Without per-user visibility nothing is filtered (the pre-#23 behaviour)."""
    kube = two_tenants()
    make.kube = kube
    c = make.client({})
    items = c.get("/api/gateways").json()["items"]
    assert sorted(g["namespace"] for g in items) == ["team-a", "team-b"]
    assert all("reduced" not in g for g in items)
    assert kube.sar_calls == []            # no reviews are run in all mode


# ---------------------------------------------------------------------------
# the object drawer: a foreign object looks exactly like a missing one
# ---------------------------------------------------------------------------

def test_foreign_object_is_a_plain_404(make, rsa_signer):
    c = vis_client(make, rsa_signer, two_tenants())
    h = alice(rsa_signer)
    hidden = c.get("/api/object?kind=Gateway&name=gw-b&namespace=team-b", headers=h)
    missing = c.get("/api/object?kind=Gateway&name=never-there&namespace=team-a", headers=h)
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json() == missing.json() == {"detail": "object not found", "code": "not_found"}


def test_hidden_route_is_a_plain_404_too(make, rsa_signer):
    c = vis_client(make, rsa_signer, two_tenants())
    h = alice(rsa_signer)
    r = c.get("/api/object?kind=HTTPRoute&name=web-b&namespace=team-b", headers=h)
    assert r.status_code == 404 and r.json() == {"detail": "object not found", "code": "not_found"}


# ---------------------------------------------------------------------------
# reduced Gateways: a hidden Gateway a visible route attaches to
# ---------------------------------------------------------------------------

def cross_referenced() -> FakeKube:
    kube = two_tenants()
    kube.routes = [route("web-a", "team-a", "team-b/gw-b", section="http")]
    return kube


def test_reduced_gateway_is_in_the_topology_only(make, rsa_signer):
    kube = cross_referenced()
    kube.gateways[1]["status"]["conditions"].append(
        {"type": "Programmed", "status": "True", "message": "address 10.0.0.9 assigned"})
    c = vis_client(make, rsa_signer, kube)
    h = alice(rsa_signer)
    assert [g["name"] for g in c.get("/api/gateways", headers=h).json()["items"]] == ["gw-a"]
    ov = c.get("/api/overview", headers=h).json()
    assert ov["counts"]["gateways"] == 1            # not counted, not a problem of this user
    assert not [p for p in ov["problems"] if p["name"] == "gw-b"]
    node = next(n for n in c.get("/api/graph", headers=h).json()["nodes"] if n["id"] == "gateway/team-b/gw-b")
    assert node["reduced"] is True and node["health"] == "ok"       # does the shared Gateway work?
    assert node["sub"] == "team-b · HTTP:80"
    assert "10.0.0.9" not in c.get("/api/graph", headers=h).text    # no address, no message


def test_reduced_gateway_has_no_object_drawer_and_no_namespaced_listing(make, rsa_signer):
    c = vis_client(make, rsa_signer, cross_referenced())
    h = alice(rsa_signer)
    drawer = c.get("/api/object?kind=Gateway&name=gw-b&namespace=team-b", headers=h)
    assert drawer.status_code == 404 and drawer.json()["code"] == "not_found"
    scoped = c.get("/api/gateways?namespace=team-b", headers=h)
    assert scoped.status_code == 200 and scoped.json()["items"] == []


def test_reduced_gateway_keeps_the_graph_connected(make, rsa_signer):
    c = vis_client(make, rsa_signer, cross_referenced())
    h = alice(rsa_signer)
    graph = c.get("/api/graph", headers=h).json()
    ids = [n["id"] for n in graph["nodes"]]
    assert "gateway/team-b/gw-b" in ids
    # the edge points gateway -> route (build_graph), so the graph stays connected
    assert {"source": "gateway/team-b/gw-b", "target": "route/team-a/web-a"} in \
        [{k: e[k] for k in ("source", "target")} for e in graph["edges"]]


# ---------------------------------------------------------------------------
# conflict findings across the visibility border
# ---------------------------------------------------------------------------

def conflicting() -> FakeKube:
    """web-a (team-a, visible) and web-b (team-b, hidden) claim the same host on gw-a."""
    kube = two_tenants()
    kube.gateways = [gw("gw-a", "team-a")]
    kube.routes = [route("web-a", "team-a", "gw-a", section="http"),
                   route("web-b", "team-b", "team-a/gw-a", section="http")]
    return kube


def test_conflict_finding_keeps_the_visible_side_and_hides_the_other(make, rsa_signer):
    c = vis_client(make, rsa_signer, conflicting())
    h = alice(rsa_signer)
    body = c.get("/api/conflicts", headers=h).json()
    assert sorted(f["type"] for f in body["findings"]) == ["cross_namespace_hostname",
                                                           "identical_match"]
    identical = next(f for f in body["findings"] if f["type"] == "identical_match")
    assert [(o["namespace"], o["name"]) for o in identical["objects"]] == [("team-a", "web-a")]
    assert "team-b" not in json.dumps(body) and "web-b" not in json.dumps(body)
    assert "a route in a namespace you cannot see" in identical["message"].lower()
    assert "a route in a namespace you cannot see" in identical["title"].lower()
    cross = next(f for f in body["findings"] if f["type"] == "cross_namespace_hostname")
    assert cross["namespaces"] == ["team-a"]     # the hidden claimant is not named
    assert body["counts"]["byType"] == {"cross_namespace_hostname": 1, "identical_match": 1}


def test_conflict_detail_on_the_visible_route_is_sanitized_too(make, rsa_signer):
    c = vis_client(make, rsa_signer, conflicting())
    h = alice(rsa_signer)
    body = c.get("/api/object?kind=HTTPRoute&name=web-a&namespace=team-a", headers=h).json()
    assert body["conflicts"], "the conflict must still be reported on the visible route"
    text = json.dumps(body)
    assert "team-b" not in text and "web-b" not in text
    assert "a route in a namespace you cannot see" in text.lower()


def test_conflicts_show_both_sides_with_full_visibility(make, rsa_signer):
    c = vis_client(make, rsa_signer, conflicting(), sar=allow_both)
    h = alice(rsa_signer)
    body = c.get("/api/conflicts", headers=h).json()
    identical = next(f for f in body["findings"] if f["type"] == "identical_match")
    assert sorted(o["namespace"] for o in identical["objects"]) == ["team-a", "team-b"]
    assert "team-b/web-b" in identical["message"]


def test_conflict_purely_in_hidden_namespaces_disappears(make, rsa_signer):
    kube = two_tenants()
    kube.routes = [route("web-b1", "team-b", "gw-b", section="http"),
                   route("web-b2", "team-b", "gw-b", section="http")]
    c = vis_client(make, rsa_signer, kube)
    h = alice(rsa_signer)
    body = c.get("/api/conflicts", headers=h).json()
    assert body["findings"] == [] and body["counts"]["total"] == 0


def test_nothing_of_the_hidden_route_is_in_a_finding(make, rsa_signer):
    """Rule names, ages and matches of the hidden side stay out, whichever side wins."""
    for hidden_wins in (True, False):
        kube = conflicting()
        mine, other = kube.routes
        mine["metadata"]["creationTimestamp"] = "2026-02-02T00:00:00Z"
        other["metadata"]["creationTimestamp"] = "2026-01-01T00:00:00Z" if hidden_wins else "2026-03-03T00:00:00Z"
        other["spec"]["rules"][0]["name"] = "internal-codename"
        c = vis_client(make, rsa_signer, kube)
        body = c.get("/api/conflicts", headers=alice(rsa_signer))
        for secret in ("team-b", "web-b", "internal-codename", "2026-01-01", "2026-03-03"):
            assert secret not in body.text
        f = next(f for f in body.json()["findings"] if f["type"] == "identical_match")
        want = "team-a/web-a rule 1 is ignored in favour of a route in a namespace you cannot see" if hidden_wins \
            else "A route in a namespace you cannot see is ignored in favour of team-a/web-a rule 1"
        assert f["title"] == want


def test_a_shadowed_rule_names_the_visible_side_only(make, rsa_signer):
    kube = conflicting()
    mine = kube.routes[0]
    rule = mine["spec"]["rules"][0]
    mine["spec"]["rules"] = [{**rule, "matches": [{"path": {"type": "PathPrefix", "value": p}} for p in ("/x", "/y")]}]
    first = route("a-first", "team-b", "team-a/gw-a", section="http")
    first["spec"]["rules"] = [{**rule, "matches": [{"path": {"type": "PathPrefix", "value": "/x"}}]}]
    second = route("b-second", "team-c", "team-a/gw-a", section="http")
    second["spec"]["rules"] = [{**rule, "matches": [{"path": {"type": "PathPrefix", "value": "/y"}}]}]
    for r in (first, second):
        r["metadata"]["creationTimestamp"] = "2025-01-01T00:00:00Z"
    mine["metadata"]["creationTimestamp"] = "2026-01-01T00:00:00Z"
    kube.routes = [mine, first, second]
    c = vis_client(make, rsa_signer, kube)
    body = c.get("/api/conflicts", headers=alice(rsa_signer))
    f = next(f for f in body.json()["findings"] if f["type"] == "shadowed_rule")
    assert f["title"] == "team-a/web-a rule 1 is never selected"
    assert "by routes in namespaces you cannot see" in f["message"]
    assert not any(x in body.text for x in ("team-b", "team-c", "a-first", "b-second"))


def test_a_claim_is_reported_even_behind_ten_hidden_ones(make, rsa_signer):
    """A finding shows ten routes; the user's own route may be the eleventh."""
    kube = conflicting()
    kube.gateways = [gw("gw", "team-a")]
    kube.routes = [route(f"r{i}", f"a-hidden-{i:02d}", "team-a/gw", section="http") for i in range(12)]
    kube.routes.append(route("mine", "team-a", "gw", section="http"))
    c = vis_client(make, rsa_signer, kube)
    body = c.get("/api/conflicts", headers=alice(rsa_signer))
    f = next(f for f in body.json()["findings"] if f["type"] == "cross_namespace_hostname")
    assert [(o["namespace"], o["name"]) for o in f["objects"]] == [("team-a", "mine")]
    assert "hidden-" not in body.text


# ---------------------------------------------------------------------------
# what a hidden namespace does to the judgement of a visible route
# ---------------------------------------------------------------------------

def test_a_backend_in_a_hidden_namespace_is_not_called_missing(make, rsa_signer):
    kube = two_tenants()
    kube.gateways, kube.routes = [gw("gw-a", "team-a")], [route("web-a", "team-a", "gw-a")]
    kube.routes[0]["spec"]["rules"][0]["backendRefs"] = [{"name": "svc", "namespace": "team-b", "port": 80}]
    c = vis_client(make, rsa_signer, kube)
    h = alice(rsa_signer)
    node = next(n for n in c.get("/api/graph", headers=h).json()["nodes"] if n["type"] == "backend")
    assert (node["serviceState"], node["health"], node["missing"]) == ("hidden", "unknown", False)
    rel = c.get("/api/related?kind=HTTPRoute&name=web-a&namespace=team-a", headers=h).json()["items"]
    backend = next(x for x in rel if x["relation"] == "backend")
    assert (backend["health"], backend["note"]) == ("unknown", "In a namespace you cannot see")
    trace = c.get("/api/trace?host=shop.example&path=/&port=80", headers=h).json()
    got = next(g["winner"] for g in trace["gateways"] if g.get("winner"))["backends"][0]
    assert got["health"] == "unknown" and got["serviceFound"] is None
    assert "in a namespace you cannot see: not checked" in got["notes"]


def test_the_request_tester_says_that_it_saw_only_a_part(make, rsa_signer):
    c = vis_client(make, rsa_signer, two_tenants())
    out = c.get("/api/trace?host=shop.example&path=/", headers=alice(rsa_signer)).json()
    assert out["limited"] is True and "namespaces you can see" in out["notes"][0]
    kube = cross_referenced()
    kube.gateways = [gw("gw-b", "team-b")]
    out = vis_client(make, rsa_signer, kube).get("/api/trace?host=shop.example&path=/", headers=alice(rsa_signer)).json()
    assert out["summary"] == "there are no Gateways in the namespaces you can see"
    assert out["otherRoutes"][0]["reason"] == "parent Gateway team-b/gw-b is in a namespace you cannot see"
    c = vis_client(make, rsa_signer, two_tenants(), sar=allow_cluster_wide)
    assert "limited" not in c.get("/api/trace?host=shop.example&path=/", headers=alice(rsa_signer)).json()


# ---------------------------------------------------------------------------
# Prometheus answers for the whole cluster: the names in it are filtered too
# ---------------------------------------------------------------------------

def test_metrics_of_hidden_routes_are_not_served(make, rsa_signer, monkeypatch):
    asked = []
    data = {"team-a/web-a": {"rps": 1}, "team-b/web-b": {"rps": 2}}
    monkeypatch.setattr("prom.enabled", lambda: True)
    monkeypatch.setattr("prom.route_metrics", lambda keys: asked.append(keys) or dict(data))
    monkeypatch.setattr("prom.route_timeseries", lambda key, *a: asked.append(key) or {"enabled": True})
    monkeypatch.setattr("prom.diagnose", lambda: {"sampleClusters": ["team-b/web-b"]})
    c = vis_client(make, rsa_signer, two_tenants())
    h = alice(rsa_signer)
    assert list(c.get("/api/metrics/routes", headers=h).json()["items"]) == ["team-a/web-a"]
    c.get("/api/metrics/routes?keys=team-a/web-a,team-b/web-b", headers=h)
    assert asked[-1] == ["team-a/web-a"]
    before = len(asked)
    assert c.get("/api/metrics/routes?keys=team-b/web-b", headers=h).json()["items"] == {}
    assert c.get("/api/metrics/route?namespace=team-b&name=web-b", headers=h).status_code == 404
    assert len(asked) == before                 # Prometheus was not asked at all
    assert c.get("/api/metrics/route?namespace=team-a&name=web-a", headers=h).status_code == 200
    assert c.get("/api/metrics/check", headers=h).status_code == 403
    c = vis_client(make, rsa_signer, two_tenants(), sar=allow_cluster_wide)
    assert c.get("/api/metrics/check", headers=h).status_code == 200
    assert len(c.get("/api/metrics/routes", headers=h).json()["items"]) == 2


# ---------------------------------------------------------------------------
# the per-user view of the client
# ---------------------------------------------------------------------------

def test_every_client_method_is_filtered_or_named_as_harmless():
    """A method added to KubeClient later must not reach a limited user unfiltered."""
    from k8s import KubeClient
    from visibility import ScopedKube
    public = {n for n in vars(KubeClient) if not n.startswith("_")}
    unknown = public - set(vars(ScopedKube)) - ScopedKube.PASS_THROUGH
    # called on the raw client only
    assert unknown <= {"create_subject_access_review", "probe_access", "probe_version"}, unknown
    scoped = ScopedKube(FakeKube(), None)
    for name in unknown | {"custom", "core", "_cached"}:
        with pytest.raises(AttributeError):
            getattr(scoped, name)


# ---------------------------------------------------------------------------
# static mode
# ---------------------------------------------------------------------------

def test_static_mode_limits_the_listings_without_reviews(make, rsa_signer):
    kube = two_tenants()
    c = vis_client(make, rsa_signer, kube, env=ENV_STATIC, sar=None)
    h = alice(rsa_signer)
    assert c.get("/api/namespaces", headers=h).json()["namespaces"] == ["team-a"]
    assert [g["namespace"] for g in c.get("/api/gateways", headers=h).json()["items"]] == ["team-a"]
    assert "team-b" not in c.get("/api/graph", headers=h).text
    assert kube.sar_calls == []            # static mode never asks the apiserver


def test_static_mode_user_without_a_matching_group_sees_nothing(make, rsa_signer):
    env = {**ENV_STATIC,
           "AUTH_VISIBILITY_STATIC_GROUPS": json.dumps({"/other": ["team-a"]})}
    c = vis_client(make, rsa_signer, two_tenants(), env=env, sar=None)
    h = alice(rsa_signer)
    assert c.get("/api/gateways", headers=h).json()["items"] == []
    assert c.get("/api/namespaces", headers=h).json()["namespaces"] == []


# ---------------------------------------------------------------------------
# /api/refresh re-asks the caller's decision
# ---------------------------------------------------------------------------

def test_refresh_reasks_and_applies_the_new_answer(make, rsa_signer):
    kube = two_tenants()
    c = vis_client(make, rsa_signer, kube)
    h = alice(rsa_signer)
    c.get("/api/gateways", headers=h)      # computes the decision from reviews
    first = len(kube.sar_calls)
    assert first > 0
    c.get("/api/gateways", headers=h)
    assert len(kube.sar_calls) == first    # served from the cache
    # the cluster grants team-b while the decision is cached
    kube.sar_decide = allow_both
    c.post("/api/refresh", headers=h)      # drops the cached decision
    items = c.get("/api/gateways", headers=h).json()["items"]
    assert sorted(g["namespace"] for g in items) == ["team-a", "team-b"]
    assert len(kube.sar_calls) > first     # the decision was really re-asked


def test_refresh_rate_limits_the_decision_reask(make, rsa_signer):
    kube = two_tenants()
    c = vis_client(make, rsa_signer, kube)
    h = alice(rsa_signer)
    c.get("/api/gateways", headers=h)      # decision computed and cached
    c.post("/api/refresh", headers=h)      # drops it ...
    c.get("/api/gateways", headers=h)      # ... so this GET re-asks
    after_reask = len(kube.sar_calls)
    c.post("/api/refresh", headers=h)      # within the 5 s window: no drop
    c.get("/api/gateways", headers=h)      # served from the still-cached decision
    assert len(kube.sar_calls) == after_reask


def test_refresh_without_identity_does_not_reask(make):
    """Unauthenticated calls keep working (the kube cache still refreshes)."""
    kube = two_tenants()
    make.kube = kube
    c = make.client({})                    # all mode: no resolver
    assert c.post("/api/refresh").status_code == 200


# ---------------------------------------------------------------------------
# writes: a fresh review with the real verb, before the cluster is touched
# ---------------------------------------------------------------------------

ENV_WRITE = {**ENV, "WRITE_ENABLED": "true", "AUTH_WRITE_GROUPS": "ops"}


def writer(signer, **extra):
    """Alice may write (group ops) and may read team-a only."""
    return bearer(signer.token({"sub": "alice", "groups": ["/readers", "/ops"], **extra}))


ROUTE_DOC = ("apiVersion: gateway.networking.k8s.io/v1\nkind: HTTPRoute\n"
             "metadata:\n  name: {n}\n  namespace: {ns}\nspec: {{}}\n")


def test_write_into_an_invisible_namespace_is_refused_before_the_cluster(make, rsa_signer):
    kube = two_tenants()
    c = vis_client(make, rsa_signer, kube, env=ENV_WRITE)
    applied = []
    kube.apply_object = lambda obj, dry_run=False: applied.append(obj) or {"action": "created"}
    r = c.post("/api/apply", json={"yaml": ROUTE_DOC.format(n="r1", ns="team-b")},
               headers=writer(rsa_signer))
    assert r.status_code == 403 and r.json()["code"] == "write_forbidden"
    assert applied == []                   # nothing reached the (fake) cluster


def test_apply_runs_a_fresh_create_and_update_review(make, rsa_signer):
    kube = two_tenants()
    c = vis_client(make, rsa_signer, kube, env=ENV_WRITE)
    before = len(kube.sar_calls)
    r = c.post("/api/apply", json={"yaml": ROUTE_DOC.format(n="r1", ns="team-a")},
               headers=writer(rsa_signer))
    assert r.status_code == 200 and r.json()["results"][0]["action"] == "created"
    reviews = [s["spec"]["resourceAttributes"] for s in kube.sar_calls[before:]]
    assert {"verb": "create", "group": "gateway.networking.k8s.io", "resource": "httproutes",
            "namespace": "team-a"} in reviews
    assert {"verb": "update", "group": "gateway.networking.k8s.io", "resource": "httproutes",
            "namespace": "team-a"} in reviews


def test_write_review_runs_again_even_when_the_read_decision_is_cached(make, rsa_signer):
    """The refusal must not depend on the read cache having expired: a namespace the
    user cannot see is refused on every request, fresh review each time."""
    kube = two_tenants()
    c = vis_client(make, rsa_signer, kube, env=ENV_WRITE)
    h = writer(rsa_signer)
    c.get("/api/gateways", headers=h)      # read decision cached now
    before = len(kube.sar_calls)
    r = c.post("/api/apply", json={"yaml": ROUTE_DOC.format(n="r1", ns="team-b")}, headers=h)
    assert r.status_code == 403
    assert len(kube.sar_calls) > before    # a NEW review, not the cached decision


def test_delete_runs_a_fresh_delete_review(make, rsa_signer):
    kube = two_tenants()
    c = vis_client(make, rsa_signer, kube, env=ENV_WRITE)
    kube.deleted.append(("HTTPRoute", "web-a", "team-a"))
    r = c.delete("/api/object?kind=HTTPRoute&name=web-a&namespace=team-a",
                 headers=writer(rsa_signer))
    assert r.status_code == 200
    reviews = [s["spec"]["resourceAttributes"] for s in kube.sar_calls]
    assert {"verb": "delete", "group": "gateway.networking.k8s.io", "resource": "httproutes",
            "namespace": "team-a"} in reviews


def test_write_review_refusal_is_audited_not_answered(make, rsa_signer, caplog):
    import logging
    c = vis_client(make, rsa_signer, two_tenants(), env=ENV_WRITE)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        r = c.post("/api/apply", json={"yaml": ROUTE_DOC.format(n="r1", ns="team-b")},
                   headers=writer(rsa_signer))
    assert r.status_code == 403
    assert "team-b" not in r.text          # the reason is not disclosed to the caller
    lines = [json.loads(x.message.removeprefix("audit ")) for x in caplog.records
             if x.name == "gateway-api-ui.audit"]
    assert any(x.get("result") == "denied:access_review" and x.get("namespace") == "team-b"
               for x in lines)


def test_write_review_failure_fails_closed(make, rsa_signer):
    kube = two_tenants()

    def broken(spec):
        raise RuntimeError("apiserver unreachable")

    c = vis_client(make, rsa_signer, kube, env=ENV_WRITE, sar=broken)
    r = c.post("/api/apply", json={"yaml": ROUTE_DOC.format(n="r1", ns="team-a")},
               headers=writer(rsa_signer))
    assert r.status_code == 403 and r.json()["code"] == "write_forbidden"


def test_static_mode_refuses_cluster_scoped_writes(make, rsa_signer):
    """A namespace map cannot answer for GatewayClass: refuse without asking."""
    kube = two_tenants()
    env = {**ENV_STATIC, "WRITE_ENABLED": "true", "AUTH_WRITE_GROUPS": "ops"}
    c = vis_client(make, rsa_signer, kube, env=env, sar=None)
    gc_doc = "apiVersion: gateway.networking.k8s.io/v1\nkind: GatewayClass\n" \
             "metadata:\n  name: gc-new\nspec:\n  controllerName: example\n"
    r = c.post("/api/apply", json={"yaml": gc_doc}, headers=writer(rsa_signer))
    assert r.status_code == 403 and r.json()["code"] == "write_forbidden"
    assert kube.applied == []
    # a namespaced write inside the visible namespace still works (cached decision)
    r = c.post("/api/apply", json={"yaml": ROUTE_DOC.format(n="r1", ns="team-a")},
               headers=writer(rsa_signer))
    assert r.status_code == 200


def test_writes_in_all_mode_need_no_review(make):
    kube = two_tenants()
    make.kube = kube
    c = make.client({"WRITE_ENABLED": "true", "WRITE_ALLOW_UNAUTHENTICATED": "true"})
    r = c.post("/api/apply", json={"yaml": ROUTE_DOC.format(n="r1", ns="team-b")})
    assert r.status_code == 200
    assert kube.sar_calls == []


# ---------------------------------------------------------------------------
# /api/me carries the mode and the visible namespaces
# ---------------------------------------------------------------------------

def test_me_names_the_mode_and_the_visible_namespaces(make, rsa_signer):
    c = vis_client(make, rsa_signer, two_tenants())
    h = alice(rsa_signer)
    me = c.get("/api/me", headers=h).json()
    assert me["visibilityMode"] == "access-review"
    assert me["visibleNamespaces"] == ["team-a"]


def test_me_shows_null_namespaces_for_cluster_wide_access(make, rsa_signer):
    c = vis_client(make, rsa_signer, two_tenants(), sar=allow_cluster_wide)
    me = c.get("/api/me", headers=alice(rsa_signer)).json()
    assert me["visibleNamespaces"] is None       # null = whole cluster


def test_me_in_all_mode_has_no_namespace_list(make):
    kube = two_tenants()
    make.kube = kube
    c = make.client({})
    me = c.get("/api/me").json()
    assert me["visibilityMode"] == "all" and me["visibleNamespaces"] is None


def test_me_without_a_session_discloses_no_decision(make, rsa_signer):
    c = vis_client(make, rsa_signer, two_tenants())
    me = c.get("/api/me").json()
    assert me["visibilityMode"] == "access-review"   # a deployment setting, like authMode
    assert me["visibleNamespaces"] is None           # but never a decision nobody asked for
