"""AUTH_VISIBILITY: configuration parsing, validation and start-up refusal (issue #23)."""

import json

import pytest
from auth import ConfigError
from settings import Settings

JWT = {"AUTH_ENABLED": "true", "AUTH_MODE": "jwt",
       "AUTH_JWT_JWKS_URL": "https://idp/jwks", "AUTH_JWT_ISSUER": "https://idp"}


# ---------------------------------------------------------------------------
# modes
# ---------------------------------------------------------------------------

def test_default_mode_is_all():
    s = Settings.from_env({})
    assert s.visibility.mode == "all" and not s.visibility.per_user
    assert s.visibility.username_claim == "sub"
    assert s.visibility.groups_claim == "groups"
    assert s.visibility.username_prefix == "" and s.visibility.groups_prefix == ""


def test_mode_is_case_insensitive_and_trimmed():
    v = Settings.from_env({**JWT, "AUTH_VISIBILITY": " Access-Review "}).visibility
    assert v.mode == "access-review" and v.per_user


def test_access_review_mode_parses_identity_mapping():
    env = {**JWT, "AUTH_VISIBILITY": "access-review",
           "AUTH_VISIBILITY_USERNAME_CLAIM": "email",
           "AUTH_VISIBILITY_USERNAME_PREFIX": "oidc:",
           "AUTH_VISIBILITY_GROUPS_PREFIX": "oidc:",
           "AUTH_VISIBILITY_CACHE_SECONDS": "30"}
    v = Settings.from_env(env).visibility
    assert v.mode == "access-review"
    assert v.username_claim == "email" and v.username_prefix == "oidc:"
    assert v.groups_prefix == "oidc:" and v.cache_seconds == 30.0


# ---------------------------------------------------------------------------
# refusal to start
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("env", [
    {"AUTH_VISIBILITY": "everything"},                       # unknown mode
    {"AUTH_VISIBILITY": "access-review"},                    # authentication off
    {"AUTH_ENABLED": "true", "AUTH_VISIBILITY": "static"},   # headers mode: no verified token
    {**JWT, "AUTH_ENABLED": "false", "AUTH_VISIBILITY": "access-review"},
    {**JWT, "AUTH_VISIBILITY": "access-review", "AUTH_VISIBILITY_CACHE_SECONDS": "0"},
    {**JWT, "AUTH_VISIBILITY": "access-review", "AUTH_VISIBILITY_CACHE_SECONDS": "nope"},
    {**JWT, "AUTH_VISIBILITY": "access-review", "AUTH_VISIBILITY_CACHE_SECONDS": "nan"},
])
def test_bad_config_refuses_to_start(env):
    with pytest.raises(ConfigError):
        Settings.from_env(env)


# ---------------------------------------------------------------------------
# static group map
# ---------------------------------------------------------------------------

def test_static_mode_parses_names_and_selectors():
    groups = {"team-a": ["ns1", "ns2"],
              "team-b": [{"matchLabels": {"team": "b"}},
                         {"matchExpressions": [{"key": "tier", "operator": "In",
                                               "values": ["gold", "silver"]}]}]}
    env = {**JWT, "AUTH_VISIBILITY": "static",
           "AUTH_VISIBILITY_STATIC_GROUPS": json.dumps(groups)}
    v = Settings.from_env(env).visibility
    assert v.mode == "static" and v.per_user
    assert v.static_groups["team-a"] == ("ns1", "ns2")
    sel = v.static_groups["team-b"]
    assert sel[0].match_labels == (("team", "b"),) and not sel[0].match_expressions
    assert sel[1].match_expressions == (("tier", "In", ("gold", "silver")),)


def test_static_entries_are_trimmed_and_scalar_values_coerced():
    groups = {"team": [" ns1 ", {"matchLabels": {"weight": 5}}]}
    env = {**JWT, "AUTH_VISIBILITY": "static",
           "AUTH_VISIBILITY_STATIC_GROUPS": json.dumps(groups)}
    v = Settings.from_env(env).visibility
    assert v.static_groups["team"][0] == "ns1"
    assert v.static_groups["team"][1].match_labels == (("weight", "5"),)


@pytest.mark.parametrize("raw", [
    "{",                                                       # not JSON
    "[]",                                                      # not an object
    '{"team": "ns1"}',                                         # value not a list
    '{"team": []}',                                            # empty list
    '{"": ["ns1"]}',                                           # empty group name
    '{"team": ["UPPER"]}',                                     # namespaces are lower case
    '{"team": ["ns_1"]}',                                      # underscore is not a DNS label
    '{"team": [42]}',                                          # entry of no known shape
    '{"team": [{"matchLabels": {"a": "b"}, "extra": 1}]}',     # unknown selector key
    '{"team": [{"matchExpressions": []}]}',                    # empty matchExpressions
    '{"team": [{"matchExpressions": [{"key": "a", "operator": "Between", "values": ["x"]}]}]}',
    '{"team": [{"matchExpressions": [{"key": "a", "operator": "In", "values": []}]}]}',
    '{"team": [{"matchExpressions": [{"key": "a", "operator": "Exists", "values": ["x"]}]}]}',
    '{"team": [{"matchExpressions": [{"operator": "In", "values": ["x"]}]}]}',   # no key
    '{"team": [{"matchExpressions": [{"key": "a", "operator": "In", "values": {"x": 1}}]}]}',
    '{"team": [{"matchLabels": "a=b"}]}',
    '{"team": [{"matchLabels": {"": "a"}}]}',
    '{"team": [{"matchLabels": {"a": ["b"]}}]}',
])
def test_bad_static_groups_refuse_to_start(raw):
    env = {**JWT, "AUTH_VISIBILITY": "static", "AUTH_VISIBILITY_STATIC_GROUPS": raw}
    with pytest.raises(ConfigError):
        Settings.from_env(env)


def test_bad_static_groups_refuse_even_when_mode_is_not_static():
    # A broken value must never be silently ignored just because the mode changed.
    with pytest.raises(ConfigError, match="AUTH_VISIBILITY_STATIC_GROUPS"):
        Settings.from_env({**JWT, "AUTH_VISIBILITY_STATIC_GROUPS": "{"})


# ---------------------------------------------------------------------------
# start-up warnings
# ---------------------------------------------------------------------------

def test_static_without_groups_warns():
    s = Settings.from_env({**JWT, "AUTH_VISIBILITY": "static"})
    assert any("AUTH_VISIBILITY_STATIC_GROUPS is empty" in w for w in s.startup_warnings())


def test_access_review_needs_no_visibility_warning():
    s = Settings.from_env({**JWT, "AUTH_VISIBILITY": "access-review"})
    assert not any("AUTH_VISIBILITY" in w for w in s.startup_warnings())
