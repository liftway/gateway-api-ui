"""GET /api/conflicts and the findings folded into overview, routes and object detail."""

import pytest
from conftest import JWT_ENV, bearer
from fakes import GW

GW_EXTRA = {"metadata": {"name": "gw2", "namespace": "team-a"},
            "spec": {"gatewayClassName": "eg", "listeners": [
                {"name": "a", "port": 80, "protocol": "HTTP", "hostname": "x.example.com"},
                {"name": "b", "port": 80, "protocol": "HTTP", "hostname": "x.example.com"}]},
            "status": {"conditions": [{"type": "Accepted", "status": "True"}, {"type": "Programmed", "status": "True"}]}}


def mkroute(name, ns, created, path="/api"):
    return {"metadata": {"name": name, "namespace": ns, "creationTimestamp": created},
            "spec": {"parentRefs": [{"name": "gw"}], "hostnames": ["a.example"],
                     "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": path}}],
                                "backendRefs": [{"name": "svc", "port": 80}]}]},
            "status": {"parents": [{"controllerName": "c", "conditions": [{"type": "Accepted", "status": "True"}]}]}}


OLD, NEW = mkroute("old", "team-a", "2026-01-01T00:00:00Z"), mkroute("new", "team-a", "2026-02-01T00:00:00Z")


@pytest.fixture
def conflicting(make):
    orig = make.kube.list_gateway
    make.kube.list_gateway = lambda plural, namespace=None: (
        [o for o in [OLD, NEW] if namespace in (None, o["metadata"]["namespace"])] if plural == "httproutes"
        else ([GW, GW_EXTRA] if plural == "gateways" and namespace is None else orig(plural, namespace)))
    kinds = {"HTTPRoute": [OLD, NEW], "Gateway": [GW, GW_EXTRA]}
    make.kube.list_kind = lambda kind, namespace=None: [
        o for o in kinds.get(kind, []) if namespace in (None, o["metadata"].get("namespace"))]
    return make


def test_conflicts_endpoint_lists_findings(conflicting):
    r = conflicting.client().get("/api/conflicts")
    assert r.status_code == 200
    body = r.json()
    assert body["counts"]["byType"] == {"listener_overlap": 1, "identical_match": 1}
    f = next(x for x in body["findings"] if x["type"] == "identical_match")
    assert {o["role"]: o["name"] for o in f["objects"]} == {"winner": "old", "loser": "new"}
    assert f["id"].startswith("identical-match-") and f["severity"] == "warn"
    assert body["limits"]["maxRoutesPerListener"] == 2000 and "types" in body


def test_no_conflicts_in_the_default_fixture(make):
    body = make.client().get("/api/conflicts").json()
    assert body["findings"] == [] and body["counts"] == {"total": 0, "byType": {}, "bySeverity": {"warn": 0, "info": 0}}


def test_type_and_namespace_filters(conflicting):
    c = conflicting.client()
    assert [f["type"] for f in c.get("/api/conflicts", params={"type": "identical_match"}).json()["findings"]] == ["identical_match"]
    assert c.get("/api/conflicts", params={"namespace": "elsewhere"}).json()["findings"] == []
    assert c.get("/api/conflicts", params={"namespace": "all"}).json()["counts"]["total"] == 2


@pytest.mark.parametrize("params", [{"type": "nope"}, {"type": "x" * 41}, {"namespace": "Bad Ns"}])
def test_invalid_parameters_are_400(conflicting, params):
    r = conflicting.client().get("/api/conflicts", params=params)
    assert r.status_code in (400, 422) and (r.status_code == 422 or r.json()["code"] == "invalid_parameter")


def test_overview_folds_findings_into_problems_as_warn(conflicting):
    body = conflicting.client().get("/api/overview").json()
    new = next(p for p in body["problems"] if p["name"] == "new")
    assert new["health"] == "warn" and new["kind"] == "HTTPRoute"
    assert new["reasons"] == ["Conflict: IdenticalMatch"]
    d = new["details"][0]
    assert d["reason"] == "IdenticalMatch" and "old" in d["message"] and d["findingId"].startswith("identical-match-")
    gw2 = next(p for p in body["problems"] if p["name"] == "gw2")
    assert gw2["details"][0]["reason"] in ("ListenerConflict", "ListenerOverlap")
    assert body["conflicts"]["total"] == 2 and body["conflicts"]["truncated"] == 0
    # the winner is named too, and counts are unchanged by the findings
    assert any(p["name"] == "old" for p in body["problems"]) and body["health"]["routes"]["ok"] == 2


def test_overview_conflicts_respect_the_namespace_filter(conflicting):
    body = conflicting.client().get("/api/overview", params={"namespace": "team-a"}).json()
    assert {p["name"] for p in body["problems"]} >= {"new", "old"}
    other = conflicting.client().get("/api/overview", params={"namespace": "elsewhere"}).json()
    assert not any(p.get("details") and p["details"][0].get("findingId") for p in other["problems"])


def test_conflict_details_are_appended_to_an_existing_problem(conflicting):
    NEW["status"] = {"parents": [{"controllerName": "c", "conditions": [{"type": "Accepted", "status": "False", "reason": "NoMatchingParent"}]}]}
    try:
        body = conflicting.client().get("/api/overview").json()
    finally:
        NEW["status"] = mkroute("new", "team-a", "x")["status"]
    new = next(p for p in body["problems"] if p["name"] == "new")
    assert new["health"] == "error" and [d["reason"] for d in new["details"]] == ["NoMatchingParent", "IdenticalMatch"]


def test_routes_list_carries_a_conflict_count(conflicting):
    items = {i["name"]: i for i in conflicting.client().get("/api/routes").json()["items"]}
    assert items["new"]["conflicts"] == 1 and items["old"]["conflicts"] == 1


def test_object_detail_names_the_other_object(conflicting):
    c = conflicting.client()
    r = c.get("/api/object", params={"kind": "HTTPRoute", "name": "new", "namespace": "team-a"}).json()
    (f,) = r["conflicts"]
    assert f["self"][0]["role"] == "loser" and f["others"][0]["name"] == "old" and f["tester"]["host"] == "a.example"
    gw = c.get("/api/object", params={"kind": "Gateway", "name": "gw2", "namespace": "team-a"}).json()
    assert gw["conflicts"][0]["type"] == "listener_overlap"
    other = c.get("/api/object", params={"kind": "Gateway", "name": "gw", "namespace": "team-a"}).json()
    assert other["conflicts"] == []


def test_analysis_is_memoised_on_the_cached_lists(make):
    calls = []
    import conflicts as cf
    real = cf.analyze
    cf.analyze = lambda *a, **k: (calls.append(1), real(*a, **k))[1]
    try:
        gws, routes, labels = [GW], [], {"team-a": {}}
        make.kube.list_gateway = lambda plural, namespace=None: gws if plural == "gateways" else routes
        make.kube.namespace_labels = lambda: labels
        c = make.client()
        for path in ("/api/conflicts", "/api/conflicts", "/api/routes"):
            c.get(path)
        assert len(calls) == 1
        routes = []  # the client replaced its cached list: analyse again
        c.get("/api/conflicts")
        assert len(calls) == 2
    finally:
        cf.analyze = real


def test_conflicts_never_write(conflicting):
    conflicting.client().get("/api/conflicts")
    assert conflicting.kube.applied == [] and conflicting.kube.deleted == [] and conflicting.kube.invalidations == 0


def test_conflicts_require_authentication_like_the_other_endpoints(make, rsa_signer):
    from fakes import FakeJwks
    make.jwks = FakeJwks(rsa_signer)
    c = make.client(JWT_ENV)
    assert c.get("/api/conflicts").status_code == 401
    assert c.get("/api/conflicts", headers=bearer(rsa_signer.token())).status_code == 200


def test_conflicts_respect_group_authorization(make):
    c = make.client({"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers"})
    assert c.get("/api/conflicts", headers={"X-Auth-Request-User": "s", "X-Auth-Request-Groups": "x"}).status_code == 403
    assert c.get("/api/conflicts", headers={"X-Auth-Request-User": "a", "X-Auth-Request-Groups": "readers"}).status_code == 200


def test_kube_down_is_a_503(make):
    from app import create_app
    from fastapi.testclient import TestClient
    from settings import Settings

    def boom():
        raise RuntimeError("no cluster")
    assert TestClient(create_app(Settings.from_env({}), kube_factory=boom)).get("/api/conflicts").status_code == 503


GW_WILD = {"metadata": {"name": "gw3", "namespace": "team-a"},
           "spec": {"gatewayClassName": "eg", "listeners": [
               {"name": "wild", "port": 81, "protocol": "HTTP", "hostname": "*.example.com"},
               {"name": "exact", "port": 81, "protocol": "HTTP", "hostname": "a.example.com"}]},
           "status": {"conditions": [{"type": "Accepted", "status": "True"}, {"type": "Programmed", "status": "True"}]}}


def test_allowed_overlap_is_info_and_not_a_problem(make):
    orig = make.kube.list_gateway
    make.kube.list_gateway = lambda plural, namespace=None: [GW, GW_WILD] if plural == "gateways" else orig(plural, namespace)
    make.kube.list_kind = lambda kind, namespace=None: [GW_WILD] if kind == "Gateway" else []
    c = make.client()
    body = c.get("/api/conflicts").json()
    (f,) = body["findings"]
    assert f["severity"] == "info" and f["conflict"] is False
    assert body["counts"]["bySeverity"] == {"warn": 0, "info": 1}
    ov = c.get("/api/overview").json()
    assert not any(p["name"] == "gw3" for p in ov["problems"])
    assert ov["conflicts"]["total"] == 0 and ov["conflicts"]["info"] == 1
    # the detail panel still shows it, the list badges do not count it
    d = c.get("/api/object", params={"kind": "Gateway", "name": "gw3", "namespace": "team-a"}).json()
    assert d["conflicts"][0]["severity"] == "info"


def test_overlap_the_controller_calls_a_conflict_stays_warn(make):
    g = {**GW_WILD, "status": {**GW_WILD["status"], "listeners": [
        {"name": "exact", "attachedRoutes": 0, "conditions": [{"type": "Conflicted", "status": "True", "reason": "HostnameConflict"}]}]}}
    orig = make.kube.list_gateway
    make.kube.list_gateway = lambda plural, namespace=None: [g] if plural == "gateways" else orig(plural, namespace)
    (f,) = make.client().get("/api/conflicts").json()["findings"]
    assert f["severity"] == "warn" and f["controller"]["agreement"] == "controller_only"
    assert any(p["name"] == "gw3" for p in make.client().get("/api/overview").json()["problems"])
