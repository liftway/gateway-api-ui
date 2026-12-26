"""The informer cache (watch mode) against a fake API server over real HTTP.

Every case runs the real `KubeClient` (kubeconfig + real kubernetes client) against
`FakeApiServer`; nothing of the client is mocked. The fake provides paging, live
events, bookmarks, both forms of 410, mid-line cuts, silence, watch refusal and
multi-version CRDs — see tests/fake_apiserver.py.
"""

from __future__ import annotations

import copy
import json
import threading
import time

import informers as inf
import pytest
from app import WarmingGate, create_app
from conftest import JWT_ENV, bearer
from fake_apiserver import FakeApiServer
from fakes import FakeJwks
from fastapi.testclient import TestClient
from informers import Subscription, _slim
from k8s import GROUP, KubeClient
from settings import ConfigError, Settings

RID_GW = "gateway.networking.k8s.io/gateways"
RID_ROUTES = "gateway.networking.k8s.io/httproutes"
RID_TLS = "gateway.networking.k8s.io/tlsroutes"
RID_CLASSES = "gateway.networking.k8s.io/gatewayclasses"
RID_CERT = "cert-manager.io/certificates"
RID_NS = "core/namespaces"
RID_EP = "discovery.k8s.io/endpointslices"


# ----- fixtures and helpers -----------------------------------------------

@pytest.fixture
def fake():
    with FakeApiServer() as server:
        yield server


@pytest.fixture
def kubeconfig(fake, monkeypatch, tmp_path):
    """Point the real kubernetes client at the fake apiserver."""
    path = tmp_path / "kubeconfig"
    path.write_text(f"""apiVersion: v1
kind: Config
clusters:
- cluster:
    server: {fake.url}
  name: fake
contexts:
- context:
    cluster: fake
    user: fake
  name: fake
current-context: fake
users:
- name: fake
  user: {{}}
""")
    monkeypatch.setenv("KUBECONFIG", str(path))
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.delenv("KUBE_CONTEXT", raising=False)
    return fake


@pytest.fixture
def make_client(kubeconfig):
    """A real KubeClient in watch mode against the fake; informers stopped after."""
    made = []

    def _make(**kw):
        kw.setdefault("cache_mode", "watch")
        kw.setdefault("cache_ttl", 1.0)
        k = KubeClient(**kw)
        made.append(k)
        return k

    yield _make
    for k in made:
        k.stop_informers()


def wait_for(fn, timeout: float = 15.0, what: str = "condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what} (last: {last!r})")


def gateway(name: str, ns: str = "apps", gen: str = "1") -> dict:
    return {"apiVersion": f"{GROUP}/v1", "kind": "Gateway",
            "metadata": {"name": name, "namespace": ns, "labels": {"gen": gen}},
            "spec": {"listeners": []}}


def names(items) -> list[str]:
    return sorted(o["metadata"]["name"] for o in items)


def lists_of(fake: FakeApiServer, rid: str) -> int:
    return fake.counts.get(f"list {rid}", 0)


def truth(fake: FakeApiServer, group: str, plural: str) -> dict:
    """The fake server's world in the store's shape (slimmed), keyed like the store."""
    return {key: _slim(obj) for key, obj in fake.store.get((group, plural), {}).items()}


# ----- initial sync, paging, discovery ------------------------------------

def test_initial_sync_paged_list_and_newest_served_version(make_client, kubeconfig):
    fake = kubeconfig
    # only the OLD version is served: discovery must skip v1 (404) and take v1beta1
    fake.serve(GROUP, "gateways", "v1beta1")
    for i in range(1200):   # 3 pages of 500
        fake.put(GROUP, "gateways", gateway(f"gw{i}", ns=f"ns{i % 3}"))
    k = make_client()
    wait_for(lambda: len(k.list_gateway("gateways")) == 1200, what="full store")
    assert k.informers.version_of("gateways") == "v1beta1"
    # 2 discovery probes (v1 -> 404, v1beta1 -> 200) + 3 pages, then only watches
    assert lists_of(fake, RID_GW) == 5
    # a namespace filter reads the same cluster-wide store
    assert len(k.informers.snapshot(RID_GW, "ns1")) == 400
    # handouts are stable per revision: two client reads return the identical
    # list object (the views memoize on its identity, as they did on the TTL
    # cache's cached lists); the store's snapshot behind it is that same object
    assert k.list_gateway("gateways") is k.list_gateway("gateways")
    assert k.informers.snapshot(RID_GW) is k.list_gateway("gateways")


def test_store_drops_server_bookkeeping(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    obj = gateway("gw0")
    obj["metadata"]["managedFields"] = [{"manager": "kubectl"}]
    obj["metadata"]["annotations"] = {
        "kubectl.kubernetes.io/last-applied-configuration": "{}", "keep": "yes"}
    fake.put(GROUP, "gateways", obj)
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_GW) == "ok", what="sync")
    stored = k.list_gateway("gateways")[0]["metadata"]
    assert "managedFields" not in stored
    assert stored["annotations"] == {"keep": "yes"}


def test_absent_crd_reports_absent_not_warming(make_client, kubeconfig):
    # nothing serves the optional CRDs: they must become "absent", never block.
    # The required non-CRD set exists on any real cluster, so the fake serves
    # endpointslices (empty); an unserved endpointslices would keep the informer
    # rightly retrying its 404 and ready() could never turn true.
    kubeconfig.serve("discovery.k8s.io", "endpointslices", "v1")
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_CERT) == "absent", what="absent state")
    assert k.informers.version_of("certificates") is None
    # readiness races nothing: it waits for EVERY required resource's first
    # definitive answer, and certificates going absent does not imply the
    # others have answered yet
    wait_for(lambda: k.informers.ready(), what="ready with absent CRDs")
    assert k.informers.warming() is None


# ----- live events ---------------------------------------------------------

def test_live_events_upsert_modify_delete(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.put(GROUP, "gateways", gateway("gw1", ns="other"))
    k = make_client()
    wait_for(lambda: names(k.list_gateway("gateways")) == ["gw0", "gw1"], what="sync")
    fake.put(GROUP, "gateways", gateway("gw2"))
    wait_for(lambda: "gw2" in names(k.list_gateway("gateways")), what="ADDED event")
    fake.put(GROUP, "gateways", gateway("gw0", gen="2"))
    wait_for(lambda: next(o for o in k.list_gateway("gateways")
                          if o["metadata"]["name"] == "gw0")["metadata"]["labels"]["gen"] == "2",
             what="MODIFIED event")
    fake.delete(GROUP, "gateways", "other/gw1")
    wait_for(lambda: names(k.list_gateway("gateways")) == ["gw0", "gw2"], what="DELETED event")
    # the namespace-filtered view saw the same changes
    assert names(k.informers.snapshot(RID_GW, "other")) == []


def test_bookmark_advances_stream_position(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_GW) == "ok", what="sync")
    res = k.informers.resources[RID_GW]
    rv_before = res.rv
    fake.put(GROUP, "gateways", gateway("gw1"))   # moves the server's rv
    wait_for(lambda: len(k.list_gateway("gateways")) == 2, what="event")
    fake.bookmark(GROUP, "gateways")              # no content change, only a position
    wait_for(lambda: res.rv == str(fake.rv), what="bookmark rv")
    assert res.rv != rv_before
    # unit shape of the position setter: empty values never move it
    res.set_rv(None)
    res.set_rv("")
    assert res.rv == str(fake.rv)


# ----- watch stream failures ----------------------------------------------

def test_http_410_relists_and_store_survives_bounded(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    # refuse every watch BEFORE the informer starts: setting the flag after
    # "ok" would race the first watch request (an already-open stream is not
    # refused, only new requests are), and the outcome would depend on whether
    # the watch won that millisecond race
    fake.watch_status[(GROUP, "gateways")] = 410
    k = make_client(start_informers=False)
    k.informers.start()
    # not the state: on a fast machine it is "ok" only for milliseconds between the
    # list and the refused watch, and after the third cycle it says "error"
    wait_for(lambda: k.informers.resources[RID_GW].synced, what="sync")
    time.sleep(4.0)
    # the store keeps its last good content the whole time
    assert names(k.list_gateway("gateways")) == ["gw0"]
    # the informer re-lists (a 410 means the position is lost) but does not loop:
    # a fresh list happens per cycle, bounded by the failed-cycle streak back-off
    delta = lists_of(fake, RID_GW)
    assert 3 <= delta <= 12, f"re-list count {delta} outside the bounded band"
    assert fake.watch_opens_rid.get((GROUP, "gateways"), 0) >= 2


def test_failed_cycle_streak_restarts_after_a_long_lived_cycle():
    """The back-off counter grows per consecutive failed cycle and starts again when
    the failing cycle itself lived longer than BACKOFF_MAX: a watch that ran a long
    time before it broke is a fresh incident, so a third 410 in a month is not a
    streak (issue #20)."""
    assert inf.InformerManager._next_streak(0, 5.0) == 1
    assert inf.InformerManager._next_streak(2, 5.0) == 3
    assert inf.InformerManager._next_streak(2, inf.BACKOFF_MAX) == 3
    assert inf.InformerManager._next_streak(2, inf.BACKOFF_MAX + 0.1) == 1


def test_stream_breaks_at_once_lists_grow_a_back_off(make_client, kubeconfig):
    """When the list works and the stream always breaks at once, the cycles must back
    off progressively. `replace()` zeroes `res.failures` every cycle, so the back-off
    may not read it: on the old code every cycle re-listed after ~2s, for ever."""
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    k = make_client()
    try:
        wait_for(lambda: k.informers.state_of(RID_GW) == "ok", what="sync")
        wait_for(lambda: fake.watch_opens_rid.get((GROUP, "gateways"), 0) >= 1,
                 what="first watch open")
        # a write ends the healthy watch; every NEW stream is cut at once, while
        # the lists keep working — the store keeps its content the whole time
        fake.stream_mode[(GROUP, "gateways")] = "cut"
        k.apply_object(gateway("gw1"))
        # the kicked cycle (exact list + cut stream) and one full failed cycle
        wait_for(lambda: lists_of(fake, RID_GW) >= 4, what="two broken cycles ran")
        base = lists_of(fake, RID_GW)
        # 9s: with a growing back-off exactly one more cycle fits (~4s sleep), the
        # one after that starts at ~9.6s at the earliest; the ~2s-for-ever bug fits
        # four
        time.sleep(9.0)
        delta = lists_of(fake, RID_GW) - base
        # each cycle is a probe + a paged list: a healthy back-off fits the
        # ~4s sleep (one cycle), the ~2s-for-ever bug fits four
        assert 2 <= delta <= 5, f"list count {delta} in 9s: no growing back-off"
        assert names(k.list_gateway("gateways")) == ["gw0", "gw1"]
    finally:
        k.stop_informers()


def test_error_event_410_and_error_event_500(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_GW) == "ok", what="sync")
    # the watch must be OPEN before an event is injected: state "ok" only means
    # the list has landed (it precedes the watch), and ERROR events are not
    # buffered for a not-yet-opened stream
    wait_for(lambda: fake.watch_opens_rid.get((GROUP, "gateways"), 0) >= 1,
             what="first watch open")
    lists_before = lists_of(fake, RID_GW)
    gw_opens_before = fake.watch_opens_rid.get((GROUP, "gateways"), 0)
    fake.error_event(GROUP, "gateways", code=410, reason="Expired")
    # 410 inside the 200 stream: exactly the same treatment as the HTTP status
    wait_for(lambda: lists_of(fake, RID_GW) > lists_before, what="re-list after 410 event")
    assert names(k.list_gateway("gateways")) == ["gw0"]
    # the informer re-opens its watch after the re-list; the fake does not buffer
    # ERROR events, so the next one must be sent to the NEW stream. Counted per
    # resource: other informers' first watches must not satisfy this wait, and a
    # counted open implies the watcher is registered (counted in _subscribe)
    wait_for(lambda: fake.watch_opens_rid.get((GROUP, "gateways"), 0) >= gw_opens_before + 1,
             timeout=10.0, what="watch re-opened after the 410")
    # any other ERROR code: a failure with back-off, counted as a restart
    restarts_before = k.informers.resources[RID_GW].restarts
    fake.error_event(GROUP, "gateways", code=500, reason="InternalError")
    wait_for(lambda: k.informers.resources[RID_GW].restarts > restarts_before,
             what="restart after 500 event")
    assert names(k.list_gateway("gateways")) == ["gw0"]   # store still last-good


def test_midline_cut_never_applies_half_event(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.stream_mode[(GROUP, "gateways")] = "cut"
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_GW) == "ok", what="sync")
    # the cut stream offers half of an event for a "ghost" object and then dies
    restarts = k.informers.resources[RID_GW].restarts
    wait_for(lambda: k.informers.resources[RID_GW].restarts > restarts,
             what="restart after cut")
    time.sleep(2.0)
    # the half event was never applied, the real content survived, and the retry
    # cadence stayed bounded (no hot loop)
    assert "ghost" not in names(k.list_gateway("gateways"))
    assert names(k.list_gateway("gateways")) == ["gw0"]
    assert lists_of(fake, RID_GW) <= 12


def test_silence_rewatches_without_relist(make_client, kubeconfig, monkeypatch):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.stream_mode[(GROUP, "gateways")] = "silence"
    # a 1s watch with a 1s read margin: the silent stream breaks after ~2s
    monkeypatch.setattr(inf, "WATCH_READ_MARGIN", 1.0)
    k = make_client(watch_seconds=1.0)
    wait_for(lambda: k.informers.state_of(RID_GW) == "ok", what="sync")
    # count gateways' opens only: the other informers also (re)open watches and
    # a global counter would let them satisfy this wait
    opens = fake.watch_opens_rid.get((GROUP, "gateways"), 0)
    lists_before = lists_of(fake, RID_GW)
    wait_for(lambda: fake.watch_opens_rid.get((GROUP, "gateways"), 0) >= opens + 2,
             timeout=10.0, what="re-watches")
    # a silent stream is a transport problem of the watch only: no new LIST, no
    # failure recorded, the store just stays as it is
    assert lists_of(fake, RID_GW) == lists_before
    assert k.informers.resources[RID_GW].restarts == 0
    assert k.informers.state_of(RID_GW) == "ok"
    assert names(k.list_gateway("gateways")) == ["gw0"]


def test_garbage_stream_backs_off_store_kept(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.stream_mode[(GROUP, "gateways")] = "garbage"
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_GW) == "ok", what="sync")
    wait_for(lambda: k.informers.resources[RID_GW].restarts >= 1, timeout=10.0,
             what="restart after garbage")
    time.sleep(2.0)
    # the store survived, and the retry cadence is bounded
    assert names(k.list_gateway("gateways")) == ["gw0"]
    assert lists_of(fake, RID_GW) <= 12
    assert k.informers.state_of(RID_GW) in ("ok", "error")


# ----- refusals and absence ------------------------------------------------

def test_watch_refused_falls_back_to_poll(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.watch_allowed[(GROUP, "gateways")] = False
    fake.put(GROUP, "gateways", gateway("gw0"))
    k = make_client()
    wait_for(lambda: names(k.list_gateway("gateways")) == ["gw0"], what="first list")
    # exactly one refused watch attempt, then the poll fallback
    wait_for(lambda: k.informers.state_rows()[0] is not None, what="rows")
    # the refusal is permanent (the switch stays off), so this state is final
    wait_for(lambda: {r["resource"]: r for r in k.informers.state_rows()}
             [RID_GW]["watch"] == "forbidden", what="watch marked forbidden")
    # exactly ONE refused attempt for this resource (other resources' watches
    # on the shared fake must not be counted)
    assert fake.watch_opens_rid.get((GROUP, "gateways"), 0) == 1
    # the poll keeps the store fresh: a new object arrives within one TTL
    fake.put(GROUP, "gateways", gateway("gw1"))
    wait_for(lambda: names(k.list_gateway("gateways")) == ["gw0", "gw1"],
             timeout=10.0, what="polled update")
    assert k.informers.state_of(RID_GW) == "ok"   # reads are healthy, only watch is not


def test_poll_mode_reads_exactly_after_a_write(make_client, kubeconfig):
    """Poll mode must honour the write kick like watch mode: the re-list after a
    write is an exact read (no resourceVersion=0), because the apiserver's watch
    cache can lag behind etcd — a watch-cache read would take the freshly written
    object back out of the store for one TTL. The kick flag is consumed, not left
    set for ever (issue #20)."""
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.watch_allowed[(GROUP, "gateways")] = False
    fake.put(GROUP, "gateways", gateway("gw0"))
    k = make_client()
    try:
        wait_for(lambda: names(k.list_gateway("gateways")) == ["gw0"], what="first list")
        wait_for(lambda: {r["resource"]: r for r in k.informers.state_rows()}
                 [RID_GW]["watch"] == "forbidden", what="poll mode")
        # from now on the watch cache lags: its rv=0 answer stays at this moment
        fake.freeze_watch_cache(GROUP, "gateways")
        before_exact = fake.counts.get(f"list exact {GROUP}/gateways", 0)
        k.apply_object(gateway("gw1"))
        # The kicked cycle must re-list EXACTLY (no resourceVersion=0): a
        # watch-cache read would answer the frozen pre-write snapshot. No single
        # observation is enough: the write is also injected into the store at
        # once (so store content can be seen before the cycle runs), and the
        # exact request is counted at the fake before its answer replaces the
        # store (and an in-flight rv=0 cycle can revert the injection). Wait for
        # both together — that state is only reachable once the kicked cycle's
        # exact answer has landed.
        wait_for(lambda: fake.counts.get(f"list exact {GROUP}/gateways", 0) > before_exact
                 and names(k.list_gateway("gateways")) == ["gw0", "gw1"],
                 what="the kicked exact re-list to land")
        assert not k.informers.resources[RID_GW].relist.is_set()
        assert names(k.list_gateway("gateways")) == ["gw0", "gw1"]
        # with the freeze lifted, the following TTL cycles keep the write too
        fake.frozen_rv0.pop((GROUP, "gateways"))
        time.sleep(2.5)
        assert names(k.list_gateway("gateways")) == ["gw0", "gw1"]
    finally:
        k.stop_informers()


@pytest.mark.parametrize("watch", [True, False], ids=["watch", "poll"])
def test_a_failed_exact_read_after_a_write_is_repeated_as_an_exact_read(make_client, kubeconfig, watch):
    """The API server fails while the read after a write is on its way. The retry must
    be exact again: an rv=0 answer from the lagging watch cache would lose the write."""
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.watch_allowed[(GROUP, "gateways")] = watch
    fake.put(GROUP, "gateways", gateway("gw0"))
    k = make_client()
    try:
        wait_for(lambda: names(k.list_gateway("gateways")) == ["gw0"], what="first list")
        wait_for(lambda: {r["resource"]: r for r in k.informers.state_rows()}
                 [RID_GW]["watch"] == ("active" if watch else "forbidden"), what="the mode")
        fake.freeze_watch_cache(GROUP, "gateways")
        fake.page_status[(GROUP, "gateways")] = 500  # the discovery probe still answers
        failures = k.informers.resources[RID_GW].failures
        k.apply_object(gateway("gw1"))
        wait_for(lambda: k.informers.resources[RID_GW].failures > failures, what="the failed read")
        before_exact = fake.counts.get(f"list exact {GROUP}/gateways", 0)
        fake.page_status.pop((GROUP, "gateways"))
        wait_for(lambda: k.informers.resources[RID_GW].failures == 0, what="the recovery")
        assert fake.counts.get(f"list exact {GROUP}/gateways", 0) > before_exact
        assert names(k.list_gateway("gateways")) == ["gw0", "gw1"]
    finally:
        k.stop_informers()


def test_list_forbidden_empty_answer_and_incomplete(make_client, kubeconfig, monkeypatch):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.list_status[(GROUP, "gateways")] = 403
    monkeypatch.setattr(inf, "FORBIDDEN_RETRY", 0.5)
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_GW) == "forbidden", what="forbidden state")
    # a refusal is a definitive empty answer, reported as incomplete; the handout
    # is the (empty) per-revision list, as in ttl mode
    assert k.list_gateway("gateways") == []
    gaps = k.incomplete([RID_GW])
    assert [(g["resource"], g["class"], g["status"]) for g in gaps] == \
        [(RID_GW, "forbidden", 403)]
    # and it recovers when the permission arrives (slow fixed cadence, not back-off)
    fake.list_status.pop((GROUP, "gateways"))
    fake.put(GROUP, "gateways", gateway("gw0"))
    wait_for(lambda: names(k.list_gateway("gateways")) == ["gw0"], timeout=10.0,
             what="recovery after RBAC fix")
    assert k.incomplete([RID_GW]) == []


def test_visibility_decision_during_warm_up_is_incomplete(make_client, kubeconfig,
                                                          rsa_signer):
    """A decision computed while an informed resource has no first answer must count
    as incomplete (retried within seconds), never as a complete "no namespaces". On
    the old code the empty candidate list read as definitive, was cached complete
    for 60s, and a user who signed in during warm-up saw nothing for a minute
    (issue #20). /api/me is not behind the warming gate, so the page asks at once."""
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.serve(GROUP, "httproutes", "v1")
    fake.put(GROUP, "httproutes", {"kind": "HTTPRoute",
                                   "metadata": {"name": "web0", "namespace": "apps"}})
    fake.list_status[(GROUP, "gateways")] = 500   # gateways keep warming
    # cluster-wide review refused, per-namespace review allowed for apps
    fake.sar_decide = lambda spec: \
        spec["spec"]["resourceAttributes"].get("namespace") == "apps"
    k = make_client()
    try:
        app = create_app(Settings.from_env({**JWT_ENV, "AUTH_ALLOWED_GROUPS": "readers",
                                            "AUTH_VISIBILITY": "access-review"}),
                         kube_factory=lambda: k, jwks_fetcher=FakeJwks(rsa_signer))
        with TestClient(app) as client:
            h = bearer(rsa_signer.token({"sub": "alice", "groups": ["readers"]}))
            wait_for(lambda: k.informers.state_of(RID_ROUTES) == "ok",
                     what="routes synced")
            r = client.get("/api/me", headers=h)
            assert r.status_code == 200
            # fail closed while warming: nothing visible, never the whole cluster
            assert r.json()["visibleNamespaces"] == []
            # the gateways answer lands: the incomplete decision must be recomputed
            # within its short window (a complete one would sit for cache_seconds)
            fake.list_status.pop((GROUP, "gateways"))
            fake.put(GROUP, "gateways", gateway("gw0"))
            wait_for(lambda: client.get("/api/me", headers=h).json()["visibleNamespaces"]
                     == ["apps"], timeout=20.0,
                     what="the decision recovered after warm-up")
    finally:
        k.stop_informers()


def test_absent_crd_late_install_starts_informing(make_client, kubeconfig, monkeypatch):
    fake = kubeconfig
    monkeypatch.setattr(inf, "ABSENT_RETRY", 0.3)
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_CERT) == "absent", what="absent")
    # the cert-manager CRD is installed later
    fake.serve("cert-manager.io", "certificates", "v1")
    fake.put("cert-manager.io", "certificates", {
        "kind": "Certificate", "metadata": {"name": "c1", "namespace": "apps"}})
    wait_for(lambda: k.informers.state_of(RID_CERT) == "ok", timeout=10.0,
             what="late install picked up")
    assert k.informers.version_of("certificates") == "v1"
    assert names(k.informers.snapshot(RID_CERT)) == ["c1"]


def test_served_version_removed_then_older_served(make_client, kubeconfig, monkeypatch):
    fake = kubeconfig
    monkeypatch.setattr(inf, "ABSENT_RETRY", 0.3)
    fake.serve(GROUP, "tlsroutes", "v1alpha3")   # an old channel only
    fake.put(GROUP, "tlsroutes", {"kind": "TLSRoute",
                                  "metadata": {"name": "t1", "namespace": "apps"}})
    k = make_client()
    wait_for(lambda: k.informers.version_of("tlsroutes") == "v1alpha3", what="old channel")
    wait_for(lambda: names(k.informers.snapshot(RID_TLS)) == ["t1"], what="sync")
    # the served version disappears (bundle change): objects must disappear too
    fake.unserve(GROUP, "tlsroutes")
    fake.watch_status[(GROUP, "tlsroutes")] = 410   # and the watch position is gone
    wait_for(lambda: k.informers.snapshot(RID_TLS) == [], timeout=15.0,
             what="objects dropped after version removal")
    # an older version appears: the full version walk finds it
    fake.watch_status.pop((GROUP, "tlsroutes"))
    fake.serve(GROUP, "tlsroutes", "v1alpha2")
    fake.put(GROUP, "tlsroutes", {"kind": "TLSRoute",
                                  "metadata": {"name": "t2", "namespace": "apps"}})
    wait_for(lambda: k.informers.version_of("tlsroutes") == "v1alpha2", timeout=15.0,
             what="older version discovered")
    wait_for(lambda: names(k.informers.snapshot(RID_TLS)) == ["t2"], what="resynced")


# ----- writes --------------------------------------------------------------

def test_apply_visible_at_once_and_after_exact_relist(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_GW) == "ok", what="sync")
    lists_after_sync = lists_of(fake, RID_GW)
    out = k.apply_object(gateway("gw-new"))
    assert out["action"] == "created"
    # the write is visible in THIS replica's store at once (injected), with no
    # dependency on the round-trip speed of the re-list
    assert "gw-new" in names(k.list_gateway("gateways"))
    # the exact re-list runs and still contains the write (the server accepted it)
    wait_for(lambda: lists_of(fake, RID_GW) > lists_after_sync, what="exact re-list")
    assert "gw-new" in names(k.list_gateway("gateways"))


def test_delete_ejected_then_confirmed(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_GW) == "ok", what="sync")
    k.apply_object(gateway("gw-del"))
    wait_for(lambda: "gw-del" in names(k.list_gateway("gateways")), what="applied")
    k.delete_object("Gateway", "gw-del", "apps")
    assert "gw-del" not in names(k.list_gateway("gateways"))   # ejected at once
    wait_for(lambda: lists_of(fake, RID_GW) >= 3, what="re-list after delete")
    assert "gw-del" not in names(k.list_gateway("gateways"))   # the server agrees


def test_late_event_cannot_revert_write(make_client, kubeconfig):
    """The write coordination, deterministic: threads stopped, store driven by hand.

    resourceVersions are opaque strings and are never compared — "older" cannot be
    established from them. The guarantee comes from ordering instead: a write pauses
    the event stream, injects its answer, and lets the exact re-list (which by then
    contains the write) restart the watch from a fresh position."""
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0", gen="1"))
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_GW) == "ok", what="sync")
    k.stop_informers()
    m, res = k.informers, k.informers.resources[RID_GW]
    # the apiserver accepted a write to gw1; the replica gets told the usual way
    fake.put(GROUP, "gateways", gateway("gw1", gen="2"))
    m.after_write(RID_GW, obj=gateway("gw1", gen="2"))
    assert res.paused
    assert "gw1" in names(m.snapshot(RID_GW))
    # a late event from the OLD stream (pre-write world) must not revert anything
    m._apply_event(res, json.dumps(
        {"type": "MODIFIED", "object": gateway("gw0", gen="0")}).encode())
    gens = {o["metadata"]["name"]: o["metadata"]["labels"]["gen"]
            for o in m.snapshot(RID_GW)}
    assert gens == {"gw0": "1", "gw1": "2"}
    # the exact re-list lands and un-pauses the stream
    res.replace(list(fake.store[(GROUP, "gateways")].values()), "99")
    assert not res.paused
    # an event on the NEW stream (from the fresh position) is by construction
    # current, so it is applied — no resourceVersion comparison exists or is needed
    m._apply_event(res, json.dumps(
        {"type": "MODIFIED", "object": gateway("gw0", gen="3")}).encode())
    gens = {o["metadata"]["name"]: o["metadata"]["labels"]["gen"]
            for o in m.snapshot(RID_GW)}
    assert gens["gw0"] == "3"


def test_after_write_on_uninformed_resource_is_noop(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_GW) == "ok", what="sync")
    rid = "cert-manager.io/issuers"   # not part of the informed set
    assert k.informers.after_write(rid, obj={}) is False
    assert k.informers.inject(rid, {}) is None   # no crash, nothing stored


# ----- lifecycle -----------------------------------------------------------

def test_shutdown_is_fast_with_a_parked_watch(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.stream_mode[(GROUP, "gateways")] = "silence"   # the read parks for minutes
    k = make_client()   # default watch_seconds=300: the read timeout is ~310s away
    wait_for(lambda: fake.watch_opens_rid.get((GROUP, "gateways"), 0) >= 1,
             what="watch open")
    t0 = time.monotonic()
    k.stop_informers()
    duration = time.monotonic() - t0
    assert duration < 3.0, f"shutdown took {duration:.2f}s"
    assert all(not t.is_alive() for t in k.informers._threads)


def test_subscribe_coalesces_and_is_bounded(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    # endpointslices too: an unserved non-CRD resource keeps retrying its 404
    # and would keep "all informers synced" false forever
    fake.serve("discovery.k8s.io", "endpointslices", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    # subscribe BEFORE the informers start: the first sync must reach the
    # subscription no matter how fast the fake answers
    k = make_client(start_informers=False)
    sub = k.informers.subscribe()
    k.informers.start()
    # the first sync notifies the kinds that changed. Every resource notifies on
    # its own first sync, not all in one instant, so keep draining until the
    # gateway resource is among the kinds (a resource that never syncs still
    # fails the assertion through the pop timeout).
    kinds, count = sub.pop(timeout=10.0)
    while RID_GW not in kinds:
        more = sub.pop(timeout=10.0)
        if more is None:
            break
        kinds, count = kinds | more[0], count + more[1]
    assert RID_GW in kinds and count >= 1
    # three quick changes arrive as one signal, with the coalesced count.
    # Wait until every informer is past its first sync: a subscription created
    # mid-sync would otherwise pick up a real notification here.
    wait_for(lambda: all(res.synced for res in k.informers.resources.values()),
             what="all informers synced")
    sub2 = k.informers.subscribe()
    assert sub2.pop(timeout=0.1) is None   # a fresh subscription has nothing pending
    sub2._offer({RID_GW})
    sub2._offer({RID_GW})
    sub2._offer({RID_NS})
    kinds, count = sub2.pop(timeout=1.0)
    assert kinds == frozenset({RID_GW, RID_NS}) and count == 3
    assert sub2.pop(timeout=0.05) is None
    sub2.close()
    assert sub2.pop(timeout=0.05) == (frozenset(), 0)
    # the subscription list is bounded
    for _ in range(70):
        k.informers.subscribe()
    assert len(k.informers._subs) <= 64


def test_subscribe_beyond_the_cap_returns_a_closed_subscription(make_client, kubeconfig):
    """A subscription over MAX_SUBSCRIPTIONS is never registered, so nobody ever
    signals it: handing out a live one would block a consumer in pop() forever.
    It must come back closed, so pop() answers an empty signal at once and the
    consumer can drain once and stop."""
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.serve("discovery.k8s.io", "endpointslices", "v1")
    k = make_client(start_informers=False)
    for _ in range(Subscription.MAX_SUBSCRIPTIONS):
        k.informers.subscribe()
    over = k.informers.subscribe()
    assert over.pop(timeout=0.05) == (frozenset(), 0)
    assert over not in k.informers._subs


def test_race_store_equals_truth(make_client, kubeconfig):
    """Thousands of random mutations under watch turbulence: the store ends equal
    to the server's truth (convergence is guaranteed by the re-lists)."""
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.serve(GROUP, "httproutes", "v1")
    fake.put(GROUP, "gateways", gateway("seed"))
    fake.put(GROUP, "httproutes", {"kind": "HTTPRoute",
                                   "metadata": {"name": "seed", "namespace": "apps"}})
    k = make_client()
    wait_for(lambda: k.informers.state_of(RID_GW) == "ok"
             and k.informers.state_of(RID_ROUTES) == "ok", what="sync")
    stop = threading.Event()
    counter = {"n": 0}

    def writer(worker: int) -> None:
        import random
        while not stop.is_set() and counter["n"] < 600:
            plural = random.choice(["gateways", "httproutes"])  # noqa: S311 - test load
            with fake.lock:
                keys = sorted(fake.store.get((GROUP, plural), {}))
            roll = random.random()  # noqa: S311 - test load
            if roll < 0.6 or not keys:
                fake.put(GROUP, plural, gateway(f"w{worker}-{counter['n']}",
                                                ns=random.choice(["apps", "other"])))  # noqa: S311
            else:
                fake.delete(GROUP, plural, random.choice(keys))  # noqa: S311 - test load
            counter["n"] += 1
            time.sleep(random.uniform(0, 0.003))  # noqa: S311 - test load

    def turbulent() -> None:
        # while writers run: a 410 on watches, a cut stream, a silent spell
        time.sleep(0.3)
        fake.watch_status[(GROUP, "gateways")] = 410
        time.sleep(0.4)
        fake.watch_status.pop((GROUP, "gateways"))
        fake.stream_mode[(GROUP, "httproutes")] = "cut"
        time.sleep(0.4)
        fake.stream_mode.pop((GROUP, "httproutes"))
        fake.stream_mode[(GROUP, "gateways")] = "silence"
        time.sleep(0.4)
        fake.stream_mode.pop((GROUP, "gateways"))

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    turbulence = threading.Thread(target=turbulent)
    for t in threads:
        t.start()
    turbulence.start()
    for t in threads:
        t.join(timeout=30.0)
        assert not t.is_alive()
    turbulence.join(timeout=10.0)
    stop.set()

    def settled() -> bool:
        for group, plural in [("gateway.networking.k8s.io", "gateways"),
                              ("gateway.networking.k8s.io", "httproutes")]:
            rid = f"{group}/{plural}"
            if dict(k.informers.resources[rid].objects) != truth(fake, group, plural):
                return False
        return True

    wait_for(settled, timeout=30.0, what="store equals server truth")
    assert counter["n"] >= 300


# ----- ttl mode and settings ----------------------------------------------

def test_ttl_mode_unchanged(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    k = make_client(cache_mode="ttl")
    assert k.informers is None
    assert k.cache_mode == "ttl"
    assert names(k.list_gateway("gateways")) == ["gw0"]
    lists_before = lists_of(fake, RID_GW)
    k.list_gateway("gateways")   # inside the TTL: served from the client cache
    assert lists_of(fake, RID_GW) == lists_before


def test_cache_mode_default_watch_and_typo_refuses():
    assert Settings.from_env({}).cache_mode == "watch"
    with pytest.raises(ConfigError):
        Settings.from_env({"CACHE_MODE": "wath"})


def test_ttl_mode_reads_do_not_start_threads(make_client, kubeconfig):
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    before = {t.name for t in threading.enumerate()}
    k = make_client(cache_mode="ttl")
    k.list_gateway("gateways")
    # a read must not start an informer thread. (The fake's one-shot connection
    # handler threads are not named, so a name filter keeps this race-free.)
    new = {t.name for t in threading.enumerate()} - before
    assert not [n for n in new if n.startswith("informer:")], new
    assert k.informers is None
    assert fake.watch_opens == 0


# ----- metrics and the app wiring -----------------------------------------

def test_metrics_from_store_without_apiserver(make_client, kubeconfig):
    from metrics import GatewayApiCollector
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    # a non-CRD resource the required set needs: without it the informer keeps
    # retrying the 404 (rightly) and "all informers synced" can never happen
    fake.serve("discovery.k8s.io", "endpointslices", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.put(GROUP, "gateways", gateway("gw1", ns="other"))
    k = make_client()
    wait_for(lambda: len(k.list_gateway("gateways")) == 2, what="sync")
    # every informer must have its first definitive answer (absent counts) before
    # the scrape, or a family row would race its own first cycle
    wait_for(lambda: all(res.synced for res in k.informers.resources.values()),
             what="all informers synced")
    counts_before = dict(fake.counts)
    families = list(GatewayApiCollector(lambda: k).collect())
    # a scrape reads the store only: no LIST anywhere
    assert fake.counts == counts_before
    by_name = {f.name: f for f in families}
    for family in ("gateway_api_ui_informer_synced", "gateway_api_ui_informer_objects",
                   "gateway_api_ui_informer_restarts",
                   "gateway_api_ui_informer_last_sync_timestamp_seconds",
                   "gatewayapi_scrape_ok"):
        assert family in by_name, family
    # prometheus_client drops the _total suffix from a counter family's name; the
    # exposition (what an operator scrapes) renders ..._restarts_total
    restarts_samples = by_name["gateway_api_ui_informer_restarts"].samples
    assert all(s.name == "gateway_api_ui_informer_restarts_total"
               for s in restarts_samples)
    synced = {s.labels["resource"]: s.value
              for s in by_name["gateway_api_ui_informer_synced"].samples}
    assert synced[RID_GW] == 1.0
    assert synced[RID_CERT] == 1.0   # absent is a definitive answer
    objects = {s.labels["resource"]: s.value
               for s in by_name["gateway_api_ui_informer_objects"].samples}
    assert objects[RID_GW] == 2.0
    last_sync = {s.labels["resource"]: s.value
                 for s in by_name["gateway_api_ui_informer_last_sync_timestamp_seconds"].samples}
    assert last_sync[RID_GW] > 0.0


def test_app_warming_gate_readyz_and_recovery(kubeconfig):
    fake = kubeconfig
    for plural in ("gatewayclasses", "gateways", "httproutes"):
        fake.serve(GROUP, plural, "v1")
    fake.serve("discovery.k8s.io", "endpointslices", "v1")
    fake.put(GROUP, "gatewayclasses", {"kind": "GatewayClass",
                                       "metadata": {"name": "ci"}})
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.list_status[("", "namespaces")] = 500   # one required resource keeps failing
    k = KubeClient(cache_mode="watch")
    try:
        app = create_app(Settings.from_env({"CACHE_MODE": "watch", "AUTH_ENABLED": "false"}),
                         kube_factory=lambda: k)
        with TestClient(app) as client:
            # the data routes answer 503 warming_up while a required resource is unknown
            r = client.get("/api/gateways")
            assert r.status_code == 503
            body = r.json()
            assert body["code"] == "warming_up"
            assert body["totalResources"] >= 16
            assert r.headers.get("Retry-After") == "2"
            assert client.get("/readyz").status_code == 503
            # liveness and the meta routes stay up during warm-up
            assert client.get("/healthz").status_code == 200
            ctx = client.get("/api/context").json()
            assert ctx["cacheMode"] == "watch" and ctx["warming"] is not None
            rows = {row["resource"]: row for row in ctx["informers"]}
            assert rows[RID_NS]["synced"] is False
            # the failing resource clears: the gate opens
            fake.list_status.pop(("", "namespaces"))
            wait_for(lambda: client.get("/readyz").status_code == 200,
                     timeout=20.0, what="ready")
            r = client.get("/api/gateways")
            assert r.status_code == 200
            assert [i["name"] for i in r.json()["items"]] == ["gw0"]
            ctx = client.get("/api/context").json()
            assert ctx["warming"] is None
    finally:
        k.stop_informers()


def test_diagnostics_export_503s_while_warming(make_client, kubeconfig):
    """GET /api/diagnostics with a namespace or gateway exports a bundle built from
    the store: while a required resource has no first answer it must answer 503
    warming_up like the data routes, never a bundle that silently lacks objects.
    The plain form (no export scope) reports the informers and stays up."""
    fake = kubeconfig
    for plural in ("gatewayclasses", "gateways", "httproutes"):
        fake.serve(GROUP, plural, "v1")
    fake.serve("discovery.k8s.io", "endpointslices", "v1")
    fake.put(GROUP, "gatewayclasses", {"kind": "GatewayClass",
                                       "metadata": {"name": "ci"}})
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.list_status[(GROUP, "gateways")] = 500   # one required resource keeps failing
    k = make_client()
    try:
        app = create_app(Settings.from_env({"CACHE_MODE": "watch", "AUTH_ENABLED": "false"}),
                         kube_factory=lambda: k)
        with TestClient(app) as client:
            wait_for(lambda: client.get("/api/context").json()["warming"] is not None,
                     what="warm-up reached")
            # the plain form stays up (it reports, it does not export)
            assert client.get("/api/diagnostics").status_code == 200
            # the export forms read the store: gated like the data routes
            for query in ("?namespace=apps", "?gateway=apps/gw0"):
                r = client.get(f"/api/diagnostics{query}")
                assert r.status_code == 503, query
                assert r.json()["code"] == "warming_up", query
                assert r.headers.get("Retry-After") == "2", query
            # the failing resource clears: the export opens
            fake.list_status.pop((GROUP, "gateways"))
            wait_for(lambda: client.get("/api/diagnostics?namespace=apps").status_code == 200,
                     timeout=20.0, what="export after warm-up")
    finally:
        k.stop_informers()


def test_every_get_route_has_a_warm_up_decision():
    """Every GET route of the app needs an explicit warm-up decision: either the gate
    covers it (it reads the store) or it is exempt here with its reason. A new GET
    route fails this test until it is classified — during warm-up it would otherwise
    answer from a half-empty store without saying so (issue #20)."""
    def _boom():
        raise AssertionError("the route walk must not touch the cluster")
    app = create_app(Settings.from_env({}), kube_factory=_boom)
    exempt = {
        "/api/health": "process state, not the store",
        "/api/me": "the SPA renders from it; the visibility decision fails closed",
        "/api/context": "reports the informers themselves",
        "/api/capabilities": "static capability list",
        "/api/diagnostics": "plain form only reports; the export form is gated by "
                            "WarmingGate.EXPORT_PARAMS",
        "/readyz": "the probe that reports warm-up",
        "/healthz": "liveness probe, no cluster access",
        "/metrics": "Prometheus text from the raw client, by design",
    }
    unclassified = []
    for route in app.routes:
        methods = getattr(route, "methods", None) or set()
        path = getattr(route, "path", "")
        if "GET" not in methods:
            continue
        if path.startswith(WarmingGate.PATHS) or path in exempt:
            continue
        unclassified.append(path)
    assert not unclassified, f"GET routes without a warm-up decision: {unclassified}"


def test_get_routes_never_mutate_or_renew_the_store_handouts(make_client, kubeconfig):
    """The store hands out its own list objects, and the views memoize work on their
    identity. A caller that sorted or appended one in place would corrupt the store
    for every other reader; a handout whose identity changed per request would break
    every memo (conflicts analysis, topology). The whole GET surface runs here and
    every handout must come out with the same identity and the same content."""
    fake = kubeconfig
    for plural in ("gatewayclasses", "gateways", "httproutes", "grpcroutes"):
        fake.serve(GROUP, plural, "v1")
    fake.serve("", "services", "v1")
    fake.serve("discovery.k8s.io", "endpointslices", "v1")
    fake.put(GROUP, "gatewayclasses", {"kind": "GatewayClass",
                                       "metadata": {"name": "ci"}})
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.put(GROUP, "httproutes", {"kind": "HTTPRoute",
                                   "metadata": {"name": "web0", "namespace": "apps"},
                                   "spec": {"parentRefs": [{"name": "gw0"}],
                                            "hostnames": ["a.example"]}})
    fake.put("", "services", {"kind": "Service",
                              "metadata": {"name": "svc", "namespace": "apps"}})
    k = make_client()
    try:
        app = create_app(Settings.from_env({"CACHE_MODE": "watch", "AUTH_ENABLED": "false"}),
                         kube_factory=lambda: k)
        with TestClient(app) as client:
            wait_for(lambda: k.informers.ready(), what="warm store")
            # freeze every handout: a strong reference (an id alone could be reused
            # by a replacement list) plus a deep copy of its content
            frozen = {rid: k.informers.snapshot(rid) for rid in k.informers.resources}
            copies = {rid: copy.deepcopy(lst) for rid, lst in frozen.items()}
            labels = k.namespace_labels()
            for path in ("/api/namespaces", "/api/namespaces/all", "/api/services",
                         "/api/gatewayclasses", "/api/gateways", "/api/routes",
                         "/api/routes?type=http", "/api/overview", "/api/graph",
                         "/api/trace?gateway=apps/gw0", "/api/conflicts",
                         "/api/object?kind=Gateway&namespace=apps&name=gw0",
                         "/api/metrics/routes", "/api/policies",
                         "/api/related?kind=Gateway&name=gw0&namespace=apps",
                         "/api/ai/routes", "/api/providers", "/api/index",
                         "/api/diagnostics?namespace=apps"):
                r = client.get(path)
                assert r.status_code < 500, (path, r.text[:200])
            for rid, lst in frozen.items():
                assert k.informers.snapshot(rid) is lst, f"{rid}: handout identity lost"
                assert lst == copies[rid], f"{rid}: a route mutated the handout"
            assert k.namespace_labels() is labels, "labels handout identity lost"
    finally:
        k.stop_informers()


def test_conflicts_analysis_memo_hits_in_watch_mode(make_client, kubeconfig):
    """The conflicts memo keys on the identity of the handed-out lists. Watch mode
    hands out the same list per revision, so repeated requests with nothing changed
    must hit the memo (one analyze), and a store change must be analysed again."""
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.serve(GROUP, "httproutes", "v1")
    fake.serve("discovery.k8s.io", "endpointslices", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.put(GROUP, "httproutes", {"kind": "HTTPRoute",
                                   "metadata": {"name": "web0", "namespace": "apps"}})
    k = make_client()
    import conflicts as cf
    real = cf.analyze
    calls: list[int] = []
    cf.analyze = lambda *a, **kw: (calls.append(1), real(*a, **kw))[1]
    try:
        app = create_app(Settings.from_env({"CACHE_MODE": "watch", "AUTH_ENABLED": "false"}),
                         kube_factory=lambda: k)
        with TestClient(app) as client:
            wait_for(lambda: k.informers.ready(), what="warm store")
            client.get("/api/conflicts")
            client.get("/api/conflicts")
            assert len(calls) == 1    # same handout identities: the memo hit
            fake.put(GROUP, "httproutes", {"kind": "HTTPRoute",
                                           "metadata": {"name": "web1", "namespace": "apps"}})
            wait_for(lambda: len(k.list_gateway("httproutes")) == 2,
                     what="the new route in the store")
            client.get("/api/conflicts")
            assert len(calls) == 2    # the lists changed identity: analysed again
    finally:
        cf.analyze = real
        k.stop_informers()


def test_a_limited_user_learns_no_informer_internals(make_client, kubeconfig, rsa_signer):
    """A user who may see only some namespaces must not learn the cache's internals:
    the 503 body carries counts only, /api/context hides the per-resource rows, and
    /api/refresh works on the raw client without leaking any of it."""
    fake = kubeconfig
    for plural in ("gatewayclasses", "gateways", "httproutes"):
        fake.serve(GROUP, plural, "v1")
    fake.serve("discovery.k8s.io", "endpointslices", "v1")
    fake.put(GROUP, "gatewayclasses", {"kind": "GatewayClass",
                                       "metadata": {"name": "ci"}})
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.put(GROUP, "gateways", gateway("gw-b", ns="team-b"))
    fake.list_status[(GROUP, "gatewayclasses")] = 500   # one required resource keeps warming
    k = make_client()
    try:
        app = create_app(Settings.from_env(
            {**JWT_ENV, "AUTH_ALLOWED_GROUPS": "readers", "AUTH_VISIBILITY": "static",
             "AUTH_VISIBILITY_STATIC_GROUPS": json.dumps({"/readers": ["apps"]})}),
            kube_factory=lambda: k, jwks_fetcher=FakeJwks(rsa_signer))
        with TestClient(app) as client:
            h = bearer(rsa_signer.token({"sub": "alice", "groups": ["readers"]}))
            wait_for(lambda: client.get("/api/gateways", headers=h).status_code == 503,
                     what="the warm-up gate for a limited user")
            body = client.get("/api/gateways", headers=h).json()
            assert set(body) <= {"detail", "code", "syncedResources", "totalResources"}
            ctx = client.get("/api/context", headers=h).json()
            assert "informers" not in ctx and ctx["cacheMode"] == "watch"
            r = client.post("/api/refresh", headers=h)
            assert r.status_code == 200
            assert set(r.json()) <= {"status", "invalidated"}
    finally:
        k.stop_informers()


def test_app_refresh_in_watch_mode_wakes_only_backoff(make_client, kubeconfig):
    fake = kubeconfig
    for plural in ("gatewayclasses", "gateways", "httproutes"):
        fake.serve(GROUP, plural, "v1")
    fake.serve("discovery.k8s.io", "endpointslices", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.list_status[("", "namespaces")] = 500
    k = make_client()
    try:
        app = create_app(Settings.from_env({"CACHE_MODE": "watch", "AUTH_ENABLED": "false"}),
                         kube_factory=lambda: k)
        with TestClient(app) as client:
            wait_for(lambda: client.get("/readyz").status_code == 503, what="app up")
            lists_gw = lists_of(fake, RID_GW)
            r = client.post("/api/refresh")
            assert r.status_code == 200 and r.json()["invalidated"] is True
            # a refresh in watch mode does NOT re-list healthy resources
            assert lists_of(fake, RID_GW) == lists_gw
    finally:
        k.stop_informers()


def test_write_410_and_broken_stream_keep_serving_the_last_answer(make_client, kubeconfig):
    """A cycle that re-lists must not unready the app: only a resource that was ABSENT
    before may lose `synced`. With a write, a 410 and a broken stream each followed by
    a failing list, the data routes keep answering 200 with the last good content and
    /readyz stays 200 until the list lands. The failing list is a paged read: the
    discovery probe still works, so every cycle reaches the list."""
    fake = kubeconfig
    for plural in ("gatewayclasses", "gateways", "httproutes"):
        fake.serve(GROUP, plural, "v1")
    fake.serve("discovery.k8s.io", "endpointslices", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    fake.put(GROUP, "httproutes", {"kind": "HTTPRoute",
                                   "metadata": {"name": "web0", "namespace": "apps"}})
    k = make_client()
    try:
        app = create_app(Settings.from_env({"CACHE_MODE": "watch", "AUTH_ENABLED": "false"}),
                         kube_factory=lambda: k)
        with TestClient(app) as client:
            wait_for(lambda: client.get("/readyz").status_code == 200, what="warm")
            assert client.get("/api/context").json()["warming"] is None

            def stays_served(seconds: float) -> None:
                """For a while: every probe 200 and the last good content in the answers."""
                deadline = time.monotonic() + seconds
                while time.monotonic() < deadline:
                    assert client.get("/readyz").status_code == 200, "readyz flipped"
                    r = client.get("/api/gateways")
                    assert r.status_code == 200 and "gw0" in [i["name"] for i in r.json()["items"]]
                    assert client.get("/api/routes").status_code == 200
                    time.sleep(0.05)

            def rows() -> dict:
                return {r["resource"]: r
                        for r in client.get("/api/context").json()["informers"]}

            # a write: the exact re-list it asks for fails, the store keeps the answer
            fake.page_status[(GROUP, "gateways")] = 500
            k.apply_object(gateway("gw-new"))
            wait_for(lambda: lists_of(fake, RID_GW) > 1, what="the failed re-list ran")
            stays_served(1.0)
            fake.page_status.pop((GROUP, "gateways"))
            wait_for(lambda: client.get("/readyz").status_code == 200, what="healthy again")

            # a 410 on the watch, then the recovery lists fail
            opens0 = fake.watch_opens_rid.get((GROUP, "gateways"), 0)
            fake.watch_status[(GROUP, "gateways")] = 410
            k.apply_object(gateway("gw-new2"))     # kick ends the healthy watch
            wait_for(lambda: fake.watch_opens_rid.get((GROUP, "gateways"), 0) > opens0,
                     what="the 410 was seen")
            fake.page_status[(GROUP, "gateways")] = 500
            k.informers.wake_backoff()             # a recovery cycle starts at once
            stays_served(2.0)
            fake.page_status.pop((GROUP, "gateways"))
            fake.watch_status.pop((GROUP, "gateways"))

            # a stream that breaks at once, then the lists fail too
            wait_for(lambda: client.get("/readyz").status_code == 200, what="healthy again")
            fake.stream_mode[(GROUP, "gateways")] = "cut"
            k.apply_object(gateway("gw-new3"))     # kick: the next stream is cut at once
            wait_for(lambda: rows()[RID_GW]["restarts"] > 0, what="the stream broke")
            fake.page_status[(GROUP, "gateways")] = 500
            k.informers.wake_backoff()
            stays_served(2.0)
            fake.page_status.pop((GROUP, "gateways"))
            fake.stream_mode.pop((GROUP, "gateways"))
            k.informers.wake_backoff()
            wait_for(lambda: client.get("/readyz").status_code == 200
                     and client.get("/api/context").json()["warming"] is None,
                     what="recovered")
    finally:
        k.stop_informers()


def test_old_data_is_named_as_old_with_the_moment_it_stopped_being_fresh(make_client, kubeconfig):
    """While the cluster does not answer, the store serves its last good content. The
    gap must say since when, the moment must not move with every failed retry, and a
    refusal (which empties the store) must not claim an old state."""
    fake = kubeconfig
    fake.serve(GROUP, "gateways", "v1")
    fake.put(GROUP, "gateways", gateway("gw0"))
    k = make_client()
    try:
        wait_for(lambda: k.informers.state_of(RID_GW) == "ok", what="sync")
        assert k.incomplete([RID_GW]) == []
        res = k.informers.resources[RID_GW]
        fake.page_status[(GROUP, "gateways")] = 500
        k.informers.kick(RID_GW)
        wait_for(lambda: res.failures >= 1, what="the first failure")
        (gap,) = k.incomplete([RID_GW])
        assert gap["staleSince"].endswith("Z")
        wait_for(lambda: res.failures >= 2, what="another failure")
        assert k.incomplete([RID_GW])[0]["staleSince"] == gap["staleSince"]
        assert names(k.list_gateway("gateways")) == ["gw0"]
        fake.page_status.pop((GROUP, "gateways"))
        wait_for(lambda: k.incomplete([RID_GW]) == [], what="the recovery")
        fake.list_status[(GROUP, "gateways")] = 403
        k.informers.kick(RID_GW)
        wait_for(lambda: k.informers.state_of(RID_GW) == "forbidden", what="the refusal")
        assert "staleSince" not in k.incomplete([RID_GW])[0]
        assert names(k.list_gateway("gateways")) == []  # the right is gone, so is the data
    finally:
        k.stop_informers()
