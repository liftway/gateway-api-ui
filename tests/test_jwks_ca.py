"""AUTH_JWT_JWKS_CA_FILE: private CA for the JWKS endpoint, and the missing-audience warning."""

from __future__ import annotations

import datetime
from functools import partial
from typing import ClassVar

import auth
import pytest
from auth import AuthConfig, ConfigError, build_authenticator, fetch_jwks
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fakes import FakeJwks
from settings import Settings

JWT = {"AUTH_ENABLED": "true", "AUTH_MODE": "jwt",
       "AUTH_JWT_JWKS_URL": "https://idp/jwks", "AUTH_JWT_ISSUER": "https://idp",
       "AUTH_JWT_AUDIENCE": "gateway-api-ui"}


@pytest.fixture
def ca_pem(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test private CA")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    path = tmp_path / "ca.crt"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(path)


# --- configuration ---------------------------------------------------------

def test_unset_keeps_default():
    assert AuthConfig.from_env(JWT).jwt_jwks_ca_file == ""


def test_valid_bundle_is_parsed(ca_pem):
    cfg = AuthConfig.from_env({**JWT, "AUTH_JWT_JWKS_CA_FILE": f"  {ca_pem} "})
    assert cfg.jwt_jwks_ca_file == ca_pem


def test_missing_file_refuses_to_start(tmp_path):
    with pytest.raises(ConfigError, match="AUTH_JWT_JWKS_CA_FILE"):
        AuthConfig.from_env({**JWT, "AUTH_JWT_JWKS_CA_FILE": str(tmp_path / "nope.crt")})


def test_directory_refuses_to_start(tmp_path):
    with pytest.raises(ConfigError, match="AUTH_JWT_JWKS_CA_FILE"):
        AuthConfig.from_env({**JWT, "AUTH_JWT_JWKS_CA_FILE": str(tmp_path)})


def test_not_a_certificate_refuses_to_start_without_echoing_content(tmp_path):
    bad = tmp_path / "bad.crt"
    bad.write_text("hunter2-not-a-certificate")
    with pytest.raises(ConfigError, match="AUTH_JWT_JWKS_CA_FILE") as exc:
        AuthConfig.from_env({**JWT, "AUTH_JWT_JWKS_CA_FILE": str(bad)})
    assert "hunter2" not in str(exc.value)


@pytest.mark.parametrize("extra", [
    {"AUTH_ENABLED": "false", "AUTH_MODE": ""},   # auth disabled
    {"AUTH_MODE": "headers"},                     # headers mode
])
def test_file_is_not_validated_outside_jwt_mode(extra, tmp_path):
    env = {**JWT, **extra, "AUTH_JWT_JWKS_CA_FILE": str(tmp_path / "nope.crt")}
    assert AuthConfig.from_env(env).jwt_jwks_ca_file.endswith("nope.crt")


# --- fetch_jwks ------------------------------------------------------------

class FakeResponse:
    status = 200

    def read(self, _n):
        return b'{"keys": []}'

    def release_conn(self):
        pass


class FakePool:
    instances: ClassVar[list] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        FakePool.instances.append(self)

    def request(self, *args, **kwargs):
        return FakeResponse()

    def clear(self):
        pass


@pytest.fixture
def pool(monkeypatch):
    FakePool.instances = []
    monkeypatch.setattr(auth.urllib3, "PoolManager", FakePool)
    return FakePool


def test_fetch_jwks_uses_given_ca_file(pool):
    assert fetch_jwks("https://idp/jwks", 5, ca_file="/etc/idp-ca/ca.crt") == {"keys": []}
    kw = pool.instances[-1].kwargs
    assert kw["ca_certs"] == "/etc/idp-ca/ca.crt"
    assert kw["cert_reqs"] == "CERT_REQUIRED"


def test_fetch_jwks_defaults_to_public_list(pool):
    fetch_jwks("https://idp/jwks", 5)
    kw = pool.instances[-1].kwargs
    assert kw["ca_certs"] == auth.certifi.where()
    assert kw["cert_reqs"] == "CERT_REQUIRED"


# --- default fetcher binding ------------------------------------------------

def test_default_fetcher_carries_the_ca_file(ca_pem):
    cfg = AuthConfig.from_env({**JWT, "AUTH_JWT_JWKS_CA_FILE": ca_pem})
    fetcher = build_authenticator(cfg).jwks._fetch
    assert isinstance(fetcher, partial)
    assert fetcher.func is fetch_jwks and fetcher.keywords == {"ca_file": ca_pem}


def test_default_fetcher_without_ca_file_uses_public_list():
    fetcher = build_authenticator(AuthConfig.from_env(JWT)).jwks._fetch
    assert fetcher.keywords == {"ca_file": None}


def test_injected_fetcher_is_used_unchanged(ca_pem):
    cfg = AuthConfig.from_env({**JWT, "AUTH_JWT_JWKS_CA_FILE": ca_pem})
    fake = FakeJwks()
    assert build_authenticator(cfg, fake).jwks._fetch is fake


# --- audience warning ------------------------------------------------------

def _audience_warnings(env):
    return [w for w in Settings.from_env(env).startup_warnings() if "AUTH_JWT_AUDIENCE" in w]


def test_warns_without_audience():
    env = {k: v for k, v in JWT.items() if k != "AUTH_JWT_AUDIENCE"}
    assert len(_audience_warnings(env)) == 1


def test_no_warning_with_audience():
    assert _audience_warnings(JWT) == []


def test_no_audience_warning_in_headers_mode():
    assert _audience_warnings({"AUTH_ENABLED": "true"}) == []
