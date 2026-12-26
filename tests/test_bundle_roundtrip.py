"""Live cluster versus opened bundle, over forty different objects.

One cluster holds forty objects of every kind the dashboard knows. Export it
unredacted, open the bundle the way a supporter does, and compare every read answer
- including the object detail of every kind, the related-resource graph and a
traffic trace - with the live app over the same cluster. Differences are allowed
only where DIFFS documents them, each with its reason. The redacted export of the
same cluster must then carry no marker value anywhere, while the unredacted one
does carry them, so the absence cannot pass for an empty check.
"""

from __future__ import annotations

import copy
import io
import json
import zipfile

import bundle
import pytest
import yaml
from app import create_app
from fakes import FakeKube
from fastapi.testclient import TestClient
from k8s import AI_GROUP, ENVOY_GW_GROUP, GROUP, KIND_REGISTRY, POLICY_KINDS
from settings import Settings

ENV = {"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers"}
READER = {"X-Auth-Request-User": "alice", "X-Auth-Request-Groups": "readers"}
NS = "team-a"

# Marker values planted in the fields a supporter would look at; the redacted export
# must carry none of them, the unredacted one must carry them all.
MARKER_HOST = "backend.attacker.test"
MARKER_ADDR = "198.51.100.77"
MARKER_ADDR_6 = "fd00:1234:5678::abcd"
MARKER_MAIL = "boss@example.com"

PLACEHOLDER_NS = "namespace-1"   # the name the export gives the scope's namespace


def _cond(kind: str) -> dict:
    return {"type": kind, "status": "True", "reason": "Ok",
            "lastTransitionTime": "2026-12-01T00:00:00Z", "message": "as expected"}


def gateway_class() -> dict:
    return {"apiVersion": f"{GROUP}/v1", "kind": "GatewayClass",
            "metadata": {"name": "prod-class"},
            "spec": {"controllerName": "gateway.envoyproxy.io/gatewayclass-controller",
                     "description": "the production class"},
            "status": {"conditions": [_cond("Accepted")],
                       "supportedFeatures": [{"name": "HTTPRoute"}, {"name": "TLSRoute"}]}}


def gateway(i: int) -> dict:
    gw = {"apiVersion": f"{GROUP}/v1", "kind": "Gateway",
          "metadata": {"name": f"edge-{i}", "namespace": NS,
                       "labels": {"app.kubernetes.io/name": "edge"},
                       "annotations": {"gateway.networking.k8s.io/note": f"row {i}"},
                       "creationTimestamp": "2026-12-01T00:00:00Z"},
          "spec": {"gatewayClassName": "prod-class",
                   "listeners": [{"name": "http", "port": 80, "protocol": "HTTP",
                                  "allowedRoutes": {"namespaces": {
                                      "from": "Same",
                                      "selector": {"matchLabels": {
                                          "kubernetes.io/metadata.name": NS}}}}}],
                   "addresses": [{"type": "IPAddress", "value": f"10.0.0.{i}"}]},
          "status": {"conditions": [_cond("Accepted"), _cond("Programmed")],
                     "listeners": [{"name": "http", "conditions": [_cond("Ready")],
                                    "supportedKinds": [{"group": GROUP, "kind": "HTTPRoute"},
                                                       {"group": GROUP, "kind": "GRPCRoute"}]}]}}
    if i <= 3:  # half of the gateways terminate TLS for one certificate each
        gw["spec"]["listeners"].append(
            {"name": "https", "port": 443, "protocol": "HTTPS",
             "tls": {"mode": "Terminate",
                     "certificateRefs": [{"kind": "Secret", "name": f"edge-{i}-tls"}]}})
    if i == 2:
        gw["status"]["addresses"] = [{"type": "Hostname", "value": MARKER_HOST}]
    if i == 3:
        gw["spec"]["addresses"] = [{"type": "IPAddress", "value": MARKER_ADDR}]
    if i == 4:
        gw["status"]["addresses"] = [{"type": "IPAddress", "value": MARKER_ADDR_6}]
    return gw


def _route(kind: str, name: str, spec: dict) -> dict:
    return {"apiVersion": f"{GROUP}/v1", "kind": kind,
            "metadata": {"name": name, "namespace": NS,
                         "labels": {"app.kubernetes.io/name": name},
                         "annotations": {"gateway.networking.k8s.io/note": f"row {name}"},
                         "creationTimestamp": "2026-12-01T00:00:00Z"},
            "spec": spec,
            "status": {"parents": [{"parentRef": {"name": spec["parentRefs"][0]["name"],
                                                  "namespace": NS},
                                    "controllerName": "gateway.envoyproxy.io/gatewayclass-controller",
                                    "conditions": [_cond("Accepted")]}]}}


def _service_ref(port: int = 80) -> dict:
    return {"group": "", "kind": "Service", "name": "svc", "port": port, "weight": 1}


def http_route(i: int) -> dict:
    spec = {"parentRefs": [{"name": f"edge-{(i - 1) % 6 + 1}", "sectionName": "http"}],
            "hostnames": [f"{chr(96 + i)}.example"],
            "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": f"/v{i}"}}],
                       "backendRefs": [_service_ref()]}]}
    if i == 2:
        spec["rules"][0]["filters"] = [
            {"type": "RequestHeaderModifier",
             "requestHeaderModifier": {"set": [{"name": "X-Row", "value": f"row-{i}"}]}}]
    if i == 3:
        spec["hostnames"] = [MARKER_HOST]       # the leak control for the redacted walk
    if i == 4:
        spec["rules"][0]["timeouts"] = {"request": "10s", "backendRequest": "5s"}
    route = _route("HTTPRoute", f"web-{i}", spec)
    if i == 5:
        route["metadata"]["annotations"]["gateway.networking.k8s.io/note"] = MARKER_MAIL
    return route


def grpc_route(i: int) -> dict:
    return _route("GRPCRoute", f"grpc-{i}",
                  {"parentRefs": [{"name": f"edge-{i}"}],
                   "hostnames": [f"grpc{i}.example"],
                   "rules": [{"matches": [{"method": {"service": f"shop.v{i}.Cart",
                                                      "method": "GetCart"}}],
                              "backendRefs": [_service_ref()]}]})


def tls_route(i: int) -> dict:
    return _route("TLSRoute", f"tls-{i}",
                  {"parentRefs": [{"name": f"edge-{i}"}],
                   "hostnames": [f"tls{i}.example"],
                   "rules": [{"backendRefs": [_service_ref(443)]}]})


def tcp_route(i: int) -> dict:
    return _route("TCPRoute", f"tcp-{i}",
                  {"parentRefs": [{"name": f"edge-{i}"}],
                   "rules": [{"backendRefs": [_service_ref(5432)]}]})


def _policy(kind: str, name: str, group: str, target: dict, spec: dict) -> dict:
    return {"apiVersion": f"{group}/v1alpha1", "kind": kind,
            "metadata": {"name": name, "namespace": NS,
                         "labels": {"app.kubernetes.io/name": name},
                         "creationTimestamp": "2026-12-01T00:00:00Z"},
            "spec": {"targetRefs": [target], **spec},
            "status": {"conditions": [_cond("Accepted")]}}


def security_policy(i: int) -> dict:
    spec = [{}, {"cors": {"allowOrigins": ["https://shop.example"]}},
            {"clientIPDetection": {"xForwardedFor": {}}}]
    return _policy("SecurityPolicy", f"sec-{i}", ENVOY_GW_GROUP,
                   {"group": GROUP, "kind": "Gateway", "name": f"edge-{i}"}, spec[i - 1])


def client_traffic_policy(i: int) -> dict:
    spec = [{"http1": {"enableTrailers": True}}, {"connection": {"bufferLimit": "64Ki"}}]
    return _policy("ClientTrafficPolicy", f"ctp-{i}", ENVOY_GW_GROUP,
                   {"group": GROUP, "kind": "Gateway", "name": f"edge-{i + 3}"}, spec[i - 1])


def backend_traffic_policy(i: int) -> dict:
    spec = [{"timeout": {"tcp": {"connectTimeout": "5s"}}}, {"retry": {"numRetries": 3}}]
    return _policy("BackendTrafficPolicy", f"btp-{i}", ENVOY_GW_GROUP,
                   {"group": GROUP, "kind": "HTTPRoute", "name": f"web-{i}"}, spec[i - 1])


def backend_security_policy(i: int) -> dict:
    spec = [{"s3": {"bucket": f"rows-{i}", "region": "us-east-1"}},
            {"oidc": {"provider": {"issuer": "https://issuer.example"}}}]
    return _policy("BackendSecurityPolicy", f"bsp-{i}", AI_GROUP,
                   {"group": GROUP, "kind": "HTTPRoute", "name": f"web-{i + 2}"}, spec[i - 1])


def ai_gateway_route(i: int) -> dict:
    return {"apiVersion": f"{AI_GROUP}/v1alpha1", "kind": "AIGatewayRoute",
            "metadata": {"name": f"ai-{i}", "namespace": NS,
                         "labels": {"app.kubernetes.io/name": f"ai-{i}"}},
            "spec": {"parentRefs": [{"name": "edge-6"}],
                     "hostnames": [f"ai{i}.example"],
                     "rules": [{"backendRefs": [_service_ref()]}]},
            "status": {"conditions": [_cond("Accepted")]}}


def certificate(i: int) -> dict:
    dns = [f"edge-{i}.example"] + ([MARKER_HOST] if i == 2 else [])
    return {"apiVersion": "cert-manager.io/v1", "kind": "Certificate",
            "metadata": {"name": f"edge-{i}-cert", "namespace": NS},
            "spec": {"secretName": f"edge-{i}-tls", "dnsNames": dns,
                     "issuerRef": {"name": "letsencrypt", "kind": "ClusterIssuer"}},
            "status": {"conditions": [_cond("Ready")],
                       "notAfter": "2027-06-01T00:00:00Z"}}


class Cluster(FakeKube):
    """The forty objects as a whole cluster; the counts are pinned by a test below."""

    def __init__(self) -> None:
        super().__init__()
        self.cert_state = "ok"
        self.certs = [certificate(i) for i in range(1, 7)]
        self._all = ([gateway_class()] + [gateway(i) for i in range(1, 7)]
                     + [http_route(i) for i in range(1, 10)]
                     + [grpc_route(i) for i in range(1, 4)]
                     + [tls_route(i) for i in range(1, 3)]
                     + [tcp_route(i) for i in range(1, 3)]
                     + [security_policy(i) for i in range(1, 4)]
                     + [client_traffic_policy(i) for i in range(1, 3)]
                     + [backend_traffic_policy(i) for i in range(1, 3)]
                     + [backend_security_policy(i) for i in range(1, 3)]
                     + [ai_gateway_route(i) for i in range(1, 3)])
        self._by_plural: dict[str, list[dict]] = {}
        for o in self._all + self.certs:
            kind = o["kind"]
            plural = "certificates" if kind == "Certificate" else KIND_REGISTRY[kind][2]
            self._by_plural.setdefault(plural, []).append(o)

    def _in(self, plural: str, namespace=None) -> list[dict]:
        return [o for o in self._by_plural.get(plural, [])
                if namespace in (None, o["metadata"].get("namespace"))]

    def list_kind(self, kind, namespace=None):
        plural = "certificates" if kind == "Certificate" else (
            KIND_REGISTRY[kind][2] if kind in KIND_REGISTRY else None)
        if plural is None:
            return []
        if kind == "GatewayClass":          # cluster-scoped: no namespace filter
            return list(self._by_plural.get(plural, []))
        return self._in(plural, namespace)

    def list_gateway(self, plural, namespace=None):
        return self._in(plural, namespace)

    def list_ai(self, plural, namespace=None):
        return self._in(plural, namespace)

    def policy_available(self, kind):
        return kind in POLICY_KINDS

    def capabilities(self):
        base = super().capabilities()
        return {**base, "resources": base["resources"] + [
            {"kind": kind, "group": group, "version": "v1alpha1", "channel": "standard",
             "installedChannel": "standard", "servedVersions": ["v1alpha1"]}
            for kind, group in (("SecurityPolicy", ENVOY_GW_GROUP),
                                ("ClientTrafficPolicy", ENVOY_GW_GROUP),
                                ("BackendTrafficPolicy", ENVOY_GW_GROUP),
                                ("BackendSecurityPolicy", AI_GROUP))]}


# ------------------------------------------------------------------ the routes

OBJECT_QUERIES = [
    ("GatewayClass", "prod-class", ""),
    ("Gateway", "edge-1", NS), ("Gateway", "edge-2", NS),
    ("Gateway", "edge-3", NS), ("Gateway", "edge-4", NS),
    ("HTTPRoute", "web-1", NS), ("HTTPRoute", "web-5", NS),
    ("GRPCRoute", "grpc-1", NS), ("TLSRoute", "tls-1", NS), ("TCPRoute", "tcp-1", NS),
    ("SecurityPolicy", "sec-1", NS), ("ClientTrafficPolicy", "ctp-1", NS),
    ("BackendTrafficPolicy", "btp-1", NS), ("BackendSecurityPolicy", "bsp-1", NS),
    ("AIGatewayRoute", "ai-1", NS),
]
RELATED_QUERIES = [("GatewayClass", "prod-class"), ("Gateway", "edge-1"),
                   ("HTTPRoute", "web-1"), ("SecurityPolicy", "sec-1"),
                   ("AIGatewayRoute", "ai-1")]

ROUTES = [
    "/api/context",
    f"/api/overview?namespace={NS}",
    "/api/gatewayclasses",
    f"/api/gateways?namespace={NS}",
    f"/api/routes?namespace={NS}",
    f"/api/policies?namespace={NS}",
    f"/api/ai/routes?namespace={NS}",
    f"/api/graph?namespace={NS}",
    "/api/namespaces",
    "/api/namespaces/all",
    f"/api/services?namespace={NS}",
    "/api/trace?host=a.example&path=/",
    "/api/capabilities",
    f"/api/index?namespace={NS}",
    "/api/metrics/routes",
    f"/api/metrics/route?namespace={NS}&name=web-1",
    "/api/metrics/check",
] + [f"/api/object?kind={kind}&name={name}" + (f"&namespace={ns}" if ns else "")
     for kind, name, ns in OBJECT_QUERIES] \
  + [f"/api/related?kind={kind}&name={name}" + (f"&namespace={NS}" if kind != "GatewayClass" else "")
     for kind, name in RELATED_QUERIES]

# In the redacted bundle every namespace is renamed, so the same walk uses the
# placeholder name; the answers must still open and must carry no marker.
REDACTED_ROUTES = [r.replace(f"namespace={NS}", f"namespace={PLACEHOLDER_NS}") for r in ROUTES]


# ------------------------------------------------------- the documented differences

DIFFS = """
1. /api/context: `context` names the bundle instead of a kube context, and a `bundle`
   object (scope, exportedAt, dashboardVersion, redacted, skipped) is added.
2. /api/services: a bundle names the Services but stores no specs, so type,
   clusterIP and ports are absent on the bundle side; the Service names match.
3. /api/trace: a bundle holds no namespace labels, so the notes honestly say the
   allowedRoutes selectors were evaluated with kubernetes.io/metadata.name only.
4. /api/trace: a bundle holds no Service ports, so the backend note says the bundle
   does not hold the Service's ports (the health comes from the exported endpoints).
5. every answer: the export strips server bookkeeping the dashboard never shows
   (uid; see SECURITY.md), so it is dropped on both sides before comparing.
6. /api/object: the export re-inserts labels and annotations at the end of the
   metadata (the allow-list walk in the export), so the yaml text is compared as
   data, not as text; `raw` is compared exactly.
7. every answer: a certificate's `secondsLeft` counts down from the wall clock, so
   two answers read seconds apart cannot match; it is compared by the hour.
8. /api/context: `cacheMode` names how the listing is served ("ttl" live, "bundle"
   in an export) and is dropped on both sides before comparing.
"""


def _drop_bookkeeping(node):
    """DIFF 5: drop `uid` wherever it appears, on both sides."""
    if isinstance(node, dict):
        return {k: _drop_bookkeeping(v) for k, v in node.items() if k != "uid"}
    if isinstance(node, list):
        return [_drop_bookkeeping(v) for v in node]
    return node


def _bucket_seconds_left(node):
    """DIFF 7: a certificate countdown is compared by the hour it falls in."""
    if isinstance(node, dict):
        return {k: _bucket_seconds_left(v) if k != "secondsLeft"
                else (v // 3600 if isinstance(v, int) and not isinstance(v, bool) else v)
                for k, v in node.items()}
    if isinstance(node, list):
        return [_bucket_seconds_left(v) for v in node]
    return node


def normalize(path: str, body, side: str):
    """Apply DIFFS: put each side into the shape the comparison allows.

    The fixtures carry no third-party annotations and no managedFields, so the
    export's allow-list stripping (proven by test_bundle.py) is a no-op here and the
    object detail can be compared exactly, YAML text included.
    """
    body = _bucket_seconds_left(_drop_bookkeeping(body))
    if path == "/api/context":
        # the two sides run different cache modes by design (diff 8); compared without it
        body = {k: v for k, v in body.items() if k != "cacheMode"}
    if path == "/api/context" and side == "bundle":                       # 1
        body = {**body, "context": "fake"}
        body.pop("bundle", None)
    elif path == f"/api/services?namespace={NS}" and side == "live":      # 2
        body = {**body, "items": [{**i, "ports": []} for i in body["items"]]}
    elif path.startswith("/api/trace") and side == "bundle":              # 3 + 4
        body = copy.deepcopy(body)
        body["notes"] = [n for n in body.get("notes") or []
                         if not n.startswith("Namespace labels are not readable")]
        winner = (body.get("gateways") or [{}])[0].get("winner")
        for b in (winner or {}).get("backends") or []:
            b["notes"] = [n for n in b.get("notes") or []
                          if n != "the bundle does not hold the Service's ports"]
    elif path.startswith("/api/object"):                                  # 6
        body = dict(body)
        body["yaml"] = yaml.safe_load(body["yaml"])
    return body


# ------------------------------------------------------------------- the tests


def live_client(kube: Cluster) -> TestClient:
    return TestClient(create_app(Settings.from_env(ENV), kube_factory=lambda: kube))


def opened_client(tmp_path, kube: Cluster, redact: bool) -> TestClient:
    data, _count, _stem = bundle.build(kube, namespace=NS, redact=redact)
    path = tmp_path / ("bundle-redacted.zip" if redact else "bundle.zip")
    path.write_bytes(data)
    return TestClient(create_app(Settings.from_env({**ENV, "BUNDLE_FILE": str(path)})))


def test_the_cluster_holds_forty_objects():
    _data, count, stem = bundle.build(Cluster(), namespace=NS, redact=False)
    assert count == 40 and stem == NS


def test_the_manifest_counts_every_kind():
    data, _count, _stem = bundle.build(Cluster(), namespace=NS, redact=False)
    manifest = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("manifest.json"))
    assert manifest["objectCounts"] == {
        "GatewayClass": 1, "Gateway": 6, "HTTPRoute": 9, "GRPCRoute": 3, "TLSRoute": 2,
        "TCPRoute": 2, "SecurityPolicy": 3, "ClientTrafficPolicy": 2,
        "BackendTrafficPolicy": 2, "BackendSecurityPolicy": 2, "AIGatewayRoute": 2,
        "Certificate": 6}


@pytest.mark.parametrize("path", ROUTES)
def test_round_trip_unredacted_matches_the_live_app(tmp_path, path):
    """The heart: open the unredacted export of the same cluster and compare the read
    answer with the live app over that cluster. Only DIFFS may differ."""
    kube = Cluster()
    a = live_client(kube).get(path, headers=READER)
    b = opened_client(tmp_path, kube, redact=False).get(path, headers=READER)
    assert a.status_code == b.status_code == 200, (path, a.text, b.text)
    got = normalize(path, b.json(), "bundle")
    want = normalize(path, a.json(), "live")
    assert got == want, f"{path} differs beyond the documented set:{DIFFS}"


@pytest.mark.parametrize("path", REDACTED_ROUTES)
def test_round_trip_redacted_carries_no_markers(tmp_path, path):
    """The redacted export, opened as a supporter opens it: it opens, every walk
    answer works, and no marker value appears anywhere in it."""
    kube = Cluster()
    b = opened_client(tmp_path, kube, redact=True).get(path, headers=READER)
    assert b.status_code == 200, (path, b.text)
    body = json.dumps(b.json())
    for marker in (MARKER_HOST, MARKER_ADDR, MARKER_ADDR_6, MARKER_MAIL, NS):
        assert marker not in body, (path, marker)


def test_the_unredacted_bundle_carries_the_markers(tmp_path):
    """The control for the redacted walk above: the unredacted answers do carry every
    marker, so the absences there cannot pass for an empty check."""
    c = opened_client(tmp_path, Cluster(), redact=False)
    seen = ""
    for path in ROUTES:
        r = c.get(path, headers=READER)
        assert r.status_code == 200, (path, r.text)
        seen += json.dumps(r.json(), default=str)
    for marker in (MARKER_HOST, MARKER_ADDR, MARKER_ADDR_6, MARKER_MAIL, NS):
        assert marker in seen, marker
