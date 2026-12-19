"""GET /api/trace: validation, limits, authorization and the response shape."""

import pytest
import request_tester as rt
from conftest import JWT_ENV, bearer

OK = {"host": "a.example", "path": "/"}


def test_trace_answers_from_the_cached_objects(make):
    r = make.client().get("/api/trace", params={**OK, "header": ["X-A: 1", "X-B: 2"]})
    assert r.status_code == 200
    body = r.json()
    assert body["outcome"] == "matched" and body["specVersion"] == rt.SPEC_VERSION
    assert body["request"]["headers"] == [["X-A", "1"], ["X-B", "2"]]
    gw = body["gateways"][0]
    assert gw["listeners"][0]["verdict"] == "candidate"
    w = gw["winner"]
    assert w["route"]["name"] == "web" and w["listener"]["name"] == "http"
    assert w["backends"][0]["name"] == "svc" and w["backends"][0]["readyEndpoints"] == 1
    assert w["backends"][0]["weight"] == 1 and w["backends"][0]["share"] == 100.0
    assert any(rr["verdict"] == "winner" for rr in gw["routes"])


def test_trace_never_writes_or_sends_anything(make):
    c = make.client()
    c.get("/api/trace", params=OK)
    assert make.kube.applied == [] and make.kube.deleted == [] and make.kube.invalidations == 0


def test_defaults_and_port_in_host_header_are_ignored(make):
    r = make.client().get("/api/trace", params={"host": "A.Example:8443"}).json()
    assert r["request"]["host"] == "a.example" and r["request"]["method"] == "GET"
    assert r["request"]["scheme"] == "http" and r["request"]["port"] is None


def test_no_listener_and_no_route_outcomes(make):
    c = make.client()
    assert c.get("/api/trace", params={**OK, "scheme": "https"}).json()["outcome"] == "no_listener"
    assert c.get("/api/trace", params={**OK, "port": 81}).json()["outcome"] == "no_listener"
    assert c.get("/api/trace", params={"host": "other.example"}).json()["outcome"] == "no_route"
    assert c.get("/api/trace", params={**OK, "path": "/x"}).json()["outcome"] == "matched"  # rule has no matches


@pytest.mark.parametrize("params,param", [
    ({"host": ""}, "host"), ({"host": "bad host"}, "host"), ({"host": "a" * 300}, "host"),
    ({"host": "a.example;drop"}, "host"), ({"host": "a.example/x"}, "host"),
    ({**OK, "path": "nope"}, "path"), ({**OK, "path": "/a b"}, "path"), ({**OK, "path": "/" + "a" * 2100}, "path"),
    ({**OK, "path": "/a\nb"}, "path"), ({**OK, "path": "/a#x"}, "path"),
    ({**OK, "method": "BREW"}, "method"), ({**OK, "method": "x" * 40}, "method"),
    ({**OK, "scheme": "gopher"}, "scheme"),
    ({**OK, "port": "0"}, "port"), ({**OK, "port": "70000"}, "port"), ({**OK, "port": "http"}, "port"),
    ({**OK, "header": "no-colon"}, "header"), ({**OK, "header": "bad name: x"}, "header"),
    ({**OK, "header": "X: " + "v" * 1100}, "header"), ({**OK, "header": "X: a\x01b"}, "header"),
    ({**OK, "header": [f"H{i}: v" for i in range(21)]}, "header"),
])
def test_invalid_input_is_a_400_naming_the_parameter(make, params, param):
    r = make.client().get("/api/trace", params=params)
    assert r.status_code == 400, r.text
    assert r.json() == {"detail": f"invalid {param}", "code": "invalid_parameter"}


def test_host_is_required(make):
    r = make.client().get("/api/trace")
    assert r.status_code == 400 and r.json()["detail"] == "invalid host"


def test_header_limit_is_exactly_twenty(make):
    c = make.client()
    assert c.get("/api/trace", params={**OK, "header": [f"H{i}: v" for i in range(20)]}).status_code == 200
    assert c.get("/api/trace", params={**OK, "header": [f"H{i}: v" for i in range(21)]}).status_code == 400


def test_regex_work_is_bounded_on_the_endpoint(make):
    evil = {"metadata": {"name": "evil", "namespace": "team-a", "creationTimestamp": "2026-01-01T00:00:00Z"},
            "spec": {"parentRefs": [{"name": "gw"}], "hostnames": ["a.example"],
                     "rules": [{"matches": [{"path": {"type": "RegularExpression", "value": "/(a+)+$"}}],
                                "backendRefs": [{"name": "svc", "port": 80}]}]}}
    orig = make.kube.list_gateway
    make.kube.list_gateway = lambda plural, namespace=None: (
        [evil] if plural == "httproutes" else orig(plural, namespace))
    r = make.client().get("/api/trace", params={"host": "a.example", "path": "/" + "a" * 40 + "b"})
    assert r.status_code == 200
    body = r.json()
    assert body["outcome"] == "no_rule" and body["approximate"] is True


def test_policies_are_listed_from_the_cache(make):
    pol = {"metadata": {"name": "sec", "namespace": "team-a"},
           "spec": {"targetRefs": [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": "web"}]}}
    make.kube.list_kind = lambda kind, namespace=None: [pol] if kind == "SecurityPolicy" else []
    w = make.client().get("/api/trace", params=OK).json()["gateways"][0]["winner"]
    assert [(p["kind"], p["name"], p["scope"]) for p in w["policies"]] == [("SecurityPolicy", "sec", "route")]


def test_trace_requires_authentication_like_the_other_endpoints(make, rsa_signer):
    from fakes import FakeJwks
    make.jwks = FakeJwks(rsa_signer)
    c = make.client(JWT_ENV)
    assert c.get("/api/trace", params=OK).status_code == 401
    assert c.get("/api/trace", params=OK, headers=bearer("garbage")).status_code == 401
    assert c.get("/api/trace", params=OK, headers=bearer(rsa_signer.token())).status_code == 200


def test_trace_respects_group_authorization(make):
    c = make.client({"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers"})
    assert c.get("/api/trace", params=OK, headers={"X-Auth-Request-User": "s", "X-Auth-Request-Groups": "x"}).status_code == 403
    assert c.get("/api/trace", params=OK, headers={"X-Auth-Request-User": "a", "X-Auth-Request-Groups": "readers"}).status_code == 200


def test_unreadable_namespaces_are_reported(make):
    make.kube.namespace_labels = lambda: None
    notes = make.client().get("/api/trace", params=OK).json()["notes"]
    assert any("not readable" in n for n in notes)


def test_kube_down_is_a_503(make):
    def boom():
        raise RuntimeError("no cluster")
    make.kube = None
    from app import create_app
    from fastapi.testclient import TestClient
    from settings import Settings
    app = create_app(Settings.from_env({}), kube_factory=boom)
    assert TestClient(app).get("/api/trace", params=OK).status_code == 503
