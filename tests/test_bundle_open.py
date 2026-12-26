"""Opening a diagnostics bundle (BUNDLE_FILE): hardened reader, BundleKube, round trip.

The heart is the round trip: the same fake cluster is exported (unredacted and
redacted), the file is opened the way a supporter opens it (BUNDLE_FILE, no kube
factory), and every read route of the bundle app is compared against the live app
over the same cluster. Differences are allowed only where EXPECTED_DIFFS documents
them, each with its reason.

Every reader limit has its own test; each one fails when its rule is removed.
"""

from __future__ import annotations

import copy
import io
import json
import struct
import subprocess
import sys
import warnings
import zipfile

import bundle
import bundle_source
import pytest
from auth import ConfigError
from bundle_source import FORMAT_VERSION, BundleError, BundleKube, load_bundle
from fakes import CLASS, GW, ROUTE, FakeKube
from fastapi.testclient import TestClient
from k8s import GROUP, KubeClient, resource_id
from settings import Settings

ENV = {"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers"}
READER = {"X-Auth-Request-User": "alice", "X-Auth-Request-Groups": "readers"}
NS = "team-a"
MARKER_HOST = "backend.attacker.test"
MARKER_ADDR = "198.51.100.77"


# --------------------------------------------------------------------- helpers


def export_bytes(kube: FakeKube | None = None, redact: bool = True) -> bytes:
    """A valid bundle from the fake cluster, built exactly as /api/diagnostics does."""
    data, _count, _stem = bundle.build(kube or FakeKube(), namespace=NS, redact=redact)
    return data


def base_entries(**overrides: bytes) -> dict[str, bytes]:
    """The entries of an unredacted export (team-a paths), with replacements by name."""
    with zipfile.ZipFile(io.BytesIO(export_bytes(redact=False))) as zf:
        entries = {n: zf.read(n) for n in zf.namelist()}
    entries.update(overrides)
    return entries


def as_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def load(tmp_path, data: bytes) -> bundle_source.Bundle:
    path = tmp_path / "bundle.zip"
    path.write_bytes(data)
    return load_bundle(str(path))


def open_app(tmp_path, kube: FakeKube | None = None, redact: bool = True) -> TestClient:
    """An app that opened a bundle file the way a supporter does: BUNDLE_FILE, no factory."""
    path = tmp_path / "bundle.zip"
    path.write_bytes(export_bytes(kube, redact=redact))
    settings = Settings.from_env({**ENV, "BUNDLE_FILE": str(path)})
    return TestClient(create_app(settings))


from app import create_app  # noqa: E402  (after the fakes import for readable ordering)

# Every read route a bundle dashboard must serve; the round trip walks all of them.
READ_ROUTES = [
    "/api/context",
    "/api/overview?namespace=" + NS,
    "/api/gatewayclasses",
    "/api/gateways?namespace=" + NS,
    "/api/routes?namespace=" + NS,
    "/api/policies?namespace=" + NS,
    "/api/ai/routes?namespace=" + NS,
    "/api/graph?namespace=" + NS,
    "/api/namespaces",
    "/api/namespaces/all",
    "/api/services?namespace=" + NS,
    "/api/object?kind=Gateway&name=gw&namespace=" + NS,
    "/api/object?kind=GatewayClass&name=eg",
    "/api/object?kind=HTTPRoute&name=web&namespace=" + NS,
    "/api/related?kind=Gateway&name=gw&namespace=" + NS,
    "/api/trace?host=a.example&path=/",
    "/api/capabilities",
    "/api/index?namespace=" + NS,
    "/api/metrics/routes",
    "/api/metrics/route?namespace=" + NS + "&name=web",
    "/api/metrics/check",
]

# The only differences the round trip may find, each with its reason. Everything else
# must be byte-identical JSON, or the export or the reader has a gap.
EXPECTED_DIFFS = """
1. /api/context: `context` names the bundle instead of a kube context, and a `bundle`
   object (scope, exportedAt, dashboardVersion, redacted, skipped) is added.
2. /api/object: the export strips third-party annotations (allow-list), so the yaml
   text is dropped from the comparison and annotations are stripped from both sides
   (the allow-list itself is proven by the export tests in test_bundle.py).
3. /api/services: a bundle names the Services but stores no specs, so type,
   clusterIP and ports are absent on the bundle side; the Service names match.
4. /api/trace: a bundle holds no namespace labels, so the notes honestly say the
   allowedRoutes selectors were evaluated with kubernetes.io/metadata.name only.
5. /api/trace: a bundle holds no Service ports, so the backend note says the bundle
   does not hold the Service's ports (the health comes from the exported endpoints).
6. every answer: the export strips server bookkeeping the dashboard never renders
   (uid; SECURITY.md names the fields), so it is dropped on both sides before
   comparing.
7. /api/context: `cacheMode` names how the listing is served ("ttl" live, "bundle"
   in an export) and is dropped on both sides before comparing.
"""


def _drop_bookkeeping(node):
    """DIFF 6: `uid` is server bookkeeping the export removes; drop it on both sides."""
    if isinstance(node, dict):
        return {k: _drop_bookkeeping(v) for k, v in node.items() if k != "uid"}
    if isinstance(node, list):
        return [_drop_bookkeeping(v) for v in node]
    return node


def normalize(path: str, body, side: str):
    """Apply EXPECTED_DIFFS: put each side into the shape the comparison allows."""
    body = _drop_bookkeeping(body)
    if path == "/api/context":
        # the two sides run different cache modes by design (diff 7); compared without it
        body = {k: v for k, v in body.items() if k != "cacheMode"}
    if path == "/api/context" and side == "bundle":                       # 1
        body = {**body, "context": "fake"}
        body.pop("bundle", None)
    elif path.startswith("/api/object"):                                  # 2
        body = dict(body)
        body.pop("yaml", None)                     # same annotation difference as raw
        raw = copy.deepcopy(body["raw"])
        # the allow-list itself is proven by the export tests; here annotations are
        # compared loosely, on both sides
        raw.get("metadata", {}).pop("annotations", None)
        body["raw"] = raw
    elif path == "/api/services?namespace=" + NS and side == "live":      # 3
        body = {**body, "items": [{**i, "ports": []} for i in body["items"]]}
    elif path.startswith("/api/trace") and side == "bundle":              # 4 + 5
        body = copy.deepcopy(body)
        body["notes"] = [n for n in body.get("notes") or []
                         if not n.startswith("Namespace labels are not readable")]
        winner = (body.get("gateways") or [{}])[0].get("winner")
        for b in (winner or {}).get("backends") or []:
            b["notes"] = [n for n in b.get("notes") or []
                          if n != "the bundle does not hold the Service's ports"]
    return body


# ------------------------------------------------------------------- the reader


def test_valid_bundle_opens_with_its_objects(tmp_path):
    b = load(tmp_path, export_bytes(redact=False))
    assert b.manifest["formatVersion"] == FORMAT_VERSION
    assert b.manifest["scope"] == {"type": "namespace", "namespace": NS}
    assert sorted(p for p, _o in b.objects) == ["gatewayclasses", "gateways", "httproutes"]
    assert b.skipped == []


def test_a_bundle_that_is_not_a_zip_is_one_sentence(tmp_path):
    with pytest.raises(BundleError, match="not a valid zip archive") as e:
        load(tmp_path, b"this is not a zip file")
    assert "\n" not in str(e.value) and str(e.value).endswith(".")


def test_a_file_beyond_the_size_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(bundle_source, "MAX_BUNDLE_FILE_BYTES", 10)
    with pytest.raises(BundleError, match="larger than"):
        load(tmp_path, export_bytes())


def test_too_many_entries_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(bundle_source, "MAX_BUNDLE_ENTRIES", 2)
    with pytest.raises(BundleError, match="more than 2 entries"):
        load(tmp_path, export_bytes())


def test_an_entry_beyond_the_per_entry_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(bundle_source, "MAX_ENTRY_BYTES", 10)
    with pytest.raises(BundleError, match="one entry may hold"):
        load(tmp_path, export_bytes())


def test_a_bundle_beyond_the_total_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(bundle_source, "MAX_TOTAL_BYTES", 10)
    with pytest.raises(BundleError, match="the most a bundle may hold"):
        load(tmp_path, export_bytes())


def test_a_zip_bomb_is_refused_by_its_compression_ratio(tmp_path):
    bomb = "0" * (4 * 1024 * 1024)  # 4 MiB of one digit: deflates to a few KiB
    data = as_zip(base_entries(**{"objects/gateways/team-a/bomb.yaml": bomb.encode()}))
    with pytest.raises(BundleError, match="zip bomb"):
        load(tmp_path, data)


def test_an_encrypted_entry_is_refused(tmp_path):
    raw = bytearray(as_zip(base_entries()))
    # set the "encrypted" general-purpose bit in every central directory header
    at = 0
    while True:
        at = raw.find(b"PK\x01\x02", at)
        if at < 0:
            break
        raw[at + 8] |= 0x1
        at += 4
    with pytest.raises(BundleError, match="encrypted"):
        load(tmp_path, bytes(raw))


def test_folder_and_link_entries_are_refused(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in base_entries().items():
            zf.writestr(name, data)
        zf.writestr("objects/gateways/team-a/", "")          # a directory entry
        link = zipfile.ZipInfo("objects/gateways/team-a/link.yaml", (1980, 1, 1, 0, 0, 0))
        link.external_attr = 0o120777 << 16                  # a symlink
        zf.writestr(link, "elsewhere")
    with pytest.raises(BundleError, match="folder or a link"):
        load(tmp_path, buf.getvalue())


def test_the_same_name_twice_is_refused(tmp_path):
    entries = base_entries()
    buf = io.BytesIO()
    with warnings.catch_warnings():        # the duplicate name is the point of this test
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("manifest.json", entries["manifest.json"])
            zf.writestr("manifest.json", entries["manifest.json"])
    with pytest.raises(BundleError, match="appears twice"):
        load(tmp_path, buf.getvalue())


def test_an_entry_outside_the_layout_is_refused(tmp_path):
    with pytest.raises(BundleError, match="not part of a diagnostics bundle"):
        load(tmp_path, as_zip(base_entries(**{"readme.txt": b"hello"})))


def test_a_name_with_path_parts_is_refused(tmp_path):
    moved = base_entries()["objects/gatewayclasses/eg.yaml"]
    with pytest.raises(BundleError, match="not part of a diagnostics bundle"):
        load(tmp_path, as_zip({"objects/../eg.yaml": moved}))


def test_a_bundle_without_manifest_is_refused(tmp_path):
    entries = base_entries()
    del entries["manifest.json"]
    with pytest.raises(BundleError, match=r"no manifest\.json"):
        load(tmp_path, as_zip(entries))


def test_a_manifest_that_is_not_json_or_not_an_object_is_refused(tmp_path):
    with pytest.raises(BundleError, match="not valid JSON"):
        load(tmp_path, as_zip(base_entries(**{"manifest.json": b"not json"})))
    with pytest.raises(BundleError, match="not a JSON object"):
        load(tmp_path, as_zip(base_entries(**{"manifest.json": b"[1, 2]"})))


def test_a_bundle_from_a_newer_dashboard_is_refused_with_advice(tmp_path):
    raw = json.dumps({**json.loads(base_entries()["manifest.json"]),
                      "formatVersion": FORMAT_VERSION + 1}).encode()
    with pytest.raises(BundleError, match="newer version"):
        load(tmp_path, as_zip(base_entries(**{"manifest.json": raw})))


def test_a_malformed_format_version_is_refused(tmp_path):
    for version in ("2", "0", "1.5", True):
        raw = json.dumps({**json.loads(base_entries()["manifest.json"]),
                          "formatVersion": version}).encode()
        with pytest.raises(BundleError, match="format version"):
            load(tmp_path, as_zip(base_entries(**{"manifest.json": raw})))


def test_a_bundle_from_before_the_format_field_still_opens(tmp_path):
    raw = json.loads(base_entries()["manifest.json"])
    raw.pop("formatVersion")
    b = load(tmp_path, as_zip(base_entries(**{"manifest.json": json.dumps(raw).encode()})))
    assert len(b.objects) == 3


def test_a_broken_object_file_is_one_sentence(tmp_path):
    body = b"%%%\n\t- ["
    with pytest.raises(BundleError, match="not valid YAML"):
        load(tmp_path, as_zip(base_entries(**{"objects/gateways/team-a/x.yaml": body})))


def test_yaml_aliases_in_an_object_are_refused(tmp_path):
    body = b"a: &x {kind: Gateway}\nb: *x\n"
    with pytest.raises(BundleError, match="aliases"):
        load(tmp_path, as_zip(base_entries(**{"objects/gateways/team-a/x.yaml": body})))


def test_two_documents_in_one_object_file_are_refused(tmp_path):
    body = b"kind: Gateway\nmetadata:\n  name: a\n---\nkind: Gateway\nmetadata:\n  name: b\n"
    with pytest.raises(BundleError, match="one YAML document"):
        load(tmp_path, as_zip(base_entries(**{"objects/gateways/team-a/x.yaml": body})))


def test_damaged_entry_data_is_a_checksum_sentence(tmp_path):
    entries = base_entries()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:  # stored: the payload is plain
        for name, data in entries.items():
            zf.writestr(name, data)
    raw = bytearray(buf.getvalue())
    with zipfile.ZipFile(io.BytesIO(bytes(raw))) as zf:
        info = zf.getinfo("objects/gateways/team-a/gw.yaml")
        n_len, e_len = struct.unpack_from("<HH", raw, info.header_offset + 26)
        payload = info.header_offset + 30 + n_len + e_len
    raw[payload + 3] ^= 0xFF              # one flipped bit inside the stored payload
    with pytest.raises(BundleError, match="damaged"):
        load(tmp_path, bytes(raw))


def test_unknown_and_nameless_objects_are_skipped_and_counted(tmp_path):
    entries = base_entries(
        **{"objects/widgets/team-a/x.yaml": b"kind: Widget\nmetadata:\n  name: x\n",
           "objects/gateways/team-a/no.yaml": b"kind: Gateway\nmetadata: {}\n",
           "objects/gateways/team-a/wrong.yaml": b"kind: ConfigMap\nmetadata:\n  name: wrong\n"})
    b = load(tmp_path, as_zip(entries))
    assert len(b.objects) == 3 and len(b.skipped) == 3
    assert all(s.endswith(")") for s in b.skipped)


@pytest.mark.parametrize("name", ["manifest.json", "health.json", "services.json",
                                  "capabilities.json", "config.json"])
def test_a_broken_json_file_is_one_sentence(tmp_path, name):
    with pytest.raises(BundleError, match="not valid JSON"):
        load(tmp_path, as_zip(base_entries(**{name: b"{oops"})))


OBJECT = f"objects/gateways/{NS}/gw.yaml"
HEAD = b"apiVersion: gateway.networking.k8s.io/v1\nkind: Gateway\nmetadata: {name: gw, namespace: team-a}\n"


@pytest.mark.parametrize("overrides", [
    {OBJECT: HEAD + b"spec: " + b"[" * 20000 + b"]" * 20000},
    {OBJECT: HEAD + b"spec: {port: " + b"9" * 6000 + b"}"},
    {OBJECT: HEAD + b"spec: {? [a] : b}"},
    {OBJECT: HEAD + b"spec: !!python/object/apply:os.system [id]"},
    {"manifest.json": b"[" * 200000},
    {"services.json": b"[" * 200000 + b"]" * 200000},
], ids=["deep-yaml", "endless-number", "list-as-key", "python-tag", "deep-manifest", "deep-services"])
def test_hostile_content_is_one_sentence_too(tmp_path, overrides):
    with pytest.raises(BundleError) as err:
        load(tmp_path, as_zip(base_entries(**overrides)))
    assert "\n" not in str(err.value)


def test_a_name_with_a_line_break_at_its_end_is_refused(tmp_path):
    with pytest.raises(BundleError, match="not part of a diagnostics bundle"):
        load(tmp_path, as_zip(base_entries(**{"health.json\n": b"[]"})))


def test_a_packing_method_the_export_never_uses_is_refused(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_LZMA) as zf:
        for name, data in base_entries().items():
            zf.writestr(name, data)
    with pytest.raises(BundleError, match="never uses"):
        load(tmp_path, buf.getvalue())


def test_a_date_in_an_object_stays_text(tmp_path):
    data = as_zip(base_entries(**{OBJECT: HEAD + b"spec: {gatewayClassName: 2025-01-02}"}))
    (gateway,) = BundleKube(load(tmp_path, data)).list_gateway("gateways")
    assert gateway["spec"]["gatewayClassName"] == "2025-01-02"


@pytest.mark.parametrize("name,value", [
    ("manifest.json", {"generatedAt": 5, "scope": "x", "unreadable": [1, {"resource": []}]}),
    ("manifest.json", {"generatedAt": ["a"], "scope": [], "unreadable": "abc", "certificatesRead": {}}),
    ("capabilities.json", {"resources": ["a", {"kind": []}, None], "bundle": 3}),
    ("capabilities.json", {"resources": 7}),
    ("services.json", [1, None, {"namespace": [], "name": {}}, {"namespace": NS, "name": "s", "readyEndpoints": "many"}]),
])
def test_json_of_another_shape_does_not_break_the_start(tmp_path, name, value):
    path = tmp_path / "bundle.zip"
    path.write_bytes(as_zip(base_entries(**{name: json.dumps(value).encode()})))
    client = TestClient(create_app(Settings.from_env({**ENV, "BUNDLE_FILE": str(path)})))
    for route in ("/api/context", "/api/diagnostics", "/api/gateways", "/api/routes", "/api/capabilities", "/api/services?namespace=" + NS):
        assert client.get(route, headers=READER).status_code == 200, route


def test_every_refusal_is_one_sentence(tmp_path):
    bad = [b"", b"garbage", as_zip({"x.txt": b"y"})]
    bad += [as_zip(base_entries(**{n: b"{oops"}))
            for n in ("health.json", "services.json", "capabilities.json", "config.json")]
    bad.append(as_zip(base_entries(**{"objects/gateways/team-a/x.yaml": b"\t\t%%"})))
    for data in bad:
        with pytest.raises(BundleError) as e:
            load(tmp_path, data)
        sentence = str(e.value)
        assert "\n" not in sentence and sentence.endswith("."), sentence


# ------------------------------------------------------------------ BundleKube

# The read surface of KubeClient, minus the write calls and the cluster probes.
READ_METHODS = {"capabilities", "certificates", "diagnostics", "endpoint_counts",
                "incomplete", "invalidate", "list_ai", "list_gateway", "list_kind",
                "list_namespaces", "list_services", "namespace_labels",
                "policy_available", "server_version"}


def test_bundle_kube_mirrors_the_kubeclient_read_surface():
    kube_public = {m for m, f in vars(KubeClient).items()
                   if not m.startswith("_") and callable(f)}
    # create_subject_access_review: per-user visibility, which a bundle refuses to start with
    # refresh_kind/stop_informers: the informer machinery, harmless no-ops on a bundle
    assert kube_public == READ_METHODS | {"probe_access", "probe_version", "create_subject_access_review",
                                          "apply_object", "delete_object",
                                          "refresh_kind", "stop_informers"}, \
        "KubeClient's surface changed; update BundleKube"
    for name in READ_METHODS | {"apply_object", "delete_object"}:
        assert callable(getattr(BundleKube, name, None)), f"BundleKube lacks {name}"


def test_bundle_app_runs_its_lifecycle_without_informers(tmp_path):
    """A bundle dashboard runs the whole app lifecycle with no informer at all:
    start-up, /api/context reporting the bundle mode, and the shutdown that asks
    the client to stop informers it never ran."""
    opened = open_app(tmp_path)
    with opened as c:
        ctx = c.get("/api/context", headers=READER).json()
        assert ctx["connected"] and ctx["cacheMode"] == "bundle"
        assert "warming" not in ctx          # no informers, nothing to warm


def test_bundle_kube_refuses_writes(tmp_path):
    b = BundleKube(load(tmp_path, export_bytes()))
    with pytest.raises(ValueError, match="diagnostics bundle"):
        b.apply_object({"kind": "Gateway", "metadata": {"name": "x"}})
    with pytest.raises(ValueError, match="diagnostics bundle"):
        b.delete_object("Gateway", "gw", NS)


def test_bundle_kube_reports_what_the_bundle_holds(tmp_path):
    b = BundleKube(load(tmp_path, export_bytes(redact=False)))
    assert b.server_version() == "1.31"
    assert b.in_cluster is False
    assert b.list_namespaces() == [NS]
    assert b.namespace_labels() is None            # labels are not part of a bundle
    assert b.list_gateway("gateways", NS)[0]["metadata"]["name"] == "gw"
    assert b.list_gateway("nope") == []            # an unknown plural is empty, not a crash
    assert b.list_kind("Gateway", NS) and b.list_kind("Nope") == []
    assert b.list_ai("aigatewayroutes") == []
    assert b.capabilities()["resources"] and "classes" not in b.capabilities()
    # Services are named, but their specs are not part of a bundle
    assert b.list_services() == {f"{NS}/svc": {"type": None, "clusterIP": None, "ports": []}}
    assert b.endpoint_counts() == {f"{NS}/svc": 1}
    assert b.policy_available("Gateway") is False      # never a policy kind, as live
    assert b.policy_available("SecurityPolicy") is False   # the CRD was not in the report
    assert b.export_time is not None


def test_bundle_kube_policy_availability_comes_from_the_capability_report(tmp_path):
    class WithSecurityPolicy(FakeKube):
        def capabilities(self):
            return {**super().capabilities(),
                    "resources": super().capabilities()["resources"]
                    + [{"kind": "SecurityPolicy", "group": "gateway.envoyproxy.io",
                        "version": "v1alpha1", "servedVersions": ["v1alpha1"]}]}

    b = BundleKube(load(tmp_path, export_bytes(WithSecurityPolicy())))
    assert b.policy_available("SecurityPolicy") is True
    assert b.policy_available("BackendTrafficPolicy") is False   # not in the report


def test_bundle_kube_certificate_state_comes_from_the_manifest(tmp_path):
    b = BundleKube(load(tmp_path, export_bytes(FakeKube())))   # cert_state defaults to absent
    assert b.certificates() == ([], "absent")

    ok = FakeKube()
    ok.cert_state = "ok"
    ok.certs = [{"apiVersion": "cert-manager.io/v1", "kind": "Certificate",
                 "metadata": {"name": "c", "namespace": NS}, "spec": {"secretName": "s"}}]
    b2 = BundleKube(load(tmp_path, export_bytes(ok, redact=False)))
    items, state = b2.certificates(NS)
    assert state == "ok" and [i["metadata"]["name"] for i in items] == ["c"]
    assert b2.certificates("other") == ([], "ok")   # cluster-scoped state, empty elsewhere


class WithHTTPRoute(FakeKube):
    """A capability report that also marks HTTPRoute served, so one ledger row is ok."""

    def capabilities(self):
        return {**super().capabilities(),
                "resources": super().capabilities()["resources"]
                + [{"kind": "HTTPRoute", "group": GROUP, "version": "v1",
                    "servedVersions": ["v1"]}]}


def test_bundle_kube_reports_the_export_gaps(tmp_path):
    kube = WithHTTPRoute()
    kube.gaps = [{"resource": resource_id(GROUP, "gateways"), "label": "gateways",
                  "class": "forbidden", "status": 403}]
    b = BundleKube(load(tmp_path, export_bytes(kube, redact=False)))
    assert b.incomplete([resource_id(GROUP, "gateways")])[0]["class"] == "forbidden"
    report = b.diagnostics()
    by_resource = {i["resource"]: i for i in report["items"]}
    gw = by_resource[resource_id(GROUP, "gateways")]
    assert gw["state"] == "forbidden" and gw["listAllowed"] is False
    assert gw["rule"] and gw["ruleYaml"]
    assert gw["lastError"]["status"] == 403 and gw["lastError"]["at"]
    ok = [i for i in report["items"] if i["state"] == "ok"]
    assert ok and all(i["lastSuccess"] == ok[0]["lastSuccess"] for i in ok)
    assert report["summary"]["forbidden"] == 1


# ------------------------------------------------------------------- app wiring


def test_context_reports_the_bundle(tmp_path):
    ctx = open_app(tmp_path, redact=False).get("/api/context", headers=READER).json()
    assert ctx["connected"] is True
    assert ctx["inCluster"] is False
    assert ctx["context"] == "diagnostics bundle"
    assert ctx["serverVersion"] == "1.31"
    assert ctx["writeEnabled"] is False and ctx["readOnly"] is True
    assert ctx["metricsEnabled"] is False
    assert ctx["bundle"]["scope"] == {"type": "namespace", "namespace": NS}
    assert ctx["bundle"]["dashboardVersion"]
    assert ctx["bundle"]["exportedAt"]
    assert ctx["bundle"]["redacted"] is False
    assert ctx["bundle"]["skipped"] == 0
    redacted = open_app(tmp_path).get("/api/context", headers=READER).json()
    assert redacted["bundle"]["redacted"] is True
    assert redacted["bundle"]["scope"]["namespace"] != NS   # the placeholder namespace


def test_bundle_mode_never_builds_a_kubernetes_client(tmp_path, monkeypatch):
    def boom(self, *a, **kw):
        raise AssertionError("KubeClient was constructed in bundle mode")

    monkeypatch.setattr(KubeClient, "__init__", boom)
    c = open_app(tmp_path)
    assert c.get("/api/context", headers=READER).status_code == 200
    assert c.get("/api/gateways", headers=READER).status_code == 200
    assert c.get("/api/overview", headers=READER).status_code == 200


def test_metrics_stay_off_even_when_configured(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMETHEUS_URL", "https://prom.example")
    c = open_app(tmp_path)
    assert c.get("/api/metrics/check", headers=READER).json() == {"enabled": False}
    assert c.get("/api/metrics/routes", headers=READER).json() == {"enabled": False, "items": {}}
    r = c.get(f"/api/metrics/route?namespace={NS}&name=web", headers=READER).json()
    assert r == {"enabled": False}
    ctx = c.get("/api/context", headers=READER).json()
    assert ctx["metricsEnabled"] is False


def test_bundle_file_and_write_mode_are_incompatible(tmp_path):
    with pytest.raises(ConfigError, match="BUNDLE_FILE"):
        Settings.from_env({"BUNDLE_FILE": str(tmp_path / "b.zip"), "WRITE_ENABLED": "true"})


def test_exporting_from_a_bundle_is_refused(tmp_path):
    r = open_app(tmp_path).get(f"/api/diagnostics?namespace={NS}", headers=READER)
    assert r.status_code == 400 and r.json()["code"] == "bundle_read_only"


def run_import(env: dict) -> subprocess.CompletedProcess:
    """`import app` the way the container entrypoint does, with BUNDLE_FILE set."""
    return subprocess.run([sys.executable, "-c", "import app"], cwd="code",
                          capture_output=True, text=True, timeout=120,
                          env={"PYTHONPATH": ".", "PATH": "/usr/bin:/bin", **env})


def test_a_bad_bundle_stops_the_start_with_one_sentence(tmp_path):
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"definitely not a zip")
    r = run_import({"BUNDLE_FILE": str(bad)})
    assert r.returncode == 1
    assert "Traceback" not in r.stderr
    lines = r.stderr.strip().splitlines()
    assert len(lines) == 1 and lines[0].endswith("."), r.stderr


def test_a_missing_bundle_file_stops_the_start_with_one_sentence(tmp_path):
    r = run_import({"BUNDLE_FILE": str(tmp_path / "nope.zip")})
    assert r.returncode == 1 and "Traceback" not in r.stderr
    assert len(r.stderr.strip().splitlines()) == 1


def test_bundle_file_with_write_enabled_stops_the_start(tmp_path):
    r = run_import({"BUNDLE_FILE": str(tmp_path / "b.zip"), "WRITE_ENABLED": "true"})
    assert r.returncode == 1 and "Traceback" not in r.stderr
    assert "WRITE_ENABLED" in r.stderr


def test_a_good_bundle_starts_the_app(tmp_path):
    path = tmp_path / "good.zip"
    path.write_bytes(export_bytes())
    r = run_import({"BUNDLE_FILE": str(path)})
    assert r.returncode == 0, r.stderr


# ------------------------------------------------------------------ round trip


@pytest.mark.parametrize("path", READ_ROUTES)
def test_round_trip_unredacted_matches_the_live_app(tmp_path, path):
    """The heart: open the unredacted export of the same fake cluster and compare every
    read route with the live app over that cluster. Only EXPECTED_DIFFS may differ."""
    kube = FakeKube()
    live = TestClient(create_app(Settings.from_env(ENV), kube_factory=lambda: kube))
    opened = open_app(tmp_path, kube, redact=False)
    a = live.get(path, headers=READER)
    b = opened.get(path, headers=READER)
    assert a.status_code == b.status_code == 200, (path, a.text, b.text)
    got = normalize(path, b.json(), "bundle")
    want = normalize(path, a.json(), "live")
    assert got == want, f"{path} differs beyond the documented set:{EXPECTED_DIFFS}"


def test_round_trip_diagnostics_matches_the_manifest(tmp_path):
    """The bundle ledger is derived from the manifest (a live cluster re-probes; a bundle
    cannot), so instead of equality with the live fake this checks it against the truth
    the bundle itself carries."""
    kube = WithHTTPRoute()
    kube.gaps = [{"resource": resource_id(GROUP, "gateways"), "label": "gateways",
                  "class": "forbidden", "status": 403}]
    c = open_app(tmp_path, kube, redact=False)
    report = c.get("/api/diagnostics", headers=READER).json()
    with zipfile.ZipFile(tmp_path / "bundle.zip") as zf:   # the opened one: a second export may be a second younger
        exported = json.loads(zf.read("manifest.json"))
    by_resource = {i["resource"]: i for i in report["items"]}
    gw_rid = resource_id(GROUP, "gateways")
    assert by_resource[gw_rid]["state"] == "forbidden"
    assert by_resource[gw_rid]["lastError"]["at"] == exported["generatedAt"]
    ok = [i for i in report["items"] if i["state"] == "ok"]
    assert ok and all(i["lastSuccess"] == exported["generatedAt"] for i in ok)
    assert report["summary"]["forbidden"] == 1
    assert set(report) == {"items", "summary", "missingRulesYaml"}


def test_round_trip_redacted_carries_no_markers(tmp_path):
    """The redacted export, opened as a supporter opens it: no marker anywhere in any
    read route - while the unredacted export of the same cluster does carry them, so
    the absence cannot pass for an empty check."""
    kube = FakeKube()
    gw = copy.deepcopy(GW)
    gw["spec"]["addresses"] = [{"type": "IPAddress", "value": MARKER_ADDR}]
    gw["status"]["addresses"] = [{"type": "Hostname", "value": MARKER_HOST}]
    kube.gateways = [gw]
    route = copy.deepcopy(ROUTE)
    route["spec"]["hostnames"] = [MARKER_HOST]
    kube.routes = [route]

    redacted = open_app(tmp_path, kube, redact=True)
    unredacted = open_app(tmp_path, kube, redact=False)
    for path in READ_ROUTES:
        r = redacted.get(path, headers=READER)
        assert r.status_code == 200 or path.startswith("/api/object"), (path, r.text)
        assert MARKER_HOST not in r.text and MARKER_ADDR not in r.text, path
    # and the values ARE in the unredacted bundle, so the sweep above can bite
    obj = unredacted.get(f"/api/object?kind=Gateway&name=gw&namespace={NS}", headers=READER).text
    routes = unredacted.get(f"/api/routes?namespace={NS}", headers=READER).text
    assert MARKER_ADDR in obj and MARKER_HOST in obj and MARKER_HOST in routes


def test_bundle_views_stay_honest_about_the_export_moment(tmp_path):
    """Certificate ages are judged at export time, not at open time: a certificate that
    was already expired when the bundle was made shows as a problem in the bundle."""
    kube = FakeKube()
    kube.cert_state = "ok"
    kube.certs = [{"apiVersion": "cert-manager.io/v1", "kind": "Certificate",
                   "metadata": {"name": "c", "namespace": NS},
                   "spec": {"secretName": "s", "dnsNames": ["shop.example"]},
                   "status": {"notAfter": "2020-01-01T00:00:00Z"}}]
    gw = copy.deepcopy(GW)
    gw["spec"]["listeners"] = [{"name": "https", "port": 443, "protocol": "HTTPS",
                                "tls": {"mode": "Terminate", "certificateRefs": [{"name": "s"}]}}]
    kube.gateways = [gw]
    c = open_app(tmp_path, kube, redact=False)
    body = c.get(f"/api/overview?namespace={NS}", headers=READER).json()
    cert_problems = [p for p in body.get("problems", [])
                     if any("ertificate" in repr(d) for d in p.get("details", []))]
    assert cert_problems, "an expired-at-export certificate must be a problem in the bundle"
    gws = c.get(f"/api/gateways?namespace={NS}", headers=READER).json()["items"]
    assert any(ls.get("certificates") for g in gws for ls in g.get("listeners", []))


def test_hostile_names_stay_data_in_bundle_views(tmp_path):
    """Hostile controller names and hostnames reach the UI as JSON values only: the
    provider key stays inside the fixed logo table, and the strings round-trip
    unchanged (the HTML templates escape them; that is checked in the browser)."""
    class HostileClass(FakeKube):
        def list_kind(self, kind, namespace=None):
            if kind == "GatewayClass":   # this is what the export reads
                return [copy.deepcopy(CLASS)
                        | {"spec": {"controllerName": '"><img src=x onerror=alert(1)>'}}]
            return super().list_kind(kind, namespace)

    kube = HostileClass()
    kube.gateways = [copy.deepcopy(GW)
                     | {"spec": {**GW["spec"], "listeners": [
                         {**GW["spec"]["listeners"][0], "hostname": MARKER_HOST}]}}]
    kube.routes = [copy.deepcopy(ROUTE) | {"spec": {**ROUTE["spec"],
                                                    "hostnames": [MARKER_HOST]}}]
    c = open_app(tmp_path, kube, redact=False)
    providers = c.get("/api/providers", headers=READER).json()["items"]
    assert providers and all(p["key"] in ("generic", "envoy", "istio", "cilium", "kong",
                                          "nginx", "envoygateway", "unknown")
                             for p in providers), providers
    # the hostile controller name survives as a value, never as structure
    classes = c.get("/api/gatewayclasses", headers=READER).json()["items"]
    assert classes and any('onerror' in json.dumps(v) for v in classes)
    gateways = c.get("/api/gateways", headers=READER).json()["items"]
    assert any(MARKER_HOST == ls.get("hostname")
               for g in gateways for ls in g.get("listeners", []))
