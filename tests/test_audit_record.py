"""Audit record fields, request id handling and the /api/me allow-list."""

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from conftest import JWT_ENV, bearer
from fakes import FakeJwks

MANIFEST = {"yaml": "apiVersion: gateway.networking.k8s.io/v1\nkind: HTTPRoute\n"
                    "metadata:\n  name: web\n  namespace: team-a\nspec: {}\n"}
OPERATOR = {"X-Auth-Request-User": "olga", "X-Auth-Request-Groups": "readers,ops"}
READER = {"X-Auth-Request-User": "alice", "X-Auth-Request-Groups": "readers"}

HEADERS_ENV = {"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers,ops",
               "AUTH_WRITE_GROUPS": "ops", "WRITE_ENABLED": "true"}
JWT_WRITE_ENV = {**JWT_ENV, "AUTH_ALLOWED_GROUPS": "readers,ops", "AUTH_WRITE_GROUPS": "ops",
                 "WRITE_ENABLED": "true"}


def audit_lines(caplog):
    return [json.loads(r.message.removeprefix("audit ")) for r in caplog.records
            if r.name == "gateway-api-ui.audit"]


def write(c, headers=None):
    return c.post("/api/apply", json=MANIFEST, headers=headers or {})


def one_line(make, caplog, env, headers):
    c = make.client(env)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        r = write(c, headers)
    lines = audit_lines(caplog)
    assert len(lines) == 1
    return r, lines[0]


def jwt_client(make, rsa_signer, **kw):
    make.jwks = FakeJwks(rsa_signer)
    return make.client(JWT_WRITE_ENV, **kw)


# ----- audit record -----

def test_jwt_audit_line_has_subject_groups_time_peer_request_id(make, rsa_signer, caplog):
    c = jwt_client(make, rsa_signer)
    tok = rsa_signer.token({"sub": "kc-1234", "groups": ["/ops", "/readers", "/a"]})
    before = datetime.now(UTC) - timedelta(seconds=5)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        r = write(c, bearer(tok))
    assert r.status_code == 200
    (line,) = audit_lines(caplog)
    assert line["actor"] == "alice" and line["subject"] == "kc-1234"
    assert line["groups"] == sorted(["/ops", "/readers", "/a"])
    assert line["requestId"] == r.headers["x-request-id"]
    assert line["client"]["peer"] == "testclient"
    assert line["client"]["forwardedFor"] == []
    assert line["time"].endswith("Z") and len(line["time"]) == len("2026-12-19T10:00:00.000Z")
    t = datetime.fromisoformat(line["time"].replace("Z", "+00:00"))
    assert t.utcoffset() == timedelta(0)
    assert before <= t <= datetime.now(UTC) + timedelta(seconds=5)
    assert "spec" not in caplog.text and "apiVersion" not in caplog.text
    assert tok not in caplog.text


def test_jwt_without_sub_has_null_subject(make, rsa_signer, caplog):
    c = jwt_client(make, rsa_signer)
    tok = rsa_signer.token({"groups": ["ops"]})
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        write(c, bearer(tok))
    assert audit_lines(caplog)[0]["subject"] is None


def test_headers_mode_subject_is_null(make, caplog):
    r, line = one_line(make, caplog, HEADERS_ENV, OPERATOR)
    assert r.status_code == 200
    assert line["subject"] is None and line["actor"] == "olga"
    assert line["groups"] == ["ops", "readers"]


def test_groups_are_capped_at_50(make, caplog):
    many = ",".join(f"g{i:03d}" for i in range(80)) + ",ops"
    _, line = one_line(make, caplog, HEADERS_ENV,
                       {"X-Auth-Request-User": "olga", "X-Auth-Request-Groups": many})
    assert len(line["groups"]) == 50 and line["groups"] == sorted(line["groups"])


def test_denied_write_is_audited_with_new_fields(make, caplog):
    r, line = one_line(make, caplog, HEADERS_ENV,
                       {**READER, "X-Forwarded-For": "203.0.113.7", "X-Request-Id": "req-1"})
    assert r.status_code == 403
    assert line["result"] == "denied:not_in_write_groups" and line["actor"] == "alice"
    assert line["requestId"] == "req-1" == r.headers["x-request-id"]
    assert line["client"] == {"peer": "testclient", "forwardedFor": ["203.0.113.7"]}
    assert line["groups"] == ["readers"] and line["subject"] is None
    assert line["time"].endswith("Z")


def test_delete_unsupported_kind_is_audited(make, caplog):
    """Every write attempt is audit-logged (README). A delete of a kind outside the
    write registry is rejected with 400 and must leave the same error line an
    unsupported kind leaves on apply."""
    c = make.client(HEADERS_ENV)
    c.headers.update(OPERATOR)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        r = c.delete("/api/object", params={"kind": "Secret", "name": "s", "namespace": "team-a"})
    assert r.status_code == 400 and r.json()["code"] == "unsupported_kind"
    lines = audit_lines(caplog)
    assert len(lines) == 1
    assert lines[0]["verb"] == "delete" and lines[0]["kind"] == "Secret"
    assert lines[0]["name"] == "s" and lines[0]["namespace"] == "team-a"
    assert lines[0]["result"] == "error:invalid" and lines[0]["actor"] == "olga"


def test_forwarded_for_several_entries_in_order(make, caplog):
    _, line = one_line(make, caplog, HEADERS_ENV,
                       {**OPERATOR, "X-Forwarded-For": "203.0.113.7, 10.0.0.1 ,  10.0.0.2"})
    assert line["client"]["forwardedFor"] == ["203.0.113.7", "10.0.0.1", "10.0.0.2"]


def test_forwarded_for_drops_empty_and_control_characters(make, caplog):
    _, line = one_line(make, caplog, HEADERS_ENV,
                       {**OPERATOR, "X-Forwarded-For": "1.1.1.1,, \t ,2.2\x01.2.2,\x7f"})
    assert line["client"]["forwardedFor"] == ["1.1.1.1", "2.2.2.2"]


def test_forwarded_for_limited_to_five_entries(make, caplog):
    xff = ",".join(f"10.0.0.{i}" for i in range(1, 10))
    _, line = one_line(make, caplog, HEADERS_ENV, {**OPERATOR, "X-Forwarded-For": xff})
    assert line["client"]["forwardedFor"] == [f"10.0.0.{i}" for i in range(1, 6)]


def test_forwarded_for_entry_truncated_to_64_chars(make, caplog):
    _, line = one_line(make, caplog, HEADERS_ENV,
                       {**OPERATOR, "X-Forwarded-For": "a" * 200 + ",1.1.1.1"})
    assert line["client"]["forwardedFor"] == ["a" * 64, "1.1.1.1"]


def test_forwarded_for_repeated_header_lines(make, caplog):
    c = make.client(HEADERS_ENV)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        c.post("/api/apply", json=MANIFEST,
               headers=[("X-Auth-Request-User", "olga"), ("X-Auth-Request-Groups", "ops"),
                        ("X-Forwarded-For", "1.1.1.1"), ("X-Forwarded-For", "2.2.2.2")])
    assert audit_lines(caplog)[0]["client"]["forwardedFor"] == ["1.1.1.1", "2.2.2.2"]


# ----- request id -----

@pytest.mark.parametrize("rid", ["abc123", "a.b_c-D", "A" * 64, "0"])
def test_valid_request_id_is_echoed_and_audited(make, caplog, rid):
    r, line = one_line(make, caplog, HEADERS_ENV, {**OPERATOR, "X-Request-Id": rid})
    assert r.headers["x-request-id"] == rid and line["requestId"] == rid


@pytest.mark.parametrize("rid", ["has space", "a" * 200, "a" * 65, "bad;id",
                                 "a,b", "", "x\ty"])
def test_invalid_request_id_is_replaced(make, caplog, rid):
    r, line = one_line(make, caplog, HEADERS_ENV, {**OPERATOR, "X-Request-Id": rid})
    got = r.headers["x-request-id"]
    assert got != rid and len(got) == 32 and int(got, 16) >= 0
    assert line["requestId"] == got
    assert len(r.headers.get_list("x-request-id")) == 1


def test_newline_in_request_id_cannot_be_sent_or_is_replaced(make):
    # h11 refuses to send a header value with a newline; the client or the server must
    # never let one reach a response.
    c = make.client()
    try:
        r = c.get("/api/health", headers={"X-Request-Id": "abc\r\nSet-Cookie: x=1"})
    except Exception:
        return
    assert "set-cookie" not in r.headers
    assert "\n" not in r.headers["x-request-id"] and len(r.headers["x-request-id"]) == 32


def test_generated_ids_are_unique(make):
    c = make.client()
    ids = {c.get("/api/health").headers["x-request-id"] for _ in range(5)}
    assert len(ids) == 5


@pytest.mark.parametrize("path", ["/", "/api/health", "/healthz", "/metrics", "/api/me",
                                  "/does-not-exist", "/app.js"])
def test_request_id_on_plain_and_static_responses(make, path):
    r = make.client().get(path)
    assert len(r.headers["x-request-id"]) == 32


def test_request_id_on_guard_403(make):
    c = make.client(HEADERS_ENV)
    r = c.post("/api/apply", json=MANIFEST, headers={**OPERATOR, "Origin": "https://evil.example",
                                                      "X-Request-Id": "csrf-1"})
    assert r.status_code == 403 and r.json()["code"] == "csrf_blocked"
    assert r.headers["x-request-id"] == "csrf-1"


def test_request_id_on_401(make):
    r = make.client(HEADERS_ENV).get("/api/overview")
    assert r.status_code == 401 and len(r.headers["x-request-id"]) == 32


def test_request_id_on_forbidden_403(make):
    r = make.client(HEADERS_ENV).get(
        "/api/overview", headers={"X-Auth-Request-User": "sam", "X-Auth-Request-Groups": "x"})
    assert r.status_code == 403 and len(r.headers["x-request-id"]) == 32


def test_request_id_on_500_fallback(make):
    class Boom:
        def __getattr__(self, name):
            raise RuntimeError("secret internal detail")

    make.kube = Boom()
    r = make.client().get("/api/overview", headers={"X-Request-Id": "r-500"})
    assert r.status_code == 500 and r.headers["x-request-id"] == "r-500"


def test_non_ascii_request_id_is_replaced(make):
    r = make.client().get("/api/health", headers={"X-Request-Id": "caf\u00e9".encode()})
    assert len(r.headers["x-request-id"]) == 32 and r.headers["x-request-id"].isascii()


def test_request_id_in_csrf_block_log(make, caplog):
    c = make.client(HEADERS_ENV)
    with caplog.at_level("WARNING", logger="gateway-api-ui"):
        c.post("/api/apply", json=MANIFEST, headers={**OPERATOR, "Sec-Fetch-Site": "cross-site",
                                                      "X-Request-Id": "csrf-2"})
    assert any("blocked POST /api/apply" in r.message and "csrf-2" in r.message
               for r in caplog.records)


def test_blocked_log_line_stays_on_one_line_with_a_forged_path(make, caplog):
    # the path is caller-controlled and ASGI delivers it percent-decoded, so a %0A
    # must not split the log line (a second line can imitate an audit entry)
    c = make.client(HEADERS_ENV)
    with caplog.at_level("WARNING", logger="gateway-api-ui"):
        c.post("/api/apply%0A2026-12-24T00:00:00Z gateway-api-ui INFO audit {\"forged\":true}",
               json=MANIFEST, headers={**OPERATOR, "Sec-Fetch-Site": "cross-site",
                                       "X-Request-Id": "csrf-3"})
    blocked = [r for r in caplog.records if "blocked" in r.message and "csrf-3" in r.message]
    assert blocked, "expected the blocked-request log record"
    assert all("\n" not in r.message for r in blocked)


# ----- /api/me -----

def test_me_hides_allow_list_from_anonymous(make):
    c = make.client({"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers,ops"})
    me = c.get("/api/me").json()
    assert me["authenticated"] is False and me["allowed"] is False
    assert me["allowedGroups"] == []


def test_me_hides_allow_list_from_invalid_token(make, rsa_signer):
    make.jwks = FakeJwks(rsa_signer)
    c = make.client({**JWT_ENV, "AUTH_ALLOWED_GROUPS": "readers"})
    me = c.get("/api/me", headers=bearer("not-a-token")).json()
    assert me["authenticated"] is False and me["allowedGroups"] == []


def test_me_shows_allow_list_to_authenticated_but_not_allowed(make):
    c = make.client({"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers,ops"})
    me = c.get("/api/me", headers={"X-Auth-Request-User": "sam",
                                   "X-Auth-Request-Groups": "strangers"}).json()
    assert me["authenticated"] is True and me["allowed"] is False
    assert me["allowedGroups"] == ["readers", "ops"]


def test_me_shows_allow_list_to_allowed_user(make):
    c = make.client({"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers,ops"})
    me = c.get("/api/me", headers=READER).json()
    assert me["allowed"] is True and me["allowedGroups"] == ["readers", "ops"]


def test_me_unchanged_when_auth_disabled(make):
    c = make.client({"AUTH_ALLOWED_GROUPS": "readers"})
    me = c.get("/api/me").json()
    assert me["authenticated"] is True and me["allowedGroups"] == ["readers"]
