"""Watch-based cache: one informer per resource keeps a local store in sync.

In `watch` cache mode the client replaces the TTL LIST cache with one informer
per resource (every entry of DIAG_RESOURCES plus referencegrants). An informer
does one paged LIST (limit=500, continue token) and then WATCHes from the
list's resourceVersion, applying events to a local store. Views read the store
and never call the apiserver; a scrape therefore cannot hit it.

Design decisions, each with its reason:

- Raw JSON only. The typed models reject legitimate nulls (EndpointSlices with
  `endpoints: null`, Services without optional fields), and every object is
  only read, never validated, so the store keeps plain dicts.
- One store per process, cluster-wide. A namespace request filters the store;
  it never triggers a namespaced read.
- Handouts are stable per revision. The views memoize work on the identity of
  the lists they receive (`id()` in app.py), so a snapshot is built once per
  revision and handed out unchanged until the resource changes again. The
  handout is the store's own list: a caller could mutate it, but every caller
  today only reads, which is the same contract the TTL cache already had
  within its TTL window (it also handed out its one cached list).
- resourceVersion values are opaque and are never compared to each other. The
  only ordering the informer relies on is the documented watch behaviour: a
  watch from RV L delivers exactly the events after L, in order. A write
  answer is made authoritative without any comparison: it is injected into the
  store at once, then the resource is re-listed (an exact read, which by then
  contains the write) and the watch restarts from that list's RV, so a late,
  older event from the previous stream can never be applied.
- No hot loop, ever. A failed watch retries with exponential back-off (1s
  doubling, capped at 60s, plus jitter). A 410 Gone — as an HTTP status or as
  an ERROR event inside a 200 stream — triggers one new LIST instead. The
  watch request itself carries `timeoutSeconds` (with jitter, so replicas do
  not all reconnect at once); when the apiserver ends the stream, the informer
  re-watches from its last RV without a new LIST. A socket read timeout set
  slightly above `timeoutSeconds` breaks a server that goes silent.
- Threads are daemons and end promptly on shutdown: the stop event wakes every
  sleep and the open watch socket is shut down, which interrupts a blocked
  read at once (verified for urllib3 2.x; closing the response alone would
  block on the reader's io lock).
"""

from __future__ import annotations

import json
import logging
import random
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import urllib3
from k8s import (
    CERT_MANAGER_GROUP,
    CLUSTER_WIDE,
    DIAG_RESOURCES,
    GATEWAY_RESOURCES,
    GROUP,
    READ_TIMEOUT,
    classify_error,
    resource_id,
)
from kubernetes import client
from kubernetes.client.rest import ApiException

log = logging.getLogger(__name__)

# Objects are listed in pages; 500 keeps one page well under the apiserver's response
# size limit even for fat objects, and is the same order of size client-go uses.
PAGE_LIMIT = 500

# The requested watch duration. The stream ends server-side after this; the informer
# then re-watches from its last RV. Jitter (+-20%) keeps replicas from reconnecting
# together.
WATCH_SECONDS = 300.0
# Socket read timeout sits slightly above the requested watch duration: a server that
# accepted the watch but never sends a byte must not park the thread forever.
WATCH_READ_MARGIN = 10.0

# A missing CRD is not an error: re-check this often, so a late install starts informing.
ABSENT_RETRY = 60.0
# A list-forbidden resource is retried on this slow fixed cadence (RBAC may be fixed
# while running); exponential back-off would grow past the point of usefulness.
FORBIDDEN_RETRY = 60.0
# Back-off doubles from this value and is capped here; both with jitter.
BACKOFF_BASE = 1.0
BACKOFF_MAX = 30.0
# A 410 right after a 410 is still bounded: after this many consecutive Gone cycles the
# normal back-off applies, so a broken server cannot cause a tight relist loop.
GONE_STREAK_LIMIT = 3

# Dropped from every stored object: server bookkeeping nobody renders, and the largest
# field of a kubectl-applied object.
_DROP_META_KEYS = ("managedFields",)
_LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"


class _Retry(Exception):
    """A transient failure; the informer waits out a back-off and retries.

    `stream` marks a failure of the watch stream as opposed to the list. The
    store already holds fresh content from this cycle's list, so the state
    stays "ok" and the trouble shows in the watch column, the restarts counter
    and the log."""

    def __init__(self, cls: str, status: int | None = None):
        super().__init__(cls)
        self.cls = cls
        self.status = status
        self.stream = False


class _Gone(Exception):
    """410 Gone: the position was compacted away, or the CRD/version vanished.
    The resource must be re-listed (and re-discovered) before watching again."""


class _WatchForbidden(Exception):
    """The watch was refused while the list is allowed: fall back to timed lists."""


@dataclass(frozen=True)
class ResourceSpec:
    """What one informer watches. `shape` selects how a raw object is stored."""

    rid: str
    group: str
    plural: str
    kind: str
    versions: list[str]
    required: bool
    namespaced: bool
    shape: str  # "object" | "service" | "slice" | "namespace"


def build_specs() -> list[ResourceSpec]:
    """The fixed set of informed resources: DIAG_RESOURCES plus referencegrants.

    Versions come from the same table the TTL reader uses, so discovery tries
    exactly the versions the views would try."""
    specs: dict[str, ResourceSpec] = {}
    for group, plural, kind, required in DIAG_RESOURCES:
        if group == "":
            shape = "namespace" if plural == "namespaces" else "service"
            versions = ["v1"]
        elif group == "discovery.k8s.io":
            shape, versions = "slice", ["v1"]
        else:
            shape, versions = "object", list(GATEWAY_RESOURCES.get(plural) or ["v1"])
            if group == CERT_MANAGER_GROUP:
                versions = ["v1"]
        specs[resource_id(group, plural)] = ResourceSpec(
            rid=resource_id(group, plural), group=group, plural=plural, kind=kind,
            versions=versions, required=required,
            namespaced=plural not in ("gatewayclasses", "namespaces"), shape=shape)
    # Not listed by any view today, but kept in the store for cross-namespace
    # reference checks to grow on; the chart's ClusterRole already grants it.
    rid = resource_id(GROUP, "referencegrants")
    specs[rid] = ResourceSpec(rid=rid, group=GROUP, plural="referencegrants",
                              kind="ReferenceGrant",
                              versions=list(GATEWAY_RESOURCES["referencegrants"]),
                              required=False, namespaced=True, shape="object")
    return list(specs.values())


def _slim(obj: dict) -> dict:
    """A copy of a raw object without managedFields and the last-applied annotation.

    Both are server/kubectl bookkeeping that no view renders, and the annotation
    is the biggest single field of a kubectl-applied object."""
    md = obj.get("metadata")
    if not isinstance(md, dict):
        return dict(obj)
    md = {k: v for k, v in md.items() if k not in _DROP_META_KEYS}
    ann = md.get("annotations")
    if isinstance(ann, dict) and _LAST_APPLIED in ann:
        ann = {k: v for k, v in ann.items() if k != _LAST_APPLIED}
        if ann:
            md["annotations"] = ann
        else:
            del md["annotations"]
    out = dict(obj)
    out["metadata"] = md
    return out


def _iso(ts: float | None) -> str | None:
    """Same timestamp shape as the access ledger reports."""
    return None if ts is None else datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sock_of(resp) -> socket.socket | None:
    """The socket under a streaming response, for the fast shutdown path.

    Verified against urllib3 2.x (response -> http.client response -> buffered
    reader -> SocketIO -> socket). Returns None when the private chain ever
    changes; shutdown then falls back to the read timeout, so nothing hangs."""
    try:
        return resp._fp.fp.raw._sock
    except Exception:
        return None


class _Resource:
    """The store for one resource, plus the informer's view of its health.

    Content changes bump `revision` and drop the cached handouts, which are
    rebuilt lazily on the next read — once per revision, never per request."""

    # Cached handouts per revision are bounded: namespace filters are caller input.
    MAX_PROJECTIONS = 64

    def __init__(self, spec: ResourceSpec):
        self.spec = spec
        self.lock = threading.Lock()
        self.objects: dict[str, Any] = {}      # key -> stored shape (never handed out raw)
        self.revision = 0
        self.rv: str | None = None             # stream position (last list/event RV)
        self.snapshot: list | None = None
        self.projections: dict[str, Any] = {}
        # Informer health, read by /api/context, metrics and the readiness gate.
        self.synced = False                    # True once the first definitive answer arrived
        self.absent = False                    # CRD not installed (object shape only)
        self.watch_state = "off"               # "active" | "forbidden" | "off"
        self.restarts = 0                      # watch streams re-opened after a failure
        self.failures = 0                      # consecutive failed attempts (drives back-off)
        self.last_event_ts: float | None = None
        self.last_sync_ts: float | None = None
        self.stale_since: float | None = None  # first failure since the last good answer
        self.last_error_class: str | None = None
        self.last_error_status: int | None = None
        self.last_error_stream = False         # the last failure was the watch stream, not the list
        # Write coordination: a write injects its answer, then asks for an exact
        # re-list. While the re-list is pending, events from the old stream are
        # dropped, so a late older event cannot revert the write.
        self.relist = threading.Event()
        self.paused = False
        # The open watch response, kept so stop() and kick() can break the blocked read.
        self.open_resp = None

    # ----- content --------------------------------------------------------

    def _bump(self) -> None:
        self.revision += 1
        self.snapshot = None
        self.projections = {}

    def key_of(self, md: dict) -> str | None:
        """Store key of a raw object, or None when it has no identity."""
        name = md.get("name")
        if not name:
            return None
        if self.spec.namespaced:
            ns = md.get("namespace") or ""
            if not ns:
                return None
            return f"{ns}/{name}"
        return name

    def _stored(self, raw: dict) -> Any:
        """The stored shape of one raw object (kept small; views read from here)."""
        if self.spec.shape == "object":
            return _slim(raw)
        md = raw.get("metadata") or {}
        if self.spec.shape == "namespace":
            # name and labels: the picker reads names, allowedRoutes checks read labels
            return {"name": md.get("name"), "labels": dict(md.get("labels") or {})}
        if self.spec.shape == "service":
            spec = raw.get("spec") or {}
            ports = [{"name": p.get("name"), "port": p.get("port"),
                      "protocol": p.get("protocol"), "targetPort": str(p.get("targetPort"))}
                     for p in (spec.get("ports") or [])]
            return {"type": spec.get("type"), "clusterIP": spec.get("clusterIP"), "ports": ports}
        # slice: only what the ready count needs; the projection sums these per Service.
        svc = (md.get("labels") or {}).get("kubernetes.io/service-name")
        ready = 0
        for ep in (raw.get("endpoints") or []):
            cond = ep.get("conditions") or {}
            if cond.get("ready") in (None, True):
                ready += len(ep.get("addresses") or [])
        return {"svc": svc, "ready": ready}

    def replace(self, items: list[dict], rv: str | None) -> None:
        """A new LIST replaces the whole store content in one step: objects that
        disappeared from the cluster disappear from the store."""
        objects: dict[str, Any] = {}
        for raw in items:
            md = raw.get("metadata") or {}
            key = self.key_of(md)
            if key is not None:
                objects[key] = self._stored(raw)
        with self.lock:
            self.objects = objects
            self.rv = rv
            self.synced = True
            self.failures = 0
            self.stale_since = None
            self.last_error_class = None
            self.last_error_stream = False
            self.last_sync_ts = time.time()
            self.last_event_ts = time.time()
            self.paused = False   # the authoritative answer landed; old-stream drops end here
            self._bump()

    def upsert(self, key: str, raw: dict) -> None:
        with self.lock:
            self.objects[key] = self._stored(raw)
            self._bump()

    def remove(self, key: str) -> None:
        with self.lock:
            if self.objects.pop(key, None) is not None:
                self._bump()

    def set_rv(self, rv: str | None) -> None:
        if not rv:
            return
        with self.lock:
            self.rv = rv

    # ----- health ---------------------------------------------------------

    def note_event(self) -> None:
        self.last_event_ts = time.time()

    def note_error(self, cls: str, status: int | None = None,
                   stream: bool = False) -> None:
        with self.lock:
            self.failures += 1
            if self.failures == 1:
                # the store was right until now; a refusal has emptied it and is no old state
                self.stale_since = time.time() if self.synced and cls != "forbidden" else None
            self.last_error_class = cls
            self.last_error_status = status
            self.last_error_stream = stream

    def mark_watch(self, state: str) -> None:
        self.watch_state = state

    def state(self) -> str:
        """warming | absent | forbidden | error | ok — what the UI and diagnostics show.

        The state describes the ANSWER (the list), not the watch stream: a
        broken stream does not make the store stale, because every retry cycle
        re-lists before it re-watches. Stream trouble stays visible in the
        `watch` column of /api/context and in the restarts metric."""
        if not self.synced:
            return "warming"
        if self.absent:
            return "absent"
        with self.lock:
            cls, failures = self.last_error_class, self.failures
            stream_only = self.last_error_stream
        if cls == "forbidden" and not stream_only:
            return "forbidden"
        if cls is not None and failures > 0 and not stream_only:
            return "error"
        return "ok"

    # ----- handouts -------------------------------------------------------

    def snapshot_of(self, namespace: str | None = None) -> list:
        """The handout for a read: the same list object until the content changes again
        (the views memoize on its identity). Namespace filters get their own list per
        revision, cached while the revision lives (bounded, cleared on every content
        change). Cluster-scoped resources ignore the filter."""
        with self.lock:
            if not self.spec.namespaced:
                namespace = None
            if namespace is None:
                if self.snapshot is None:
                    self.snapshot = [self.objects[k] for k in sorted(self.objects)]
                return self.snapshot
            hit = self.projections.get(namespace)
            if hit is None:
                hit = [o for k, o in sorted(self.objects.items())
                       if k.split("/", 1)[0] == namespace]
                if len(self.projections) < self.MAX_PROJECTIONS:
                    self.projections[namespace] = hit
            return hit

    def projection(self, name: str, build: Callable[[], Any]) -> Any:
        """A derived shape (service map, ready counts, ...) built once per revision."""
        with self.lock:
            hit = self.projections.get(name)
            if hit is None:
                hit = build()
                if len(self.projections) < self.MAX_PROJECTIONS:
                    self.projections[name] = hit
            return hit


class Subscription:
    """A bounded, coalescing "kinds changed" signal.

    `pop()` returns the set of resources that changed since the last pop and how
    many change notifications were coalesced into it. Only resource ids travel,
    never object names; a slow consumer loses nothing but the intermediate
    counts, because at most one pending set is kept."""

    MAX_SUBSCRIPTIONS = 64

    def __init__(self):
        self._cv = threading.Condition()
        self._kinds: set[str] = set()
        self._count = 0
        self._closed = False

    def _offer(self, kinds: set[str]) -> None:
        with self._cv:
            if self._closed:
                return
            self._kinds |= kinds
            self._count += 1
            self._cv.notify_all()

    def pop(self, timeout: float | None = None) -> tuple[frozenset[str], int] | None:
        """(kinds, coalesced notifications), or None when nothing changed in time.

        After close() this returns an empty signal immediately, so a consumer
        can drain once and stop."""
        with self._cv:
            if not self._closed and not self._kinds:
                self._cv.wait_for(lambda: bool(self._kinds) or self._closed, timeout)
            if not self._kinds:
                return (frozenset(), 0) if self._closed else None
            out, n = frozenset(self._kinds), self._count
            self._kinds.clear()
            self._count = 0
            return out, n

    def close(self) -> None:
        with self._cv:
            self._closed = True
            self._cv.notify_all()


class InformerManager:
    """Runs one informer thread per resource and owns the store they fill.

    Created only in `watch` cache mode; every consumer (app routes, metrics)
    treats its absence as "behave exactly like the TTL cache did"."""

    def __init__(self, *, ledger, read_opts: Callable[[], dict], ttl: float,
                 custom=None, core=None, specs: list[ResourceSpec] | None = None,
                 watch_seconds: float = WATCH_SECONDS):
        self.ledger = ledger
        self._read_opts = read_opts
        self._ttl = max(ttl, 1.0)  # the poll fallback never hammers, whatever the TTL is
        self._watch_seconds = watch_seconds
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._subs: list[Subscription] = []
        self._subs_lock = threading.Lock()
        self._discovered: dict[str, str | None] = {}   # plural -> served version (or None)
        self._custom = custom or client.CustomObjectsApi()
        self._core = core or client.CoreV1Api()
        self._slices = client.DiscoveryV1Api()
        self.resources: dict[str, _Resource] = {}
        for spec in (specs if specs is not None else build_specs()):
            self.resources[spec.rid] = _Resource(spec)
        self._wake: dict[str, threading.Event] = {rid: threading.Event() for rid in self.resources}

    # ----- lifecycle ------------------------------------------------------

    def start(self) -> None:
        for rid, res in self.resources.items():
            t = threading.Thread(target=self._run, args=(res,), daemon=True,
                                 name=f"informer:{rid}")
            self._threads.append(t)
            t.start()

    def stop(self) -> None:
        self._stop.set()
        for res in self.resources.values():
            self._break_watch(res)
            res.relist.set()   # ends a pending write pause too
            self._wake[res.spec.rid].set()
        deadline = time.monotonic() + 3.0
        for t in self._threads:
            t.join(timeout=max(0.0, deadline - time.monotonic()))
        for sub in self._subs:
            sub.close()

    # ----- external triggers ---------------------------------------------

    def kick(self, rid: str) -> None:
        """Ask for an exact re-list of one resource (after a write). Interrupts a
        parked watch read; never blocks the caller."""
        res = self.resources.get(rid)
        if res is None:
            return
        res.paused = True      # old-stream events are dropped until the re-list lands
        res.relist.set()
        self._break_watch(res)
        self._wake[rid].set()

    def inject(self, rid: str, obj: dict) -> None:
        """Put a write answer into the store so the next read of this replica
        shows it, before the re-list confirms it."""
        res = self.resources.get(rid)
        if res is None or not isinstance(obj, dict):
            return
        key = res.key_of(obj.get("metadata") or {})
        if key is not None:
            res.upsert(key, obj)

    def eject(self, rid: str, key: str) -> None:
        """Remove a deleted object from the store at once; the re-list confirms."""
        res = self.resources.get(rid)
        if res is not None:
            res.remove(key)

    def wake_backoff(self) -> None:
        """Wake informers that are waiting out a back-off (POST /api/refresh).
        Healthy informers are left alone: their watches already carry changes."""
        for rid, res in self.resources.items():
            with res.lock:
                waiting = res.failures > 0
            if waiting:
                self._wake[rid].set()

    def version_of(self, plural: str) -> str | None:
        """The discovered served version of a CRD plural, or None."""
        return self._discovered.get(plural)

    def warming(self) -> dict | None:
        """The 503 body while required resources have not had their first sync."""
        pending = [res for res in self.resources.values()
                   if res.spec.required and not res.synced]
        if not pending:
            return None
        synced = sum(1 for res in self.resources.values() if res.synced)
        return {"detail": "cache is warming up", "code": "warming_up",
                "syncedResources": synced, "totalResources": len(self.resources)}

    def ready(self) -> bool:
        """/readyz: every required resource has a first definitive answer."""
        return all(res.synced for res in self.resources.values() if res.spec.required)

    def state_rows(self) -> list[dict]:
        """Short per-informer state for /api/context."""
        rows = []
        for rid in sorted(self.resources):
            res = self.resources[rid]
            with res.lock:
                rows.append({"resource": rid, "synced": res.synced,
                             "objects": len(res.objects), "restarts": res.restarts,
                             "lastEvent": _iso(res.last_event_ts),
                             "lastSync": _iso(res.last_sync_ts),
                             "lastError": res.last_error_class,
                             "watch": res.watch_state})
        return rows

    def metric_rows(self) -> list[tuple[str, bool, int, int, float]]:
        """(rid, synced, objects, restarts, last_sync) for the metrics families."""
        rows = []
        for rid in sorted(self.resources):
            res = self.resources[rid]
            with res.lock:
                rows.append((rid, res.synced, len(res.objects), res.restarts,
                             res.last_sync_ts or 0.0))
        return rows

    def snapshot(self, rid: str, namespace: str | None = None) -> list:
        """The store handout of one resource (see _Resource.snapshot_of)."""
        res = self.resources.get(rid)
        if res is None:
            return []
        return res.snapshot_of(namespace)

    def state_of(self, rid: str) -> str:
        """The state of one resource ("warming", "ok", "absent", "forbidden", "error")."""
        res = self.resources.get(rid)
        return res.state() if res is not None else "warming"

    def gap_rows(self, rids: list[str],
                 namespace: str | None = None) -> list[tuple[str, str, int | None, str | None]]:
        """(rid, error class, status, stale since) for the requested resources whose latest
        answer failed. "Stale since" is set when the store still serves the last good answer. One cluster-wide informer serves every namespace, so a namespace filter
        cannot narrow a failure: a failed list fails everywhere. `namespace` is accepted
        for signature parity with the TTL reader's gap lookup."""
        rows = []
        for rid in rids:
            res = self.resources.get(rid)
            if res is None:
                continue
            with res.lock:
                # same rule as _Resource.state(): a recorded failure that no successful
                # answer has cleared yet; the class is what classify_error produces
                if res.synced and res.failures > 0 and res.last_error_class:
                    rows.append((rid, res.last_error_class, res.last_error_status,
                                 _iso(res.stale_since)))
        return rows

    def label_map(self, rid: str) -> dict[str, dict[str, str]]:
        """{namespace: labels} built once per revision (the allowedRoutes selector
        check reads it; app.py memoizes on the dict's identity, as on the lists)."""
        res = self.resources.get(rid)
        if res is None:
            return {}

        def build() -> dict[str, dict[str, str]]:
            return {k: o["labels"] for k, o in sorted(res.objects.items())}
        return res.projection(("labels",), build)

    def service_map(self, rid: str, namespace: str | None = None) -> dict[str, dict]:
        """{"<ns>/<name>": stored service} built once per revision (the shape the
        backend resolution reads). Values are the store's own dicts: read-only."""
        res = self.resources.get(rid)
        if res is None:
            return {}
        prefix = f"{namespace}/" if namespace else ""

        def build() -> dict[str, dict]:
            return {k: o for k, o in sorted(res.objects.items()) if k.startswith(prefix)}
        return res.projection(("svcmap", namespace), build)

    def ready_counts(self, rid: str, namespace: str | None = None) -> dict[str, int]:
        """{"<ns>/<service>": ready addresses} summed across the Service's EndpointSlices,
        built once per revision."""
        res = self.resources.get(rid)
        if res is None:
            return {}
        prefix = f"{namespace}/" if namespace else ""

        def build() -> dict[str, int]:
            counts: dict[str, int] = {}
            for k, o in res.objects.items():
                if not k.startswith(prefix) or not o["svc"]:
                    continue
                key = f"{k.split('/', 1)[0]}/{o['svc']}"
                counts[key] = counts.get(key, 0) + o["ready"]
            return counts
        return res.projection(("ready", namespace), build)

    def after_write(self, rid: str, obj: dict | None = None,
                    key: str | None = None) -> bool:
        """Make a write visible in this replica's store at once, and ask for the exact
        re-list that makes it authoritative. False when the resource is not informed."""
        if rid not in self.resources:
            return False
        # pause the old stream FIRST, then land the answer: a late event from the
        # previous stream must not overwrite what the write put in the store
        self.kick(rid)
        if obj is not None:
            self.inject(rid, obj)
        if key is not None:
            self.eject(rid, key)
        return True

    # ----- subscriptions --------------------------------------------------

    def subscribe(self) -> Subscription:
        """A coalescing "kinds changed" subscription (nothing consumes it yet)."""
        sub = Subscription()
        with self._subs_lock:
            if len(self._subs) < Subscription.MAX_SUBSCRIPTIONS:
                self._subs.append(sub)
            else:
                # over the cap nobody would ever signal this one, so it is handed
                # out closed: pop() answers an empty signal at once and a consumer
                # can drain once and stop, instead of blocking forever
                sub.close()
        return sub

    def _notify(self, kinds: set[str]) -> None:
        with self._subs_lock:
            subs = [s for s in self._subs if not s._closed]
            self._subs = subs
        for sub in subs:
            sub._offer(kinds)

    # ----- the informer loop ---------------------------------------------

    def _run(self, res: _Resource) -> None:
        mode = "watch"
        streak = 0   # consecutive failed cycles, see _next_streak
        while not self._stop.is_set():
            # A wake that arrived while the last cycle was running was meant for that
            # cycle's work (a kick, a refresh); clear it here so the sleep below only
            # waits for wakes that arrive from now on.
            self._wake[res.spec.rid].clear()
            cycle_start = time.monotonic()
            delay = 0.0
            try:
                if mode == "watch":
                    self._sync_watch(res)
                else:
                    self._sync_poll(res)
                streak = 0
            except _Gone:
                # normal watch life (compaction) or a vanished CRD: re-list now, but
                # bound the streak so a broken server cannot cause a tight loop
                streak = self._next_streak(streak, time.monotonic() - cycle_start)
                if streak >= GONE_STREAK_LIMIT:
                    res.note_error("gone")
                    delay = self._backoff(res, streak)
            except _Retry as exc:
                res.note_error(exc.cls, exc.status, stream=exc.stream)
                if self.ledger is not None:
                    self.ledger.fail(res.spec.rid, CLUSTER_WIDE, exc.cls, exc.status)
                streak = self._next_streak(streak, time.monotonic() - cycle_start)
                # a refusal gets the slow fixed cadence; everything else backs off
                delay = (FORBIDDEN_RETRY if exc.cls == "forbidden"
                         else self._backoff(res, streak))
                log.warning("informer %s: %s (%s), retrying in %.1fs",
                            res.spec.rid, exc.cls, exc.__cause__ or exc, delay)
            except _WatchForbidden:
                mode = "poll"   # watch refused but list allowed: today's TTL behaviour
            except Exception as exc:
                res.note_error("other")
                streak = self._next_streak(streak, time.monotonic() - cycle_start)
                delay = self._backoff(res, streak)
                log.warning("informer %s: unexpected %s: %s, retrying in %.1fs",
                            res.spec.rid, type(exc).__name__, exc, delay)
            if res.watch_state == "forbidden":
                mode = "poll"
            if delay:
                self._sleep(res, delay)

    @staticmethod
    def _next_streak(streak: int, lived: float) -> int:
        """The failed-cycle counter that drives the back-off (issue #20). It grows
        with each failed cycle and starts again when the failing cycle has lived
        longer than BACKOFF_MAX: a watch that ran a long time before it broke is a
        fresh incident, so a third 410 in a month does not count as a streak.
        `res.failures` cannot drive the back-off — replace() zeroes it in every
        cycle — it only keeps its display meaning in state() and the diagnostics."""
        if lived > BACKOFF_MAX:
            return 1
        return streak + 1

    def _backoff(self, res: _Resource, streak: int) -> float:
        # the streak counts failed cycles in _run; res.failures is zeroed by every
        # successful replace() and would hold the stream short all over again
        return min(BACKOFF_MAX, BACKOFF_BASE * (2 ** min(streak, 7))) * random.uniform(0.8, 1.2)  # noqa: S311 - reconnect jitter, not a secret

    def _sleep(self, res: _Resource, delay: float) -> None:
        """A wait that stop(), a refresh, or a write can interrupt."""
        self._wake[res.spec.rid].wait(delay)

    def _wait_fixed(self, res: _Resource, base: float) -> None:
        self._sleep(res, base * random.uniform(0.9, 1.1))  # noqa: S311 - retry jitter

    def _list_cycle(self, res: _Resource, version: str | None):
        """The LIST of one cycle. After a write it is an exact read: the watch cache
        (rv=0) can lag behind etcd and would take the freshly injected write back out
        of the store. The kick is taken before the read, so a write that lands during
        it asks for another one; when the read fails the kick is put back, or the
        retry would be answered from the lagging cache."""
        if not res.relist.is_set():
            return self._list_pages(res, version, self._read_opts())
        res.relist.clear()
        try:
            return self._list_pages(res, version, {"_request_timeout": READ_TIMEOUT})
        except BaseException:
            res.relist.set()
            raise

    def _sync_watch(self, res: _Resource) -> None:
        """One cycle: (re)discover, LIST, replace the store, watch from its RV."""
        version = self._version_for(res)
        if version is None:
            self._wait_fixed(res, ABSENT_RETRY)   # late CRD install: check again later
            return
        items, rv = self._list_cycle(res, version)
        res.replace(items, rv)
        if self.ledger is not None:
            self.ledger.ok(res.spec.rid, CLUSTER_WIDE, version)
        res.mark_watch("active")
        self._notify({res.spec.rid})
        self._watch_loop(res, version)

    def _sync_poll(self, res: _Resource) -> None:
        """List-only fallback (watch refused): today's TTL cache, in a thread."""
        version = self._version_for(res)
        if version is None and res.spec.shape == "object" and res.absent:
            self._wait_fixed(res, ABSENT_RETRY)
            return
        items, rv = self._list_cycle(res, version)
        res.replace(items, rv)
        if self.ledger is not None:
            self.ledger.ok(res.spec.rid, CLUSTER_WIDE, version)
        self._notify({res.spec.rid})
        self._sleep(res, self._ttl * random.uniform(0.9, 1.1))  # noqa: S311 - poll jitter

    def _version_for(self, res: _Resource) -> str | None:
        """The served version for a CRD resource; core resources need none."""
        if res.spec.shape != "object":
            return "v1"
        version = self._discover(res)
        if version is not None:
            self._discovered[res.spec.plural] = version
            with res.lock:
                was_absent = res.absent
                res.absent = False
                if was_absent and res.synced:
                    # Back from absent: the store holds the empty absent answer and
                    # must not read as "ok" while the recovery list is on its way.
                    # This is the only case that loses `synced`: every other cycle
                    # (write, 410, broken stream) re-lists over last good content,
                    # and un-syncing it would 503 the whole app until the list lands
                    # (issue #20) — with a failing list, for ever.
                    res.synced = False
        return version

    def _watch_loop(self, res: _Resource, version: str | None) -> None:
        """Watch from the store's RV; a clean end (timeoutSeconds) just re-watches.
        A 410 (or a vanished version) must re-list, so it propagates to the outer
        cycle — where the failed-cycle streak bound keeps a broken server from looping."""
        while not self._stop.is_set() and not res.relist.is_set():
            timeout_s = self._watch_seconds * random.uniform(0.8, 1.2)  # noqa: S311 - jitter
            try:
                self._watch_stream(res, version, timeout_s)
            except _Retry as exc:
                exc.stream = True   # the list of this cycle already succeeded
                with res.lock:
                    res.restarts += 1
                raise   # the outer loop records the error and waits out the back-off

    def _watch_stream(self, res: _Resource, version: str | None, timeout_s: float) -> None:
        kwargs = {"watch": True, "resource_version": res.rv or "0",
                  "allow_watch_bookmarks": True, "timeout_seconds": max(1, int(timeout_s)),
                  "_preload_content": False,
                  "_request_timeout": (READ_TIMEOUT, timeout_s + WATCH_READ_MARGIN)}
        try:
            resp = self._call(res, version, kwargs)
        except ApiException as exc:
            # the client answers a non-2xx by raising (it reads the small error
            # body first); a refusal is never seen as an open stream
            self._watch_refused(res, exc.status)
            return
        res.open_resp = resp
        try:
            self._stream_lines(res, resp)
        finally:
            res.open_resp = None
            try:
                resp.close()
            except Exception:  # noqa: S110 - closing must never break the loop
                pass

    def _watch_refused(self, res: _Resource, status: int | None) -> None:
        """A non-200 answer to the watch request."""
        if status == 410:
            raise _Gone()
        if status == 403:
            res.mark_watch("forbidden")
            if self.ledger is not None:
                self.ledger.ok(res.spec.rid, CLUSTER_WIDE)   # the list still works
            log.warning("informer %s: watch not allowed, serving from timed lists",
                        res.spec.rid)
            raise _WatchForbidden()
        if status in (404, 405):
            raise _Gone()   # the CRD or its served version vanished: re-discover
        cls, _ = classify_error(ApiException(status=status or 0))
        raise _Retry(cls, status)

    def _stream_lines(self, res: _Resource, resp) -> None:
        buf = b""
        while not self._stop.is_set() and not res.relist.is_set():
            try:
                chunk = resp.read1(65536)
            except urllib3.exceptions.ReadTimeoutError:
                return   # the safety margin fired; re-watch from the store's RV
            except (urllib3.exceptions.ProtocolError, OSError) as exc:
                raise _Retry("connection") from exc
            if not chunk:
                return   # the server ended the stream cleanly
            buf += chunk
            while b"\n" in buf:
                line, _, buf = buf.partition(b"\n")
                if line.strip():
                    self._apply_event(res, line)

    def _apply_event(self, res: _Resource, line: bytes) -> None:
        if res.paused:
            return   # a write is waiting for its authoritative re-list
        try:
            ev = json.loads(line)
        except ValueError as exc:
            raise _Retry("other") from exc   # garbage in a 200 stream: back off, re-watch
        if not isinstance(ev, dict):
            raise _Retry("other")
        etype = ev.get("type")
        obj = ev.get("object")
        if etype == "BOOKMARK":
            if isinstance(obj, dict):
                res.set_rv((obj.get("metadata") or {}).get("resourceVersion"))
            return
        if etype == "ERROR":
            code = obj.get("code") if isinstance(obj, dict) else None
            reason = obj.get("reason") if isinstance(obj, dict) else None
            if code == 410 or reason in ("Expired", "Gone"):
                raise _Gone()
            status = code if isinstance(code, int) else 500
            cls, _ = classify_error(ApiException(status=status))
            raise _Retry(cls, status)
        if etype not in ("ADDED", "MODIFIED", "DELETED"):
            return   # unknown types are ignored, like the upstream watch tool does
        if not isinstance(obj, dict):
            raise _Retry("other")
        md = obj.get("metadata") or {}
        key = res.key_of(md)
        if key is None:
            return   # an event without identity cannot be stored
        if etype == "DELETED":
            res.remove(key)
        else:
            res.upsert(key, obj)
        res.set_rv(md.get("resourceVersion"))
        res.note_event()
        self._notify({res.spec.rid})

    # ----- discovery and listing -----------------------------------------

    def _discover(self, res: _Resource) -> str | None:
        """The served version of a CRD, newest first; None when the CRD is absent.

        A version that stops being served (404 on the cached one) is forgotten and
        the full walk runs again, so a downgrade of the installed Gateway API
        bundle — or a move to an older channel — is picked up."""
        plural = res.spec.plural
        cached = self._discovered.get(plural, "__unset__")
        order = [cached] if cached not in (None, "__unset__") else list(res.spec.versions)
        while True:
            found = self._probe_versions(res, order)
            if found is not None:
                return found
            if cached not in (None, "__unset__"):
                # the remembered version is gone: forget it and try every version once
                self._discovered.pop(plural, None)
                cached = None
                order = list(res.spec.versions)
                continue
            break
        # absent: definitive, retried on the slow fixed cadence (late CRD install)
        self._discovered[plural] = None
        with res.lock:
            res.absent = True
            res.synced = True
            was_empty = not res.objects
        if not was_empty:
            res.replace([], None)   # the CRD vanished: its objects must disappear
        if self.ledger is not None:
            self.ledger.absent(res.spec.rid, CLUSTER_WIDE)
        return None

    def _probe_versions(self, res: _Resource, order: list[str]) -> str | None:
        """The first version in `order` the server answers; None when none does."""
        for version in order:
            try:
                resp = self._call(res, version, {"limit": 1, "_preload_content": False,
                                                 "_request_timeout": READ_TIMEOUT})
            except ApiException as exc:
                # the client raises for non-2xx; the probe only needs the status
                if exc.status in (404, 405):
                    continue
                if exc.status == 403:
                    # a refusal is a definitive answer: what was read while the right
                    # existed must not be shown any longer (as in _list_pages)
                    res.replace([], None)
                    raise _Retry("forbidden", 403) from exc
                cls, _ = classify_error(exc)
                raise _Retry(cls, exc.status) from exc
            try:
                # a 2xx that is not 200 is not an answer a list probe can use
                if resp.status == 200:
                    return version
                cls, _ = classify_error(ApiException(status=resp.status))
                raise _Retry(cls, resp.status)
            finally:
                try:
                    resp.close()
                except Exception:  # noqa: S110 - a probe response is never worth a crash
                    pass
        return None

    def _list_pages(self, res: _Resource, version: str | None,
                    opts: dict) -> tuple[list, str | None]:
        """One paged LIST; returns (items, list resourceVersion)."""
        items: list[dict] = []
        cont: str | None = None
        rv: str | None = None
        while True:
            kwargs = {**opts, "limit": PAGE_LIMIT, "_preload_content": False}
            if cont:
                kwargs["_continue"] = cont
            try:
                resp = self._call(res, version, kwargs)
            except ApiException as exc:
                # the client raises for non-2xx (the error body is small and read first)
                if exc.status == 403:
                    with res.lock:
                        res.synced = True   # a refusal is a definitive answer
                    res.replace([], None)
                    raise _Retry("forbidden", 403) from exc
                if exc.status in (404, 405):
                    raise _Gone() from exc
                cls, _ = classify_error(exc)
                raise _Retry(cls, exc.status) from exc
            try:
                if resp.status != 200:
                    cls, _ = classify_error(ApiException(status=resp.status))
                    raise _Retry(cls, resp.status)
                try:
                    data = json.loads(resp.data)
                except ValueError as exc:
                    raise _Retry("other") from exc
            finally:
                try:
                    resp.close()
                except Exception:  # noqa: S110 - a page is fully read or dropped
                    pass
            items.extend(data.get("items") or [])
            md = data.get("metadata") or {}
            cont = md.get("continue")
            rv = md.get("resourceVersion") or rv
            if not cont:
                return items, rv

    def _call(self, res: _Resource, version: str | None, kwargs: dict):
        """The right list/watch call for the resource's shape.

        Transport failures (refused, reset, timed out) become a `_Retry` of class
        "connection": the caller's back-off, never a hot loop. ApiExceptions pass
        through — their status decides, per caller."""
        try:
            if res.spec.shape == "object":
                return self._custom.list_cluster_custom_object(
                    res.spec.group, version, res.spec.plural, **kwargs)
            if res.spec.shape == "namespace":
                return self._core.list_namespace(**kwargs)
            if res.spec.shape == "service":
                return self._core.list_service_for_all_namespaces(**kwargs)
            return self._slices.list_endpoint_slice_for_all_namespaces(**kwargs)
        except (urllib3.exceptions.HTTPError, OSError) as exc:
            raise _Retry("connection") from exc

    # ----- plumbing -------------------------------------------------------

    def _break_watch(self, res: _Resource) -> None:
        """Break a read parked on the open watch response (see module docstring)."""
        resp = res.open_resp
        res.open_resp = None
        if resp is None:
            return
        sock = _sock_of(resp)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)   # the blocked read1 raises at once
            except OSError:
                pass
