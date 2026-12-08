import pytest

BAD = ["UPPER", "a b", "a/b", "../x", "-x", "x-", "a" * 300, "x;y", "a\nb", "%00", 'x"y', "x}y"]


@pytest.mark.parametrize("bad", BAD)
@pytest.mark.parametrize("path,param", [
    ("/api/object", "name"), ("/api/object", "namespace"), ("/api/related", "name"),
    ("/api/related", "namespace"), ("/api/services", "namespace"), ("/api/metrics/route", "name"),
    ("/api/metrics/route", "namespace"), ("/api/metrics/routes", "namespace"),
    ("/api/gateways", "namespace"), ("/api/routes", "namespace"), ("/api/overview", "namespace"),
])
def test_bad_names_rejected(make, path, param, bad):
    params = {"kind": "HTTPRoute", "name": "web", "namespace": "team-a", param: bad}
    r = make.client().get(path, params=params)
    assert r.status_code == 400, (path, param, bad)
    assert r.json()["code"] == "invalid_parameter"


@pytest.mark.parametrize("bad", ["Http Route", "a/b", "x" * 100, "1x", "../x", "kind;drop"])
def test_bad_kind_rejected(make, bad):
    c = make.client()
    for path in ("/api/object", "/api/related"):
        assert c.get(path, params={"kind": bad, "name": "web", "namespace": "n"}).status_code == 400


def test_unknown_but_well_formed_kind(make):
    r = make.client().get("/api/object", params={"kind": "Pod", "name": "x", "namespace": "n"})
    assert r.status_code == 400 and r.json()["code"] == "unsupported_kind"


def test_delete_validates_before_acting(make):
    c = make.client({"WRITE_ENABLED": "true", "WRITE_ALLOW_UNAUTHENTICATED": "true"})
    assert c.delete("/api/object", params={"kind": "HTTPRoute", "name": "../x", "namespace": "n"}).status_code == 400
    assert c.delete("/api/object", params={"kind": "Pod", "name": "x", "namespace": "n"}).status_code == 400
    assert make.kube.deleted == []


def test_valid_names_and_all_namespace(make):
    c = make.client()
    assert c.get("/api/gateways", params={"namespace": "all"}).status_code == 200
    assert c.get("/api/gateways", params={"namespace": "team-a"}).status_code == 200
    assert c.get("/api/object", params={"kind": "HTTPRoute", "name": "web", "namespace": "team-a"}).status_code == 200


def test_keys_parameter_validated(make):
    c = make.client()
    assert c.get("/api/metrics/routes", params={"keys": 'a/b",x=~"'}).status_code == 400
    assert c.get("/api/metrics/routes", params={"keys": "team-a/web,team-a/api"}).status_code == 200


def test_metrics_key_cannot_break_out_of_selector(make, monkeypatch):
    import prom
    monkeypatch.setenv("PROMETHEUS_URL", "http://prom.invalid:9090")
    called = []
    monkeypatch.setattr(prom, "route_metrics", lambda keys=None: called.append(keys) or {})
    assert make.client().get("/api/metrics/route", params={"namespace": 'a"}', "name": "x"}).status_code == 400
    assert called == []


def test_raw_object_drops_managed_fields_and_last_applied(make):
    r = make.client().get("/api/object", params={"kind": "HTTPRoute", "name": "web", "namespace": "team-a"})
    meta = r.json()["raw"]["metadata"]
    assert "managedFields" not in meta
    assert meta["annotations"] == {"keep": "me"}
    assert "last-applied" not in r.json()["yaml"] and "secret" not in r.json()["yaml"]
    # the cached object itself is not mutated
    assert "managedFields" in make.kube.list_kind("HTTPRoute")[0]["metadata"]


def test_not_found_does_not_echo_input(make):
    r = make.client().get("/api/object", params={"kind": "HTTPRoute", "name": "nope", "namespace": "team-a"})
    assert r.status_code == 404 and "nope" not in r.text


def test_query_search_is_bounded(make):
    assert make.client().get("/api/routes", params={"q": "x" * 500}).status_code == 422


def test_docs_disabled_by_default(make):
    c = make.client()
    for path in ("/api/docs", "/api/openapi.json", "/api/redoc", "/docs", "/openapi.json"):
        assert c.get(path).status_code == 404, path


def test_docs_can_be_enabled(make):
    c = make.client({"API_DOCS_ENABLED": "true"})
    assert c.get("/api/openapi.json").status_code == 200
    assert c.get("/api/docs").status_code == 200


def test_refresh_is_rate_limited(make):
    c = make.client()
    a = c.post("/api/refresh").json()
    b = c.post("/api/refresh").json()
    assert a == {"status": "ok", "invalidated": True}
    assert b == {"status": "ok", "invalidated": False}
    assert make.kube.invalidations == 1
