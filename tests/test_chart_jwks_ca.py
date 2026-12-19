"""Chart: AUTH_JWT_JWKS_CA_FILE is rendered only in jwt mode and only when set."""

import shutil

import pytest
from test_chart import JWT, env, render

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")

CA = "auth.jwt.jwksCaFile=/etc/idp-ca/ca.crt"


def test_ca_file_is_rendered_when_set():
    assert env(render(*JWT, CA))["AUTH_JWT_JWKS_CA_FILE"] == "/etc/idp-ca/ca.crt"


def test_ca_file_is_absent_by_default():
    assert "AUTH_JWT_JWKS_CA_FILE" not in env(render(*JWT))


def test_ca_file_is_absent_in_headers_mode():
    docs = render("auth.enabled=true", "auth.mode=headers", CA)
    assert "AUTH_JWT_JWKS_CA_FILE" not in env(docs)
