"""Health roll-up, with fixtures stripped down from real objects of the dev cluster."""

import model
from fakes import GW, FakeKube


def cond(type_, status, reason="", message=""):
    return {"type": type_, "status": status, "reason": reason, "message": message}


def listener(name, *conds):
    return {"name": name, "attachedRoutes": 1, "conditions": list(conds)}


# Gateway "edge": HTTPS listener references a Secret that does not exist.
EDGE = {
    "metadata": {"name": "edge", "namespace": "gateway-system"},
    "spec": {"gatewayClassName": "envoy", "listeners": [
        {"name": "http", "port": 80, "protocol": "HTTP"},
        {"name": "https", "port": 443, "protocol": "HTTPS", "hostname": "*.example.com"}]},
    "status": {
        "conditions": [cond("Accepted", "True", "Accepted"), cond("Programmed", "True", "Programmed")],
        "listeners": [
            {"name": "http", "attachedRoutes": 5, "conditions": [
                cond("Programmed", "True"), cond("Accepted", "True"), cond("ResolvedRefs", "True")]},
            {"name": "https", "attachedRoutes": 6, "conditions": [
                cond("ResolvedRefs", "False", "InvalidCertificateRef",
                     "No valid secrets exist: Secret gateway-system/example-com-tls does not exist."),
                cond("Accepted", "True", "Accepted"),
                cond("Programmed", "False", "Invalid", "Listener is invalid, see other Conditions for details.")]},
        ]},
}

# Gateway "legacy": its GatewayClass is claimed by no controller.
LEGACY = {
    "metadata": {"name": "legacy", "namespace": "gateway-system"},
    "spec": {"gatewayClassName": "orphan-class", "listeners": [{"name": "http", "port": 80, "protocol": "HTTP"}]},
    "status": {"conditions": [cond("Accepted", "Unknown", "Pending", "Waiting for controller"),
                              cond("Programmed", "Unknown", "Pending", "Waiting for controller")]},
}

ORPHAN_CLASS = {
    "metadata": {"name": "orphan-class"},
    "spec": {"controllerName": "example.net/missing-controller"},
    "status": {"conditions": [cond("Accepted", "Unknown", "Pending", "Waiting for controller")]},
}


def route(*parents):
    return {"metadata": {"name": "r", "namespace": "n"}, "spec": {"parentRefs": [{"name": "gw"}]},
            "status": {"parents": [{"conditions": list(p)} for p in parents]}}


OK = [cond("Accepted", "True"), cond("ResolvedRefs", "True")]


def test_edge_listener_failures_are_surfaced():
    v = model.gateway_view(EDGE)
    assert v["health"] == "error"
    assert [c["type"] for c in v["conditions"]] == ["Accepted", "Programmed"]   # unchanged shape
    lc = v["listenerConditions"]
    assert {(c["listener"], c["type"], c["reason"]) for c in lc if c["status"] == "False"} == {
        ("https", "ResolvedRefs", "InvalidCertificateRef"), ("https", "Programmed", "Invalid")}
    assert "does not exist" in next(c["message"] for c in lc if c["reason"] == "InvalidCertificateRef")
    assert v["listeners"][1]["conditions"][0]["reason"] == "InvalidCertificateRef"  # existing field kept
    d = model.problem_details(v)
    assert model.problem_reason(next(x for x in d if x["type"] == "ResolvedRefs")) == \
        "listener https · ResolvedRefs: InvalidCertificateRef"


def test_overview_problem_reasons_name_the_listener(make):
    make.kube.list_gateway = lambda plural, namespace=None: {"gateways": [EDGE, LEGACY]}.get(plural, [])
    items = make.client().get("/api/overview").json()["problems"]
    edge = next(p for p in items if p["name"] == "edge")
    assert edge["health"] == "error"
    assert "listener https · ResolvedRefs: InvalidCertificateRef" in edge["reasons"]
    assert any("does not exist" in d["message"] for d in edge["details"])


def test_gateway_with_unknown_conditions_is_unknown():
    assert model.gateway_view(LEGACY)["health"] == "unknown"


def test_gatewayclass_with_unknown_accepted_is_unknown():
    assert model.gatewayclass_view(ORPHAN_CLASS)["health"] == "unknown"


def test_healthy_objects_stay_ok():
    healthy = {"metadata": {"name": "ok"}, "spec": {}, "status": {"conditions": [cond("Accepted", "True")]}}
    assert model.gatewayclass_view(healthy)["health"] == "ok"
    assert model.gateway_view(GW | {"status": {"conditions": [cond("Accepted", "True"), cond("Programmed", "True")]}})["health"] == "ok"


def test_rollup_rules():
    h = model._health_from_conditions
    assert h([]) == "unknown"
    assert h([cond("Accepted", "True")]) == "ok"
    assert h([cond("Accepted", "True"), cond("Programmed", "Unknown")]) == "unknown"
    assert h([cond("Accepted", "True")], ("Accepted", "Programmed")) == "unknown"   # required type missing
    assert h([cond("Ready", "True")]) == "unknown"                                  # nothing relevant
    assert h([cond("Accepted", "True"), cond("Programmed", "False")]) == "error"
    assert h([cond("Accepted", "Unknown"), cond("Programmed", "False")]) == "error"  # False beats Unknown
    assert h([cond("Accepted", "True"), cond("BackendsAvailable", "False")]) == "warn"
    assert h([cond("Accepted", "Unknown"), cond("BackendsAvailable", "False")]) == "warn"
    assert h([cond("Accepted", "True"), cond("Other", "Unknown")]) == "ok"           # irrelevant Unknown ignored


def test_missing_gateway_status_is_unknown():
    assert model.gateway_view({"metadata": {"name": "g"}, "spec": {}})["health"] == "unknown"


def test_routes():
    r = lambda *p: model.route_view(route(*p), "http")["health"]  # noqa: E731
    s = lambda *p: model.route_summary(route(*p), "http")["health"]  # noqa: E731
    cases = [
        ((), "unknown"),                                                  # parent never reported status
        ((OK,), "ok"),
        (([*OK, cond("BackendsAvailable", "False", "EndpointsNotFound")],), "warn"),      # catalog, search
        (([cond("Accepted", "True"), cond("ResolvedRefs", "False", "BackendNotFound")],), "error"),
        (([cond("Accepted", "False", "NoMatchingListenerHostname"), cond("ResolvedRefs", "True")],), "error"),
        (([cond("Accepted", "Unknown")],), "unknown"),
        ((OK, [cond("Accepted", "Unknown")]), "unknown"),                 # second parent pending
        ((OK, [cond("Accepted", "False")]), "error"),
    ]
    for parents, expected in cases:
        assert r(*parents) == expected, parents
        assert s(*parents) == expected, parents


def test_policies():
    def pol(conds=None, ancestors=None):
        status = {}
        if conds is not None:
            status["conditions"] = conds
        if ancestors is not None:
            status["ancestors"] = [{"conditions": a} for a in ancestors]
        return model.policy_view({"metadata": {"name": "p", "namespace": "n"}, "spec": {}, "status": status},
                                 "SecurityPolicy")["health"]
    assert pol() == "unknown"                                           # never reported (the "dangling" case)
    assert pol(ancestors=[[cond("Accepted", "True")]]) == "ok"
    assert pol(ancestors=[[cond("Accepted", "Unknown")]]) == "unknown"
    assert pol(ancestors=[[cond("Accepted", "False", "Invalid")]]) == "error"
    assert pol(ancestors=[[cond("Accepted", "True")], [cond("Accepted", "False")]]) == "error"


def test_fakekube_is_unaffected():
    assert FakeKube().server_version()
