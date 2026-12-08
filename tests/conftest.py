from __future__ import annotations

import pytest
from app import create_app
from fakes import AUDIENCE, ISSUER, JWKS_URL, FakeJwks, FakeKube, Signer
from fastapi.testclient import TestClient
from settings import Settings

JWT_ENV = {
    "AUTH_ENABLED": "true",
    "AUTH_MODE": "jwt",
    "AUTH_JWT_JWKS_URL": JWKS_URL,
    "AUTH_JWT_ISSUER": ISSUER,
    "AUTH_JWT_AUDIENCE": AUDIENCE,
}


class Env:
    """Builds an app + TestClient for a given environment (no process env involved)."""

    def __init__(self) -> None:
        self.kube = FakeKube()
        self.jwks: FakeJwks | None = None

    def client(self, env: dict | None = None, **kwargs) -> TestClient:
        settings = Settings.from_env(env or {})
        app = create_app(settings, kube_factory=lambda: self.kube, jwks_fetcher=self.jwks)
        return TestClient(app, **kwargs)


@pytest.fixture
def make():
    return Env()


@pytest.fixture(scope="session")
def rsa_signer() -> Signer:
    return Signer("rsa", "k1")


@pytest.fixture(scope="session")
def ec_signer() -> Signer:
    return Signer("ec", "e1")


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}
