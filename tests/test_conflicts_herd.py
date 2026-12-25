"""A cache expiry must be computed once, not once per waiting browser.

The conflicts analysis is memoised on the identity of the cached cluster lists;
when that identity changes (the client's TTL expired, /api/refresh), every
concurrent request misses and used to run the whole analysis — the same heavy
work as many times as there are browsers on the page.
"""

from __future__ import annotations

import json
import threading
import time

import conflicts
from conftest import JWT_ENV, bearer
from fakes import CLASS, FakeJwks, FakeKube
from fastapi.testclient import TestClient

ENV = {**JWT_ENV, "AUTH_ALLOWED_GROUPS": "readers", "AUTH_VISIBILITY": "static",
       "AUTH_VISIBILITY_STATIC_GROUPS": json.dumps({"/readers": ["team-a"]})}


def gw(name, ns):
    return {"metadata": {"name": name, "namespace": ns, "uid": f"u-{name}"},
            "spec": {"gatewayClassName": "eg",
                     "listeners": [{"name": "http", "port": 80, "protocol": "HTTP",
                                    "allowedRoutes": {"namespaces": {"from": "All"}}}]},
            "status": {"conditions": [{"type": "Accepted", "status": "True"}],
                       "listeners": [{"name": "http", "attachedRoutes": 1}]}}


def route(name, ns, parent, host):
    return {"metadata": {"name": name, "namespace": ns},
            "spec": {"parentRefs": [{"name": parent}],
                     "hostnames": [host],
                     "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": "/"}}],
                                "backendRefs": [{"name": "svc", "port": 80}]}]},
            "status": {"parents": []}}


class HerdKube(FakeKube):
    """Behaves like the real client's cache: within one generation every reader is
    handed the same list objects; a new generation carries fresh objects with the
    same content (what a refill after a TTL expiry looks like to _conflicts)."""

    def __init__(self) -> None:
        super().__init__()
        self._refill()

    def _refill(self) -> None:
        self._gws = [gw("gw-a", "team-a"), gw("gw-b", "team-b")]
        # Two routes claiming the same hostname on the same listener: a finding
        # exists (the analysis really runs), team-b stays invisible to the viewer.
        self._rts = [route("web-a", "team-a", "gw-a", "shop.example"),
                     route("web-b", "team-b", "gw-b", "shop.example")]
        self._classes = [CLASS]
        self._empty: list = []               # cached empty answer, one object per generation

    def invalidate(self) -> None:
        super().invalidate()
        self._refill()

    def list_gateway(self, plural, namespace=None):
        data = {"gateways": self._gws, "httproutes": self._rts,
                "gatewayclasses": self._classes}.get(plural)
        if data is None:
            data = self._empty               # the same empty list while the cache lives
        if namespace is None:
            return data          # the shared list object itself, like the real cache
        return [o for o in data if o["metadata"].get("namespace") == namespace]


def herd_env(make, rsa_signer):
    kube = HerdKube()
    kube.list_namespaces = lambda: ["team-a", "team-b"]
    labels = {"team-a": {"env": "a"}, "team-b": {"env": "b"}}     # one object, like the cache
    kube.namespace_labels = lambda: labels
    make.jwks = FakeJwks(rsa_signer)
    make.kube = kube
    return make.client(ENV)


def test_one_expiry_is_analysed_once(make, rsa_signer, monkeypatch):
    first = herd_env(make, rsa_signer)
    h = bearer(rsa_signer.token({"sub": "alice"}))

    analyses = {"n": 0}
    original = conflicts.analyze

    def counting(gws, rts, labels):
        analyses["n"] += 1
        time.sleep(0.3)          # one analysis is slow enough for the herd to pile up
        return original(gws, rts, labels)

    monkeypatch.setattr(conflicts, "analyze", counting)

    # Ten browsers ask together, right after the lists changed (fresh identities
    # for all of them at once): one analysis, nine waiters, ten equal answers.
    barrier = threading.Barrier(10)
    answers: list = []
    lock = threading.Lock()

    def ask():
        client = TestClient(first.app)     # the same app, its own connection
        barrier.wait()
        try:
            r = client.get("/api/conflicts", headers=h)
            with lock:
                answers.append((r.status_code, r.json()))
        finally:
            client.close()

    threads = [threading.Thread(target=ask) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert analyses["n"] == 1, f"the same expiry was analysed {analyses['n']} times"
    assert len(answers) == 10
    assert all(status == 200 for status, _ in answers)
    first_body = json.dumps(answers[0][1], sort_keys=True)
    assert all(json.dumps(body, sort_keys=True) == first_body for _, body in answers)
    assert first_body, "the finding must be present in the answer"
