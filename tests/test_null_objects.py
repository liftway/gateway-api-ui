"""Malformed objects (null where a dict or list belongs) must degrade, not crash.

A broken conversion webhook or proxy can deliver `metadata: null`, `spec: null` or
`listeners: null`; the views already tolerate every other null (rules, parents,
conditions). One malformed object must not turn the main views into a 500.
"""

import model

GW = {"metadata": {"name": "edge", "namespace": "team-a"},
      "spec": {"gatewayClassName": "eg", "listeners": [{"name": "http", "port": 80}]},
      "status": {"conditions": [{"type": "Accepted", "status": "True"}]}}

ROUTE = {"metadata": {"name": "web", "namespace": "team-a"},
         "spec": {"parentRefs": [{"name": "edge"}], "hostnames": ["a.example"],
                  "rules": [{"backendRefs": [{"name": "svc", "port": 80}]}]},
         "status": {"parents": [{"conditions": [{"type": "Accepted", "status": "True"}]}]}}


def test_views_tolerate_null_spec_metadata_and_list_fields():
    obj = {"metadata": None, "spec": None, "status": None}
    views = [model.route_view(obj, "http"), model.route_summary(obj, "http"),
             model.gateway_view(obj), model.gatewayclass_view(obj),
             model.policy_view(obj, "SecurityPolicy"),
             model.gateway_view({"metadata": {"name": "gw"},
                                 "spec": {"gatewayClassName": None, "listeners": None}})]
    assert all(isinstance(v, dict) and v["kind"] for v in views)


def test_api_survives_one_malformed_route(make):
    make.kube.list_gateway = lambda plural, namespace=None: \
        [ROUTE] if plural == "gateways" else [ROUTE, {**ROUTE, "spec": None}]
    c = make.client()
    for path in ("/api/routes", "/api/overview", "/api/graph", "/api/conflicts"):
        assert c.get(path).status_code == 200, path


def test_api_survives_one_malformed_gateway(make):
    make.kube.list_gateway = lambda plural, namespace=None: \
        [ROUTE] if plural == "httproutes" else [GW, {**GW, "spec": None}]
    c = make.client()
    for path in ("/api/gateways", "/api/overview", "/api/graph", "/api/conflicts"):
        assert c.get(path).status_code == 200, path
