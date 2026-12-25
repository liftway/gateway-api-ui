"""Group-name matching in the auth gates must not fold Unicode look-alikes.

AUTH_ALLOWED_GROUPS and AUTH_WRITE_GROUPS match group names case-insensitively.
A full Unicode case fold maps look-alike characters onto plain letters (the
Kelvin sign U+212A onto k), so a token group spelled with one passed the
allow-list and the write gate of a group it was never meant to name. Names now
match over ASCII only, like the static visibility map (code/groupnames.py).
"""

from conftest import JWT_ENV, bearer
from fakes import FakeJwks, FakeKube

KELVIN = "\u212a"    # U+212A KELVIN SIGN: str.lower() maps it onto a plain k

ENV = {**JWT_ENV, "WRITE_ENABLED": "true",
       "AUTH_ALLOWED_GROUPS": "k8s-ops", "AUTH_WRITE_GROUPS": "k8s-ops"}

APPLY = {"yaml": "apiVersion: gateway.networking.k8s.io/v1\nkind: HTTPRoute\n"
                 "metadata:\n  name: web\n  namespace: team-a\nspec: {}\n"}


def client(make, rsa_signer) -> object:
    make.jwks = FakeJwks(rsa_signer)
    make.kube = FakeKube()
    return make.client(ENV)


def test_lookalike_group_is_refused_at_the_allow_list(make, rsa_signer):
    """A token group that only a Unicode fold maps onto the configured group must not
    pass AUTH_ALLOWED_GROUPS: the answer is the same 403 as any stranger's."""
    c = client(make, rsa_signer)
    h = bearer(rsa_signer.token({"sub": "mallory", "groups": [KELVIN + "8s-ops"]}))
    me = c.get("/api/me", headers=h).json()
    assert me["allowed"] is False, me
    assert me["authenticated"] is True          # the token itself is fine
    assert c.get("/api/overview", headers=h).status_code == 403


def test_lookalike_group_is_refused_at_the_write_gate(make, rsa_signer):
    """The same name must not pass AUTH_WRITE_GROUPS: no write right, and an apply
    is refused with 403 before anything reaches the cluster."""
    c = client(make, rsa_signer)
    h = bearer(rsa_signer.token({"sub": "mallory", "groups": [KELVIN + "8s-ops"]}))
    assert c.get("/api/me", headers=h).json()["canWrite"] is False
    r = c.post("/api/apply", json=APPLY, headers=h)
    assert r.status_code == 403, r.status_code
    assert make.kube.applied == [], make.kube.applied


def test_plain_spellings_of_the_group_still_pass(make, rsa_signer):
    """The documented matching keeps working for ordinary names: ASCII case and a
    leading slash make no difference."""
    c = client(make, rsa_signer)
    for groups in (["k8s-ops"], ["K8S-OPS"], ["/k8s-ops"], ["K8s-Ops"]):
        h = bearer(rsa_signer.token({"sub": "olga", "groups": groups}))
        assert c.get("/api/me", headers=h).json()["allowed"] is True, groups
        assert c.get("/api/me", headers=h).json()["canWrite"] is True, groups


def test_group_with_another_lookalike_character_is_also_refused(make, rsa_signer):
    """The fold is ASCII-only, so every full-width or mathematical look-alike misses:
    the fullwidth k (U+FF4B) must not pass either."""
    c = client(make, rsa_signer)
    h = bearer(rsa_signer.token({"sub": "mallory", "groups": ["\uff4b8s-ops"]}))
    assert c.get("/api/me", headers=h).json()["allowed"] is False
