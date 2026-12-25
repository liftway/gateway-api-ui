"""Telling "not allowed" from "nothing there": the access ledger, /api/diagnostics, `incomplete`
in the views, the paste-ready RBAC rule and the metrics."""

import json
import shutil
import subprocess
from pathlib import Path

import k8s
import metrics
import pytest
import urllib3
import yaml
from fakes import api_exception
from test_k8s_reads import Recorder, make_client

ROOT = Path(__file__).resolve().parent.parent
GW = k8s.GROUP
HTTPROUTES = k8s.resource_id(GW, "httproutes")
SERVICES = k8s.resource_id("", "services")
SLICES = k8s.resource_id("discovery.k8s.io", "endpointslices")

ENV = {"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers", "AUTH_WRITE_GROUPS": "ops"}
READER = {"X-Auth-Request-User": "alice", "X-Auth-Request-Groups": "readers"}


@pytest.fixture(autouse=True)
def fake_discovery(monkeypatch):
    """EndpointSlices are read through a freshly built DiscoveryV1Api: keep it off the network."""
    disc = Recorder()
    monkeypatch.setattr(k8s.client, "DiscoveryV1Api", lambda: disc)
    return disc


def row(report: dict, rid: str) -> dict:
    return next(i for i in report["items"] if i["resource"] == rid)


def forbidden():
    return api_exception(403, "Forbidden", "httproutes.gateway.networking.k8s.io is forbidden")


def expire(k):
    k._cache.clear()


# ---------------------------------------------------------------------------
# the ledger behind the cached readers
# ---------------------------------------------------------------------------

def test_forbidden_list_is_recorded_not_swallowed():
    k = make_client(custom=Recorder(raises={"list_cluster_custom_object": forbidden}))
    assert k.list_gateway("httproutes") == []
    r = row(k.access.report(), HTTPROUTES)
    assert r["state"] == "forbidden" and r["listAllowed"] is False
    assert r["lastError"]["class"] == "forbidden" and r["lastError"]["status"] == 403
    assert r["lastSuccess"] is None
    assert k.incomplete([HTTPROUTES]) == [
        {"resource": HTTPROUTES, "label": "HTTPRoute", "class": "forbidden", "status": 403}]


def test_missing_crd_is_absent_not_a_gap():
    k = make_client(custom=Recorder(raises={"list_cluster_custom_object":
                                            lambda: api_exception(404, "Not Found")}))
    assert k.list_gateway("tcproutes") == []
    r = row(k.access.report(), k8s.resource_id(GW, "tcproutes"))
    assert r["state"] == "absent" and r["version"] is None and r["listAllowed"] is None
    assert r["lastError"] is None
    assert k.incomplete([k8s.resource_id(GW, "tcproutes")]) == []


def test_served_version_and_last_success_are_recorded(monkeypatch):
    monkeypatch.setattr(k8s.time, "time", lambda: 1_700_000_000.0)
    k = make_client()
    k.list_gateway("gateways")
    r = row(k.access.report(), k8s.resource_id(GW, "gateways"))
    assert r["state"] == "ok" and r["listAllowed"] is True and r["version"] == "v1"
    assert r["lastSuccess"] == "2023-11-14T22:13:20Z"


def test_transient_error_is_recorded_raised_and_recovers():
    custom = Recorder(raises={"list_cluster_custom_object": lambda: api_exception(503, "Unavailable")})
    k = make_client(custom=custom)
    with pytest.raises(k8s.ApiException):
        k.list_gateway("httproutes")
    r = row(k.access.report(), HTTPROUTES)
    assert r["state"] == "error" and r["lastError"]["class"] == "server_error"
    assert r["lastError"]["status"] == 503 and r["listAllowed"] is None
    assert k.incomplete([HTTPROUTES])[0]["class"] == "server_error"

    custom.raises.clear()                       # the apiserver comes back
    assert k.list_gateway("httproutes") == []
    r = row(k.access.report(), HTTPROUTES)
    assert r["state"] == "ok" and r["lastSuccess"]
    assert r["lastError"]["class"] == "server_error"       # history stays, state does not
    assert k.incomplete([HTTPROUTES]) == []


def test_forbidden_then_granted_recovers():
    custom = Recorder(raises={"list_cluster_custom_object": forbidden})
    k = make_client(custom=custom)
    k.list_gateway("httproutes")
    custom.raises.clear()
    expire(k)
    k.list_gateway("httproutes")
    assert row(k.access.report(), HTTPROUTES)["state"] == "ok"
    assert k.incomplete([HTTPROUTES]) == []
    assert row(k.access.report(), HTTPROUTES)["rule"] is None


@pytest.mark.parametrize("exc,cls", [
    (urllib3.exceptions.ReadTimeoutError(None, "u", "t"), "timeout"),
    (urllib3.exceptions.MaxRetryError(None, "u"), "connection"),
    (urllib3.exceptions.SSLError("x"), "tls"),
    (api_exception(401, "Unauthorized"), "unauthorized"),
    (api_exception(429, "TooMany"), "rate_limited"),
    (api_exception(504, "Timeout"), "timeout"),
    (ValueError("boom"), "other"),
])
def test_error_classes(exc, cls):
    assert k8s.classify_error(exc)[0] == cls


def test_non_api_exception_is_recorded_and_raised():
    k = make_client(custom=Recorder(raises={"list_cluster_custom_object":
                                            lambda: urllib3.exceptions.MaxRetryError(None, "u")}))
    with pytest.raises(urllib3.exceptions.MaxRetryError):
        k.list_gateway("gateways")
    assert row(k.access.report(), k8s.resource_id(GW, "gateways"))["lastError"]["class"] == "connection"


def test_error_body_never_reaches_the_ledger_or_report():
    k = make_client(custom=Recorder(raises={"list_cluster_custom_object": forbidden}))
    k.list_gateway("httproutes")
    k.custom.raises["list_cluster_custom_object"] = lambda: api_exception(500, "Internal")
    with pytest.raises(k8s.ApiException):
        k.list_gateway("gateways")
    text = json.dumps(k.access.report()) + json.dumps(k.incomplete([HTTPROUTES]))
    assert "do-not-leak" not in text and "is forbidden" not in text


def test_core_lists_are_recorded_and_still_degrade_to_empty():
    core = Recorder(raises={"list_service_for_all_namespaces": forbidden,
                            "list_namespace": lambda: api_exception(500, "Internal")})
    k = make_client(core=core)
    assert k.list_services() == {}
    assert k.list_namespaces() == []
    assert {g["resource"]: g["class"] for g in k.incomplete([SERVICES, k8s.resource_id("", "namespaces")])} == {
        SERVICES: "forbidden", k8s.resource_id("", "namespaces"): "server_error"}
    core.raises.clear()
    expire(k)
    k.list_services()
    assert k.incomplete([SERVICES]) == []


def test_endpointslice_failure_is_recorded(monkeypatch):
    disc = Recorder(raises={"list_endpoint_slice_for_all_namespaces": forbidden})
    monkeypatch.setattr(k8s.client, "DiscoveryV1Api", lambda: disc)
    k = make_client()
    assert k.endpoint_counts() == {}
    assert k.incomplete([SLICES])[0]["class"] == "forbidden"


def test_scopes_are_kept_apart():
    """A namespace the account cannot read does not make the cluster-wide read look broken."""
    k = make_client()
    k.list_gateway("httproutes")
    k.custom.raises["list_namespaced_custom_object"] = forbidden
    k.list_gateway("httproutes", "locked")
    assert k.incomplete([HTTPROUTES]) == []
    assert k.incomplete([HTTPROUTES], "locked")[0]["class"] == "forbidden"
    assert row(k.access.report(), HTTPROUTES)["failingScopes"] == ["locked"]


def test_cluster_scoped_kind_ignores_the_namespace_filter():
    k = make_client(custom=Recorder(raises={"list_cluster_custom_object": forbidden}))
    k.list_gateway("gatewayclasses", "team-a")
    assert k.incomplete([k8s.resource_id(GW, "gatewayclasses")], "team-a")


def test_namespace_scopes_are_bounded():
    k = make_client()
    for i in range(200):
        k.list_gateway("httproutes", f"ns-{i}")
    k.list_gateway("httproutes")
    assert len(k.access._res[HTTPROUTES].scopes) <= k8s._Access.MAX_SCOPES
    assert k8s.CLUSTER_WIDE in k.access._res[HTTPROUTES].scopes


# ---------------------------------------------------------------------------
# the diagnostics report and the paste-ready rule
# ---------------------------------------------------------------------------

def test_diagnostics_probes_every_resource_once_per_ttl():
    k = make_client()
    rep = k.diagnostics()
    assert [i["resource"] for i in rep["items"]] == [
        k8s.resource_id(g, p) for g, p, _k, _r in k8s.DIAG_RESOURCES]
    assert {i["state"] for i in rep["items"]} == {"ok"}
    probes = [kw for name, _a, kw in k.custom.calls if name == "list_cluster_custom_object"]
    assert probes and all(kw == {"limit": 1, "_request_timeout": k8s.READ_TIMEOUT}
                          for kw in probes)
    assert {kw.get("limit") for name, _a, kw in k.core.calls} == {1}
    n = len(k.custom.calls) + len(k.core.calls)
    k.diagnostics()
    assert len(k.custom.calls) + len(k.core.calls) == n


def test_diagnostics_separates_forbidden_absent_and_ok():
    def custom_list(group, version, plural, **kw):
        if plural == "httproutes":
            raise forbidden()
        if group != GW:
            raise api_exception(404, "Not Found")
        return {"items": []}
    custom = Recorder()
    custom.list_cluster_custom_object = custom_list
    k = make_client(custom=custom)
    rep = k.diagnostics()
    assert row(rep, HTTPROUTES)["state"] == "forbidden"
    assert row(rep, k8s.resource_id("gateway.envoyproxy.io", "securitypolicies"))["state"] == "absent"
    assert row(rep, k8s.resource_id(GW, "gateways"))["state"] == "ok"
    assert rep["summary"] == {"ok": 9, "absent": 6, "forbidden": 1, "error": 0, "unknown": 0}


def test_missing_rule_is_paste_ready_and_merged_per_group():
    core = Recorder(raises={"list_service_for_all_namespaces": forbidden})

    def custom_list(group, version, plural, **kw):
        if plural in ("httproutes", "gateways"):
            raise forbidden()
        return {"items": []}
    custom = Recorder()
    custom.list_cluster_custom_object = custom_list
    k = make_client(custom=custom, core=core)
    rep = k.diagnostics()
    assert row(rep, HTTPROUTES)["rule"] == {
        "apiGroups": [GW], "resources": ["httproutes"], "verbs": ["get", "list", "watch"]}
    assert rep["missingRulesYaml"] == (
        '- apiGroups: ["gateway.networking.k8s.io"]\n'
        '  resources: ["gateways", "httproutes"]\n'
        '  verbs: ["get", "list", "watch"]\n'
        '- apiGroups: [""]\n'
        '  resources: ["services"]\n'
        '  verbs: ["get", "list", "watch"]\n')
    # what is pasted must be valid ClusterRole rules
    rules = yaml.safe_load(rep["missingRulesYaml"])
    assert rules[1] == {"apiGroups": [""], "resources": ["services"], "verbs": ["get", "list", "watch"]}


def test_no_rule_when_nothing_is_forbidden():
    rep = make_client().diagnostics()
    assert rep["missingRulesYaml"] is None and all(i["rule"] is None for i in rep["items"])


def _read_rules(docs) -> set[tuple[str, str]]:
    role = next(d for d in docs if d and d["kind"] == "ClusterRole")
    return {(g, res) for r in role["rules"] if {"get", "list", "watch"} <= set(r["verbs"])
            and "resourceNames" not in r for g in r["apiGroups"] for res in r["resources"]}


def test_reference_rules_match_the_manifest_and_cover_every_resource():
    reference = {(g, res) for g, resources in k8s.REFERENCE_RBAC for res in resources}
    docs = list(yaml.safe_load_all((ROOT / "deploy" / "rbac.yaml").read_text()))
    assert reference == _read_rules(docs)
    assert {(g, p) for g, p, _k, _r in k8s.DIAG_RESOURCES} <= reference


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_reference_rules_match_the_chart_clusterrole():
    out = subprocess.run(["helm", "template", "t", str(ROOT / "charts" / "gateway-api-ui")],  # noqa: S603, S607
                         capture_output=True, text=True, check=True).stdout
    reference = {(g, res) for g, resources in k8s.REFERENCE_RBAC for res in resources}
    assert reference == _read_rules(list(yaml.safe_load_all(out)))


# ---------------------------------------------------------------------------
# the API
# ---------------------------------------------------------------------------

def test_diagnostics_endpoint_serves_the_report(make):
    make.kube.diag = {"items": [{"resource": HTTPROUTES, "state": "forbidden"}],
                      "summary": {"forbidden": 1}, "missingRulesYaml": "- x\n"}
    r = make.client().get("/api/diagnostics")
    assert r.status_code == 200 and r.json() == make.kube.diag


def test_diagnostics_follows_the_access_model_of_the_other_reads(make):
    """Anyone allowed to use the dashboard may read it, including a caller without write
    rights; an unknown caller and a caller outside the allowed groups may not."""
    c = make.client(ENV)
    assert c.get("/api/diagnostics").status_code == 401
    assert c.get("/api/diagnostics", headers={**READER, "X-Auth-Request-Groups": "strangers"}).status_code == 403
    assert c.get("/api/diagnostics", headers=READER).status_code == 200
    assert c.post("/api/diagnostics", headers=READER).status_code in (403, 405)


def test_diagnostics_is_read_only_and_refuses_a_malformed_scope(make):
    # the report itself stays parameter-free; a namespace that would start an export
    # must be a valid DNS name, so injected strings are refused instead of ignored
    c = make.client()
    assert c.get("/api/diagnostics").status_code == 200
    assert c.get("/api/diagnostics?namespace=%24%7Bx%7D").status_code == 400
    assert c.delete("/api/diagnostics").status_code in (403, 405)


GAP = {"resource": HTTPROUTES, "label": "HTTPRoute", "class": "forbidden", "status": 403}


@pytest.mark.parametrize("path", [
    "/api/overview", "/api/gateways", "/api/gatewayclasses", "/api/routes", "/api/policies",
    "/api/graph", "/api/index", "/api/providers", "/api/ai/routes", "/api/namespaces",
])
def test_views_carry_an_empty_incomplete_by_default(make, path):
    assert make.client().get(path).json()["incomplete"] == []


def test_views_name_what_could_not_be_read(make):
    make.kube.gaps = [GAP]
    c = make.client()
    for path in ("/api/overview", "/api/routes", "/api/graph", "/api/index", "/api/namespaces"):
        assert c.get(path).json()["incomplete"] == [GAP], path
    assert c.get("/api/gateways").json()["incomplete"] == []          # not what was missing


def test_service_namespaces_and_policy_gaps(make):
    svc = {"resource": SERVICES, "label": "Service", "class": "forbidden", "status": 403}
    ns = {"resource": k8s.resource_id("", "namespaces"), "label": "Namespace",
          "class": "server_error", "status": 500}
    pol = {"resource": k8s.resource_id("gateway.envoyproxy.io", "securitypolicies"),
           "label": "SecurityPolicy", "class": "forbidden", "status": 403}
    make.kube.gaps = [svc, ns, pol]
    c = make.client()
    assert c.get("/api/services?namespace=team-a").json()["incomplete"] == [svc]
    assert c.get("/api/namespaces/all").json()["incomplete"] == [ns]
    assert c.get("/api/policies").json()["incomplete"] == [pol]


def test_object_not_found_is_not_claimed_when_the_kind_could_not_be_listed(make):
    c = make.client()
    r = c.get("/api/object?kind=HTTPRoute&name=nope&namespace=team-a")
    assert r.status_code == 404 and r.json()["detail"] == "object not found" and "incomplete" not in r.json()
    make.kube.gaps = [GAP]
    r = c.get("/api/object?kind=HTTPRoute&name=nope&namespace=team-a")
    assert r.status_code == 404 and r.json()["incomplete"] == [GAP]
    assert "could not be listed" in r.json()["detail"]


# ---------------------------------------------------------------------------
# topology and related objects: "not found" versus "could not be listed"
# ---------------------------------------------------------------------------

def backend(graph, name="svc"):
    return next(n for n in graph["nodes"] if n["type"] == "backend" and n["label"] == name)


def test_graph_service_found(make):
    n = backend(make.client().get("/api/graph").json())
    assert n["serviceState"] == "found" and n["missing"] is False and n["health"] == "ok"


def test_graph_service_not_found_is_an_error(make):
    make.kube.list_services = lambda namespace=None: {}
    n = backend(make.client().get("/api/graph").json())
    assert n["serviceState"] == "missing" and n["missing"] is True and n["health"] == "error"


def test_graph_services_unlisted_is_unknown_not_an_error(make):
    make.kube.list_services = lambda namespace=None: {}
    make.kube.gaps = [{"resource": SERVICES, "label": "Service", "class": "forbidden", "status": 403}]
    g = make.client().get("/api/graph").json()
    n = backend(g)
    assert n["serviceState"] == "unknown" and n["missing"] is False and n["health"] == "unknown"
    assert g["incomplete"][0]["resource"] == SERVICES


def test_graph_endpoints_unlisted_is_unknown_not_zero(make):
    make.kube.endpoint_counts = lambda namespace=None: {}
    make.kube.gaps = [{"resource": SLICES, "label": "EndpointSlice", "class": "forbidden", "status": 403}]
    n = backend(make.client().get("/api/graph").json())
    assert n["serviceState"] == "found" and n["health"] == "unknown" and "? eps" in n["sub"]


def test_graph_backend_with_zero_endpoints_is_an_error(make):
    from model import build_graph
    route = {"namespace": "a", "name": "r", "kind": "HTTPRoute", "routeType": "http", "health": "ok",
             "parentRefs": [], "hostnames": [],
             "rules": [{"backendRefs": [{"name": "s", "namespace": "b", "port": 80}]}]}
    n = backend(build_graph([], [], [route], {"b/s": {"name": "s"}}, {"b/s": 0}), "s")
    assert n["serviceState"] == "found" and n["health"] == "error" and "0 eps" in n["sub"]


def test_graph_backend_outside_the_namespace_filter_is_not_called_missing(make):
    make.kube.list_services = lambda namespace=None: {}
    g = make.client().get("/api/graph?namespace=other").json()
    assert all(n["type"] != "backend" for n in g["nodes"])      # route filtered out entirely
    from model import build_graph
    route = {"namespace": "a", "name": "r", "kind": "HTTPRoute", "routeType": "http", "health": "ok",
             "parentRefs": [], "hostnames": [],
             "rules": [{"backendRefs": [{"name": "s", "namespace": "b", "port": 80}]}]}
    n = backend(build_graph([], [], [route], {}, {}, scope_ns="a"), "s")
    assert n["serviceState"] == "unknown" and n["missing"] is False


def related(make, **kw):
    return make.client().get("/api/related?kind=HTTPRoute&name=web&namespace=team-a").json()


def test_related_backend_found_not_found_and_unlisted(make):
    def backend_of(body):
        return next(i for i in body["items"] if i["relation"] == "backend")
    ok = backend_of(related(make))
    assert ok["health"] == "ok" and "note" not in ok

    make.kube.list_services = lambda namespace=None: {}
    missing = backend_of(related(make))
    assert missing["health"] == "error" and missing["note"] == "Service not found"

    make.kube.gaps = [{"resource": SERVICES, "label": "Service", "class": "forbidden", "status": 403}]
    body = related(make)
    unknown = backend_of(body)
    assert unknown["health"] == "unknown" and unknown["note"] == "Services could not be listed"
    assert body["incomplete"][0]["resource"] == SERVICES


def test_related_endpoints_unlisted_is_unknown(make):
    make.kube.endpoint_counts = lambda namespace=None: {}
    make.kube.gaps = [{"resource": SLICES, "label": "EndpointSlice", "class": "forbidden", "status": 403}]
    b = next(i for i in related(make)["items"] if i["relation"] == "backend")
    assert b["health"] == "unknown" and b["note"] == "EndpointSlices could not be listed"


# ---------------------------------------------------------------------------
# metrics
# ---------------------------------------------------------------------------

def test_metrics_report_list_failures_by_resource_and_class():
    custom = Recorder(raises={"list_cluster_custom_object": forbidden})
    k = make_client(custom=custom)
    k.list_gateway("httproutes")
    expire(k)
    k.list_gateway("httproutes")
    out = {}
    for fam in metrics.GatewayApiCollector._access_families(k):
        for s in fam.samples:
            out[(s.name, tuple(sorted(s.labels.items())))] = s.value
    lab = (("resource", HTTPROUTES),)
    assert out[("gatewayapi_resource_readable", lab)] == 0.0
    assert out[("gatewayapi_list_failures_total",
                (("class", "forbidden"), ("resource", HTTPROUTES)))] == 2.0
    custom.raises.clear()
    expire(k)
    k.list_gateway("httproutes")
    again = {s.name: s.value for fam in metrics.GatewayApiCollector._access_families(k)
             for s in fam.samples if s.labels.get("resource") == HTTPROUTES}
    assert again["gatewayapi_resource_readable"] == 1.0 and again["gatewayapi_list_failures_total"] == 2.0


def test_metrics_endpoint_still_renders_with_a_client_without_a_ledger(make):
    assert make.client().get("/metrics").status_code == 200


# ---------------------------------------------------------------------------
# the UI wiring (the SPA has no JS test runner: structural checks, plus the browser check in the report)
# ---------------------------------------------------------------------------

def test_ui_has_diagnostics_view_and_incomplete_banner():
    html = (ROOT / "code" / "static" / "index.html").read_text()
    js = (ROOT / "code" / "static" / "app.js").read_text()
    assert 'href="#/diagnostics"' in html and "diagnostics" in js
    assert 'id="incomplete-banner"' in html and 'href="#/diagnostics"' in html.split("incomplete-banner")[1][:900]
    assert "/api/diagnostics" in js and "incomplete" in js
    assert "serviceState" in html
