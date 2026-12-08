import base64
import json

import auth
import pytest


def b64(value) -> str:
    return base64.b64encode(json.dumps(value).encode()).decode()


@pytest.mark.parametrize("raw,expected", [
    (None, []),
    ("", []),
    ("admins", ["admins"]),
    ("admins, devs", ["admins", "devs"]),
    ("/admins;/devs", ["/admins", "/devs"]),
    ('["a","b"]', ["a", "b"]),
    (b64(["a", "b"]), ["a", "b"]),
    (b64(["/gateway-admins"]).rstrip("="), ["/gateway-admins"]),
    ("[not json", ["[not json"]),
])
def test_parse_groups(raw, expected):
    assert auth.parse_groups(raw) == expected


def test_group_matching_ignores_slash_and_case():
    cfg = auth.AuthConfig(enabled=True, allowed_groups=("Gateway-Admins",))
    p = auth.Principal(True, "a", "a", None, ("/gateway-admins",))
    assert auth.is_allowed(cfg, p)
    assert not auth.is_allowed(cfg, auth.Principal(True, "a", "a", None, ("other",)))


def test_enabled_without_allowlist_allows_any_authenticated_user():
    cfg = auth.AuthConfig(enabled=True)
    assert auth.is_allowed(cfg, auth.Principal(True, "a", "a", None, ()))
    assert not auth.is_allowed(cfg, auth.Principal())


def test_write_group_membership():
    cfg = auth.AuthConfig(enabled=True, write_groups=("ops",))
    assert auth.has_write_group(cfg, auth.Principal(True, "a", "a", None, ("/ops",)))
    assert not auth.has_write_group(cfg, auth.Principal(True, "a", "a", None, ("dev",)))
    # empty AUTH_WRITE_GROUPS: nobody may write
    empty = auth.AuthConfig(enabled=True)
    assert not auth.has_write_group(empty, auth.Principal(True, "a", "a", None, ("ops",)))
