"""Stale status (observedGeneration < generation) and route parents that never reported."""

import model
import pytest


def cond(type_, status="True", og=None):
    c = {"type": type_, "status": status, "reason": "R", "message": "m"}
    if og is not None:
        c["observedGeneration"] = og
    return c


def meta(gen=None, name="x", ns="n"):
    m = {"name": name, "namespace": ns}
    if gen is not None:
        m["generation"] = gen
    return m


def gateway(gen, og, lis_og=None):
    ls = [cond("Accepted", og=lis_og), cond("ResolvedRefs", og=lis_og)]
    return {"metadata": meta(gen),
            "spec": {"gatewayClassName": "eg", "listeners": [{"name": "http", "port": 80, "protocol": "HTTP"}]},
            "status": {"conditions": [cond("Accepted", og=og), cond("Programmed", og=og)],
                       "listeners": [{"name": "http", "attachedRoutes": 0, "conditions": ls}]}}


def gwclass(gen, og):
    return {"metadata": meta(gen, "eg", None), "spec": {"controllerName": "x/y"},
            "status": {"conditions": [cond("Accepted", og=og)]}}


def route(gen, parents, parent_refs=None):
    return {"metadata": meta(gen, "web"),
            "spec": {"parentRefs": parent_refs or [{"name": "gw"}]},
            "status": {"parents": parents}}


def parent(name="gw", og=None, ns=None, **ref):
    pr = {"name": name, **ref}
    if ns:
        pr["namespace"] = ns
    return {"parentRef": pr, "controllerName": "x/y",
            "conditions": [cond("Accepted", og=og), cond("ResolvedRefs", og=og)]}


def policy(gen, og, ancestors=False):
    conds = [cond("Accepted", og=og)]
    status = {"ancestors": [{"conditions": conds}]} if ancestors else {"conditions": conds}
    return {"metadata": meta(gen, "p"), "spec": {"targetRefs": [{"kind": "Gateway", "name": "gw"}]},
            "status": status}


def fields(v):
    return v["health"], v["stale"], v["generation"], v["observedGeneration"]


# --- helpers ----------------------------------------------------------------

def test_helpers():
    cs = [cond("Accepted", og=2), cond("Programmed", og=4), cond("Other", og=1), cond("ResolvedRefs")]
    assert model._observed(cs) == 2                      # Other is not relevant, missing is skipped
    assert model._observed([cond("Accepted")]) is None
    assert model._is_stale(cs, 3) and not model._is_stale(cs, 2)
    assert not model._is_stale(cs, None)
    assert not model._is_stale([cond("Other", og=1)], 5)
    assert model._generation({"metadata": {"generation": True}}) is None
    assert model._generation({"metadata": {"generation": "3"}}) is None
    assert model._generation({"metadata": {"generation": 3}}) == 3


def test_health_from_conditions_is_unchanged():
    assert model._health_from_conditions([cond("Accepted", og=1)]) == "ok"


# --- GatewayClass -----------------------------------------------------------

@pytest.mark.parametrize("gen,og,expected", [
    (3, 3, ("ok", False, 3, 3)),
    (3, 2, ("unknown", True, 3, 2)),
    (3, None, ("ok", False, 3, None)),      # controller does not set observedGeneration
    (None, 2, ("ok", False, None, 2)),      # no metadata.generation
    (2, 5, ("ok", False, 2, 5)),            # ahead is not stale
])
def test_gatewayclass(gen, og, expected):
    assert fields(model.gatewayclass_view(gwclass(gen, og))) == expected


# --- Gateway ----------------------------------------------------------------

@pytest.mark.parametrize("gen,og,lis,expected", [
    (4, 4, 4, ("ok", False, 4, 4)),
    (4, 3, 3, ("unknown", True, 4, 3)),
    (4, 4, 2, ("unknown", True, 4, 2)),     # only a listener condition is stale
    (4, None, None, ("ok", False, 4, None)),
    (None, 1, 1, ("ok", False, None, 1)),
])
def test_gateway(gen, og, lis, expected):
    assert fields(model.gateway_view(gateway(gen, og, lis))) == expected


def test_gateway_listener_conditions_carry_observed_generation():
    v = model.gateway_view(gateway(4, 4, 2))
    assert {c["observedGeneration"] for c in v["listenerConditions"]} == {2}
    assert {c["observedGeneration"] for c in v["conditions"]} == {4}


# --- routes -----------------------------------------------------------------

@pytest.mark.parametrize("gen,og,expected", [
    (2, 2, ("ok", False, 2, 2)),
    (2, 1, ("unknown", True, 2, 1)),
    (2, None, ("ok", False, 2, None)),
    (None, 1, ("ok", False, None, 1)),
])
def test_route_view_and_summary(gen, og, expected):
    obj = route(gen, [parent(og=og)])
    assert fields(model.route_view(obj, "http")) == expected
    assert fields(model.route_summary(obj, "http")) == expected


# --- policies ---------------------------------------------------------------

@pytest.mark.parametrize("ancestors", [False, True])
@pytest.mark.parametrize("gen,og,expected", [
    (5, 5, ("ok", False, 5, 5)),
    (5, 4, ("unknown", True, 5, 4)),
    (5, None, ("ok", False, 5, None)),
    (None, 4, ("ok", False, None, 4)),
])
def test_policy(gen, og, expected, ancestors):
    assert fields(model.policy_view(policy(gen, og, ancestors), "SecurityPolicy")) == expected


# --- stale keeps error and warn ---------------------------------------------

def test_stale_error_stays_error():
    obj = gateway(4, 3, 3)
    obj["status"]["conditions"][1]["status"] = "False"
    v = model.gateway_view(obj)
    assert v["health"] == "error" and v["stale"] is True

    r = route(2, [{"parentRef": {"name": "gw"}, "conditions": [cond("Accepted", "False", og=1)]}])
    assert fields(model.route_view(r, "http"))[:2] == ("error", True)


def test_stale_warn_stays_warn():
    r = route(2, [{"parentRef": {"name": "gw"}, "conditions": [
        cond("Accepted", og=1), cond("ResolvedRefs", og=1), cond("BackendsAvailable", "False", og=1)]}])
    assert fields(model.route_view(r, "http"))[:2] == ("warn", True)


# --- unreported parents -----------------------------------------------------

def test_partial_parent_status_is_unknown():
    obj = route(1, [parent("gw", og=1)], [{"name": "gw"}, {"name": "gw-typo"}])
    for v in (model.route_view(obj, "http"), model.route_summary(obj, "http")):
        assert v["health"] == "unknown" and v["stale"] is False
        assert [p["name"] for p in v["unreportedParents"]] == ["gw-typo"]
    reasons, details = model.problem_entry(model.route_view(obj, "http"))
    assert reasons == ["No parent status: gateway n/gw-typo has not reported"]
    assert details[0]["type"] is None and details[0]["status"] == "Unknown"


def test_fully_reported_parents():
    obj = route(1, [parent("a", og=1), parent("b", og=1, ns="other")],
                [{"name": "a"}, {"name": "b", "namespace": "other"}])
    v = model.route_view(obj, "http")
    assert v["health"] == "ok" and v["unreportedParents"] == []


def test_unreported_error_keeps_error():
    obj = route(1, [{"parentRef": {"name": "gw"}, "conditions": [cond("Accepted", "False")]}],
                [{"name": "gw"}, {"name": "typo"}])
    v = model.route_view(obj, "http")
    assert v["health"] == "error" and len(v["unreportedParents"]) == 1


def test_namespace_and_kind_defaulting():
    # status omits namespace and kind: they default to the route's namespace and Gateway
    obj = route(1, [parent("gw")], [{"name": "gw", "namespace": "n", "kind": "Gateway"}])
    assert model.route_view(obj, "http")["unreportedParents"] == []
    # same name in another namespace is a different parent
    obj = route(1, [parent("gw", ns="other")], [{"name": "gw"}])
    assert len(model.route_view(obj, "http")["unreportedParents"]) == 1
    # a different kind is a different parent
    obj = route(1, [parent("gw", kind="Service")], [{"name": "gw"}])
    assert len(model.route_view(obj, "http")["unreportedParents"]) == 1


def test_section_name_matching():
    refs = [{"name": "gw", "sectionName": "https"}]
    for status_ref, unreported in [({}, 0), ({"sectionName": "https"}, 0), ({"sectionName": "http"}, 1)]:
        obj = route(1, [parent("gw", **status_ref)], refs)
        assert len(model.route_view(obj, "http")["unreportedParents"]) == unreported
    # spec without sectionName is answered by any entry of that Gateway
    obj = route(1, [parent("gw", sectionName="http")], [{"name": "gw"}])
    assert model.route_view(obj, "http")["unreportedParents"] == []
    # port follows the same rule
    obj = route(1, [parent("gw", port=80)], [{"name": "gw", "port": 443}])
    assert len(model.route_view(obj, "http")["unreportedParents"]) == 1
    obj = route(1, [parent("gw")], [{"name": "gw", "port": 443}])
    assert model.route_view(obj, "http")["unreportedParents"] == []


def test_route_without_status_parents_behaves_as_before():
    obj = route(1, [], [{"name": "gw"}, {"name": "gw2"}])
    v = model.route_view(obj, "http")
    assert v["health"] == "unknown" and v["unreportedParents"] == [] and v["stale"] is False
    reasons, _ = model.problem_entry(v)
    assert reasons == ["No parent status: gateway n/gw has not reported",
                       "No parent status: gateway n/gw2 has not reported"]
    assert model.route_summary(obj, "http")["unreportedParents"] == []


# --- problem_entry ----------------------------------------------------------

def test_problem_entry_stale_after_conditions():
    obj = gateway(4, 3, 3)
    obj["status"]["conditions"][1]["status"] = "False"
    reasons, details = model.problem_entry(model.gateway_view(obj))
    assert reasons[0].startswith("Programmed:")
    assert reasons[-1] == "Stale status: the controller has not processed generation 4 (status is for generation 3)"
    assert details[-1]["type"] is None


def test_problem_entry_stale_only():
    reasons, _ = model.problem_entry(model.gateway_view(gateway(4, 3, 3)))
    assert reasons == ["Stale status: the controller has not processed generation 4 (status is for generation 3)"]


def test_problem_entry_stale_and_unreported_no_duplicates():
    obj = route(3, [parent("gw", og=2)], [{"name": "gw"}, {"name": "typo", "namespace": "o", "kind": "Mesh"}])
    reasons, _ = model.problem_entry(model.route_view(obj, "http"))
    assert reasons == [
        "Stale status: the controller has not processed generation 3 (status is for generation 2)",
        "No parent status: mesh o/typo has not reported"]


def test_problem_entry_fallbacks_still_work():
    # unknown without any detail still gets the generic line
    reasons, _ = model.problem_entry({"kind": "HTTPRoute", "health": "unknown", "conditions": [cond("X")]})
    assert reasons == ["No status reported by a controller"]
    # missing required condition is kept next to the stale line
    gw = gateway(4, 3, 3)
    gw["status"]["conditions"] = [cond("Accepted", og=3)]
    reasons, _ = model.problem_entry(model.gateway_view(gw))
    assert reasons[0] == "Missing condition: Programmed" and reasons[1].startswith("Stale status")


# --- object_health ----------------------------------------------------------

def test_object_health_fields():
    h = model.object_health("Gateway", gateway(4, 3, 3))
    assert (h["health"], h["stale"], h["generation"], h["observedGeneration"]) == ("unknown", True, 4, 3)
    assert "listenerConditions" in h
    h = model.object_health("GatewayClass", gwclass(2, 2))
    assert (h["health"], h["stale"]) == ("ok", False)
    h = model.object_health("SecurityPolicy", policy(5, 4))
    assert (h["health"], h["stale"], h["observedGeneration"]) == ("unknown", True, 4)
    h = model.object_health("HTTPRoute", route(1, [parent(og=1)], [{"name": "gw"}, {"name": "typo"}]))
    assert h["health"] == "unknown" and [p["name"] for p in h["unreportedParents"]] == ["typo"]


# --- API --------------------------------------------------------------------

def test_overview_lists_stale_gateway(make):
    stale = gateway(4, 3, 3)
    stale["metadata"].update(name="gw", namespace="team-a")
    make.kube.list_gateway = lambda plural, namespace=None: {"gateways": [stale]}.get(plural, [])
    problems = make.client().get("/api/overview").json()["problems"]
    p = next(x for x in problems if x["name"] == "gw")
    assert p["health"] == "unknown"
    assert p["reasons"] == ["Stale status: the controller has not processed generation 4 (status is for generation 3)"]
    assert p["details"][0]["reason"].startswith("Stale status")


def test_routes_and_object_return_new_fields(make):
    r = route(2, [parent("gw", og=1)], [{"name": "gw"}, {"name": "typo"}])
    r["metadata"].update(name="web", namespace="team-a")
    make.kube.list_gateway = lambda plural, namespace=None: {"httproutes": [r]}.get(plural, [])
    make.kube.list_kind = lambda kind, namespace=None: [r] if kind == "HTTPRoute" else []
    c = make.client()
    item = c.get("/api/routes").json()["items"][0]
    assert item["health"] == "unknown" and item["stale"] is True
    assert (item["generation"], item["observedGeneration"]) == (2, 1)
    assert [p["name"] for p in item["unreportedParents"]] == ["typo"]
    obj = c.get("/api/object", params={"kind": "HTTPRoute", "name": "web", "namespace": "team-a"}).json()
    assert obj["health"] == "unknown" and obj["stale"] is True and obj["generation"] == 2
    assert obj["observedGeneration"] == 1 and len(obj["unreportedParents"]) == 1
