"""Attack proofs, static visibility map: a look-alike group name must not match.

The static map (AUTH_VISIBILITY_STATIC_GROUPS) matches group names
case-insensitively. A token group that only a Unicode fold maps onto a
configured name (the Kelvin sign K for a plain k) used to receive that
group's namespaces. These tests pin the repair.
"""

import json

from conftest import JWT_ENV, bearer
from fakes import FakeJwks, FakeKube

ENV_STATIC = {**JWT_ENV, "AUTH_ALLOWED_GROUPS": "readers", "AUTH_VISIBILITY": "static"}

KELVIN = "\u212a"    # looks like (and lower()s to) a plain k


def gw(name, ns):
    return {"metadata": {"name": name, "namespace": ns, "uid": f"u-{name}"},
            "spec": {"gatewayClassName": "eg",
                     "listeners": [{"name": "http", "port": 80, "protocol": "HTTP",
                                    "allowedRoutes": {"namespaces": {"from": "All"}}}]},
            "status": {"conditions": [{"type": "Accepted", "status": "True"}],
                       "addresses": [{"type": "IPAddress", "value": "10.0.0.9"}]}}


def route(name, ns, parent):
    ref = {"name": parent}
    if "/" in parent:
        ref["namespace"], ref["name"] = parent.split("/", 1)
    return {"metadata": {"name": name, "namespace": ns},
            "spec": {"parentRefs": [ref], "hostnames": ["shop.example"],
                     "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": "/"}}],
                                "backendRefs": [{"name": "svc", "port": 80}]}]},
            "status": {"parents": []}}


def static_cluster() -> FakeKube:
    kube = FakeKube()
    kube.gateways = [gw("gw-a", "team-a"), gw("gw-b", "team-b")]
    kube.routes = [route("web-a", "team-a", "gw-a"), route("web-b", "team-b", "gw-b")]
    kube.list_namespaces = lambda: ["team-a", "team-b"]
    kube.namespace_labels = lambda: {"team-a": {"kubernetes.io/metadata.name": "team-a"},
                                     "team-b": {"kubernetes.io/metadata.name": "team-b"}}
    return kube


def vis_client(make, rsa_signer, kube, env):
    make.jwks = FakeJwks(rsa_signer)
    make.kube = kube
    return make.client(env)


def test_lookalike_group_name_gets_no_namespaces(make, rsa_signer):
    """A token group that only lower() maps onto a configured group (Kelvin sign K for
    k) must not receive that group's namespaces. Names are matched as they are or not
    at all; folding a look-alike onto a configured name is an over-grant."""
    env = {**ENV_STATIC, "AUTH_VISIBILITY_STATIC_GROUPS":
           json.dumps({"Kube-Admins": ["team-a"]})}
    h = bearer(rsa_signer.token({"sub": "mallory", "groups": ["readers", KELVIN + "ube-admins"]}))
    c = vis_client(make, rsa_signer, static_cluster(), env)
    assert [g["namespace"] for g in c.get("/api/gateways", headers=h).json()["items"]] == []
    assert c.get("/api/namespaces", headers=h).json()["namespaces"] == []


def test_plain_case_spelling_of_a_configured_group_still_matches(make, rsa_signer):
    """The repair keeps the documented case-insensitive spelling for ordinary names
    (the config validation promises that upper or lower case make no difference)."""
    env = {**ENV_STATIC, "AUTH_VISIBILITY_STATIC_GROUPS":
           json.dumps({"Kube-Admins": ["team-a"]})}
    h = bearer(rsa_signer.token({"sub": "alice", "groups": ["readers", "kube-admins"]}))
    c = vis_client(make, rsa_signer, static_cluster(), env)
    assert [g["namespace"] for g in c.get("/api/gateways", headers=h).json()["items"]] == ["team-a"]
