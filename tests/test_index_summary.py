"""The ⌘K index wants four fields per object, not the full route view.

/api/index builds name, namespace, kind and health for every object in the
cluster. For routes it used model.route_view — the heaviest shaping there is
(per-rule matches, filters, matchSpecs, full backendRefs) — where the slim
route_summary carries the same four fields at a fraction of the work.
"""

from __future__ import annotations

import model
from conftest import bearer
from fakes import FakeJwks, FakeKube


def gw(name, ns):
    return {"metadata": {"name": name, "namespace": ns, "uid": f"u-{name}"},
            "spec": {"gatewayClassName": "eg",
                     "listeners": [{"name": "http", "port": 80, "protocol": "HTTP",
                                    "allowedRoutes": {"namespaces": {"from": "All"}}}]},
            "status": {"conditions": [{"type": "Accepted", "status": "True"}]}}


def route(name, ns, parent):
    return {"metadata": {"name": name, "namespace": ns},
            "spec": {"parentRefs": [{"name": parent}],
                     "hostnames": ["shop.example"],
                     "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": "/"}}],
                                "filters": [{"type": "RequestHeaderModifier",
                                             "requestHeaderModifier": {"set": [
                                                 {"name": "x-a", "value": "b"}]}}],
                                "backendRefs": [{"name": "svc", "port": 80}]}]},
            "status": {"parents": [{"controllerName": "gateway.envoyproxy.io/gatewayclass-controller",
                                    "conditions": [{"type": "Accepted", "status": "True"}]}]}}


def test_index_shapes_routes_slimly(make, rsa_signer, monkeypatch):
    kube = FakeKube()
    kube.gateways = [gw("gw-a", "team-a")]
    kube.routes = [route("web-a", "team-a", "gw-a"), route("web-b", "team-a", "gw-a")]
    make.jwks = FakeJwks(rsa_signer)
    make.kube = kube
    c = make.client()

    views = {"n": 0}
    original = model.route_view

    def counting(obj, rtype):
        views["n"] += 1
        return original(obj, rtype)

    monkeypatch.setattr(model, "route_view", counting)

    r = c.get("/api/index", headers=bearer(rsa_signer.token({"sub": "alice"})))
    assert r.status_code == 200
    assert views["n"] == 0, f"/api/index shaped {views['n']} full route views for 4 fields"

    items = r.json()["items"]
    routes = [i for i in items if i["kind"] == "HTTPRoute"]
    assert [(i["name"], i["namespace"]) for i in routes] == [
        ("web-a", "team-a"), ("web-b", "team-a")]
    assert all(i["health"] for i in routes)
