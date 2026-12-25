import pytest
from security import csrf_violation

OPEN = {"WRITE_ENABLED": "true", "WRITE_ALLOW_UNAUTHENTICATED": "true"}
BODY = {"yaml": "kind: HTTPRoute\nmetadata:\n  name: a\n  namespace: n\n"}


def post(c, path="/api/apply", headers=None):
    kwargs = {"json": BODY} if path == "/api/apply" else {}
    return c.post(path, headers=headers or {}, **kwargs)


@pytest.mark.parametrize("site", ["cross-site", "same-site", "bogus"])
def test_bad_fetch_site_blocked_even_without_origin(make, site):
    c = make.client(OPEN)
    r = post(c, headers={"Sec-Fetch-Site": site})
    assert r.status_code == 403 and r.json()["code"] == "csrf_blocked"
    assert make.kube.applied == []


@pytest.mark.parametrize("site", ["same-origin", "none", "Same-Origin"])
def test_good_fetch_site_allowed(make, site):
    assert post(make.client(OPEN), headers={"Sec-Fetch-Site": site}).status_code == 200


def test_no_browser_headers_is_a_non_browser_client(make):
    assert post(make.client(OPEN)).status_code == 200


def test_origin_must_match_host(make):
    c = make.client(OPEN)
    assert post(c, headers={"Origin": "http://testserver"}).status_code == 200
    assert post(c, headers={"Origin": "https://testserver"}).status_code == 200   # scheme-independent
    assert post(c, headers={"Origin": "http://evil.example"}).status_code == 403
    assert post(c, headers={"Origin": "null"}).status_code == 403
    assert post(c, headers={"Origin": "http://testserver:8080"}).status_code == 403  # port matters


def test_referer_is_used_when_origin_missing(make):
    c = make.client(OPEN)
    assert post(c, headers={"Referer": "http://testserver/page"}).status_code == 200
    assert post(c, headers={"Referer": "http://evil.example/page"}).status_code == 403


def test_default_ports_are_treated_as_absent(make):
    c = make.client(OPEN)
    assert post(c, headers={"Origin": "http://testserver:80"}).status_code == 200
    assert post(c, headers={"Origin": "https://testserver:443"}).status_code == 200
    assert post(c, headers={"Origin": "http://testserver:8080"}).status_code == 403  # non-default stays


def test_origin_wins_over_referer(make):
    c = make.client(OPEN)
    assert post(c, headers={"Origin": "http://evil.example", "Referer": "http://testserver/"}).status_code == 403


def test_refresh_and_delete_are_checked_too(make):
    c = make.client(OPEN)
    assert post(c, "/api/refresh", {"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert post(c, "/api/refresh", {"Origin": "http://evil.example"}).status_code == 403
    r = c.delete("/api/object", params={"kind": "HTTPRoute", "name": "a", "namespace": "n"},
                 headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert make.kube.deleted == [] and make.kube.invalidations == 0


def test_csrf_runs_before_authentication(make):
    c = make.client({"AUTH_ENABLED": "true"})
    r = c.post("/api/refresh", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403  # not 401


def test_get_is_not_subject_to_csrf_check(make):
    assert make.client().get("/api/overview", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200


def test_trusted_origins_host_and_full_origin(make):
    c = make.client({**OPEN, "TRUSTED_ORIGINS": "ui.example.com, https://other.example.org:8443/"})
    assert post(c, headers={"Origin": "https://ui.example.com"}).status_code == 200
    assert post(c, headers={"Origin": "http://ui.example.com"}).status_code == 200    # bare host: any scheme
    assert post(c, headers={"Origin": "https://other.example.org:8443"}).status_code == 200
    assert post(c, headers={"Origin": "http://other.example.org:8443"}).status_code == 403  # origin is scheme-exact
    assert post(c, headers={"Origin": "https://other.example.org"}).status_code == 403
    assert post(c, headers={"Origin": "https://evil.example"}).status_code == 403


def test_trusted_origins_do_not_override_fetch_metadata(make):
    c = make.client({**OPEN, "TRUSTED_ORIGINS": "ui.example.com"})
    r = post(c, headers={"Origin": "https://ui.example.com", "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403


@pytest.mark.parametrize("host,origin,ok", [
    ("example.com", "https://example.com:443", True),
    ("example.com:443", "https://example.com", True),
    ("Example.COM", "http://example.com", True),
    ("example.com", "http://example.com.evil.test", False),
])
def test_default_ports_and_case(host, origin, ok):
    assert (csrf_violation({"host": host, "origin": origin}, ()) is None) is ok
