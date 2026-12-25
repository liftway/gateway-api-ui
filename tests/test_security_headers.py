import pytest
from settings import DEFAULT_CSP

EXPECTED = {
    "content-security-policy": DEFAULT_CSP,
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "cross-origin-opener-policy": "same-origin",
}


def check(r):
    for name, value in EXPECTED.items():
        assert r.headers[name] == value, name
    assert "camera=()" in r.headers["permissions-policy"]


def test_default_csp_text():
    assert "script-src 'self' 'unsafe-eval'" in DEFAULT_CSP
    assert "frame-ancestors 'none'" in DEFAULT_CSP and "object-src 'none'" in DEFAULT_CSP
    assert "base-uri 'none'" in DEFAULT_CSP and "form-action 'self'" in DEFAULT_CSP


@pytest.mark.parametrize("path", ["/", "/api/health", "/healthz", "/metrics", "/api/me",
                                  "/does-not-exist", "/api/zzz", "/app.js"])
def test_headers_on_every_response(make, path):
    r = make.client().get(path)
    check(r)


def test_api_is_never_cached(make):
    c = make.client()
    assert c.get("/api/overview").headers["cache-control"] == "no-store"
    assert c.get("/api/zzz").headers["cache-control"] == "no-store"
    assert c.get("/api/health").headers["cache-control"] == "no-store"
    assert c.get("/healthz").headers.get("cache-control") != "no-store"


def test_headers_on_error_responses(make):
    c = make.client({"AUTH_ENABLED": "true"})
    for r in (c.get("/api/overview"), c.post("/api/refresh", headers={"Sec-Fetch-Site": "cross-site"}),
              c.get("/api/object")):
        check(r)
        assert r.headers["cache-control"] == "no-store"


def test_headers_on_unhandled_exception(make):
    class Boom:
        def __getattr__(self, name):
            raise RuntimeError("secret internal detail")

    make.kube = Boom()
    r = make.client().get("/api/overview")
    assert r.status_code == 500
    check(r)
    assert "secret" not in r.text


def test_csp_override(make):
    c = make.client({"CONTENT_SECURITY_POLICY": "default-src 'none'"})
    assert c.get("/").headers["content-security-policy"] == "default-src 'none'"
    assert c.get("/").headers["x-frame-options"] == "DENY"


def test_api_cache_control_replaces_any_app_header():
    from security import SecurityHeadersMiddleware
    mw = SecurityHeadersMiddleware(lambda scope, receive, send: None)
    out = mw._decorate([(b"cache-control", b"max-age=60")], "/api/overview")
    assert [v for k, v in out if k == b"cache-control"] == [b"no-store"]
    keep = mw._decorate([(b"cache-control", b"max-age=60")], "/app.js")
    assert [v for k, v in keep if k == b"cache-control"] == [b"max-age=60"]
