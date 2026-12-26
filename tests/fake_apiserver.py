"""A fake Kubernetes API server over real HTTP, for the informer tests.

It speaks just enough of the API to exercise the real KubeClient and the informers:
paged LISTs (limit/continue against a frozen snapshot), watch event streams
(ADDED/MODIFIED/DELETED/BOOKMARK), the two forms of 410 Gone (HTTP status and an
ERROR event inside a 200 stream), mid-line chunk cuts, silent streams, watch
refusal, and multi-version discovery answers.

Everything binds to 127.0.0.1 on an ephemeral port. The tests point a kubeconfig
at it and run the real KubeClient against it — no mocks of the client itself.

Behaviour switches (per (group, plural) resource):
  watch_allowed      False -> the watch request is refused with 403
  list_status        this status is answered for LISTs (e.g. 500)
  page_status        this status is answered for PAGED list reads (limit > 1) while
                     small reads (the discovery probe, limit=1) still work
  watch_status       this status is answered for watch requests (e.g. 410)
  stream_mode        "events" | "garbage" | "silence" | "cut"
  served             the versions served for a CRD (others answer 404)

The store is driven by put()/delete()/bookmark(); every mutation bumps a
monotonic resourceVersion and is buffered per resource, so a watch that opens
with resourceVersion=RV replays exactly the events newer than RV — the same
"no gap between list and watch" guarantee the real apiserver gives.
"""

from __future__ import annotations

import json
import socketserver
import sys
import threading
import time
import urllib.parse
from collections import deque
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# How much event history a resource keeps for watch replay (a bound, not a
# correctness requirement: the tests never compact that far back).
EVENT_HISTORY = 2000


def _status_body(code: int, reason: str, message: str) -> dict:
    """The apiserver's Status object shape, used for error answers."""
    return {"kind": "Status", "apiVersion": "v1", "status": "Failure",
            "message": message, "reason": reason, "code": code}


class _Watcher:
    """One open watch stream: a queue of serialized event lines."""

    def __init__(self, rid: str):
        self.rid = rid
        self.queue: deque[bytes | None] = deque()
        self.cond = threading.Condition()
        self.closed = False

    def send(self, line: bytes | None) -> None:
        with self.cond:
            if self.closed:
                return
            self.queue.append(line)
            self.cond.notify_all()

    def close(self) -> None:
        with self.cond:
            if not self.closed:
                self.closed = True
                self.queue.append(None)
                self.cond.notify_all()

    def drain(self, timeout: float) -> list[bytes | None]:
        """All lines available now, or wait up to `timeout` for the first one."""
        with self.cond:
            if not self.queue and not self.closed:
                self.cond.wait(timeout)
            items = []
            while self.queue:
                items.append(self.queue.popleft())
        return items


class FakeApiServer:
    """The fake apiserver. Create with `with FakeApiServer() as server:`."""

    def __init__(self):
        self.rv = 10   # object versions start here; "0" stays "the oldest"
        self.lock = threading.RLock()
        # (group, plural) -> {key: object}; core resources use group "".
        self.store: dict[tuple[str, str], dict[str, dict]] = {}
        # (group, plural) -> {version} for CRDs; unserved versions answer 404.
        self.served: dict[tuple[str, str], set[str]] = {}
        # (group, plural) -> [(rv, line)] buffered events for watch replay.
        self.events: dict[tuple[str, str], deque[tuple[str, bytes]]] = {}
        self.watchers: dict[tuple[str, str], list[_Watcher]] = {}
        # watch opens per resource: a test that counts "one refused attempt"
        # must not be confused by other resources' watches on the same fake
        self.watch_opens_rid: dict[tuple[str, str], int] = {}
        # behaviour switches, all read by the handler under `lock`
        self.watch_allowed: dict[tuple[str, str], bool] = {}
        self.list_status: dict[tuple[str, str], int] = {}
        self.page_status: dict[tuple[str, str], int] = {}
        self.watch_status: dict[tuple[str, str], int] = {}
        self.stream_mode: dict[tuple[str, str], str] = {}
        # rv=0 lists answer this snapshot (taken at freeze time) instead of the
        # live store: the watch cache can lag behind etcd, see freeze_watch_cache
        self.frozen_rv0: dict[tuple[str, str], tuple[str, list[dict]]] = {}
        # SubjectAccessReview answers: None refuses everything (fail closed)
        self.sar_decide: Callable[[dict], bool] | None = None
        # exact read (no limit) after a write: answered like any other list
        self.counts: dict[str, int] = {}
        self.watch_opens = 0
        self.snap_seq = 0
        self.snapshots: dict[str, tuple[str, list[dict]]] = {}   # token -> (rv, items)
        self._stopping = False
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        # the handler calls back into this instance
        self.httpd.fake = self   # type: ignore[attr-defined]
        self.httpd.daemon_threads = True
        # a client that hangs up mid-stream (stop(), a back-off) must not print
        # socketserver's "Exception occurred" noise into the test output
        def _quiet(request, client_address):
            if not isinstance(sys.exc_info()[1],
                              (ConnectionResetError, BrokenPipeError, TimeoutError)):
                socketserver.BaseServer.handle_error(self.httpd, request, client_address)
        self.httpd.handle_error = _quiet
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       name="fake-apiserver", daemon=True)

    # ----- lifecycle ------------------------------------------------------

    def __enter__(self) -> FakeApiServer:
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    @property
    def port(self) -> int:
        return self.httpd.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        with self.lock:
            if self._stopping:
                return
            self._stopping = True
            for watchers in list(self.watchers.values()):
                for w in watchers:
                    w.close()
        self.httpd.shutdown()
        self.httpd.server_close()

    # ----- driving the store from the tests -------------------------------

    def serve(self, group: str, plural: str, version: str = "v1") -> None:
        """Serve a CRD at `version` (late CRD install / version change)."""
        with self.lock:
            self.served.setdefault((group, plural), set()).add(version)

    def unserve(self, group: str, plural: str) -> None:
        """Stop serving a CRD: LIST and discovery probes answer 404.

        Like the real apiserver deleting a CRD, the objects are gone too and
        open watches for it end at once: each gets a 410 ERROR event and the
        stream closes, so the client learns that its position is gone instead
        of waiting out the read margin."""
        with self.lock:
            self.served.pop((group, plural), None)
            self.store.pop((group, plural), None)
            rid = (group, plural)
            line = json.dumps({"type": "ERROR",
                               "object": _status_body(410, "Expired",
                                                      "the resource is gone")}).encode()
            for w in self.watchers.get(rid, []):
                w.send(line)
                w.close()

    def _next_rv(self) -> str:
        self.rv += 1
        return str(self.rv)

    def put(self, group: str, plural: str, obj: dict) -> dict:
        """Add or change one object and deliver its event to open watches."""
        md = obj.setdefault("metadata", {})
        key = f"{md.get('namespace')}/{md['name']}" if md.get("namespace") else md["name"]
        with self.lock:
            rid = (group, plural)
            rv = self._next_rv()
            stored = json.loads(json.dumps(obj))   # the server owns its copy
            stored["metadata"]["resourceVersion"] = rv
            etype = "ADDED" if key not in self.store.get(rid, {}) else "MODIFIED"
            self.store.setdefault(rid, {})[key] = stored
            self._record_event(rid, etype, stored, rv, key)
        return stored

    def delete(self, group: str, plural: str, key: str) -> None:
        """Remove one object by its store key ("<ns>/<name>" or "<name>") and
        deliver the DELETED event."""
        with self.lock:
            rid = (group, plural)
            obj = self.store.get(rid, {}).pop(key, None)
            if obj is None:
                return
            rv = self._next_rv()
            obj = json.loads(json.dumps(obj))
            obj["metadata"]["resourceVersion"] = rv
            self._record_event(rid, "DELETED", obj, rv, key)

    def bookmark(self, group: str, plural: str) -> None:
        """Send a BOOKMARK with the resource's current resourceVersion."""
        with self.lock:
            rid = (group, plural)
            rv = str(self.rv)
            line = json.dumps({"type": "BOOKMARK",
                               "object": {"metadata": {"resourceVersion": rv}}}).encode()
            for w in self.watchers.get(rid, []):
                w.send(line)

    def error_event(self, group: str, plural: str, code: int = 410,
                    reason: str = "Expired") -> None:
        """An ERROR event on the open watch streams, as the real apiserver sends
        when the watched position is compacted away. Not buffered: a fresh watch
        starts before the compaction and must not see it."""
        with self.lock:
            rid = (group, plural)
            line = json.dumps({"type": "ERROR",
                               "object": _status_body(code, reason, "too old")}).encode()
            for w in self.watchers.get(rid, []):
                w.send(line)

    def set_stream_mode(self, group: str, plural: str, mode: str) -> None:
        with self.lock:
            self.stream_mode[(group, plural)] = mode

    # ----- internals ------------------------------------------------------

    def _record_event(self, rid: tuple[str, str], etype: str,
                      obj: dict, rv: str, key: str) -> None:
        """Buffer the event (for replay) and hand it to open watchers.

        Called with self.lock held; the ADDED/MODIFIED distinction here is only
        for the buffered stream — the informer treats both as an upsert."""
        line = json.dumps({"type": etype, "object": obj}).encode()
        history = self.events.setdefault(rid, deque(maxlen=EVENT_HISTORY))
        history.append((rv, line))
        for w in self.watchers.get(rid, []):
            w.send(line)

    def _count_watch_open(self, rid: tuple[str, str]) -> None:
        """One watch open attempt (called with the lock held)."""
        self.watch_opens += 1
        self.watch_opens_rid[rid] = self.watch_opens_rid.get(rid, 0) + 1

    def freeze_watch_cache(self, group: str, plural: str) -> None:
        """Serve this resource's resourceVersion=0 LISTs from a snapshot taken now.

        The real apiserver serves rv=0 reads from its watch cache, which can lag
        behind etcd: a read that goes to the watch cache may miss an object that
        was just written. The freeze pins that lag deterministically."""
        rid = (group, plural)
        with self.lock:
            self.frozen_rv0[rid] = (str(self.rv),
                                    list(self.store.get(rid, {}).values()))

    def _subscribe(self, rid: tuple[str, str], from_rv: str) -> _Watcher:
        """Register a watcher and replay everything newer than from_rv.

        Under the store lock, so no event can land between the replay and the
        registration — the same ordering the real apiserver guarantees. The
        open counter ticks here too, so a counted open implies registration."""
        w = _Watcher(rid[0] + "/" + rid[1])
        with self.lock:
            for rv, line in self.events.get(rid, []):
                if int(rv) > int(from_rv or "0"):
                    w.send(line)
            self.watchers.setdefault(rid, []).append(w)
            self._count_watch_open(rid)
        return w

    def _unsubscribe(self, rid: tuple[str, str], w: _Watcher) -> None:
        with self.lock:
            watchers = self.watchers.get(rid, [])
            if w in watchers:
                watchers.remove(w)
        w.close()


class _Handler(BaseHTTPRequestHandler):
    """One thread per connection; watch streams are pumped here."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass   # keep the test output clean

    # ----- helpers --------------------------------------------------------

    @property
    def fake(self) -> FakeApiServer:
        return self.server.fake   # type: ignore[attr-defined]

    def _send_json(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def _start_stream(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

    # ----- request routing ------------------------------------------------

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        query = urllib.parse.parse_qs(parsed.query)
        if parts and parts[0] == "apis" and len(parts) == 5:
            self._single(parts, query)
            return
        rid = self._resource_id(parts)
        if rid is None:
            self._send_json(404, _status_body(404, "NotFound", "unknown path"))
            return
        if query.get("watch", ["false"])[0].lower() == "true":
            # watches are counted separately (fake.watch_opens): the tests reason
            # about exact LIST numbers, and a watch is not a list
            self._watch(rid, parts, query)
        else:
            self.fake.counts[f"list {rid[0]}/{rid[1]}"] = \
                self.fake.counts.get(f"list {rid[0]}/{rid[1]}", 0) + 1
            self._list(rid, parts, query)

    def _single(self, parts: list[str], query: dict[str, list[str]]) -> None:
        """GET of one named object (the write path's read-back)."""
        rid = (parts[1], parts[3])
        version, name = parts[2], parts[4]
        with self.fake.lock:
            if version not in self.fake.served.get(rid, set()):
                self._send_json(404, _status_body(404, "NotFound", "not served"))
                return
            for key, obj in self.fake.store.get(rid, {}).items():
                if key.split("/", 1)[-1] == name:
                    self._send_json(200, obj)
                    return
        self._send_json(404, _status_body(404, "NotFound", "not found"))

    def do_POST(self):
        parts = [p for p in urllib.parse.urlparse(self.path).path.split("/") if p]
        if parts[:4] == ["apis", "authorization.k8s.io", "v1", "subjectaccessreviews"]:
            self._subject_access_review()
            return
        self._write("create")

    def _subject_access_review(self) -> None:
        """One SubjectAccessReview: answered by fake.sar_decide (default: refused).
        The request body is echoed back like the real apiserver does — the typed
        client validates the answer into a full V1SubjectAccessReview."""
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        decide = self.fake.sar_decide
        allowed = bool(decide(body)) if decide else False
        body.setdefault("apiVersion", "authorization.k8s.io/v1")
        body.setdefault("kind", "SubjectAccessReview")
        body["status"] = {"allowed": allowed}
        self._send_json(201, body)

    def do_PUT(self):
        self._write("replace")

    def do_DELETE(self):
        parts = [p for p in urllib.parse.urlparse(self.path).path.split("/") if p]
        rid, name = self._resource_and_name(parts)
        if rid is None or name is None:
            self._send_json(404, _status_body(404, "NotFound", "unknown path"))
            return
        with self.fake.lock:
            # the store keys namespaced objects "<ns>/<name>"
            ns = self._single_ns(rid, name)
            key = f"{ns}/{name}" if ns else name
            obj = self.fake.store.get(rid, {}).get(key)
            if obj is None:
                self._send_json(404, _status_body(404, "NotFound", "not found"))
                return
            self.fake.delete(rid[0], rid[1], key)
        self._send_json(200, _status_body(200, "Success", "deleted"))

    # ----- list / watch ---------------------------------------------------

    def _resource_id(self, parts: list[str]) -> tuple[str, str] | None:
        """(group, plural) of a collection path, or None for unknown shapes."""
        if parts[0] == "apis":
            if len(parts) == 6 and parts[3] == "namespaces":
                return parts[1], parts[5]   # namespaced collection
            if len(parts) >= 4:
                return parts[1], parts[3]
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "v1":
            return "", parts[2]
        return None

    def _resource_and_name(self, parts: list[str]) -> tuple[tuple[str, str], str] | None:
        if parts[0] != "apis":
            return None
        if len(parts) == 7 and parts[3] == "namespaces":
            return (parts[1], parts[5]), parts[6]
        if len(parts) == 5:
            return (parts[1], parts[3]), parts[4]
        return None

    def _single_ns(self, rid: tuple[str, str], name: str) -> str | None:
        """The namespace of a single-object write, read from the stored object."""
        for key in self.fake.store.get(rid, {}):
            if key.split("/", 1)[-1] == name and "/" in key:
                return key.split("/", 1)[0]
        return None

    def _list(self, rid: tuple[str, str], parts: list[str],
              query: dict[str, list[str]]) -> None:
        version = parts[2] if parts[0] == "apis" else "v1"
        fake = self.fake
        with fake.lock:
            status = fake.list_status.get(rid)
            if status is not None:
                self._send_json(status, _status_body(status, "Failure", "injected"))
                return
            # page_status models an apiserver that fails big paged reads while small
            # ones (the informer's discovery probe, limit=1) still succeed
            try:
                asked_limit = int(query.get("limit", ["0"])[0])
            except ValueError:
                asked_limit = 0
            page_status = fake.page_status.get(rid)
            if page_status is not None and asked_limit > 1:
                self._send_json(page_status, _status_body(page_status, "Failure", "injected page"))
                return
            if parts[0] == "apis" and version not in fake.served.get(rid, set()):
                self._send_json(404, _status_body(404, "NotFound", "not served"))
                return
            items = list(fake.store.get(rid, {}).values())
            # how the read was served, for tests that reason about exactness:
            # resourceVersion=0 is a watch-cache read; a read without it is exact.
            # The discovery probe (limit=1) is neither, and a paged read counts
            # once per request, not once per logical read.
            if query.get("resourceVersion", [None])[0] == "0":
                fake.counts[f"list rv0 {rid[0]}/{rid[1]}"] = \
                    fake.counts.get(f"list rv0 {rid[0]}/{rid[1]}", 0) + 1
            elif asked_limit != 1:
                fake.counts[f"list exact {rid[0]}/{rid[1]}"] = \
                    fake.counts.get(f"list exact {rid[0]}/{rid[1]}", 0) + 1
            # a `continue` token reads a frozen snapshot, like the real apiserver
            token = query.get("continue", [None])[0]
            if token:
                # the offset rides in the token after the last colon; the snapshot
                # itself lives under the base token issued on the first page
                snap = fake.snapshots.get(token.rsplit(":", 1)[0])
                if snap is None:
                    self._send_json(410, _status_body(410, "Expired", "unknown continue"))
                    return
                snap_rv, snap_items = snap
            else:
                frozen = fake.frozen_rv0.get(rid)
                if frozen is not None and query.get("resourceVersion", [None])[0] == "0":
                    # the resource's watch cache is frozen: rv=0 reads see the
                    # state at freeze time, writes after it are not in the answer
                    snap_rv, snap_items = frozen
                else:
                    snap_rv, snap_items = str(fake.rv), items
            try:
                # no limit in the request: everything at once, like the real
                # apiserver answers an unpaginated list
                limit = int(query.get("limit", ["0"])[0])
            except ValueError:
                limit = 0
            limit = limit or len(snap_items)
            offset = 0
            if token and ":" in token:
                offset = int(token.rsplit(":", 1)[1])
            page = snap_items[offset:offset + limit]
            has_more = offset + limit < len(snap_items)
            if has_more:
                fake.snap_seq += 1
                # the snapshot content stays under the first token; the offset rides along
                base = token or f"snap{fake.snap_seq}"
                fake.snapshots.setdefault(base, (snap_rv, snap_items))
                cont = f"{base}:{offset + limit}"
            else:
                cont = ""
        body = {"apiVersion": "v1", "kind": "List",
                "metadata": {"resourceVersion": snap_rv,
                             **({"continue": cont} if cont else {})},
                "items": page}
        self._send_json(200, body)

    def _watch(self, rid: tuple[str, str], parts: list[str],
               query: dict[str, list[str]]) -> None:
        fake = self.fake
        watcher = None
        with fake.lock:
            status = fake.watch_status.get(rid)
            if status is not None:
                # every watch request counts as an open attempt, refused ones
                # included: a test that counts attempts must see them all
                fake._count_watch_open(rid)
                self._send_json(status, _status_body(status, "Gone", "too old"))
                return
            if parts[0] == "apis" and parts[2] not in fake.served.get(rid, set()):
                # a real apiserver refuses a watch for a deleted CRD with 404
                # instead of opening a stream that stays silent forever; without
                # this, an open that races `unserve` (before the test can set
                # watch_status) would park the informer until its read margin
                fake._count_watch_open(rid)
                self._send_json(404, _status_body(404, "NotFound", "not served"))
                return
            if fake.watch_allowed.get(rid, True) is False:
                fake._count_watch_open(rid)
                self._send_json(403, _status_body(403, "Forbidden", "watch not allowed"))
                return
            mode = fake.stream_mode.get(rid, "events")
            if mode != "events":
                # silence/garbage/cut never reach _subscribe; count them here so
                # every accepted stream is counted exactly once
                fake._count_watch_open(rid)
            else:
                # the served check above and the registration are one atomic
                # step: an `unserve` either lands before it (this open is
                # refused with 404) or after it (the watcher is registered, so
                # it receives the 410 ERROR event). Between the two, the stream
                # could open on a resource that is already gone and then stay
                # silent until the client's read margin.
                from_rv = query.get("resourceVersion", ["0"])[0]
                watcher = fake._subscribe(rid, from_rv)
        try:
            self._start_stream()
        except (BrokenPipeError, ConnectionResetError):
            if watcher is not None:
                fake._unsubscribe(rid, watcher)
            return
        if mode == "silence":
            # 200 with a stream that never says anything: only the client's read
            # timeout (timeout_seconds + margin) can end this
            self._park()
            return
        if mode == "garbage":
            # bytes that are not a JSON object, inside a 200 stream
            try:
                self._chunk(b"this is not json\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
            self._park()
            return
        if mode == "cut":
            # half of an event line, then the connection dies without a
            # terminating chunk: the client must not apply the half event
            try:
                self._chunk(b'{"type":"ADDED","object":{"kind":"Gateway","met')
            except (BrokenPipeError, ConnectionResetError):
                pass
            self.close_connection = True
            return
        try:
            while not fake._stopping:
                for item in watcher.drain(0.5):
                    if item is None:
                        return
                    # a real apiserver streams newline-terminated JSON events; the
                    # \r\n below is chunk framing, which the client's chunked
                    # decoder strips, so the newline must live in the payload
                    self._chunk(item + b"\n")
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            fake._unsubscribe(rid, watcher)
            self.close_connection = True

    def _park(self) -> None:
        """Hold the connection open, sending nothing, until the client leaves."""
        try:
            while not self.fake._stopping:
                time.sleep(0.2)
                # a client that went away makes the next write (or the socket
                # state) fail; detect it cheaply instead of busy-writing
                if self.connection.fileno() == -1:
                    return
        except OSError:
            pass
        finally:
            self.close_connection = True

    # ----- writes ---------------------------------------------------------

    def _write(self, action: str) -> None:
        parts = [p for p in urllib.parse.urlparse(self.path).path.split("/") if p]
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        body = json.loads(raw or b"{}")
        md = body.setdefault("metadata", {})
        if action == "create":
            # POST on the collection: the name rides in the body, not the URL
            rid = self._resource_id(parts)
            name = md.get("name")
            if rid is None or not name:
                self._send_json(404, _status_body(404, "NotFound", "unknown path"))
                return
        else:
            rid_name = self._resource_and_name(parts)
            if rid_name is None:
                self._send_json(404, _status_body(404, "NotFound", "unknown path"))
                return
            rid, name = rid_name
            md["name"] = name
        group, plural = rid
        with self.fake.lock:
            version = parts[2]
            if version not in self.fake.served.get(rid, set()):
                self._send_json(404, _status_body(404, "NotFound", "not served"))
                return
            key = f"{md.get('namespace')}/{name}" if md.get("namespace") else name
            existing = self.fake.store.get(rid, {}).get(key)
            if action == "create":
                if existing is not None:
                    self._send_json(409, _status_body(409, "AlreadyExists", "exists"))
                    return
            else:   # replace carries the client's resourceVersion like a real server
                if existing is not None and md.get("resourceVersion") != \
                        existing["metadata"].get("resourceVersion"):
                    self._send_json(409, _status_body(409, "Conflict", "rv mismatch"))
                    return
            stored = self.fake.put(group, plural, body)
        self._send_json(200 if action == "replace" else 201, stored)
