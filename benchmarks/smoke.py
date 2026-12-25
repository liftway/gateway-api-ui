"""Smoke test for the benchmark wiring: app + BigKube + JWT, a few routes, all modes."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "code"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "benchmarks"))

from app import create_app  # noqa: E402
from bigcluster import USER_COUNT, BigKube, static_groups_env  # noqa: E402
from fakes import AUDIENCE, ISSUER, JWKS_URL, FakeJwks, Signer  # noqa: E402
from settings import Settings  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

JWT_ENV = {"AUTH_ENABLED": "true", "AUTH_MODE": "jwt", "AUTH_JWT_JWKS_URL": JWKS_URL,
           "AUTH_JWT_ISSUER": ISSUER, "AUTH_JWT_AUDIENCE": AUDIENCE}

signer = Signer("ec", "k1")
jwks = FakeJwks(signer)
kube = BigKube(cache_ttl=5.0, review_latency=0.005)

for mode, extra in (("all", {"AUTH_VISIBILITY": "all"}),
                    ("static", {"AUTH_VISIBILITY": "static",
                                "AUTH_VISIBILITY_STATIC_GROUPS": static_groups_env()}),
                    ("review5", {"AUTH_VISIBILITY": "access-review"})):
    settings = Settings.from_env({**JWT_ENV, **extra})
    app = create_app(settings, kube_factory=lambda: kube, jwks_fetcher=jwks)
    client = TestClient(app)
    tok = signer.token(claims={"sub": "user-00", "preferred_username": "user-00",
                               "groups": ["team-00"]})
    hdr = {"Authorization": f"Bearer {tok}"}
    checks = ["/api/health", "/api/me", "/api/namespaces", "/api/gateways?limit=5",
              "/api/routes?limit=5", "/api/overview", "/api/graph", "/api/index",
              "/api/conflicts", "/api/object?kind=HTTPRoute&namespace=ns-007&name=route-7",
              "/api/related?kind=Gateway&namespace=ns-007&name=gw-7",
              "/api/trace?host=app7.team7.example&path=/svc-7/r0",
              "/api/policies", "/api/services?namespace=ns-007", "/api/diagnostics"]
    for path in checks:
        r = client.get(path, headers=hdr)
        note = ""
        if r.status_code != 200:
            note = r.text[:200]
        print(f"{mode:8s} {r.status_code} {path} {len(r.content):>9,d} B {note}", flush=True)
        if r.status_code != 200:
            raise RuntimeError(f"{mode} {path}: status {r.status_code}")
    # a limited user must see only their window
    r = client.get("/api/namespaces", headers=hdr)
    n = len(r.json()["namespaces"])
    print(f"{mode:8s} user-00 sees {n} namespaces", flush=True)
    if mode != "all":
        if n != 30:
            raise RuntimeError(f"{mode}: user-00 sees {n} namespaces, expected 30")
    client.close()
print(f"sar calls recorded: {len(kube.sar_calls)}", flush=True)
print(f"users: {USER_COUNT}; smoke OK", flush=True)
