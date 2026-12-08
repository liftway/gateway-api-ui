import metrics
import prom
from prometheus_client.parser import text_string_to_metric_families

# ---------------------------------------------------------------------------
# error redaction
# ---------------------------------------------------------------------------


def test_kube_config_error_is_redacted(make, caplog):
    def broken():
        raise RuntimeError("Invalid kube-config file at /home/alice/.kube/config: token=SEKRET")

    from app import create_app
    from fastapi.testclient import TestClient
    from settings import Settings
    c = TestClient(create_app(Settings.from_env({}), kube_factory=broken))
    with caplog.at_level("ERROR"):
        r = c.get("/api/overview")
        ctx = c.get("/api/context")
    assert r.status_code == 503 and r.json() == {"detail": "cannot connect to the Kubernetes API",
                                                 "code": "kube_unavailable"}
    assert ctx.status_code == 503 and "SEKRET" not in ctx.text and "alice" not in ctx.text
    assert ctx.json()["connected"] is False
    assert "SEKRET" in caplog.text  # detail is kept server-side


def test_prometheus_url_credentials_are_stripped():
    assert prom.safe_url("https://user:pw@prom.example:9090/p?x=1") == "https://prom.example:9090/p?x=1"
    assert prom.safe_url("http://token@prom/") == "http://prom/"
    assert prom.safe_url("http://prom:9090") == "http://prom:9090"
    assert prom.safe_url("http://u:p@[::1]:9090/") == "http://[::1]:9090/"


def test_metrics_check_hides_credentials_and_error_detail(make, monkeypatch, caplog):
    monkeypatch.setenv("PROMETHEUS_URL", "http://admin:hunter2@127.0.0.1:1")
    with caplog.at_level("WARNING"):
        r = make.client().get("/api/metrics/check")
    body = r.json()
    assert body["url"] == "http://127.0.0.1:1"
    assert "hunter2" not in r.text and "admin" not in r.text
    assert body["reachable"] is False and body["errorCode"] == "connection_failed"
    assert "Max retries" not in r.text and "Errno" not in r.text
    assert "hunter2" not in caplog.text


def test_metrics_check_disabled(make, monkeypatch):
    monkeypatch.delenv("PROMETHEUS_URL", raising=False)
    assert make.client().get("/api/metrics/check").json() == {"enabled": False}


def test_only_http_and_https_prometheus_urls(monkeypatch):
    for bad in ("file:///etc/passwd", "ftp://x", "gopher://x", "prom:9090", "//prom", "javascript:1"):
        monkeypatch.setenv("PROMETHEUS_URL", bad)
        assert prom.enabled() is False, bad
    for good in ("http://prom:9090", "https://prom.example/"):
        monkeypatch.setenv("PROMETHEUS_URL", good)
        assert prom.enabled() is True


def test_prometheus_tls_verification_cannot_be_disabled():
    pool_kwargs = prom._POOL.connection_pool_kw
    assert pool_kwargs["cert_reqs"] == "CERT_REQUIRED"
    assert pool_kwargs["ca_certs"]


def test_bearer_token_only_over_https(monkeypatch, tmp_path):
    token = tmp_path / "t"
    token.write_text("abc\n")
    monkeypatch.setattr(prom, "_TOKEN_FILE", str(token))
    assert prom._headers("https://prom") == {"Authorization": "Bearer abc"}
    assert prom._headers("http://prom") == {}


def test_metrics_query_failure_is_generic(make, monkeypatch):
    monkeypatch.setenv("PROMETHEUS_URL", "http://prom.invalid")

    def boom(*a, **k):
        raise RuntimeError("http://u:p@prom/ exploded")

    monkeypatch.setattr(prom, "route_metrics", boom)
    monkeypatch.setattr(prom, "route_timeseries", boom)
    c = make.client()
    for r in (c.get("/api/metrics/routes"), c.get("/api/metrics/route", params={"namespace": "a", "name": "b"})):
        assert r.status_code == 200
        assert r.json()["error"] == "metrics query failed" and "exploded" not in r.text


# ---------------------------------------------------------------------------
# metrics label cardinality
# ---------------------------------------------------------------------------


def series(client) -> dict[tuple[str, str], float]:
    out: dict[tuple[str, str], float] = {}
    for fam in text_string_to_metric_families(client.get("/metrics").text):
        for s in fam.samples:
            if s.name == "gatewayapi_ui_http_requests_total":
                key = (s.labels["method"], s.labels["path"])
                out[key] = out.get(key, 0) + s.value
    return out


def test_random_api_paths_collapse_to_other(make):
    c = make.client()
    before = series(c)
    for i in range(50):
        assert c.get(f"/api/random-{i}").status_code == 404
        c.get(f"/nope/{i}")
        c.get(f"/api/object/{i}/x")
    after = series(c)
    assert set(after) - set(before) <= {("GET", "other")}
    assert not any("random" in p or "nope" in p for _, p in after)
    assert after[("GET", "other")] - before.get(("GET", "other"), 0) == 150


def test_known_routes_use_the_route_template(make):
    c = make.client()
    c.get("/api/object", params={"kind": "HTTPRoute", "name": "web", "namespace": "team-a"})
    c.get("/api/health")
    c.get("/healthz")
    c.get("/")
    c.get("/app.js")
    s = series(c)
    assert {("GET", "/api/object"), ("GET", "/api/health"), ("GET", "/healthz"),
            ("GET", "/static")} <= set(s)
    assert not any("team-a" in p or "web" in p for _, p in s)


def test_unknown_methods_are_bucketed(make):
    c = make.client()
    c.request("BREW", "/api/health")
    assert not any(m == "BREW" for m, _ in series(c))
    assert metrics.method_label("BREW") == "other" and metrics.method_label("GET") == "GET"


def test_auth_failures_are_counted_under_the_route(make):
    c = make.client({"AUTH_ENABLED": "true"})
    c.get("/api/overview")
    assert ("GET", "/api/overview") in series(c)


def test_domain_gauges_still_exported(make):
    c = make.client()
    text = c.get("/metrics").text
    assert "gatewayapi_scrape_ok 1.0" in text
    assert 'gatewayapi_gateways{health="ok"} 1.0' in text
