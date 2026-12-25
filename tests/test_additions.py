"""Host-header robustness, /api/capabilities, dry-run apply, object health."""

import k8s
import model
import pytest
from conftest import JWT_ENV, bearer
from fakes import FakeJwks, api_exception
from kubernetes.client.rest import ApiException

EVIL_HOSTS = ["victim/api/me?x=", "victim/api/health#", "victim/api/me", "evil.example/api/me?",
              "a b", "victim:80/api/me?x=", "[::1]/api/me", ""]
HEADER_ENV = {"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers", "AUTH_WRITE_GROUPS": "ops"}
BODY = {"yaml": "kind: HTTPRoute\nmetadata:\n  name: a\n  namespace: n\n"}


def attempts(c, headers):
    return [
        c.get("/api/overview", headers=headers),
        c.get("/api/namespaces", headers=headers),
        c.get("/api/object", params={"kind": "HTTPRoute", "name": "web", "namespace": "team-a"}, headers=headers),
        c.get("/api/capabilities", headers=headers),
        c.post("/api/apply", json=BODY, headers=headers),
        c.delete("/api/object", params={"kind": "HTTPRoute", "name": "web", "namespace": "team-a"}, headers=headers),
        c.post("/api/refresh", headers=headers),
    ]


@pytest.mark.parametrize("host", EVIL_HOSTS)
@pytest.mark.parametrize("forwarded", [False, True])
@pytest.mark.parametrize("write", [False, True])
def test_header_mode_malformed_host_cannot_bypass_auth(make, host, forwarded, write):
    c = make.client({**HEADER_ENV, **({"WRITE_ENABLED": "true"} if write else {})})
    extra = {"X-Forwarded-Host": host} if forwarded else {}
    hdrs = {"Host": host, **extra} if host else extra
    for r in attempts(c, hdrs):
        assert r.status_code in (401, 403), (r.request.url.path, r.status_code)
    # a user outside the allowed group: 403, never 200
    for r in attempts(c, {**hdrs, "X-Auth-Request-User": "sam", "X-Auth-Request-Groups": "strangers"}):
        assert r.status_code in (401, 403)
    assert make.kube.applied == [] and make.kube.deleted == []


@pytest.mark.parametrize("host", EVIL_HOSTS)
@pytest.mark.parametrize("write", [False, True])
def test_jwt_mode_malformed_host_cannot_bypass_auth(make, rsa_signer, host, write):
    make.jwks = FakeJwks(rsa_signer)
    c = make.client({**JWT_ENV, **({"WRITE_ENABLED": "true", "AUTH_WRITE_GROUPS": "ops"} if write else {})})
    hdrs = {"Host": host, "X-Forwarded-Host": host} if host else {"X-Forwarded-Host": "victim/api/me?"}
    for r in attempts(c, hdrs):
        assert r.status_code == 401
    # a valid reader token still cannot write, whatever Host says
    tok = bearer(rsa_signer.token(groups=["readers"]))
    for r in attempts(c, {**hdrs, **tok})[4:6]:
        assert r.status_code == 403
    assert make.kube.applied == []


def test_host_header_does_not_change_csrf_or_metrics_decisions(make):
    c = make.client({"WRITE_ENABLED": "true", "WRITE_ALLOW_UNAUTHENTICATED": "true"})
    r = c.post("/api/apply", json=BODY, headers={"Host": "evil.example", "Origin": "http://evil.example"})
    assert r.status_code == 200      # Origin matches Host: same-origin by the documented rule
    r = c.post("/api/apply", json=BODY, headers={"Host": "victim/api/me?", "Origin": "http://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "csrf_blocked"
    c.get("/api/health", headers={"Host": "victim/api/zzz?"})
    from prometheus_client.parser import text_string_to_metric_families
    paths = {s.labels["path"] for f in text_string_to_metric_families(c.get("/metrics").text)
             for s in f.samples if s.name == "gatewayapi_ui_http_requests_total"}
    assert not any("victim" in p or "zzz" in p for p in paths)


def test_allowed_hosts(make):
    c = make.client({"ALLOWED_HOSTS": "dash.example.com,*.corp.test"})
    assert c.get("/api/health", headers={"Host": "dash.example.com"}).status_code == 200
    assert c.get("/api/health", headers={"Host": "dash.example.com:8443"}).status_code == 200
    assert c.get("/api/health", headers={"Host": "x.corp.test"}).status_code == 200
    r = c.get("/api/health", headers={"Host": "evil.example"})
    assert r.status_code == 400 and r.headers["x-frame-options"] == "DENY"
    assert c.get("/api/health", headers={"Host": "victim/api/me?"}).status_code == 400
    # probes use the pod IP and must keep working
    assert c.get("/healthz", headers={"Host": "10.1.2.3:8000"}).status_code == 200
    assert c.get("/healthz", headers={"Host": "evil.example"}).text == "ok"


def test_allowed_hosts_unset_accepts_any(make):
    assert make.client().get("/api/health", headers={"Host": "anything.example"}).status_code == 200


# ---------------------------------------------------------------------------
# /api/capabilities
# ---------------------------------------------------------------------------

def test_capabilities(make):
    body = make.client().get("/api/capabilities").json()
    assert body["upstreamRelease"] == "v1.7.0"
    assert body["bundle"] == {"version": "v1.6.1", "channel": "experimental"}
    assert body["resources"][0] == {"kind": "Gateway", "group": "gateway.networking.k8s.io",
                                    "version": "v1", "channel": "standard",
                                    "installedChannel": "experimental", "servedVersions": ["v1", "v1beta1"]}
    assert body["resources"][1]["version"] is None
    assert body["classes"] == [{"name": "eg", "controller": "gateway.envoyproxy.io/gatewayclass-controller",
                                "supportedFeatures": ["Gateway", "HTTPRoute"]}]


def test_capabilities_needs_read_authorization(make):
    c = make.client(HEADER_ENV)
    assert c.get("/api/capabilities").status_code == 401
    assert c.get("/api/capabilities", headers={"X-Auth-Request-User": "a",
                                               "X-Auth-Request-Groups": "strangers"}).status_code == 403
    assert c.get("/api/capabilities", headers={"X-Auth-Request-User": "a",
                                               "X-Auth-Request-Groups": "readers"}).status_code == 200


def test_supported_features_formats():
    assert model.supported_features({"status": {"supportedFeatures": ["B", "A"]}}) == ["A", "B"]
    assert model.supported_features({"status": {"supportedFeatures": [{"name": "B"}, {"name": "A"}, "A"]}}) == ["A", "B"]
    assert model.supported_features({}) == []


class FakeCustomApi:
    """Serves some (group, version, plural) combinations; others 404 or 403."""

    def __init__(self, served, forbidden=()):
        self.served, self.forbidden, self.calls = set(served), set(forbidden), []

    def list_cluster_custom_object(self, group, version, plural, **kw):
        self.calls.append((version, plural, kw))
        if (plural) in self.forbidden:
            raise ApiException(status=403)
        if (version, plural) not in self.served:
            raise ApiException(status=404)
        return {"items": []}


def probe_client(api, apiext=None):
    k = k8s.KubeClient.__new__(k8s.KubeClient)
    k._cache, k._keylocks, k._cache_ttl = {}, {}, 5.0
    import threading
    k._lock = threading.Lock()
    k.custom = api
    k.apiext = apiext or FakeApiext({})
    return k


class FakeApiext:
    """read_custom_resource_definition stand-in. `crds`: name -> (annotations, served versions)."""

    def __init__(self, crds, forbidden=False):
        self.crds, self.forbidden, self.reads = crds, forbidden, []

    def read_custom_resource_definition(self, name, **kwargs):
        from types import SimpleNamespace as NS
        self.reads.append(name)
        if self.forbidden:
            raise ApiException(status=403)
        if name not in self.crds:
            raise ApiException(status=404)
        ann, served = self.crds[name]
        versions = [NS(name=v, served=sv) for v, sv in served]
        return NS(metadata=NS(annotations=ann), spec=NS(versions=versions))


BUNDLE = {"gateway.networking.k8s.io/bundle-version": "v1.6.1",
          "gateway.networking.k8s.io/channel": "experimental"}


def test_capability_resources_probe_served_versions_and_channels():
    api = FakeCustomApi({("v1", "gateways"), ("v1beta1", "referencegrants"), ("v1alpha2", "tcproutes"),
                         ("v1alpha1", "securitypolicies"), ("v1", "backendtlspolicies")},
                        forbidden={"httproutes"})
    res = {r["kind"]: r for r in probe_client(api, FakeApiext({}, forbidden=True)).capabilities()['resources']}
    assert res["Gateway"] == {"kind": "Gateway", "group": "gateway.networking.k8s.io",
                              "version": "v1", "channel": "standard",
                              "installedChannel": None, "servedVersions": None}   # CRD unreadable: probed only
    assert res["ReferenceGrant"]["version"] == "v1beta1"          # falls through v1
    assert res["TCPRoute"]["version"] == "v1alpha2"
    assert res["BackendTLSPolicy"]["version"] == "v1" and res["BackendTLSPolicy"]["channel"] == "standard"
    assert res["HTTPRoute"]["version"] is None                    # not readable
    assert res["GatewayClass"]["version"] is None                 # CRD absent
    assert res["UDPRoute"]["version"] is None
    assert res["SecurityPolicy"] == {"kind": "SecurityPolicy", "group": "gateway.envoyproxy.io",
                                     "version": "v1alpha1", "channel": "implementation",
                                     "installedChannel": None, "servedVersions": None}
    assert res["AIGatewayRoute"]["channel"] == "implementation"
    assert {"UDPRoute", "ReferenceGrant", "BackendTLSPolicy", "ListenerSet"} <= set(res)
    assert set(k8s.KIND_REGISTRY) <= set(res)
    assert all(kw == {"limit": 1, "_request_timeout": k8s.READ_TIMEOUT}
               for _, _, kw in api.calls)


def test_capabilities_read_installed_bundle_from_crds():
    crds = {
        "gateways.gateway.networking.k8s.io": (BUNDLE, [("v1", True), ("v1beta1", True), ("v1alpha2", False)]),
        "httproutes.gateway.networking.k8s.io": (BUNDLE, [("v1", True)]),
        "listenersets.gateway.networking.k8s.io": (BUNDLE, [("v1", True)]),
        "securitypolicies.gateway.envoyproxy.io": ({}, [("v1alpha1", True)]),
    }
    api = FakeApiext(crds)
    k = probe_client(FakeCustomApi({("v1", "gateways"), ("v1", "listenersets"),
                                    ("v1alpha1", "securitypolicies")}), api)
    out = k.capabilities()
    assert out["bundle"] == {"version": "v1.6.1", "channel": "experimental"}
    assert out["upstreamRelease"] == "v1.7.0"
    res = {r["kind"]: r for r in out["resources"]}
    assert res["Gateway"]["installedChannel"] == "experimental"
    assert res["Gateway"]["servedVersions"] == ["v1", "v1beta1"]            # only served: true
    assert res["Gateway"]["channel"] == "standard"                           # upstream statement unchanged
    assert res["ListenerSet"] == {"kind": "ListenerSet", "group": "gateway.networking.k8s.io",
                                  "version": "v1", "channel": "standard",
                                  "installedChannel": "experimental", "servedVersions": ["v1"]}
    assert res["SecurityPolicy"]["installedChannel"] is None                 # not a Gateway API CRD
    assert res["SecurityPolicy"]["servedVersions"] == ["v1alpha1"]
    assert res["TCPRoute"]["version"] is None and res["TCPRoute"]["servedVersions"] == []
    assert set(api.reads) == {f"{p}.{g}" for kind, (g, _v, p, _n) in k8s.KIND_REGISTRY.items()} | {
        "udproutes.gateway.networking.k8s.io", "referencegrants.gateway.networking.k8s.io",
        "backendtlspolicies.gateway.networking.k8s.io", "listenersets.gateway.networking.k8s.io"}


def test_capabilities_without_annotations_have_no_bundle():
    api = FakeApiext({"gateways.gateway.networking.k8s.io": ({}, [("v1", True)])})
    out = probe_client(FakeCustomApi({("v1", "gateways")}), api).capabilities()
    assert out["bundle"] is None
    gw = next(r for r in out["resources"] if r["kind"] == "Gateway")
    assert gw["installedChannel"] is None and gw["servedVersions"] == ["v1"] and gw["version"] == "v1"


def test_installed_bundle_reports_the_majority_version():
    # CRDs can update one at a time; the installed bundle is the version most CRDs carry
    old = {"gateway.networking.k8s.io/bundle-version": "v1.5.0",
           "gateway.networking.k8s.io/channel": "standard"}
    new = {"gateway.networking.k8s.io/bundle-version": "v1.6.1",
           "gateway.networking.k8s.io/channel": "experimental"}
    crds = {
        "gateways.gateway.networking.k8s.io": (new, [("v1", True)]),
        "httproutes.gateway.networking.k8s.io": (new, [("v1", True)]),
        "listenersets.gateway.networking.k8s.io": (old, [("v1", True)]),
    }
    out = probe_client(FakeCustomApi({("v1", "gateways")}), FakeApiext(crds)).capabilities()
    assert out["bundle"] == {"version": "v1.6.1", "channel": "experimental"}


def test_capabilities_fall_back_to_probing_when_crd_read_is_forbidden():
    api = FakeCustomApi({("v1", "gateways"), ("v1", "httproutes")})
    out = probe_client(api, FakeApiext({}, forbidden=True)).capabilities()
    assert out["bundle"] is None
    res = {r["kind"]: r for r in out["resources"]}
    assert res["Gateway"] == {"kind": "Gateway", "group": "gateway.networking.k8s.io", "version": "v1",
                              "channel": "standard", "installedChannel": None, "servedVersions": None}
    assert res["TCPRoute"]["version"] is None and res["TCPRoute"]["servedVersions"] is None


def test_extra_capability_kinds_are_not_writable():
    for kind in ("UDPRoute", "ReferenceGrant", "BackendTLSPolicy", "ListenerSet"):
        assert kind not in k8s.KIND_REGISTRY


# ---------------------------------------------------------------------------
# dry run
# ---------------------------------------------------------------------------

WRITE = {"WRITE_ENABLED": "true", "WRITE_ALLOW_UNAUTHENTICATED": "true"}


def test_dry_run_changes_nothing_and_reports_it(make, caplog):
    c = make.client(WRITE)
    with caplog.at_level("INFO", logger="gateway-api-ui.audit"):
        r = c.post("/api/apply?dryRun=true", json=BODY)
    assert r.status_code == 200
    assert r.json() == {"results": [{"kind": "HTTPRoute", "name": "a", "namespace": "n",
                                     "action": "created"}], "dryRun": True}
    assert make.kube.applied == [] and len(make.kube.dry_runs) == 1
    assert '"verb": "create (dry-run)"' in caplog.text
    assert c.post("/api/apply", json=BODY).json()["dryRun"] is False
    assert len(make.kube.applied) == 1


def test_dry_run_needs_the_same_authorization_and_checks(make):
    c = make.client({**HEADER_ENV, "WRITE_ENABLED": "true"})
    reader = {"X-Auth-Request-User": "r", "X-Auth-Request-Groups": "readers"}
    assert c.post("/api/apply?dryRun=true", json=BODY).status_code == 401
    assert c.post("/api/apply?dryRun=true", json=BODY, headers=reader).status_code == 403
    ops = {"X-Auth-Request-User": "o", "X-Auth-Request-Groups": "readers,ops"}
    assert c.post("/api/apply?dryRun=true", json=BODY, headers={**ops, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post("/api/apply?dryRun=true", json={"yaml": "# " + "x" * 300000}, headers=ops).status_code == 413
    assert c.post("/api/apply?dryRun=true", json=BODY, headers=ops).status_code == 200
    assert make.kube.applied == []


def test_dry_run_errors_like_apply(make):
    make.kube.apply_error = api_exception(422, "Invalid", "spec.rules is invalid")
    r = make.client(WRITE).post("/api/apply?dryRun=true", json=BODY)
    assert r.status_code == 422 and r.json()["detail"] == "apply failed: spec.rules is invalid"


class RecordingCustom:
    def __init__(self, exists):
        self.exists, self.calls = exists, []

    def create_namespaced_custom_object(self, group, version, ns, plural, obj, **kw):
        self.calls.append(("create", kw))
        if self.exists:
            raise ApiException(status=409)
        return obj

    def get_namespaced_custom_object(self, *a, **kw):
        return {"metadata": {"resourceVersion": "7"}}

    def replace_namespaced_custom_object(self, group, version, ns, plural, name, obj, **kw):
        self.calls.append(("replace", kw))
        return obj


@pytest.mark.parametrize("exists,expected", [(False, ["create"]), (True, ["create", "replace"])])
def test_kube_client_dry_run_passes_dry_run_all_on_both_paths(exists, expected):
    api = RecordingCustom(exists)
    k = probe_client(api)
    obj = {"kind": "HTTPRoute", "apiVersion": "gateway.networking.k8s.io/v1",
           "metadata": {"name": "a", "namespace": "n"}}
    k._cache["x"] = "keep"
    k.apply_object(dict(obj), dry_run=True)
    assert [c for c, _ in api.calls] == expected
    assert all(kw == {"dry_run": "All", "_request_timeout": k8s.WRITE_TIMEOUT}
               for _, kw in api.calls)
    assert "x" in k._cache                                  # cache untouched by a dry run
    api.calls.clear()
    k.apply_object(dict(obj))
    assert all(kw == {"_request_timeout": k8s.WRITE_TIMEOUT} for _, kw in api.calls)
    assert "x" not in k._cache                              # a real apply invalidates


# ---------------------------------------------------------------------------
# /api/object health
# ---------------------------------------------------------------------------

def test_object_health_for_route_and_gateway(make):
    c = make.client()
    r = c.get("/api/object", params={"kind": "HTTPRoute", "name": "web", "namespace": "team-a"}).json()
    assert r["health"] == "unknown" and "raw" in r and "yaml" in r        # no parent status reported
    g = c.get("/api/object", params={"kind": "Gateway", "name": "gw", "namespace": "team-a"}).json()
    assert g["health"] == "ok" and g["listenerConditions"] == []


def test_object_health_matches_list_views():
    import test_health as th
    for kind, obj in (("Gateway", th.EDGE), ("Gateway", th.LEGACY), ("GatewayClass", th.ORPHAN_CLASS)):
        view = (model.gateway_view if kind == "Gateway" else model.gatewayclass_view)(obj)
        assert model.object_health(kind, obj)["health"] == view["health"]
    edge = model.object_health("Gateway", th.EDGE)
    assert edge["health"] == "error"
    assert any(c["listener"] == "https" and c["status"] == "False" for c in edge["listenerConditions"])
    assert model.object_health("HTTPRoute", th.route(th.OK))["health"] == "ok"
    assert model.object_health("SecurityPolicy", {"status": {}})["health"] == "unknown"
    assert model.object_health("AIGatewayRoute", {})["health"] == "unknown"
