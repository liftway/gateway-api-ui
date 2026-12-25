"""The visibility decision is computed once per request, not once per object.

build_graph asks can_see for every backendRef, conflicts.for_viewer asks it for
every object of every finding, ScopedKube asks for every listing — and every one
of those asks went through resolver.visible(), which re-maps the token claims and
takes the resolver lock each time. With one decision per request context all of
them share the same Decision object; the claims are mapped exactly once.
"""

from __future__ import annotations

import json

import visibility
from conftest import JWT_ENV, bearer
from fakes import FakeJwks, FakeKube

ENV = {**JWT_ENV, "AUTH_ALLOWED_GROUPS": "readers", "AUTH_VISIBILITY": "static",
       "AUTH_VISIBILITY_STATIC_GROUPS": json.dumps({"/readers": ["team-a"]})}


def gw(name, ns):
    return {"metadata": {"name": name, "namespace": ns, "uid": f"u-{name}"},
            "spec": {"gatewayClassName": "eg",
                     "listeners": [{"name": "http", "port": 80, "protocol": "HTTP",
                                    "allowedRoutes": {"namespaces": {"from": "All"}}}]},
            "status": {"conditions": [{"type": "Accepted", "status": "True"}]}}


def route(name, ns, parent, backends=2):
    """A route with several rules, each with several backendRefs (the per-object asks)."""
    return {"metadata": {"name": name, "namespace": ns},
            "spec": {"parentRefs": [{"name": parent}],
                     "hostnames": ["shop.example"],
                     "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": f"/{i}"}}],
                                "backendRefs": [{"name": f"svc-{i}-{b}", "port": 80}
                                                for b in range(backends)]}
                               for i in range(3)]},
            "status": {"parents": []}}


def tenants() -> FakeKube:
    kube = FakeKube()
    kube.gateways = [gw("gw-a", "team-a"), gw("gw-b", "team-b")]
    kube.routes = [route("web-a", "team-a", "gw-a"), route("web-b", "team-b", "gw-b")]
    kube.list_namespaces = lambda: ["team-a", "team-b"]
    kube.namespace_labels = lambda: {"team-a": {"env": "a"}, "team-b": {"env": "b"}}
    return kube


def test_decision_is_mapped_once_per_request(make, rsa_signer, monkeypatch):
    make.jwks = FakeJwks(rsa_signer)
    make.kube = tenants()
    c = make.client(ENV)
    h = bearer(rsa_signer.token({"sub": "alice"}))

    calls = {"n": 0}
    original = visibility.IdentityMapper.identity

    def counting(self, claims):
        calls["n"] += 1
        return original(self, claims)

    monkeypatch.setattr(visibility.IdentityMapper, "identity", counting)

    r = c.get("/api/graph", headers=h)
    assert r.status_code == 200
    # 6 rules with 2 backendRefs each, findings, listings: every one of them used to
    # ask the resolver again. One request, one decision.
    assert calls["n"] == 1, f"claims were mapped {calls['n']} times for one request"

    c.get("/api/graph", headers=h)
    assert calls["n"] == 2     # once per request; nothing leaks between requests


def test_limited_view_stays_limited_with_the_shared_decision(make, rsa_signer):
    """The memo must not widen what a user sees: team-b stays invisible everywhere."""
    make.jwks = FakeJwks(rsa_signer)
    make.kube = tenants()
    c = make.client(ENV)
    h = bearer(rsa_signer.token({"sub": "alice"}))

    r = c.get("/api/graph", headers=h)
    assert r.status_code == 200
    assert "team-b" not in r.text
    r = c.get("/api/conflicts", headers=h)
    assert r.status_code == 200
    assert "team-b" not in r.text
    r = c.get("/api/me", headers=h)
    assert r.json()["visibleNamespaces"] == ["team-a"]
