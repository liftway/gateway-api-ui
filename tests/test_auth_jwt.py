import json
import time

import pytest
from auth import JwksCache, JwksUnavailable, UnknownKey
from conftest import JWT_ENV, bearer
from fakes import AUDIENCE, ISSUER, FakeJwks, hs256_with_public_key


@pytest.fixture
def client(make, rsa_signer):
    make.jwks = FakeJwks(rsa_signer)
    return make.client({**JWT_ENV, "AUTH_ALLOWED_GROUPS": "readers", "AUTH_WRITE_GROUPS": "ops"})


def test_valid_token(client, rsa_signer):
    r = client.get("/api/overview", headers=bearer(rsa_signer.token()))
    assert r.status_code == 200
    me = client.get("/api/me", headers=bearer(rsa_signer.token())).json()
    assert me["authenticated"] and me["allowed"] and me["authMode"] == "jwt"
    assert me["username"] == "alice" and me["email"] == "alice@example.com" and me["name"] == "Alice"
    assert me["groups"] == ["/readers"] and me["canWrite"] is False


def test_es256_token(make, ec_signer):
    make.jwks = FakeJwks(ec_signer)
    c = make.client({**JWT_ENV})
    assert c.get("/api/overview", headers=bearer(ec_signer.token())).status_code == 200


def test_missing_token(client):
    r = client.get("/api/overview")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("name,kwargs", [
    ("wrong issuer", {"iss": "https://evil.example"}),
    ("wrong audience", {"aud": "someone-else"}),
    ("missing audience", {"aud": None}),
    ("expired", {"exp": int(time.time()) - 3600}),
    ("no exp", {"exp": None}),
    ("not yet valid", {"nbf": int(time.time()) + 3600}),
])
def test_rejected_claims(client, rsa_signer, name, kwargs):
    r = client.get("/api/overview", headers=bearer(rsa_signer.token(**kwargs)))
    assert r.status_code == 401, name
    assert r.json()["code"] == "invalid_token"


def test_audience_is_optional(make, rsa_signer):
    make.jwks = FakeJwks(rsa_signer)
    env = {k: v for k, v in JWT_ENV.items() if k != "AUTH_JWT_AUDIENCE"}
    c = make.client(env)
    assert c.get("/api/overview", headers=bearer(rsa_signer.token(aud="whatever"))).status_code == 200
    assert c.get("/api/overview", headers=bearer(rsa_signer.token(aud=None))).status_code == 200


def test_alg_none_is_rejected(client, rsa_signer):
    import jwt
    claims = {"iss": ISSUER, "aud": AUDIENCE, "exp": int(time.time()) + 600,
              "preferred_username": "mallory", "groups": ["readers", "ops"]}
    tok = jwt.encode(claims, None, algorithm="none", headers={"kid": "k1"})
    assert client.get("/api/overview", headers=bearer(tok)).status_code == 401
    # unsigned token with an empty signature segment, built by hand
    import base64
    def b64(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    manual = f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64({'iss': 'x', 'exp': 9999999999})}."
    assert client.get("/api/overview", headers=bearer(manual)).status_code == 401


def test_hs256_signed_with_public_key_is_rejected(client, rsa_signer):
    tok = hs256_with_public_key(rsa_signer, {"groups": ["readers", "ops"]})
    r = client.get("/api/overview", headers=bearer(tok))
    assert r.status_code == 401 and r.json()["code"] == "invalid_token"


def test_tampered_payload_is_rejected(client, rsa_signer):
    head, body, sig = rsa_signer.token().split(".")
    import base64
    claims = json.loads(base64.urlsafe_b64decode(body + "=="))
    claims["groups"] = ["ops"]
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    assert client.get("/api/overview", headers=bearer(f"{head}.{forged}.{sig}")).status_code == 401


def test_token_signed_by_unknown_key(client):
    from fakes import Signer
    other = Signer("rsa", "k1")  # same kid, different key
    assert client.get("/api/overview", headers=bearer(other.token())).status_code == 401


def test_unknown_kid_and_refresh_is_throttled(make, rsa_signer):
    from fakes import Signer
    jwks = make.jwks = FakeJwks(rsa_signer)
    c = make.client(JWT_ENV)
    stranger = Signer("rsa", "nope")
    for _ in range(5):
        assert c.get("/api/overview", headers=bearer(stranger.token())).status_code == 401
    assert jwks.calls == 1  # garbage tokens cannot hammer the IdP


def test_key_rotation_is_picked_up(rsa_signer):
    from fakes import Signer
    clock = {"t": 1000.0}
    jwks = FakeJwks(rsa_signer)
    cache = JwksCache("https://idp.example/realms/main/protocol/openid-connect/certs", jwks,
                      clock=lambda: clock["t"])
    cache.get("k1")
    new = Signer("rsa", "k2")
    jwks.signers.append(new)
    with pytest.raises(UnknownKey):          # too soon to refresh
        cache.get("k2")
    clock["t"] += 31
    assert cache.get("k2") is not None        # rotation after the cooldown
    assert jwks.calls == 2


def test_jwks_outage_fails_closed_with_503(make, rsa_signer):
    jwks = make.jwks = FakeJwks(rsa_signer)
    jwks.fail = True
    c = make.client(JWT_ENV)
    r = c.get("/api/overview", headers=bearer(rsa_signer.token()))
    assert r.status_code == 503 and r.json()["code"] == "auth_unavailable"
    assert "idp" not in r.text.lower()
    me = c.get("/api/me", headers=bearer(rsa_signer.token())).json()
    assert me["authenticated"] is False


def test_jwks_outage_uses_cached_keys_then_fails_closed():
    from fakes import JWKS_URL, Signer
    s = Signer("rsa", "k1")
    clock = {"t": 0.0}
    jwks = FakeJwks(s)
    cache = JwksCache(JWKS_URL, jwks, ttl=300, max_stale=3600, clock=lambda: clock["t"])
    assert cache.get("k1")
    jwks.fail = True
    clock["t"] = 400          # past TTL, refresh fails, keys still within max_stale
    assert cache.get("k1")
    clock["t"] = 4000         # beyond max_stale: closed
    with pytest.raises(JwksUnavailable):
        cache.get("k1")


def test_malformed_tokens(client):
    for bad in ("garbage", "a.b.c", "Bearer", "x" * 20000):
        r = client.get("/api/overview", headers={"Authorization": f"Bearer {bad}"})
        assert r.status_code == 401, bad[:10]


def test_raw_token_without_bearer_prefix_and_custom_header(make, rsa_signer):
    make.jwks = FakeJwks(rsa_signer)
    c = make.client({**JWT_ENV, "AUTH_JWT_HEADER": "X-Forwarded-Access-Token"})
    tok = rsa_signer.token()
    assert c.get("/api/overview", headers={"X-Forwarded-Access-Token": tok}).status_code == 200
    assert c.get("/api/overview", headers={"X-Forwarded-Access-Token": f"Bearer {tok}"}).status_code == 200
    assert c.get("/api/overview", headers=bearer(tok)).status_code == 401  # wrong header


def test_forged_identity_headers_are_ignored_in_jwt_mode(client):
    r = client.get("/api/overview", headers={"X-Auth-Request-User": "root",
                                             "X-Auth-Request-Groups": "readers,ops"})
    assert r.status_code == 401


def test_custom_claims_and_nested_groups(make, rsa_signer):
    make.jwks = FakeJwks(rsa_signer)
    c = make.client({**JWT_ENV, "AUTH_JWT_GROUPS_CLAIM": "realm_access.roles",
                     "AUTH_JWT_NAME_CLAIM": "full_name", "AUTH_JWT_EMAIL_CLAIM": "mail",
                     "AUTH_JWT_USERNAME_CLAIM": "sub", "AUTH_ALLOWED_GROUPS": "dev"})
    tok = rsa_signer.token(realm_access={"roles": ["dev"]}, full_name="Alice A", mail="a@x.test", sub="u-1")
    me = c.get("/api/me", headers=bearer(tok)).json()
    assert me["allowed"] and me["name"] == "Alice A" and me["email"] == "a@x.test" and me["username"] == "u-1"


def test_token_without_user_identity_is_rejected(client, rsa_signer):
    tok = rsa_signer.token(preferred_username=None, name=None, email=None)
    assert client.get("/api/overview", headers=bearer(tok)).status_code == 401


def test_group_allowlist_in_jwt_mode(client, rsa_signer):
    tok = rsa_signer.token(groups=["strangers"])
    r = client.get("/api/overview", headers=bearer(tok))
    assert r.status_code == 403 and "strangers" not in r.text


def test_audience_list_accepts_any_configured(make, rsa_signer):
    make.jwks = FakeJwks(rsa_signer)
    c = make.client({**JWT_ENV, "AUTH_JWT_AUDIENCE": f"other,{AUDIENCE}"})
    assert c.get("/api/overview", headers=bearer(rsa_signer.token())).status_code == 200


def test_alg_not_matching_key_type_is_invalid_not_error(make, rsa_signer, ec_signer):
    """A token whose alg does not match the key type of the key its kid selects is
    rejected as invalid. PyJWT raises a plain TypeError (not a PyJWTError) for
    this; uncaught it turned every /api request of such a caller into a 500."""
    make.jwks = FakeJwks(rsa_signer, ec_signer)
    c = make.client({**JWT_ENV, "AUTH_ALLOWED_GROUPS": "readers"})
    r = c.get("/api/overview", headers=bearer(ec_signer.token(headers={"kid": rsa_signer.kid})))
    assert r.status_code == 401 and r.json()["code"] == "invalid_token"
    r = c.get("/api/overview", headers=bearer(rsa_signer.token(headers={"kid": ec_signer.kid})))
    assert r.status_code == 401 and r.json()["code"] == "invalid_token"
