"""Attack proofs for the per-user namespace visibility feature.

Each test here pinned a way a limited user could learn something about a
namespace their decision does not cover. They are regression proofs: the repair
that made them pass must keep them passing, and the sentences in SECURITY.md
about side channels must stay true for a reader.

This file proves the side channel through the conflict analysis truncation
counter; tests/test_visibility_groups.py proves the look-alike group-name
over-grant of the static visibility map.
"""

from conftest import JWT_ENV, bearer
from fakes import FakeJwks, FakeKube

ENV = {**JWT_ENV, "AUTH_ALLOWED_GROUPS": "readers", "AUTH_VISIBILITY": "access-review"}


def gw(name, ns):
    return {"metadata": {"name": name, "namespace": ns, "uid": f"u-{name}"},
            "spec": {"gatewayClassName": "eg",
                     "listeners": [{"name": "http", "port": 80, "protocol": "HTTP",
                                    "allowedRoutes": {"namespaces": {"from": "All"}}}]},
            "status": {"conditions": [{"type": "Accepted", "status": "True"}],
                       "addresses": [{"type": "IPAddress", "value": "10.0.0.9"}]}}


def route(name, ns, parent, hostnames=("shop.example",)):
    ref = {"name": parent}
    if "/" in parent:
        ref["namespace"], ref["name"] = parent.split("/", 1)
    return {"metadata": {"name": name, "namespace": ns},
            "spec": {"parentRefs": [ref], "hostnames": list(hostnames),
                     "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": "/"}}],
                                "backendRefs": [{"name": "svc", "port": 80}]}]},
            "status": {"parents": []}}


def allow_team_a(spec) -> bool:
    return spec["spec"]["resourceAttributes"].get("namespace") == "team-a"


def vis_client(make, rsa_signer, kube, env=ENV, sar=allow_team_a):
    make.jwks = FakeJwks(rsa_signer)
    make.kube = kube
    kube.sar_decide = sar
    return make.client(env)


def alice(rsa_signer, **claims):
    return bearer(rsa_signer.token(claims or {"sub": "alice", "groups": ["readers"]}))


# ---------------------------------------------------------------------------
# side channel: the truncation counter of the conflict analysis
# ---------------------------------------------------------------------------

def conflict_cluster(visible_hosts: int, hidden_hosts: int) -> FakeKube:
    """team-a shares `visible_hosts` hostnames with team-b on team-a's own Gateway
    (findings the team-a user may know about), and team-b shares `hidden_hosts`
    more with team-c on team-b's own Gateway (findings no limited user may count)."""
    kube = FakeKube()
    kube.gateways = [gw("gw-a", "team-a"), gw("gw-b", "team-b")]
    kube.routes = [
        route("web-a", "team-a", "gw-a", [f"v{i}.example" for i in range(visible_hosts)]),
        route("web-b", "team-b", "team-a/gw-a", [f"v{i}.example" for i in range(visible_hosts)]),
        route("web-b2", "team-b", "gw-b", [f"h{i}.example" for i in range(hidden_hosts)]),
        route("web-c", "team-c", "team-b/gw-b", [f"h{i}.example" for i in range(hidden_hosts)]),
    ]
    kube.list_namespaces = lambda: ["team-a", "team-b", "team-c"]
    kube.namespace_labels = lambda: {n: {"kubernetes.io/metadata.name": n}
                                     for n in ("team-a", "team-b", "team-c")}
    return kube


def test_truncation_counter_names_only_cuts_the_viewer_can_see(make, rsa_signer):
    """`truncated` is the number of findings the cap cut from the WHOLE cluster. Served
    as it is, a limited user reads how busy the hidden namespaces are: here 1001 cut
    findings that live only between team-b and team-c. Their own view cuts nothing,
    so the number their response carries must be 0."""
    kube = conflict_cluster(visible_hosts=1, hidden_hosts=1997)
    c = vis_client(make, rsa_signer, kube)
    h = alice(rsa_signer)
    body = c.get("/api/conflicts", headers=h).json()
    assert [f["type"] for f in body["findings"]] == ["identical_match", "cross_namespace_hostname"]
    assert body["counts"]["total"] == 2
    assert body["truncated"] == 0, body["truncated"]
    assert "cutByGateway" not in body
    ov = c.get("/api/overview", headers=h).json()
    assert ov["conflicts"]["truncated"] == 0, ov["conflicts"]


def test_unlimited_viewer_still_gets_the_whole_cluster_truncation_count(make, rsa_signer):
    """The counter itself is not removed: a user who may see everything still learns
    that the analysis cut findings (here 1001, all of them on the hidden Gateway)."""
    kube = conflict_cluster(visible_hosts=1, hidden_hosts=1997)
    make.kube = kube
    c = make.client({})   # no authentication: the whole-cluster answer
    body = c.get("/api/conflicts").json()
    assert body["counts"]["total"] == 1000 and body["truncated"] == 1001


def test_a_cut_on_the_viewers_own_gateway_is_still_counted(make, rsa_signer, monkeypatch):
    """The repair must not swing to hiding everything: when the cap cuts findings on a
    Gateway the viewer CAN see, their `truncated` still says so (4 cut findings on
    team-a/gw-a: 3 hostname claims and 1 shadowed rule; the 6 hidden-side cuts on
    team-b/gw-b stay out of their answer)."""
    monkeypatch.setattr("conflicts.MAX_FINDINGS", 2)
    kube = conflict_cluster(visible_hosts=3, hidden_hosts=5)
    c = vis_client(make, rsa_signer, kube)
    h = alice(rsa_signer)
    body = c.get("/api/conflicts", headers=h).json()
    assert len(body["findings"]) == 1 and body["counts"]["total"] == 1
    assert body["truncated"] == 4, body["truncated"]
    raw = make.client({}).get("/api/conflicts").json()   # no auth: the whole-cluster answer
    assert raw["truncated"] == 10


def test_limited_conflict_bodies_carry_no_hidden_names(make, rsa_signer):
    kube = conflict_cluster(visible_hosts=1, hidden_hosts=1997)
    c = vis_client(make, rsa_signer, kube)
    h = alice(rsa_signer)
    for url in ("/api/conflicts", "/api/overview"):
        r = c.get(url, headers=h)
        for secret in ("team-b", "team-c", "gw-b", "web-b"):
            assert secret not in r.text, (url, secret)
