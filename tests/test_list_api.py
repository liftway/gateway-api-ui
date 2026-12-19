"""Server-side status filter, sort, counts for the list endpoints."""

import pytest


def cond(t, s):
    return {"type": t, "status": s}


OKC = [cond("Accepted", "True"), cond("ResolvedRefs", "True")]
ERRC = [cond("Accepted", "True"), cond("ResolvedRefs", "False")]
WARNC = [*OKC, cond("BackendsAvailable", "False")]
UNKC = [cond("Accepted", "Unknown")]


def route(name, ns, conds, created):
    parents = [{"conditions": conds}] if conds is not None else []
    return {"metadata": {"name": name, "namespace": ns, "creationTimestamp": created},
            "spec": {"parentRefs": [{"name": "gw"}], "hostnames": [f"{name}.example"]},
            "status": {"parents": parents}}


ROUTES = [
    route("b-ok", "shop", OKC, "2026-01-02T00:00:00Z"),
    route("a-err", "shop", ERRC, "2026-01-05T00:00:00Z"),
    route("c-warn", "pay", WARNC, "2026-01-03T00:00:00Z"),
    route("d-unk", "pay", UNKC, "2026-01-04T00:00:00Z"),
    route("e-err", "pay", ERRC, "2026-01-01T00:00:00Z"),
    route("f-none", "app", None, None),
]


@pytest.fixture
def client(make):
    make.kube.list_gateway = lambda plural, namespace=None: [
        r for r in (ROUTES if plural == "httproutes" else [])
        if namespace in (None, r["metadata"]["namespace"])]
    return make.client()


def names(r):
    return [i["name"] for i in r.json()["items"]]


def test_default_order_and_new_fields_unchanged(client):
    r = client.get("/api/routes").json()
    assert [i["name"] for i in r["items"]] == ["f-none", "c-warn", "d-unk", "e-err", "a-err", "b-ok"]
    assert r["total"] == 6 and r["offset"] == 0 and r["limit"] == 100 and r["hasMore"] is False
    assert r["counts"] == {"all": 6, "error": 2, "warn": 1, "unknown": 2, "ok": 1}
    first = next(i for i in r["items"] if i["name"] == "a-err")
    assert first["health"] == "error" and first["createdAt"] == "2026-01-05T00:00:00Z"


@pytest.mark.parametrize("query,expected", [
    ("status=error", ["e-err", "a-err"]),
    ("status=error,warn", ["c-warn", "e-err", "a-err"]),
    ("status=error&status=warn", ["c-warn", "e-err", "a-err"]),
    ("status=warn,unknown&status=ok", ["f-none", "c-warn", "d-unk", "b-ok"]),
    ("status=ERROR", ["e-err", "a-err"]),
    ("status=", ["f-none", "c-warn", "d-unk", "e-err", "a-err", "b-ok"]),
])
def test_status_filter(client, query, expected):
    assert names(client.get(f"/api/routes?{query}")) == expected


def test_counts_ignore_the_status_filter_but_follow_the_other_filters(client):
    all_ = client.get("/api/routes").json()["counts"]
    only = client.get("/api/routes?status=error").json()
    assert only["counts"] == all_ and only["total"] == 2
    pay = client.get("/api/routes?namespace=pay&status=ok").json()
    assert pay["counts"] == {"all": 3, "error": 1, "warn": 1, "unknown": 1, "ok": 0}
    assert pay["total"] == 0 and pay["items"] == []
    q = client.get("/api/routes?q=err&status=warn").json()
    assert q["counts"] == {"all": 2, "error": 2, "warn": 0, "unknown": 0, "ok": 0} and q["total"] == 0
    t = client.get("/api/routes?type=grpc").json()
    assert t["counts"]["all"] == 0 and t["total"] == 0


@pytest.mark.parametrize("sort,order,expected", [
    ("name", "asc", ["a-err", "b-ok", "c-warn", "d-unk", "e-err", "f-none"]),
    ("name", "desc", ["f-none", "e-err", "d-unk", "c-warn", "b-ok", "a-err"]),
    ("namespace", "asc", ["f-none", "c-warn", "d-unk", "e-err", "a-err", "b-ok"]),
    ("namespace", "desc", ["a-err", "b-ok", "c-warn", "d-unk", "e-err", "f-none"]),
    ("status", "asc", ["e-err", "a-err", "c-warn", "f-none", "d-unk", "b-ok"]),
    ("status", "desc", ["b-ok", "f-none", "d-unk", "c-warn", "e-err", "a-err"]),
    ("age", "asc", ["a-err", "d-unk", "c-warn", "b-ok", "e-err", "f-none"]),     # youngest first, undated last
    ("age", "desc", ["e-err", "b-ok", "c-warn", "d-unk", "a-err", "f-none"]),    # oldest first, undated last
])
def test_sort_orders(client, sort, order, expected):
    assert names(client.get(f"/api/routes?sort={sort}&order={order}")) == expected


def test_status_sort_is_error_warn_unknown_ok_then_namespace_name(client):
    got = [(i["health"], i["namespace"], i["name"]) for i in client.get("/api/routes?sort=status").json()["items"]]
    assert got == [("error", "pay", "e-err"), ("error", "shop", "a-err"), ("warn", "pay", "c-warn"),
                   ("unknown", "app", "f-none"), ("unknown", "pay", "d-unk"), ("ok", "shop", "b-ok")]


def test_sort_is_stable_for_equal_keys(client):
    # equal primary key: namespace/name order is kept, also when descending
    r = client.get("/api/routes?sort=status&order=desc&status=error")
    assert names(r) == ["e-err", "a-err"]


def test_filter_then_paginate(client):
    p1 = client.get("/api/routes?status=error,warn&sort=status&limit=2&offset=0").json()
    p2 = client.get("/api/routes?status=error,warn&sort=status&limit=2&offset=2").json()
    assert [i["name"] for i in p1["items"]] == ["e-err", "a-err"]
    assert [i["name"] for i in p2["items"]] == ["c-warn"]
    assert p1["total"] == p2["total"] == 3 and p1["hasMore"] is True and p2["hasMore"] is False
    assert p1["counts"]["all"] == 6
    assert client.get("/api/routes?status=error&offset=5").json()["items"] == []


@pytest.mark.parametrize("query", ["status=bad", "status=error,bogus", "sort=colour", "order=sideways",
                                   "sort=name&order=ASC", "status=error%20warn"])
def test_invalid_values_are_400_with_stable_shape(client, query):
    r = client.get(f"/api/routes?{query}")
    assert r.status_code == 400 and r.json() == {"detail": f"invalid {r.json()['detail'].split()[-1]}",
                                                 "code": "invalid_parameter"}


def test_other_list_endpoints(make):
    gw = {"metadata": {"name": "edge", "namespace": "gw-system", "creationTimestamp": "2026-02-01T00:00:00Z"},
          "spec": {"gatewayClassName": "c", "listeners": []},
          "status": {"conditions": [cond("Accepted", "True"), cond("Programmed", "False")]}}
    gw2 = {"metadata": {"name": "internal", "namespace": "gw-system", "creationTimestamp": "2026-03-01T00:00:00Z"},
           "spec": {"gatewayClassName": "c", "listeners": []},
           "status": {"conditions": [cond("Accepted", "True"), cond("Programmed", "True")]}}
    cls = [{"metadata": {"name": n, "creationTimestamp": t}, "spec": {"controllerName": "x"},
            "status": {"conditions": [cond("Accepted", a)]}}
           for n, t, a in [("envoy", "2026-01-01T00:00:00Z", "True"), ("orphan", "2026-01-02T00:00:00Z", "Unknown")]]
    make.kube.list_gateway = lambda plural, namespace=None: {"gateways": [gw, gw2], "gatewayclasses": cls}.get(plural, [])
    pol = {"metadata": {"name": "p1", "namespace": "n", "creationTimestamp": "2026-04-01T00:00:00Z"}, "spec": {},
           "status": {"ancestors": [{"conditions": [cond("Accepted", "False")]}]}}
    make.kube.list_kind = lambda kind, namespace=None: [pol] if kind == "SecurityPolicy" else []
    c = make.client()

    g = c.get("/api/gateways").json()
    assert [i["name"] for i in g["items"]] == ["edge", "internal"] and "limit" not in g   # no pagination by default
    assert g["counts"] == {"all": 2, "error": 1, "warn": 0, "unknown": 0, "ok": 1} and g["total"] == 2
    assert g["items"][0]["createdAt"] == "2026-02-01T00:00:00Z"
    assert [i["name"] for i in c.get("/api/gateways?status=ok").json()["items"]] == ["internal"]
    assert c.get("/api/gateways?status=ok").json()["counts"]["all"] == 2
    assert [i["name"] for i in c.get("/api/gateways?sort=age").json()["items"]] == ["internal", "edge"]
    assert [i["name"] for i in c.get("/api/gateways?q=INTERN").json()["items"]] == ["internal"]
    assert [i["name"] for i in c.get("/api/gateways?q=gw-sys&sort=status").json()["items"]] == ["edge", "internal"]
    paged = c.get("/api/gateways?limit=1&offset=1").json()
    assert [i["name"] for i in paged["items"]] == ["internal"] and paged["hasMore"] is False and paged["total"] == 2

    k = c.get("/api/gatewayclasses?sort=status").json()
    assert [i["name"] for i in k["items"]] == ["orphan", "envoy"]
    assert k["counts"] == {"all": 2, "error": 0, "warn": 0, "unknown": 1, "ok": 1}
    assert [i["name"] for i in c.get("/api/gatewayclasses?status=unknown").json()["items"]] == ["orphan"]
    assert [i["name"] for i in c.get("/api/gatewayclasses?q=env").json()["items"]] == ["envoy"]
    assert c.get("/api/gatewayclasses").json()["items"][0]["createdAt"] == "2026-01-01T00:00:00Z"

    p = c.get("/api/policies?status=error").json()
    assert [i["name"] for i in p["items"]] == ["p1"] and p["counts"]["all"] == 1 and p["total"] == 1
    assert {"available", "anyAvailable"} <= set(p)
    assert c.get("/api/policies?status=ok").json()["items"] == []
    assert p["items"][0]["createdAt"] == "2026-04-01T00:00:00Z"


@pytest.mark.parametrize("path", ["/api/gateways", "/api/gatewayclasses", "/api/policies"])
def test_other_endpoints_validate_too(client, path):
    for q in ("status=nope", "sort=bad", "order=up", "limit=0", "limit=5000"):
        assert client.get(f"{path}?{q}").status_code in (400, 422), (path, q)
    assert client.get(f"{path}?status=nope").json()["code"] == "invalid_parameter"


def test_list_endpoints_stay_behind_authorization(make):
    c = make.client({"AUTH_ENABLED": "true"})
    for path in ("/api/routes?status=error", "/api/gateways", "/api/gatewayclasses", "/api/policies"):
        assert c.get(path).status_code == 401


def test_no_extra_apiserver_calls(client, make):
    calls = []
    orig = make.kube.list_gateway
    make.kube.list_gateway = lambda plural, namespace=None: calls.append(plural) or orig(plural, namespace)
    client.get("/api/routes?status=error,warn&sort=age&order=desc")
    # one cached read per kind, plus the Gateways and HTTP/GRPC routes again for the conflict badge (#18)
    assert sorted(calls) == ["gateways", "grpcroutes", "grpcroutes", "httproutes", "httproutes", "tcproutes", "tlsroutes"]
