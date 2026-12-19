"""Read/write authorization matrix and audit logging."""

import json
import logging

import pytest
from fakes import api_exception

MANIFEST = {"yaml": "apiVersion: gateway.networking.k8s.io/v1\nkind: HTTPRoute\n"
                    "metadata:\n  name: web\n  namespace: team-a\nspec: {}\n"}
READER = {"X-Auth-Request-User": "alice", "X-Auth-Request-Groups": "readers"}
OPERATOR = {"X-Auth-Request-User": "olga", "X-Auth-Request-Groups": "readers,ops"}
STRANGER = {"X-Auth-Request-User": "sam", "X-Auth-Request-Groups": "strangers"}

AUTH_ENV = {"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers,ops", "AUTH_WRITE_GROUPS": "ops"}
WRITE_ENV = {**AUTH_ENV, "WRITE_ENABLED": "true"}


def apply(c, headers=None):
    return c.post("/api/apply", json=MANIFEST, headers=headers or {})


def delete(c, headers=None):
    return c.delete("/api/object", params={"kind": "HTTPRoute", "name": "web", "namespace": "team-a"},
                    headers=headers or {})


def test_default_is_read_only(make):
    c = make.client()
    assert apply(c).status_code == 403 and apply(c).json()["code"] == "write_disabled"
    assert delete(c).status_code == 403
    assert c.get("/api/context").json() | {} == c.get("/api/context").json()
    ctx = c.get("/api/context").json()
    assert ctx["writeEnabled"] is False and ctx["readOnly"] is True
    assert c.get("/api/me").json()["canWrite"] is False
    assert make.kube.applied == [] and make.kube.deleted == []


def test_write_enabled_without_auth_stays_off(make, caplog):
    with caplog.at_level("WARNING", logger="gateway-api-ui"):
        c = make.client({"WRITE_ENABLED": "true"})
    assert any("ignored because AUTH_ENABLED=false" in r.message for r in caplog.records)
    assert apply(c).status_code == 403 and apply(c).json()["code"] == "write_requires_auth"
    assert delete(c).status_code == 403
    ctx = c.get("/api/context").json()
    assert ctx["writeEnabled"] is False and ctx["readOnly"] is True
    assert c.get("/api/me").json()["canWrite"] is False


def test_write_without_auth_when_explicitly_allowed(make):
    c = make.client({"WRITE_ENABLED": "true", "WRITE_ALLOW_UNAUTHENTICATED": "true"})
    assert apply(c).status_code == 200
    assert delete(c).status_code == 200
    ctx = c.get("/api/context").json()
    assert ctx["writeEnabled"] is True and ctx["readOnly"] is False
    assert c.get("/api/me").json()["canWrite"] is True


def test_allow_unauthenticated_alone_does_not_enable_write(make):
    c = make.client({"WRITE_ALLOW_UNAUTHENTICATED": "true"})
    assert apply(c).status_code == 403 and apply(c).json()["code"] == "write_disabled"


@pytest.mark.parametrize("headers,expected_apply,can_write", [
    (OPERATOR, 200, True),
    (READER, 403, False),
    (STRANGER, 403, False),     # not even allowed to read
    ({}, 401, False),
])
def test_matrix_with_write_groups(make, headers, expected_apply, can_write):
    c = make.client(WRITE_ENV)
    assert apply(c, headers).status_code == expected_apply
    assert delete(c, headers).status_code == expected_apply
    assert c.get("/api/me", headers=headers).json()["canWrite"] is can_write
    assert len(make.kube.applied) == (1 if expected_apply == 200 else 0)


def test_reader_gets_forbidden_with_stable_code(make):
    c = make.client(WRITE_ENV)
    r = apply(c, READER)
    assert r.json() == {"detail": "not authorized to modify objects", "code": "write_forbidden"}


def test_empty_write_groups_deny_everybody(make):
    c = make.client({**WRITE_ENV, "AUTH_WRITE_GROUPS": ""})
    assert apply(c, OPERATOR).status_code == 403
    assert delete(c, OPERATOR).status_code == 403
    assert c.get("/api/me", headers=OPERATOR).json()["canWrite"] is False
    # the global write state still reports "enabled": the gate is per user
    assert c.get("/api/context", headers=OPERATOR).json()["writeEnabled"] is True


def test_write_group_without_read_group_cannot_write(make):
    c = make.client({**WRITE_ENV, "AUTH_ALLOWED_GROUPS": "readers"})
    only_ops = {"X-Auth-Request-User": "o", "X-Auth-Request-Groups": "ops"}
    assert apply(c, only_ops).status_code == 403


def test_audit_log_for_writes(make, caplog):
    c = make.client(WRITE_ENV)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        apply(c, OPERATOR)
        delete(c, OPERATOR)
        apply(c, READER)
    lines = [json.loads(r.message.removeprefix("audit ")) for r in caplog.records
             if r.name == "gateway-api-ui.audit"]
    # the record also carries time, subject, groups, client and requestId (test_audit_record.py)
    assert {k: lines[0][k] for k in ("actor", "verb", "kind", "namespace", "name", "result")} == {
        "actor": "olga", "verb": "create", "kind": "HTTPRoute",
        "namespace": "team-a", "name": "web", "result": "ok"}
    assert lines[1]["verb"] == "delete" and lines[1]["result"] == "ok"
    assert lines[2]["actor"] == "alice" and lines[2]["result"].startswith("denied")
    assert "spec" not in caplog.text and "apiVersion" not in caplog.text  # no manifest contents


def test_audit_log_records_failures(make, caplog):
    make.kube.apply_error = api_exception(403, "Forbidden", "gateways is forbidden")
    c = make.client(WRITE_ENV)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        r = apply(c, OPERATOR)
    assert r.status_code == 422
    rec = [r.message for r in caplog.records if r.name == "gateway-api-ui.audit"]
    assert '"result": "error:403"' in rec[0]


def test_refresh_requires_auth_but_not_write_group(make):
    c = make.client(WRITE_ENV)
    assert c.post("/api/refresh").status_code == 401
    assert c.post("/api/refresh", headers=READER).status_code == 200
