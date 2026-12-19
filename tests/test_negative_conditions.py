"""Negative-polarity conditions (Conflicted and friends): True is the problem, False is healthy."""

import model
import pytest
from fakes import CLASS, GW

OK = [{"type": "Accepted", "status": "True"}, {"type": "Programmed", "status": "True"}]


def gw(listener_conds, gw_conds=None):
    return model.gateway_view({
        "metadata": {"name": "g", "namespace": "ns"},
        "spec": {"gatewayClassName": "eg", "listeners": [{"name": "http", "port": 80, "protocol": "HTTP"}]},
        "status": {"conditions": gw_conds or OK,
                   "listeners": [{"name": "http", "attachedRoutes": 0, "conditions": listener_conds}]}})


LISTENER_OK = [{"type": "Accepted", "status": "True"}, {"type": "Programmed", "status": "True"},
               {"type": "ResolvedRefs", "status": "True"}]


def test_conflicted_false_is_healthy_and_not_a_problem():
    g = gw([*LISTENER_OK, {"type": "Conflicted", "status": "False", "reason": "NoConflicts"}])
    assert g["health"] == "ok"
    assert model.problem_details(g) == []


def test_conflicted_true_is_a_warning_with_its_reason():
    g = gw([*LISTENER_OK, {"type": "Conflicted", "status": "True", "reason": "HostnameConflict", "message": "same host"}])
    assert g["health"] == "warn"
    (d,) = model.problem_details(g)
    assert (d["listener"], d["type"], d["status"], d["reason"]) == ("http", "Conflicted", "True", "HostnameConflict")
    assert model.problem_entry(g)[0] == ["listener http · Conflicted: HostnameConflict"]


def test_positive_types_keep_their_polarity():
    g = gw([{"type": "Accepted", "status": "True"}, {"type": "ResolvedRefs", "status": "False", "reason": "InvalidCertificateRef"}])
    assert g["health"] == "error"
    g = gw([*LISTENER_OK, {"type": "BackendsAvailable", "status": "False"}])
    assert g["health"] == "warn"


@pytest.mark.parametrize("ctype", sorted(model.NEGATIVE_CONDITIONS))
def test_every_negative_type_has_both_polarities(ctype):
    healthy = gw([*LISTENER_OK, {"type": ctype, "status": "False"}])
    bad = gw([*LISTENER_OK, {"type": ctype, "status": "True"}])
    assert healthy["health"] == "ok" and model.problem_details(healthy) == []
    assert bad["health"] == "warn" and len(model.problem_details(bad)) == 1


def test_unknown_negative_condition_is_still_listed():
    g = gw([*LISTENER_OK, {"type": "Conflicted", "status": "Unknown", "reason": "Pending"}])
    assert [d["type"] for d in model.problem_details(g)] == ["Conflicted"]


def test_partially_invalid_route_is_a_warning_and_false_is_fine():
    def route(status):
        return model.route_view({"metadata": {"name": "r", "namespace": "ns"}, "spec": {"parentRefs": [{"name": "g"}]},
                                 "status": {"parents": [{"controllerName": "c", "conditions": [
                                     {"type": "Accepted", "status": "True"}, {"type": "PartiallyInvalid", "status": status}]}]}}, "http")
    assert route("False")["health"] == "ok" and route("True")["health"] == "warn"


def test_overview_no_longer_lists_conflicted_false(make):
    g = {**GW, "status": {**GW["status"], "listeners": [{"name": "http", "attachedRoutes": 0, "conditions": [
        *LISTENER_OK, {"type": "Conflicted", "status": "False", "reason": "NoConflicts"}]}]}}
    make.kube.list_gateway = lambda plural, namespace=None: {"gateways": [g], "gatewayclasses": [CLASS]}.get(plural, [])
    body = make.client().get("/api/overview").json()
    assert not any(p["kind"] == "Gateway" for p in body["problems"]) and body["health"]["gateways"]["ok"] == 1


def test_overview_lists_conflicted_true(make):
    g = {**GW, "status": {**GW["status"], "listeners": [{"name": "http", "attachedRoutes": 0, "conditions": [
        *LISTENER_OK, {"type": "Conflicted", "status": "True", "reason": "HostnameConflict"}]}]}}
    make.kube.list_gateway = lambda plural, namespace=None: {"gateways": [g], "gatewayclasses": [CLASS]}.get(plural, [])
    body = make.client().get("/api/overview").json()
    p = next(p for p in body["problems"] if p["kind"] == "Gateway")
    assert p["health"] == "warn" and p["reasons"][0] == "listener http · Conflicted: HostnameConflict"
