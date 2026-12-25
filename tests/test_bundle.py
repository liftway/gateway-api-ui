"""The diagnostics bundle export: scope, ZIP layout, strip rules, redaction, limits.

The redaction test is attacker-style: a marker hostname and a marker address sit in
every string field the fake cluster can hold, and the export must carry none of
them - not in a file body, not in an entry name. The same markers are asserted
present in an unredacted export, so an empty marker cannot pass for a working rule.
"""

from __future__ import annotations

import copy
import io
import json
import logging
import re
import zipfile

import pytest
import yaml
from fakes import CLASS, GW, ROUTE
from version import DASHBOARD_VERSION

ENV = {"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers"}
READER = {"X-Auth-Request-User": "alice", "X-Auth-Request-Groups": "readers"}

NS = "team-a"
UNREDACTED = "namespace=team-a&redact=false"
MARKER_HOST = "backend.attacker.test"
MARKER_HOST_2 = "shop.corp.internal"
MARKER_ADDR = "198.51.100.77"
MARKER_ADDR_6 = "fd00:1234:5678::abcd"

ENTRY_RE = re.compile(r"^(manifest\.json|health\.json|services\.json|capabilities\.json|config\.json"
                      r"|objects/[a-z0-9-]+(?:/[a-z0-9-]+)?/[a-z0-9.-]+\.yaml)$")


def marker_gateway() -> dict:
    gw = copy.deepcopy(GW)
    gw["metadata"]["annotations"] = {
        # one allow-listed key (stays) and one third-party key (dropped and counted)
        "cert-manager.io/allow-from": f"only from {MARKER_HOST_2}",
        "vendor.example.com/note": "internal-only",
    }
    gw["spec"]["addresses"] = [{"type": "IPAddress", "value": MARKER_ADDR}]
    gw["status"]["addresses"] = [{"type": "Hostname", "value": MARKER_HOST}]
    gw["status"]["conditions"] = [
        {"type": "Accepted", "status": "True", "reason": "Accepted", "message": f"ok in {NS}"},
        {"type": "Programmed", "status": "True", "reason": "Programmed",
         "message": f"ready at {MARKER_HOST}, {MARKER_ADDR} and {MARKER_ADDR_6} in namespace {NS}"},
    ]
    return gw


def marker_route() -> dict:
    route = copy.deepcopy(ROUTE)
    route["spec"]["hostnames"] = [MARKER_HOST, MARKER_HOST_2]
    route["spec"]["rules"][0]["filters"] = [{
        "type": "RequestHeaderModifier",
        "requestHeaderModifier": {"set": [{"name": "x-forwarded-host",
                                           "value": f".*{MARKER_HOST_2}.*"}]},
    }]
    return route


def marker_certificate() -> dict:
    return {"apiVersion": "cert-manager.io/v1", "kind": "Certificate",
            "metadata": {"name": "shop-cert", "namespace": NS},
            "spec": {"dnsNames": [MARKER_HOST_2], "secretName": "shop-tls"},
            "status": {"conditions": [{"type": "Ready", "status": "True", "reason": "Ready",
                                       "message": f"issued for {MARKER_HOST_2}"}]}}


def export_env(make):
    """A client whose fake cluster carries the markers in every readable place."""
    make.kube.gateways = [marker_gateway()]
    make.kube.routes = [marker_route()]
    make.kube.cert_state = "ok"
    make.kube.certs = [marker_certificate()]
    return make.client(ENV)


def get_zip(c, query="namespace=team-a", headers=READER):
    r = c.get(f"/api/diagnostics?{query}", headers=headers)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/zip")
    assert r.headers["content-disposition"].startswith('attachment; filename="gateway-diagnostics-')
    return r.content


def open_zip(data: bytes) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(data))


def entries(zf: zipfile.ZipFile) -> dict[str, str]:
    return {n: zf.read(n).decode() for n in zf.namelist()}


# --------------------------------------------------------------------- scope


def test_no_params_returns_the_access_report(make):
    c = make.client(ENV)
    r = c.get("/api/diagnostics", headers=READER)
    assert r.status_code == 200
    assert r.json() == {"items": [], "summary": {}, "missingRulesYaml": None}


def test_both_scope_params_are_refused(make):
    c = make.client(ENV)
    r = c.get("/api/diagnostics?namespace=team-a&gateway=team-a/gw", headers=READER)
    assert r.status_code == 400
    assert r.json()["code"] == "ambiguous_scope"


def test_malformed_gateway_scope_is_refused(make):
    c = make.client(ENV)
    for bad in ("gw", "team-a/", "/gw", "Team-A/gw", "team-a/gw!"):
        r = c.get(f"/api/diagnostics?gateway={bad}", headers=READER)
        assert r.status_code == 400, bad


def test_gateway_scope_holds_only_that_gateway_and_its_routes(make):
    c = export_env(make)
    zf = open_zip(get_zip(c, "gateway=team-a/gw&redact=false"))
    got = entries(zf)
    manifests = [n for n in got if n.startswith("objects/")]
    # no listener of this gateway names the secret of the certificate
    assert sorted(manifests) == ["objects/gatewayclasses/eg.yaml",
                                 "objects/gateways/team-a/gw.yaml",
                                 "objects/httproutes/team-a/web.yaml"]


# --------------------------------------------------------------------- layout


def test_manifest_is_the_first_entry_and_names_stay_in_their_directories(make):
    c = export_env(make)
    zf = open_zip(get_zip(c))
    names = zf.namelist()
    assert names[0] == "manifest.json"
    for name in names:
        assert ENTRY_RE.match(name), name
        assert ".." not in name


def test_manifest_names_the_dashboard_version_time_scope_counts_and_gaps(make):
    c = export_env(make)
    m = json.loads(entries(open_zip(get_zip(c, UNREDACTED)))["manifest.json"])
    assert m["dashboardVersion"] == DASHBOARD_VERSION
    assert m["scope"] == {"type": "namespace", "namespace": NS}
    assert m["redacted"] is False
    assert m["objectCounts"]["Gateway"] == 1 and m["objectCounts"]["HTTPRoute"] == 1
    assert m["objectCounts"]["Certificate"] == 1
    assert m["kubernetesVersion"] == "1.31"
    assert "limits" in m and m["limits"]["objects"] > 0 and m["limits"]["bytes"] > 0


def test_one_yaml_per_object_and_the_summary_files(make):
    c = export_env(make)
    got = entries(open_zip(get_zip(c, UNREDACTED)))
    assert set(got) >= {"manifest.json", "health.json", "services.json",
                        "capabilities.json", "config.json"}
    route_yaml = yaml.safe_load(got["objects/httproutes/team-a/web.yaml"])
    assert route_yaml["metadata"]["name"] == "web"
    health = json.loads(got["health.json"])
    row = next(h for h in health if h["name"] == "gw")
    assert row["health"] == "ok"  # Accepted=True, Programmed=True
    assert any(r["message"].startswith("ready at") for r in row["reasons"])
    assert json.loads(got["services.json"]) == [
        {"namespace": NS, "name": "svc", "readyEndpoints": 1}]
    assert json.loads(got["config.json"]) == {"writeMode": False, "authentication": True,
                                              "authMode": "headers", "prometheus": False,
                                              "metricsEndpoint": False, "apiDocs": False}


def test_health_json_carries_the_computed_health_of_every_object(make):
    c = export_env(make)
    health = json.loads(entries(open_zip(get_zip(c)))["health.json"])
    assert {h["kind"] for h in health} == {"Gateway", "HTTPRoute", "GatewayClass", "Certificate"}


# --------------------------------------------------------------------- strips


def test_noise_and_secret_material_is_removed_and_counted(make):
    c = export_env(make)
    got = entries(open_zip(get_zip(c, UNREDACTED)))
    route_yaml = got["objects/httproutes/team-a/web.yaml"]
    assert "managedFields" not in route_yaml
    assert "last-applied-configuration" not in route_yaml
    gw_yaml = got["objects/gateways/team-a/gw.yaml"]
    assert "cert-manager.io/allow-from" in gw_yaml  # allow-listed key stays
    assert "vendor.example.com/note" not in gw_yaml  # third-party key does not
    m = json.loads(got["manifest.json"])
    assert m["removed"]["managedFields"] == 1
    assert m["removed"]["last-applied annotation"] == 1
    assert m["removed"]["annotation outside the allow-list"] >= 1


def test_secret_data_is_dropped_but_the_name_stays():
    from collections import Counter

    import bundle

    counts: Counter = Counter()
    obj = {"apiVersion": "v1", "kind": "Secret",
           "metadata": {"name": "shop-tls", "namespace": NS},
           "type": "kubernetes.io/tls",
           "data": {"tls.crt": "Y2VydGlmaWNhdGU=", "tls.key": "a2V5"},
           "stringData": {"token": "let-me-in"}}
    clean = bundle.clean(obj, counts)
    assert "data" not in clean and "stringData" not in clean
    assert clean["metadata"]["name"] == "shop-tls"
    assert counts["Secret data"] == 2


def test_environment_variables_are_dropped_wherever_they_hide():
    from collections import Counter

    import bundle

    counts: Counter = Counter()
    obj = {"spec": {"template": {"spec": {"containers": [
        {"name": "app", "env": [{"name": "TOKEN", "value": "t"}],
         "envFrom": [{"secretRef": {"name": "s"}}], "image": "app:1"}]}}}}
    clean = bundle.clean(obj, counts)
    container = clean["spec"]["template"]["spec"]["containers"][0]
    assert "env" not in container and "envFrom" not in container
    assert container["image"] == "app:1"
    assert counts["environment variables"] == 2


# ------------------------------------------------------------------ redaction


def test_redacted_export_carries_no_marker_in_any_file_or_entry_name(make):
    c = export_env(make)
    got = entries(open_zip(get_zip(c)))
    for marker in (MARKER_HOST, MARKER_HOST_2, MARKER_ADDR, MARKER_ADDR_6, NS):
        for name, body in got.items():
            assert marker not in name, (marker, name)
            assert marker not in body, (marker, name)
    m = json.loads(got["manifest.json"])
    assert m["redacted"] is True
    assert m["scope"]["namespace"] != NS
    assert m["redaction"]["values"] >= 3 and m["redaction"]["replacements"] >= 5
    assert not any(k == "mapping" for k in m)  # the mapping never enters the archive


def test_placeholders_are_stable_across_files(make):
    c = export_env(make)
    got = entries(open_zip(get_zip(c)))
    gw_yaml = next(v for k, v in got.items() if k.startswith("objects/gateways/"))
    route_yaml = next(v for k, v in got.items() if k.startswith("objects/httproutes/"))
    host_placeholder = re.findall(r"host-\d+\.example", gw_yaml)
    addr_placeholder = re.findall(r"192\.0\.2\.\d+", gw_yaml)
    assert host_placeholder and addr_placeholder
    # the same value becomes the same placeholder in the route, the health file
    # and the entry names
    assert set(host_placeholder) & set(re.findall(r"host-\d+\.example", got["health.json"]))
    assert set(re.findall(r"namespace-\d+", gw_yaml)) == set(
        re.findall(r"namespace-\d+", route_yaml))
    # the marker hostname inside a regex-style filter value is replaced too
    assert re.search(r"host-\d+\.example", yaml.safe_load(route_yaml)
                     ["spec"]["rules"][0]["filters"][0]
                     ["requestHeaderModifier"]["set"][0]["value"])


def test_ipv6_and_timestamps_are_kept_apart(make):
    c = export_env(make)
    got = entries(open_zip(get_zip(c)))
    gw_yaml = next(v for k, v in got.items() if k.startswith("objects/gateways/"))
    assert re.search(r"2001:db8::[0-9a-f]+", gw_yaml), "the IPv6 marker must be redacted"
    # a clock time is not an address: the manifest timestamp must survive intact
    m = json.loads(got["manifest.json"])
    assert re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", m["generatedAt"])


def test_unredacted_export_keeps_the_original_values(make):
    """The control: with redact=off the markers are all there, so the redaction
    assertions above cannot pass on an empty marker."""
    c = export_env(make)
    got = entries(open_zip(get_zip(c, UNREDACTED)))
    all_bodies = "\n".join(got.values())
    for marker in (MARKER_HOST, MARKER_HOST_2, MARKER_ADDR, NS):
        assert marker in all_bodies, marker
    m = json.loads(got["manifest.json"])
    assert m["redacted"] is False and m["redaction"]["values"] == 0


def test_entry_names_carry_the_namespace_placeholder_not_the_real_one(make):
    c = export_env(make)
    names = open_zip(get_zip(c)).namelist()
    assert "objects/gateways/team-a-gw.yaml" not in names
    assert any(re.match(r"objects/gateways/namespace-\d+/gw\.yaml", n) for n in names)


# -------------------------------------------------------------------- limits


def test_too_many_objects_are_refused_with_a_plain_sentence(make, monkeypatch):
    import bundle

    monkeypatch.setattr(bundle, "MAX_BUNDLE_OBJECTS", 1)
    c = export_env(make)
    r = c.get("/api/diagnostics?namespace=team-a", headers=READER)
    assert r.status_code == 413
    body = r.json()
    assert body["code"] == "bundle_too_large"
    assert "Narrow the scope: export one gateway" in body["detail"]


def test_too_many_bytes_are_refused_with_a_plain_sentence(make, monkeypatch):
    import bundle

    monkeypatch.setattr(bundle, "MAX_BUNDLE_BYTES", 300)
    c = export_env(make)
    r = c.get("/api/diagnostics?namespace=team-a", headers=READER)
    assert r.status_code == 413
    assert "Narrow the scope: export one gateway" in r.json()["detail"]


def test_gateway_scope_still_respects_the_object_limit(make, monkeypatch):
    import bundle

    monkeypatch.setattr(bundle, "MAX_BUNDLE_OBJECTS", 0)
    c = export_env(make)
    r = c.get("/api/diagnostics?gateway=team-a/gw", headers=READER)
    assert r.status_code == 413
    assert "one by one" in r.json()["detail"]  # there is no narrower scope to suggest


# --------------------------------------------------------------------- audit


def audit_lines(caplog):
    return [json.loads(r.message.removeprefix("audit ")) for r in caplog.records
            if r.name == "gateway-api-ui.audit"]


def test_export_is_audited_like_a_write(make, caplog):
    c = export_env(make)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        data = get_zip(c)
    (line,) = audit_lines(caplog)
    assert line["actor"] == "alice"
    assert line["verb"] == "export" and line["kind"] == "diagnostics"
    assert line["namespace"] == NS and line["name"] is None
    assert line["result"] == f"ok objects=4 bytes={len(data)} redacted=true"


def test_refused_export_is_audited_too(make, caplog, monkeypatch):
    import bundle

    monkeypatch.setattr(bundle, "MAX_BUNDLE_OBJECTS", 1)
    c = export_env(make)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        c.get("/api/diagnostics?namespace=team-a", headers=READER)
    (line,) = audit_lines(caplog)
    assert line["result"] == "denied:too_large"


# ------------------------------------------------------------------ exporter


def test_unreadable_kinds_are_named_in_the_manifest(make):

    c = export_env(make)
    make.kube.gaps = [{"resource": "gateway.networking.k8s.io/grpcroutes", "class": "forbidden",
                       "status": 403, "label": "GRPCRoutes"}]
    m = json.loads(entries(open_zip(get_zip(c)))["manifest.json"])
    assert m["unreadable"] == [{"resource": "gateway.networking.k8s.io/grpcroutes",
                                "class": "forbidden", "status": 403,
                                "label": "GRPCRoutes"}]


def test_a_failing_certificate_read_is_reported_not_raised(make):
    c = export_env(make)
    make.kube.cert_state = "forbidden"
    r = c.get("/api/diagnostics?namespace=team-a", headers=READER)
    assert r.status_code == 200
    m = json.loads(zipfile.ZipFile(io.BytesIO(r.content)).read("manifest.json"))
    assert m["certificatesRead"] == "forbidden"
    assert m["objectCounts"]["Certificate"] == 0


def redactor(*namespaces):
    import bundle
    return bundle.Redactor(set(namespaces))


@pytest.mark.parametrize("text, expected", [
    # a hostname inside a regular expression, and the result is still the same regex
    (r"^shop\.corp\.internal$", r"^host-1\.example$"),
    (r"(www|api)[.]corp[.]internal", r"(www|api)[.]host-1\.example"),
    ("*.corp.internal", "*.host-1.example"),
    ("shop.xn--p1ai", "host-1.example"),
    ("https://shop.corp.internal:8443/x", "https://host-1.example:8443/x"),
    ("ops@corp.internal", "user-1@mail.example"),
    # punctuation right behind an address
    ("cannot reach fd00:12::9.", "cannot reach 2001:db8::1."),
    ("dial fd00:12::7: refused", "dial 2001:db8::1: refused"),
    ("dial [fd00:12::7]:443", "dial [2001:db8::1]:443"),
    ("from ::ffff:10.1.2.3 now", "from 2001:db8::1 now"),
    ("10.1.2.0/24 and 10.1.2.3:80.", "192.0.2.1/24 and 192.0.2.2:80."),
    (r"^10\.1\.2\.3$", r"^192\.0\.2\.1$"),
    # one value, several spellings
    ("A.Corp.Internal a.corp.internal", "host-1.example host-1.example"),
    ("fd00:0::1 fd00::1", "2001:db8::1 2001:db8::1"),
    # namespaces are whole words, also behind a dot
    ("svc.team-a in team-a, not team-a-2 or my-team-a",
     "svc.namespace-1 in namespace-1, not team-a-2 or my-team-a"),
])
def test_redaction_of_one_value(text, expected):
    assert redactor("team-a").apply(text) == expected


@pytest.mark.parametrize("text", [
    "gateway.networking.k8s.io/v1", "cert-manager.io/issuer", "aigateway.envoyproxy.io/v1alpha1",
    "gateway.envoyproxy.io/gatewayclass-controller", "istio.io/gateway-controller",
    "Gateway", "2026-12-25T10:00:00Z", "at 12:30:45", "02:42:ac:11:00:02", "v1.31.2", "www.example.com",
])
def test_api_groups_kinds_and_times_survive_even_next_to_namespaces_of_the_same_name(text):
    assert redactor("gateway", "cert-manager", "io").apply(text) == text


def test_a_field_name_is_not_a_namespace():
    assert redactor("default").apply({"default": "default"}) == {"default": "namespace-1"}


def test_values_that_already_look_like_placeholders_do_not_collide():
    out = redactor().apply(["192.0.2.2", "10.0.0.9", "host-2.example", "new.corp.internal"])
    assert len(set(out)) == 4
    assert out == ["192.0.2.1", "192.0.2.2", "host-1.example", "host-2.example"]


def test_many_addresses_still_become_valid_and_distinct_addresses():
    import ipaddress
    out = redactor().apply([f"10.0.{i // 250}.{i % 250}" for i in range(600)])
    assert len({ipaddress.IPv4Address(a) for a in out}) == 600


def test_credentials_are_removed_even_without_redaction():
    from collections import Counter

    import bundle
    counts: Counter = Counter()
    word = "x" * 12
    obj = {"kind": "HTTPRoute", "metadata": {"name": "web"}, "spec": {
        "set": [{"name": "Authorization", "value": word}, {"name": "X-Api-Key", "value": word},
                {"name": "x-env", "value": "prod"}, {"name": "x-forward", "value": f"Bearer {word}"}],
        "queryParams": [{"name": "access_token", "type": "Exact", "value": word}],
        "issuer": f"https://{word}:{word}@idp.corp.internal/a?client_secret={word}&b=1",
        "password": word, "clientSecret": {"name": "oidc"},
        "selector": {"matchLabels": {"env": "prod"}}}}
    text = json.dumps(bundle.clean(obj, counts))
    assert word not in text
    spec = json.loads(text)["spec"]
    assert spec["set"][2]["value"] == "prod" and spec["clientSecret"] == {"name": "oidc"}
    assert spec["queryParams"][0]["name"] == "access_token"
    assert spec["issuer"] == "https://removed@idp.corp.internal/a?client_secret=removed&b=1"
    assert spec["selector"] == {"matchLabels": {"env": "prod"}}  # a label, not a container
    assert counts["credential-like values"] == 7
    assert obj["spec"]["password"] == word  # the cached object of the cluster is untouched


def test_the_file_name_is_redacted_with_the_content(make):
    c = export_env(make)
    r = c.get("/api/diagnostics?gateway=team-a/gw", headers=READER)
    assert r.headers["content-disposition"] == 'attachment; filename="gateway-diagnostics-namespace-1-gw.zip"'
    assert r.headers["cache-control"] == "no-store"
    r = c.get("/api/diagnostics?gateway=team-a/gw&redact=false", headers=READER)
    assert 'gateway-diagnostics-team-a-gw.zip' in r.headers["content-disposition"]


def test_gateway_scope_follows_attachment_across_namespaces(make):
    def route(name, ns, **parent):
        r = copy.deepcopy(ROUTE)
        r["metadata"] = {"name": name, "namespace": ns}
        r["spec"]["parentRefs"] = [{"name": "gw", **parent}]
        r["spec"]["rules"] = [{"backendRefs": [{"name": f"{name}-svc", "port": 80}]}]
        return r

    c = export_env(make)
    gw = marker_gateway()
    gw["spec"]["listeners"][0]["tls"] = {"certificateRefs": [{"name": "shop-tls"}]}
    make.kube.gateways = [gw]
    make.kube.routes = [route("near", NS), route("far", "team-b", namespace=NS),
                        route("same-name-elsewhere", "team-b"), route("mesh", NS, kind="Service")]
    got = entries(open_zip(get_zip(c, "gateway=team-a/gw&redact=false")))
    assert sorted(n for n in got if "routes/" in n) == [
        "objects/httproutes/team-a/near.yaml", "objects/httproutes/team-b/far.yaml"]
    assert "objects/certificates/team-a/shop-cert.yaml" in got
    assert [(s["namespace"], s["name"]) for s in json.loads(got["services.json"])] == [
        (NS, "near-svc"), ("team-b", "far-svc")]
    redacted = "".join(entries(open_zip(get_zip(c, "gateway=team-a/gw"))).values())
    assert "team-b" not in redacted


def test_policies_follow_their_target():
    import bundle
    targets = {("Gateway", NS, "gw"), ("HTTPRoute", "team-b", "far")}

    def on(ns, *refs, **spec):
        return bundle._targets({"metadata": {"name": "p", "namespace": ns},
                                "spec": {"targetRefs": list(refs), **spec}}, "SecurityPolicy", targets)

    assert on(NS, {"kind": "Gateway", "name": "gw"})
    assert on("team-b", {"kind": "HTTPRoute", "name": "far"})
    assert not on(NS, {"kind": "Gateway", "name": "other"})
    assert not on("team-b", {"kind": "Gateway", "name": "gw"})
    # undecidable targets: kept when the namespace is in scope
    assert on(NS, {"kind": "AIServiceBackend", "name": "llm"})
    assert on("team-b") and not on("team-c")


def test_an_unknown_gateway_and_every_namespace_are_refused(make):
    c = export_env(make)
    r = c.get("/api/diagnostics?gateway=team-a/nope", headers=READER)
    assert r.status_code == 404 and r.json()["detail"] == "gateway team-a/nope was not found"
    r = c.get("/api/diagnostics?namespace=all", headers=READER)
    assert r.status_code == 400 and r.json()["code"] == "scope_required"


def test_class_object_of_the_in_scope_gateway_is_included(make):
    c = export_env(make)
    got = entries(open_zip(get_zip(c, UNREDACTED)))
    assert "objects/gatewayclasses/eg.yaml" in got
    assert yaml.safe_load(got["objects/gatewayclasses/eg.yaml"])["metadata"]["name"] == CLASS["metadata"]["name"]


@pytest.mark.parametrize("field", ["spec", "status", "metadata"])
def test_marker_in_every_string_field_of_the_fake_cluster_is_covered(make, field):
    """Each top-level section of the Gateway carries the marker somewhere; the
    redacted bundle must not contain it. Fails if a section stops being walked."""
    c = export_env(make)
    got = entries(open_zip(get_zip(c)))
    gateway_yaml = next(v for k, v in got.items() if k.startswith("objects/gateways/"))
    assert MARKER_HOST not in gateway_yaml and MARKER_ADDR not in gateway_yaml
    # and the marker really is in the unredacted section this parametrization names
    raw = yaml.safe_load(entries(open_zip(get_zip(c, UNREDACTED)))[
        "objects/gateways/team-a/gw.yaml"])
    dumped = json.dumps(raw.get(field))
    assert any(m in dumped for m in (MARKER_HOST, MARKER_HOST_2, MARKER_ADDR))
