import pytest
from auth import AuthConfig, ConfigError
from settings import Settings

JWT = {"AUTH_ENABLED": "true", "AUTH_MODE": "jwt",
       "AUTH_JWT_JWKS_URL": "https://idp/jwks", "AUTH_JWT_ISSUER": "https://idp"}


def test_defaults_are_closed():
    s = Settings.from_env({})
    assert not s.auth.enabled and not s.write_enabled and not s.api_docs_enabled
    assert not s.write_effective


def test_auth_enabled_defaults_to_header_mode():
    assert AuthConfig.from_env({"AUTH_ENABLED": "true"}).mode == "headers"


@pytest.mark.parametrize("env", [
    {"AUTH_MODE": "jwt"},                                      # jwt without AUTH_ENABLED
    {"AUTH_MODE": "bogus", "AUTH_ENABLED": "true"},
    {**JWT, "AUTH_JWT_JWKS_URL": "http://idp/jwks"},           # not https
    {**JWT, "AUTH_JWT_JWKS_URL": ""},
    {**JWT, "AUTH_JWT_ISSUER": ""},
    {**JWT, "AUTH_JWT_ALGORITHMS": "HS256"},
    {**JWT, "AUTH_JWT_ALGORITHMS": "none"},
])
def test_invalid_configuration_refuses_to_start(env):
    with pytest.raises(ConfigError):
        AuthConfig.from_env(env)


def test_valid_jwt_config():
    cfg = AuthConfig.from_env({**JWT, "AUTH_JWT_ALGORITHMS": "es256, rs256"})
    assert cfg.jwt_algorithms == ("ES256", "RS256")
    assert cfg.jwt_header == "Authorization" and cfg.jwt_groups_claim == "groups"


def test_write_needs_auth_unless_explicitly_allowed():
    assert not Settings.from_env({"WRITE_ENABLED": "true"}).write_effective
    assert Settings.from_env({"WRITE_ENABLED": "true", "WRITE_ALLOW_UNAUTHENTICATED": "true"}).write_effective
    assert Settings.from_env({"WRITE_ENABLED": "true", "AUTH_ENABLED": "true"}).write_effective
    assert not Settings.from_env({"WRITE_ALLOW_UNAUTHENTICATED": "true"}).write_effective


def test_startup_warnings():
    assert any("AUTH_MODE=headers" in w for w in
               Settings.from_env({"AUTH_ENABLED": "true"}).startup_warnings())
    assert not any("AUTH_MODE=headers" in w for w in Settings.from_env(JWT).startup_warnings())
    w = Settings.from_env({"WRITE_ENABLED": "true"}).startup_warnings()
    assert any("ignored because AUTH_ENABLED=false" in x for x in w)
    w = Settings.from_env({"WRITE_ENABLED": "true", "WRITE_ALLOW_UNAUTHENTICATED": "true"}).startup_warnings()
    assert any("WITHOUT authentication" in x for x in w)
    w = Settings.from_env({"WRITE_ENABLED": "true", "AUTH_ENABLED": "true"}).startup_warnings()
    assert any("AUTH_WRITE_GROUPS is empty" in x for x in w)


def test_header_mode_warning_is_logged_at_startup(make, caplog):
    with caplog.at_level("WARNING", logger="gateway-api-ui"):
        make.client({"AUTH_ENABLED": "true"})
    assert any("only safe when nothing but the trusted proxy" in r.message for r in caplog.records)
