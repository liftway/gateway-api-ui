"""Listener certificates: expiry and readiness from cert-manager Certificate objects.

The dashboard never reads Secrets, so every state here comes from `Certificate` status, joined to
a listener's `certificateRefs` by Secret namespace and name."""

import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import certs
import k8s
import metrics
import model
import pytest
import yaml
from auth import ConfigError
from fakes import GW, api_exception
from settings import Settings
from test_k8s_reads import Recorder, make_client

NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
NS = "team-a"


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    monkeypatch.setattr(certs, "utcnow", lambda: NOW)


@pytest.fixture(autouse=True)
def fake_discovery(monkeypatch):
    """Diagnostics probes EndpointSlices through a new DiscoveryV1Api: keep it off the network."""
    disc = Recorder()
    monkeypatch.setattr(k8s.client, "DiscoveryV1Api", lambda: disc)


def stamp(delta: timedelta) -> str:
    return (NOW + delta).strftime("%Y-%m-%dT%H:%M:%SZ")


def certificate(name="web", sname="web-tls", ns=NS, names=("app.example.com",), left=timedelta(days=60),
                ready="True", issuer=("ClusterIssuer", "letsencrypt"), reason="Ready",
                message="Certificate is up to date and has not expired"):
    status = {"conditions": []}
    if ready is not None:
        status["conditions"].append({"type": "Ready", "status": ready, "reason": reason, "message": message})
    if left is not None:
        status["notAfter"] = stamp(left)
        status["notBefore"] = stamp(left - timedelta(days=90))
    spec = {"secretName": sname, "dnsNames": list(names)}
    if issuer:
        spec["issuerRef"] = {"kind": issuer[0], "name": issuer[1], "group": "cert-manager.io"}
    return {"metadata": {"name": name, "namespace": ns}, "spec": spec, "status": status}


def gateway(name="edge", ns=NS, listeners=None):
    return {"metadata": {"name": name, "namespace": ns, "uid": "u-" + name},
            "spec": {"gatewayClassName": "eg", "listeners": listeners or [https_listener()]},
            "status": {"conditions": [{"type": "Accepted", "status": "True"},
                                      {"type": "Programmed", "status": "True"}]}}


def https_listener(name="https", host="app.example.com", refs=("web-tls",), mode=None, protocol="HTTPS"):
    tls = {"certificateRefs": [{"name": r} if isinstance(r, str) else r for r in refs]}
    if mode:
        tls["mode"] = mode
    ls = {"name": name, "port": 443, "protocol": protocol, "tls": tls}
    if host:
        ls["hostname"] = host
    return ls


def setup(make, gateways, certificates, state="ok", env=None):
    make.kube.gateways = gateways
    make.kube.certs = certificates
    make.kube.cert_state = state
    return make.client(env or {})


def listener_certs(client, gw="edge", listener="https"):
    items = client.get("/api/gateways").json()["items"]
    g = next(i for i in items if i["name"] == gw)
    return next(ls for ls in g["listeners"] if ls["name"] == listener)["certificates"]


def one(client, **kw):
    entries = listener_certs(client, **kw)
    assert len(entries) == 1
    return entries[0]


# ---------------------------------------------------------------------------
# wildcard matching
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("pattern, host, expected", [
    ("app.example.com", "app.example.com", True),
    ("APP.Example.COM", "app.example.com", True),
    ("app.example.com.", "app.example.com", True),
    ("app.example.com", "other.example.com", False),
    ("*.example.com", "app.example.com", True),          # one label
    ("*.example.com", "App.Example.com", True),
    ("*.example.com", "example.com", False),             # the apex is not covered
    ("*.example.com", "a.b.example.com", False),         # two labels are not covered
    ("*.example.com", "app.example.org", False),
    ("*.example.com", "badexample.com", False),          # suffix must start at a label boundary
    ("*.example.com", "*.example.com", True),            # a wildcard listener, same wildcard
    ("app.example.com", "*.example.com", False),         # one host does not cover a wildcard listener
    ("*.b.example.com", "*.example.com", False),
    ("*", "app.example.com", False),                     # a bare star is not a wildcard name
    ("", "app.example.com", False),
    ("*.example.com", "", False),
])
def test_covers(pattern, host, expected):
    assert certs.covers(pattern, host) is expected


def test_hostname_matches_is_none_without_a_hostname_or_names():
    assert certs.hostname_matches(["a.example.com"], None) is None
    assert certs.hostname_matches(["a.example.com"], "") is None
    assert certs.hostname_matches([], "a.example.com") is None
    assert certs.hostname_matches(["x.example.com", "*.example.com"], "a.example.com") is True


# ---------------------------------------------------------------------------
# every state
# ---------------------------------------------------------------------------

def test_ok(make):
    c = setup(make, [gateway()], [certificate(left=timedelta(days=60, hours=3))])
    e = one(c)
    assert e["state"] == "ok" and e["health"] == "ok" and e["issues"] == []
    assert e["secret"] == {"namespace": NS, "name": "web-tls"}
    assert e["certificate"] == {"namespace": NS, "name": "web"}
    assert e["names"] == ["app.example.com"]
    assert e["issuer"] == {"kind": "ClusterIssuer", "name": "letsencrypt", "group": "cert-manager.io"}
    assert e["notAfter"] == stamp(timedelta(days=60, hours=3))
    assert e["notBefore"] == stamp(timedelta(days=-30, hours=3))
    assert e["daysLeft"] == 60 and e["secondsLeft"] == 60 * 86400 + 3 * 3600
    assert e["summary"] == "expires in 60 days"
    assert e["ready"] is True and e["covered"] is True


def test_expiring_is_inside_the_window_and_boundary_is_inclusive(make):
    c = setup(make, [gateway()], [certificate(left=timedelta(days=21))])
    e = one(c)
    assert e["state"] == "expiring" and e["health"] == "warn" and e["issues"] == ["expiring"]
    assert e["summary"] == "expires in 21 days" and "21-day warning window" in e["message"]


def test_just_outside_the_window_is_ok(make):
    c = setup(make, [gateway()], [certificate(left=timedelta(days=21, seconds=1))])
    assert one(c)["state"] == "ok"


def test_expired(make):
    c = setup(make, [gateway()], [certificate(left=timedelta(days=-3, hours=-2), ready="False",
                                              reason="Expired", message="certificate has expired")])
    e = one(c)
    assert e["state"] == "expired" and e["health"] == "error"
    assert e["issues"] == ["expired", "not_ready"]       # worst first, both reported
    assert e["secondsLeft"] < 0 and e["summary"] == "expired 3 days ago"
    assert "Clients will reject" in e["message"] and "not Ready: certificate has expired" in e["message"]


def test_expiry_instant_counts_as_expired(make):
    assert one(setup(make, [gateway()], [certificate(left=timedelta(0))]))["state"] == "expired"


def test_expired_under_a_day_is_phrased_in_hours(make):
    e = one(setup(make, [gateway()], [certificate(left=timedelta(hours=-5))]))
    assert e["summary"] == "expired 5 hours ago" and e["daysLeft"] == 0


def test_not_ready_with_a_valid_certificate(make):
    c = setup(make, [gateway()], [certificate(ready="False", reason="Issuing",
                                              message="Issuing certificate as Secret does not exist")])
    e = one(c)
    assert e["state"] == "not_ready" and e["health"] == "error" and e["ready"] is False
    assert "Issuing certificate as Secret does not exist" in e["message"]


def test_certificate_without_status_is_not_ready_and_has_no_date(make):
    c = setup(make, [gateway()], [certificate(ready=None, left=None)])
    e = one(c)
    assert e["state"] == "not_ready" and e["ready"] is None
    assert e["notAfter"] is None and e["secondsLeft"] is None and e["summary"] is None
    assert "has not reported a Ready condition" in e["message"]


def test_ready_without_notafter_is_unknown_not_ok(make):
    e = one(setup(make, [gateway()], [certificate(left=None)]))
    assert e["state"] == "no_expiry" and e["health"] == "unknown" and e["issues"] == []


def test_unparsable_notafter_is_treated_as_missing(make):
    obj = certificate()
    obj["status"]["notAfter"] = "next tuesday"
    assert one(setup(make, [gateway()], [obj]))["state"] == "no_expiry"


def test_hostname_mismatch(make):
    c = setup(make, [gateway(listeners=[https_listener(host="app.example.com")])],
              [certificate(names=("other.example.com", "*.example.org"))])
    e = one(c)
    assert e["state"] == "mismatch" and e["health"] == "warn" and e["covered"] is False
    assert "does not include the listener hostname app.example.com" in e["message"]
    assert "other.example.com, *.example.org" in e["message"]


def test_wildcard_certificate_covers_one_label_only(make):
    wild = certificate(names=("*.example.com",))
    ok = setup(make, [gateway(listeners=[https_listener(host="app.example.com")])], [wild])
    assert one(ok)["state"] == "ok"
    deep = setup(make, [gateway(listeners=[https_listener(host="a.b.example.com")])], [wild])
    assert one(deep)["state"] == "mismatch"
    apex = setup(make, [gateway(listeners=[https_listener(host="example.com")])], [wild])
    assert one(apex)["state"] == "mismatch"


def test_wildcard_listener_needs_the_same_wildcard_name(make):
    same = setup(make, [gateway(listeners=[https_listener(host="*.example.com")])],
                 [certificate(names=("*.example.com",))])
    assert one(same)["state"] == "ok"
    single = setup(make, [gateway(listeners=[https_listener(host="*.example.com")])],
                   [certificate(names=("app.example.com",))])
    assert one(single)["state"] == "mismatch"


def test_listener_without_hostname_is_not_a_mismatch(make):
    e = one(setup(make, [gateway(listeners=[https_listener(host=None)])], [certificate(names=("x.test",))]))
    assert e["state"] == "ok" and e["covered"] is None


def test_common_name_is_used_only_when_dns_names_are_empty(make):
    obj = certificate(names=())
    obj["spec"]["commonName"] = "app.example.com"
    assert one(setup(make, [gateway()], [obj]))["names"] == ["app.example.com"]
    obj2 = certificate(names=("a.example.com",))
    obj2["spec"]["commonName"] = "b.example.com"
    assert one(setup(make, [gateway()], [obj2]))["names"] == ["a.example.com"]


def test_issuer_defaults_when_kind_is_omitted(make):
    obj = certificate()
    obj["spec"]["issuerRef"] = {"name": "selfsigned"}
    assert one(setup(make, [gateway()], [obj]))["issuer"] == {
        "kind": "Issuer", "name": "selfsigned", "group": "cert-manager.io"}
    obj["spec"].pop("issuerRef")
    assert one(setup(make, [gateway()], [obj]))["issuer"] is None


def test_no_certificate_found_for_the_secret(make):
    c = setup(make, [gateway()], [certificate(sname="another-secret")])
    e = one(c)
    assert e["state"] == "no_certificate" and e["health"] == "unknown"
    assert e["certificate"] is None and e["secondsLeft"] is None
    assert "issued outside cert-manager" in e["message"]


def test_certificate_in_another_namespace_does_not_match(make):
    c = setup(make, [gateway()], [certificate(ns="team-b")])
    assert one(c)["state"] == "no_certificate"


def test_cert_manager_not_installed(make):
    e = one(setup(make, [gateway()], [], state="absent"))
    assert e["state"] == "no_cert_manager" and e["health"] == "unknown"
    assert "cert-manager is not installed" in e["message"]
    assert "does not read Secrets" in e["message"]


def test_not_allowed(make):
    e = one(setup(make, [gateway()], [], state="forbidden"))
    assert e["state"] == "not_allowed" and e["health"] == "unknown"
    assert "Diagnostics" in e["message"]


def test_certificates_unreadable(make):
    e = one(setup(make, [gateway()], [], state="error"))
    assert e["state"] == "unreadable" and e["health"] == "unknown"


def test_cross_namespace_ref_is_not_checked_even_if_a_certificate_exists(make):
    ref = {"name": "shared-tls", "namespace": "infra"}
    c = setup(make, [gateway(listeners=[https_listener(refs=[ref])])],
              [certificate(ns="infra", sname="shared-tls", left=timedelta(days=-9))])
    e = one(c)
    assert e["state"] == "not_checked" and e["health"] == "unknown"
    assert e["secret"] == {"namespace": "infra", "name": "shared-tls"}
    assert e["secondsLeft"] is None and e["certificate"] is None
    assert "ReferenceGrant" in e["message"] and "not checked" in e["message"]
    problems = c.get("/api/overview").json()["problems"]
    assert not any(p["name"] == "edge" for p in problems)      # no expired claim for an unproven ref


def test_ref_naming_the_gateways_own_namespace_is_same_namespace(make):
    ref = {"name": "web-tls", "namespace": NS}
    assert one(setup(make, [gateway(listeners=[https_listener(refs=[ref])])], [certificate()]))["state"] == "ok"


def test_reference_to_another_kind_is_not_checked(make):
    ref = {"name": "bundle", "kind": "ConfigMap", "group": ""}
    e = one(setup(make, [gateway(listeners=[https_listener(refs=[ref])])], [certificate(sname="bundle")]))
    assert e["state"] == "not_checked" and "ConfigMap" in e["message"]
    ref = {"name": "web-tls", "kind": "Secret", "group": "example.dev"}
    e = one(setup(make, [gateway(listeners=[https_listener(refs=[ref])])], [certificate()]))
    assert e["state"] == "not_checked"


def test_core_group_spelled_core_is_a_secret(make):
    ref = {"name": "web-tls", "kind": "Secret", "group": "core"}
    assert one(setup(make, [gateway(listeners=[https_listener(refs=[ref])])], [certificate()]))["state"] == "ok"


def test_several_refs_are_each_reported(make):
    gws = [gateway(listeners=[https_listener(refs=["web-tls", "api-tls", "gone"])])]
    c = setup(make, gws, [certificate(), certificate(name="api", sname="api-tls", left=timedelta(days=2))])
    entries = listener_certs(c)
    assert [(e["secret"]["name"], e["state"]) for e in entries] == [
        ("web-tls", "ok"), ("api-tls", "expiring"), ("gone", "no_certificate")]


def test_two_certificates_for_one_secret_show_the_ready_one_with_the_latest_expiry(make):
    c = setup(make, [gateway()], [
        certificate(name="a", left=timedelta(days=2)),
        certificate(name="b", left=timedelta(days=80)),
        certificate(name="c", left=timedelta(days=200), ready="False")])
    e = one(c)
    assert e["certificate"]["name"] == "b" and e["state"] == "ok"


def test_listeners_that_do_not_terminate_tls_with_refs_are_skipped(make):
    listeners = [
        {"name": "http", "port": 80, "protocol": "HTTP"},
        https_listener(name="pass", protocol="TLS", mode="Passthrough"),
        https_listener(name="tls-term", protocol="TLS", mode="Terminate"),
        {"name": "https-bare", "port": 8443, "protocol": "HTTPS", "hostname": "x.example.com"},
        https_listener(name="https", mode="Terminate"),
    ]
    c = setup(make, [gateway(listeners=listeners)], [certificate()])
    g = c.get("/api/gateways").json()["items"][0]
    by = {ls["name"]: ls["certificates"] for ls in g["listeners"]}
    assert by["http"] == [] and by["pass"] == [] and by["https-bare"] == []
    assert len(by["tls-term"]) == 1 and len(by["https"]) == 1


# ---------------------------------------------------------------------------
# the gateway view: nearest expiry, health, no needless reads
# ---------------------------------------------------------------------------

def test_gateway_reports_the_nearest_expiry_and_worst_known_health(make):
    gws = [gateway(listeners=[https_listener(name="a", refs=["web-tls"]),
                              https_listener(name="b", host="api.example.com", refs=["api-tls"]),
                              https_listener(name="c", host="x.example.com", refs=["none"])])]
    c = setup(make, gws, [certificate(left=timedelta(days=90)),
                          certificate(name="api", sname="api-tls", names=("api.example.com",),
                                      left=timedelta(days=5))])
    g = c.get("/api/gateways").json()["items"][0]
    near = g["certExpiry"]
    assert near["listener"] == "b" and near["secret"] == "api-tls" and near["state"] == "expiring"
    assert near["secondsLeft"] == 5 * 86400 and near["daysLeft"] == 5 and near["summary"] == "expires in 5 days"
    assert g["certHealth"] == "warn"
    assert g["health"] == "ok"           # the Gateway's own status is not changed


def test_gateway_without_tls_has_no_certificate_summary_and_no_read(make):
    c = setup(make, [gateway(listeners=[{"name": "http", "port": 80, "protocol": "HTTP"}])], [certificate()])
    g = c.get("/api/gateways").json()["items"][0]
    assert g["certExpiry"] is None and g["certHealth"] is None
    assert c.get("/api/overview").status_code == 200
    assert make.kube.cert_reads == []     # Certificates are listed only when a listener needs them


def test_unknown_gateway_summary_says_why(make):
    g = setup(make, [gateway()], [], state="absent").get("/api/gateways").json()["items"][0]
    x = g["certExpiry"]
    assert x["secondsLeft"] is None and x["summary"] is None and x["state"] == "no_cert_manager"
    assert "not installed" in x["reason"] and x["health"] == "unknown"
    assert g["certHealth"] == "unknown"


def test_namespace_filter_is_passed_to_the_read(make):
    c = setup(make, [gateway(), gateway(name="other", ns="team-b")], [certificate()])
    c.get(f"/api/gateways?namespace={NS}")
    c.get("/api/gateways")
    assert make.kube.cert_reads == [NS, None]


def test_certificates_do_not_change_status_filter_counts(make):
    c = setup(make, [gateway()], [certificate(left=timedelta(days=-1))])
    body = c.get("/api/gateways?status=ok").json()
    assert body["counts"]["ok"] == 1 and body["total"] == 1


def test_gateway_detail_carries_certificates_by_listener(make):
    c = setup(make, [gateway()], [certificate(left=timedelta(days=3))])
    d = c.get(f"/api/object?kind=Gateway&name=edge&namespace={NS}").json()
    assert d["certificates"]["https"][0]["state"] == "expiring"
    assert d["health"] == "ok"
    assert make.kube.cert_reads[-1] == NS


def test_detail_of_other_kinds_has_no_certificates(make):
    c = setup(make, [gateway()], [])
    d = c.get(f"/api/object?kind=HTTPRoute&name=web&namespace={NS}").json()
    assert "certificates" not in d


# ---------------------------------------------------------------------------
# Problems
# ---------------------------------------------------------------------------

def problems_of(c, name="edge"):
    return [p for p in c.get("/api/overview").json()["problems"] if p["name"] == name]


@pytest.mark.parametrize("cert, health, reason", [
    ({"left": timedelta(days=-2), "ready": "False"}, "error", "CertificateExpired"),
    ({"left": timedelta(days=40), "ready": "False", "reason": "Issuing", "message": "waiting"}, "error",
     "CertificateNotReady"),
    ({"left": timedelta(days=4)}, "warn", "CertificateExpiring"),
    ({"left": timedelta(days=40), "names": ("else.example.com",)}, "warn", "CertificateHostnameMismatch"),
])
def test_problem_entries(make, cert, health, reason):
    c = setup(make, [gateway()], [certificate(**cert)])
    (p,) = problems_of(c)
    assert p["kind"] == "Gateway" and p["namespace"] == NS and p["health"] == health
    assert f"listener https · Certificate: {reason}" in p["reasons"]
    d = next(x for x in p["details"] if x["reason"] == reason)
    assert d["listener"] == "https" and d["type"] == "Certificate" and d["status"] == "False"
    assert "Certificate team-a/web" in d["message"]
    assert d["severity"] == health          # each row carries its own level


def test_expired_and_not_ready_are_two_rows_under_one_entry(make):
    c = setup(make, [gateway()], [certificate(left=timedelta(days=-2), ready="False")])
    (p,) = problems_of(c)
    assert [d["reason"] for d in p["details"]] == ["CertificateExpired", "CertificateNotReady"]
    assert p["health"] == "error"


def test_healthy_and_unknown_certificates_make_no_problem(make):
    ok = setup(make, [gateway()], [certificate()])
    assert problems_of(ok) == []
    for state in ("absent", "forbidden", "error"):
        c = setup(make, [gateway()], [], state=state)
        assert problems_of(c) == [], state
    assert problems_of(setup(make, [gateway()], [])) == []     # ok read, no Certificate for the Secret


def test_certificate_problem_joins_the_gateways_condition_problem(make):
    gw = gateway()
    gw["status"]["conditions"][1] = {"type": "Programmed", "status": "False", "reason": "Invalid",
                                     "message": "no address"}
    c = setup(make, [gw], [certificate(left=timedelta(days=3))])
    (p,) = problems_of(c)                     # one entry per Gateway: the list keys rows by it
    assert p["health"] == "error"
    assert any("Programmed" in r for r in p["reasons"])
    assert any("CertificateExpiring" in r for r in p["reasons"])


def test_a_worse_certificate_problem_raises_the_entry(make):
    gw = gateway()
    gw["status"]["conditions"] = [{"type": "Accepted", "status": "True"},
                                  {"type": "Programmed", "status": "True"},
                                  {"type": "Other", "status": "False", "reason": "Meh"}]
    c = setup(make, [gw], [certificate(left=timedelta(days=-1))])
    (p,) = problems_of(c)
    assert p["health"] == "error"


def test_problems_sort_certificate_errors_before_warnings(make):
    gws = [gateway(name="warn-gw"), gateway(name="err-gw", listeners=[https_listener(refs=["old"])])]
    c = setup(make, gws, [certificate(left=timedelta(days=3)),
                          certificate(name="old", sname="old", left=timedelta(days=-3))])
    order = [p["name"] for p in c.get("/api/overview").json()["problems"]]
    assert order.index("err-gw") < order.index("warn-gw")


def test_overview_health_counts_are_unchanged_by_certificates(make):
    c = setup(make, [gateway()], [certificate(left=timedelta(days=-1))])
    assert c.get("/api/overview").json()["health"]["gateways"]["ok"] == 1


# ---------------------------------------------------------------------------
# the setting
# ---------------------------------------------------------------------------

def test_default_window_is_21_days():
    assert Settings.from_env({}).cert_warn_days == 21
    assert Settings.from_env({"CERT_EXPIRY_WARN_DAYS": ""}).cert_warn_days == 21
    assert Settings.from_env({"CERT_EXPIRY_WARN_DAYS": " 45 "}).cert_warn_days == 45
    assert Settings.from_env({"CERT_EXPIRY_WARN_DAYS": "1"}).cert_warn_days == 1
    assert Settings.from_env({"CERT_EXPIRY_WARN_DAYS": "3650"}).cert_warn_days == 3650


@pytest.mark.parametrize("value", ["0", "-5", "3651", "abc", "1.5", "21d", "1e2"])
def test_invalid_window_refuses_to_start(value):
    with pytest.raises(ConfigError, match="CERT_EXPIRY_WARN_DAYS"):
        Settings.from_env({"CERT_EXPIRY_WARN_DAYS": value})


def test_window_changes_what_is_expiring(make):
    cert = certificate(left=timedelta(days=10))
    assert one(setup(make, [gateway()], [cert]))["state"] == "expiring"
    assert one(setup(make, [gateway()], [cert], env={"CERT_EXPIRY_WARN_DAYS": "9"}))["state"] == "ok"
    assert one(setup(make, [gateway()], [cert], env={"CERT_EXPIRY_WARN_DAYS": "30"}))["state"] == "expiring"
    e = one(setup(make, [gateway()], [certificate(left=timedelta(days=8))], env={"CERT_EXPIRY_WARN_DAYS": "7"}))
    assert e["state"] == "ok"


def test_app_refuses_to_start_with_an_invalid_window(make):
    with pytest.raises(ConfigError):
        make.client({"CERT_EXPIRY_WARN_DAYS": "0"})


# ---------------------------------------------------------------------------
# the KubeClient read
# ---------------------------------------------------------------------------

def cert_client(**kw):
    return make_client(custom=Recorder(**kw))


def test_certificates_are_listed_through_the_cached_recorded_path():
    k = cert_client(items=[certificate()])
    items, state = k.certificates()
    assert state == "ok" and len(items) == 1
    # a LIST of cert-manager.io/v1 certificates from the watch cache, like every other CRD
    assert k.custom.calls == [("list_cluster_custom_object",
                               ("cert-manager.io", "v1", "certificates"),
                               {"resource_version": "0", "_request_timeout": k8s.READ_TIMEOUT})]
    rid = k8s.resource_id("cert-manager.io", "certificates")
    r = next(i for i in k.access.report()["items"] if i["resource"] == rid)
    assert r["state"] == "ok" and r["version"] == "v1"
    k.certificates()
    assert len(k.custom.calls) == 1                                   # cached for the TTL


def test_certificates_per_namespace():
    k = cert_client(items=[certificate()])
    k.certificates(NS)
    assert k.custom.calls[0][0] == "list_namespaced_custom_object"
    assert k.custom.calls[0][1] == ("cert-manager.io", "v1", NS, "certificates")


def test_absent_crd_is_absent_and_not_a_gap():
    k = cert_client(raises={"list_cluster_custom_object": lambda: api_exception(404, "Not Found")})
    assert k.certificates() == ([], "absent")
    assert k.incomplete([k8s.resource_id("cert-manager.io", "certificates")]) == []


def test_forbidden_is_reported_and_recorded():
    k = cert_client(raises={"list_cluster_custom_object": lambda: api_exception(403, "Forbidden")})
    assert k.certificates() == ([], "forbidden")
    gap = k.incomplete([k8s.resource_id("cert-manager.io", "certificates")])
    assert gap[0]["label"] == "Certificate" and gap[0]["class"] == "forbidden"
    rep = next(i for i in k.diagnostics()["items"] if i["plural"] == "certificates")
    assert rep["state"] == "forbidden"
    assert rep["rule"] == {"apiGroups": ["cert-manager.io"], "resources": ["certificates"],
                           "verbs": ["get", "list", "watch"]}


def test_server_error_is_reported_without_raising_and_recovers():
    state = {"fail": True}

    def maybe():
        if state["fail"]:
            raise api_exception(500, "Internal Server Error")
        return {"items": [certificate()]}
    custom = Recorder()
    custom.list_cluster_custom_object = lambda *a, **kw: maybe()
    k = make_client(custom=custom)
    assert k.certificates() == ([], "error")
    state["fail"] = False
    k._cache.clear()
    assert k.certificates()[1] == "ok"


def test_secrets_are_never_read():
    core = Recorder()
    k = make_client(custom=Recorder(items=[certificate()]), core=core)
    k.certificates()
    k.diagnostics()
    assert not any("secret" in name for name, _a, _kw in core.calls)
    assert not any("secret" in name for name, _a, _kw in k.custom.calls)
    assert not any(g == "" and "secrets" in res for g, resources in k8s.REFERENCE_RBAC for res in resources)


def test_diagnostics_lists_certificates_as_an_optional_resource():
    rid = k8s.resource_id("cert-manager.io", "certificates")
    assert ("cert-manager.io", "certificates", "Certificate", False) in k8s.DIAG_RESOURCES
    assert ("cert-manager.io", ["certificates"]) in k8s.REFERENCE_RBAC
    assert k8s.resource_label(rid) == "Certificate"


# ---------------------------------------------------------------------------
# the metric
# ---------------------------------------------------------------------------

def scrape(make, gateways, certificates, state="ok"):
    make.kube.gateways = gateways
    make.kube.certs = certificates
    make.kube.cert_state = state
    make.client({})                       # registers the collector with this kube
    metrics.register(lambda: make.kube)
    out = {}
    for fam in metrics.GatewayApiCollector(lambda: make.kube).collect():
        if fam.name == "gatewayapi_listener_certificate_expiry_seconds":
            for s in fam.samples:
                out[(s.labels["namespace"], s.labels["gateway"], s.labels["listener"], s.labels["secret"])] = s.value
            return out, fam
    raise AssertionError("metric not exposed")


def test_metric_values(make):
    gws = [gateway(listeners=[https_listener(name="a", refs=["web-tls"]),
                              https_listener(name="b", host="old.example.com", refs=["old-tls"]),
                              https_listener(name="c", host="n.example.com", refs=["nobody"])])]
    values, fam = scrape(make, gws, [
        certificate(left=timedelta(days=2, hours=1)),
        certificate(name="old", sname="old-tls", names=("old.example.com",), left=timedelta(seconds=-90))])
    assert values == {(NS, "edge", "a", "web-tls"): 2 * 86400 + 3600.0,
                      (NS, "edge", "b", "old-tls"): -90.0}      # negative once expired; none for "nobody"
    assert fam.type == "gauge"
    assert fam.samples[0].name == "gatewayapi_listener_certificate_expiry_seconds"


def test_a_repeated_certificate_ref_emits_one_series_not_two(make):
    # The API server accepts the same Secret twice in one listener's certificateRefs; two entries
    # share one label set, and a scrape carrying a duplicate series is rejected by Prometheus as a
    # whole, which would silence every metric for that target, not only the certificates.
    values, fam = scrape(make, [gateway(listeners=[https_listener(refs=["web-tls", "web-tls"])])],
                         [certificate()])
    assert len(fam.samples) == 1
    assert values == {(NS, "edge", "https", "web-tls"): 60 * 86400.0}


def test_a_certificate_without_expiry_hides_no_sibling_series(make):
    # cert-manager can report Ready without a notAfter; that entry has no number, but a sibling
    # certificate with a known expiry must still be scraped, also when it is listed after it.
    values, fam = scrape(make, [gateway(listeners=[https_listener(refs=["no-exp-tls", "web-tls"])])],
                         [certificate(name="noexp", sname="no-exp-tls", left=None), certificate()])
    assert values == {(NS, "edge", "https", "web-tls"): 60 * 86400.0} and len(fam.samples) == 1


def test_metric_has_no_series_when_nothing_is_known(make):
    for state in ("absent", "forbidden", "error"):
        values, _ = scrape(make, [gateway()], [certificate()], state=state)
        assert values == {}, state
    values, _ = scrape(make, [gateway()], [], state="ok")
    assert values == {}


def test_metric_skips_cross_namespace_refs_and_gateways_without_tls(make):
    ref = {"name": "shared", "namespace": "infra"}
    values, _ = scrape(make, [gateway(listeners=[https_listener(refs=[ref])]),
                              gateway(name="plain", listeners=[{"name": "h", "port": 80, "protocol": "HTTP"}])],
                       [certificate(ns="infra", sname="shared")])
    assert values == {}


def test_metric_is_exposed_on_the_metrics_endpoint(make):
    c = setup(make, [gateway()], [certificate(left=timedelta(days=5))])
    c.get("/api/health")
    body = c.get("/metrics").text
    assert ('gatewayapi_listener_certificate_expiry_seconds{gateway="edge",listener="https",'
            'namespace="team-a",secret="web-tls"} 432000.0') in body


def test_a_failing_certificate_read_does_not_break_the_scrape(make):
    def boom(namespace=None):
        raise RuntimeError("apiserver gone")
    make.kube.gateways = [gateway()]
    make.kube.certificates = boom
    make.client({})
    fams = [f.name for f in metrics.GatewayApiCollector(lambda: make.kube).collect()]
    assert "gatewayapi_gateways" in fams and "gatewayapi_scrape_ok" in fams


# ---------------------------------------------------------------------------
# model and the empty-state fix
# ---------------------------------------------------------------------------

def test_gateway_view_exposes_certificate_refs():
    v = model.gateway_view(gateway(listeners=[https_listener(refs=[
        "a", {"name": "b", "namespace": "infra"}, {"name": "c", "kind": "ConfigMap", "group": ""}])]))
    refs = v["listeners"][0]["certificateRefs"]
    assert refs[0] == {"group": "", "kind": "Secret", "name": "a", "namespace": None}
    assert refs[1]["namespace"] == "infra" and refs[2]["kind"] == "ConfigMap"
    assert v["listeners"][0]["tlsRefs"] == ["a", "b", "c"]         # existing field kept


def test_default_fake_gateway_is_untouched_by_certificates(make):
    c = make.client({})
    g = c.get("/api/gateways").json()["items"][0]
    assert g["name"] == GW["metadata"]["name"] and g["certExpiry"] is None


# ---------------------------------------------------------------------------
# RBAC, chart, manifests: Certificates only, never Secrets
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
READ = ["get", "list", "watch"]


def _rules(docs):
    return next(d for d in docs if d and d["kind"] == "ClusterRole")["rules"]


def _only_certificates(rules):
    hits = [r for r in rules if any(g == "cert-manager.io" for g in r["apiGroups"])]
    assert len(hits) == 1
    assert hits[0] == {"apiGroups": ["cert-manager.io"], "resources": ["certificates"], "verbs": READ}
    for r in rules:                       # no rule anywhere reaches Secrets, or everything
        assert "secrets" not in r.get("resources", []) and "*" not in r.get("resources", [])
        assert "*" not in r.get("apiGroups", [])


def test_manifest_clusterrole_reads_certificates_and_no_secrets():
    _only_certificates(_rules(yaml.safe_load_all((ROOT / "deploy" / "rbac.yaml").read_text())))


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
@pytest.mark.parametrize("sets", [[], ["write.enabled=true", "auth.enabled=true", "auth.writeGroups={ops}"]])
def test_chart_clusterrole_reads_certificates_with_read_verbs_only_even_in_write_mode(sets):
    cmd = ["helm", "template", "t", str(ROOT / "charts" / "gateway-api-ui")]
    for s in sets:
        cmd += ["--set", s]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout  # noqa: S603
    _only_certificates(_rules(yaml.safe_load_all(out)))


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_chart_value_becomes_the_env_var():
    def env_of(*sets):
        cmd = ["helm", "template", "t", str(ROOT / "charts" / "gateway-api-ui")]
        for s in sets:
            cmd += ["--set", s]
        out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout  # noqa: S603
        dep = next(d for d in yaml.safe_load_all(out) if d and d["kind"] == "Deployment")
        return {e["name"]: e.get("value") for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env_of()["CERT_EXPIRY_WARN_DAYS"] == "21"
    assert env_of("config.certExpiryWarnDays=45")["CERT_EXPIRY_WARN_DAYS"] == "45"
    values = yaml.safe_load((ROOT / "charts" / "gateway-api-ui" / "values.yaml").read_text())
    assert values["config"]["certExpiryWarnDays"] == Settings.from_env({}).cert_warn_days == 21


def test_plain_deployment_sets_the_same_default():
    dep = next(d for d in yaml.safe_load_all((ROOT / "deploy" / "deployment.yaml").read_text())
               if d and d["kind"] == "Deployment")
    env = {e["name"]: e.get("value") for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["CERT_EXPIRY_WARN_DAYS"] == "21"


# ---------------------------------------------------------------------------
# UI wiring (structural: the SPA has no JS test runner) and the empty-state fix
# ---------------------------------------------------------------------------

def _ui():
    static = ROOT / "code" / "static"
    return ((static / "index.html").read_text(), (static / "app.js").read_text(),
            (static / "reasons.js").read_text())


def test_unreadable_empty_states_offer_diagnostics_not_the_guide():
    html, _js, _r = _ui()
    guide = '<a class="btn btn-secondary" href="#/learn"'
    diag = '<a class="btn btn-secondary" href="#/diagnostics"'
    # both empty states with a banner reason (the lists and Topology) switch on `incomplete`
    assert html.count(diag + ' x-show="incomplete.length"') == 2
    assert html.count(guide + ' x-show="!incomplete.length"') == 2
    assert "Open Diagnostics</a>" in html
    assert "emptyTitle()" in html and "Nothing could be shown" in _js


def test_ui_shows_certificates_in_the_list_and_the_detail_panel():
    html, js, reasons = _ui()
    assert "<th scope=\"col\" class=\"hide-xl col-opt\">Certificate</th>" in html
    assert "row.o.certExpiry" in html and "certTitle(row.o.certExpiry)" in html
    assert 'class="cert-block"' in html and "l.certs" in html
    assert "certificates: {}" in js and "found.d.certificates" in js and "CERT_STATE" in js
    for reason in ("CertificateExpired", "CertificateNotReady", "CertificateExpiring",
                   "CertificateHostnameMismatch"):
        assert reason + ":" in reasons and reason in js          # explained, and mapped from a state
    assert 'x-show="r.exp.href"' in html                         # no dead "Learn more" for these


def test_ui_adds_no_inline_script_or_handler():
    html, _js, _r = _ui()
    assert "<script>" not in html and "javascript:" not in html


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
@pytest.mark.parametrize("value", ["0", "-5", "3651", "1.5", "abc", "''", "null"])
def test_chart_refuses_an_invalid_warning_window(value):
    cmd = ["helm", "template", "t", str(ROOT / "charts" / "gateway-api-ui"),
           "--set-string" if value == "abc" else "--set", f"config.certExpiryWarnDays={value}"]
    proc = subprocess.run(cmd, capture_output=True, text=True)  # noqa: S603
    assert proc.returncode != 0
    assert "config.certExpiryWarnDays must be a whole number of days from 1 to 3650" in proc.stderr


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
@pytest.mark.parametrize("value", ["1", "21", "3650"])
def test_chart_accepts_the_bounds_of_the_warning_window(value):
    cmd = ["helm", "template", "t", str(ROOT / "charts" / "gateway-api-ui"),
           "--set", f"config.certExpiryWarnDays={value}"]
    assert subprocess.run(cmd, capture_output=True, text=True).returncode == 0  # noqa: S603


def test_a_warning_row_keeps_its_level_under_an_error_gateway(make):
    gw = gateway()
    gw["status"]["conditions"][1] = {"type": "Programmed", "status": "False", "reason": "Invalid",
                                     "message": "no address"}
    c = setup(make, [gw], [certificate(left=timedelta(days=3))])
    (p,) = problems_of(c)
    assert p["health"] == "error"
    cert_row = next(d for d in p["details"] if d["type"] == "Certificate")
    assert cert_row["severity"] == "warn"
    assert not any("severity" in d for d in p["details"] if d["type"] != "Certificate")


def test_overview_draws_each_reason_at_its_own_level():
    html, js, _r = _ui()
    assert """:class="r.level==='warn' ? 'warn'""" in html
    assert "p.health==='warn' ? 'warn' : (p.health==='unknown'" not in html
    assert "level: d.severity || p.health" in js
