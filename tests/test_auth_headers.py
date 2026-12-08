import base64
import json

ENV = {"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers", "AUTH_WRITE_GROUPS": "ops"}


def h(user="alice", groups="readers", **extra):
    out = {}
    if user:
        out["X-Auth-Request-User"] = user
    if groups:
        out["X-Auth-Request-Groups"] = groups
    return {**out, **extra}


def test_missing_identity_is_401(make):
    c = make.client(ENV)
    r = c.get("/api/overview")
    assert r.status_code == 401 and r.json()["code"] == "not_authenticated"


def test_only_a_groups_header_is_not_authenticated(make):
    """A forged groups header alone must not authenticate (identity is required)."""
    c = make.client(ENV)
    assert c.get("/api/overview", headers={"X-Auth-Request-Groups": "readers,ops"}).status_code == 401
    me = c.get("/api/me", headers={"X-Auth-Request-Groups": "readers,ops"}).json()
    assert me["authenticated"] is False and me["canWrite"] is False


def test_any_identity_header_counts(make):
    c = make.client(ENV)
    for name in ("X-Auth-Request-User", "X-Auth-Request-Preferred-Username", "X-Auth-Request-Email"):
        r = c.get("/api/overview", headers={name: "x", "X-Auth-Request-Groups": "readers"})
        assert r.status_code == 200, name


def test_blank_identity_header_is_not_identity(make):
    c = make.client(ENV)
    assert c.get("/api/overview", headers=h(user="   ")).status_code == 401


def test_group_allowlist_and_no_group_echo(make):
    c = make.client(ENV)
    r = c.get("/api/overview", headers=h(groups="strangers"))
    assert r.status_code == 403
    assert "strangers" not in r.text and "groups" not in r.json()


def test_me_is_reachable_without_allowed_group(make):
    c = make.client(ENV)
    me = c.get("/api/me", headers=h(groups="strangers")).json()
    assert me["authenticated"] is True and me["allowed"] is False and me["canWrite"] is False
    assert me["groups"] == ["strangers"]  # existing fields are kept


def test_base64_groups_header(make):
    raw = base64.b64encode(json.dumps(["/readers"]).encode()).decode()
    assert make.client(ENV).get("/api/overview", headers=h(groups=raw)).status_code == 200


def test_custom_header_names(make):
    c = make.client({**ENV, "AUTH_NAME_HEADER": "X-User", "AUTH_GROUPS_HEADER": "X-Groups"})
    assert c.get("/api/overview", headers={"X-User": "a", "X-Groups": "readers"}).status_code == 200
    assert c.get("/api/overview", headers=h()).status_code == 401


def test_unauthenticated_paths_stay_open(make):
    c = make.client(ENV)
    assert c.get("/healthz").text == "ok"
    assert c.get("/metrics").status_code == 200
    assert c.get("/").status_code == 200


def test_auth_disabled_is_open(make):
    c = make.client()
    assert c.get("/api/overview").status_code == 200
    me = c.get("/api/me").json()
    assert me["authEnabled"] is False and me["authenticated"] is True
