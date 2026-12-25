#!/usr/bin/env python
"""Benchmark the dashboard API against the fake cluster in bigcluster.py.

Runs the app under uvicorn (thread, 127.0.0.1, ephemeral port) and measures, per
API route and per AUTH_VISIBILITY mode:

- first call (right after the fake cluster's cache was invalidated) vs cached call,
  wall time and response bytes (no tracemalloc in this pass: it would inflate times);
- server-side memory in a separate tracemalloc pass (peak allocations above the
  baseline during the request, first and cached call);
- ten concurrent clients with fifty rotating users for the heaviest routes
  (p50/p95/max, requests per second), after a warmup so per-user visibility
  decisions are not measured as route time;
- the cold visibility decision (first /api/me of a new user) in review modes.

Not measured here (see the report): a real cluster's apiserver latency, JSON
deserialization cost on the kube client, and the browser (no Chromium on the
machine that ran this).

Results go to <out>/results-<mode>.json and a combined <out>/summary.md.
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import platform
import sys
import threading
import time
import tracemalloc
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "code"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "benchmarks"))

import uvicorn  # noqa: E402
from app import create_app  # noqa: E402
from bigcluster import USER_COUNT, BigKube, static_groups_env  # noqa: E402
from fakes import AUDIENCE, ISSUER, JWKS_URL, FakeJwks, Signer  # noqa: E402
from settings import Settings  # noqa: E402

# Every measured route: (label, method, path). The paths use objects that exist in
# the fake cluster (ns-007 holds gw-7, route-7, svc-7 and its policies).
ROUTES = [
    ("GET /api/health", "GET", "/api/health"),
    ("GET /api/me", "GET", "/api/me"),
    ("GET /api/context", "GET", "/api/context"),
    ("GET /api/namespaces", "GET", "/api/namespaces"),
    ("GET /api/namespaces/all", "GET", "/api/namespaces/all"),
    ("GET /api/services?namespace=ns-007", "GET", "/api/services?namespace=ns-007"),
    ("GET /api/gatewayclasses", "GET", "/api/gatewayclasses"),
    ("GET /api/gateways", "GET", "/api/gateways"),
    ("GET /api/gateways?namespace=ns-007", "GET", "/api/gateways?namespace=ns-007"),
    ("GET /api/routes", "GET", "/api/routes"),
    ("GET /api/routes?namespace=ns-007", "GET", "/api/routes?namespace=ns-007"),
    ("GET /api/overview", "GET", "/api/overview"),
    ("GET /api/overview?namespace=ns-007", "GET", "/api/overview?namespace=ns-007"),
    ("GET /api/graph", "GET", "/api/graph"),
    ("GET /api/trace", "GET", "/api/trace?host=app7.team7.example&path=/svc-7/r0"),
    ("GET /api/conflicts", "GET", "/api/conflicts"),
    ("GET /api/object route", "GET", "/api/object?kind=HTTPRoute&namespace=ns-007&name=route-7"),
    ("GET /api/object gateway", "GET", "/api/object?kind=Gateway&namespace=ns-007&name=gw-7"),
    ("GET /api/metrics/check", "GET", "/api/metrics/check"),
    ("GET /api/metrics/route", "GET", "/api/metrics/route?namespace=ns-007&name=route-7"),
    ("GET /api/metrics/routes", "GET", "/api/metrics/routes"),
    ("GET /api/policies", "GET", "/api/policies"),
    ("GET /api/related gateway", "GET", "/api/related?kind=Gateway&namespace=ns-007&name=gw-7"),
    ("GET /api/related route", "GET",
     "/api/related?kind=HTTPRoute&namespace=ns-007&name=route-7"),
    ("GET /api/ai/routes", "GET", "/api/ai/routes"),
    ("GET /api/providers", "GET", "/api/providers"),
    ("GET /api/index", "GET", "/api/index"),
    ("GET /api/capabilities", "GET", "/api/capabilities"),
    ("GET /api/diagnostics", "GET", "/api/diagnostics"),
    ("GET / (SPA shell)", "GET", "/"),
    ("POST /api/refresh", "POST", "/api/refresh"),
]

# The routes the ten concurrent clients hammer.
CONC_LABELS = {"GET /api/me", "GET /api/routes", "GET /api/overview",
               "GET /api/graph", "GET /api/gateways", "GET /api/index"}

MODES = {
    "all": {"AUTH_VISIBILITY": "all"},
    "static": {"AUTH_VISIBILITY": "static",
               "AUTH_VISIBILITY_STATIC_GROUPS": static_groups_env()},
    "review5": {"AUTH_VISIBILITY": "access-review"},
    "review200": {"AUTH_VISIBILITY": "access-review"},
}
JWT_ENV = {"AUTH_ENABLED": "true", "AUTH_MODE": "jwt", "AUTH_JWT_JWKS_URL": JWKS_URL,
           "AUTH_JWT_ISSUER": ISSUER, "AUTH_JWT_AUDIENCE": AUDIENCE}


def machine_info() -> dict:
    cpu_model = ""
    with open("/proc/cpuinfo") as fh:
        for line in fh:
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    mem_kb = 0
    with open("/proc/meminfo") as fh:
        for line in fh:
            if line.startswith("MemTotal"):
                mem_kb = int(line.split()[1])
                break
    return {"platform": platform.platform(), "python": platform.python_version(),
            "cpus": os.cpu_count(), "cpuModel": cpu_model,
            "memGB": round(mem_kb / 1024 / 1024, 1)}


def rss_mb() -> float:
    with open("/proc/self/statm") as fh:
        pages = int(fh.read().split()[1])
    return pages * os.sysconf("SC_PAGE_SIZE") / 1024 / 1024


class Server:
    """The app under uvicorn in a daemon thread; port known after start."""

    def __init__(self, settings: Settings, kube: BigKube, jwks: FakeJwks) -> None:
        app = create_app(settings, kube_factory=lambda: kube, jwks_fetcher=jwks)
        config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning",
                                access_log=False)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 60
        while not self.server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        if not self.server.started:
            raise RuntimeError("uvicorn did not start")
        sock = self.server.servers[0].sockets[0]
        self.host, self.port = sock.getsockname()[0], sock.getsockname()[1]

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=30)


class Client:
    """One keep-alive HTTP connection; thread-confined."""

    def __init__(self, host: str, port: int) -> None:
        self.host, self.port = host, port
        self.conn = HTTPConnection(host, port, timeout=300)

    def call(self, method: str, path: str, token: str) -> tuple[int, bytes, float]:
        headers = {"Authorization": f"Bearer {token}"}
        for attempt in (0, 1):
            try:
                t0 = time.perf_counter()
                self.conn.request(method, path, headers=headers)
                resp = self.conn.getresponse()
                body = resp.read()
                dt = (time.perf_counter() - t0) * 1000
                return resp.status, body, dt
            except Exception:
                self.conn.close()
                self.conn = HTTPConnection(self.host, self.port, timeout=300)
                if attempt:
                    raise
        raise RuntimeError("unreachable")

    def close(self) -> None:
        self.conn.close()


def pctl(values: list[float], q: float) -> float:
    data = sorted(values)
    idx = min(len(data) - 1, max(0, round(q * (len(data) - 1))))
    return data[idx]


class Bench:
    def __init__(self, mode: str, review_latency: float, out: Path) -> None:
        self.mode = mode
        self.out = out
        self.signer = Signer("ec", "k1")
        self.jwks = FakeJwks(self.signer)
        self.kube = BigKube(cache_ttl=5.0, review_latency=review_latency)
        env = {**JWT_ENV, **MODES[mode]}
        settings = Settings.from_env(env)
        self.server = Server(settings, self.kube, self.jwks)
        self.tokens = [self.signer.token(claims={"sub": f"user-{i:02d}",
                                                 "preferred_username": f"user-{i:02d}",
                                                 "groups": [f"team-{i:02d}"]})
                       for i in range(USER_COUNT)]
        self.results: dict = {"mode": mode, "reviewLatencyMs": review_latency * 1000,
                              "machine": machine_info(), "routes": {}}

    # -- passes --------------------------------------------------------------

    def cold_decision(self) -> dict:
        """First /api/me of a brand-new user = the cold visibility decision cost."""
        extra = self.signer.token(claims={"sub": f"user-new-{time.monotonic_ns()}",
                                          "preferred_username": "user-cold",
                                          "groups": [f"team-{USER_COUNT - 1:02d}"]})
        c = Client(self.server.host, self.server.port)
        try:
            _, body, ms = c.call("GET", "/api/me", extra)
            return {"coldDecisionMs": round(ms, 1), "coldDecisionBytes": len(body)}
        finally:
            c.close()

    def timing_pass(self) -> None:
        rows = self.results["routes"]
        c = Client(self.server.host, self.server.port)
        try:
            for label, method, path in ROUTES:
                row: dict = {}
                # first call: invalidate first, so caches and the conflicts memo are cold
                self.kube.invalidate()
                status, body, first_ms = c.call(method, path, self.tokens[0])
                row["status"] = status
                row["firstMs"] = round(first_ms, 1)
                row["bytes"] = len(body)
                # cached call: everything warm
                status2, _, cached_ms = c.call(method, path, self.tokens[0])
                row["cachedMs"] = round(cached_ms, 1)
                if status2 != status:
                    row["status2"] = status2
                rows[label] = row
                print(f"  {label}: first {first_ms:8.1f} ms  cached {cached_ms:8.1f} ms  "
                      f"{len(body):9,d} B  [{status}]", flush=True)
        finally:
            c.close()

    def memory_pass(self) -> None:
        """Peak server-side allocations above the baseline, per request (tracemalloc)."""
        rows = self.results["routes"]
        c = Client(self.server.host, self.server.port)
        try:
            tracemalloc.start()
            for label, method, path in ROUTES:
                self.kube.invalidate()
                gc.collect()
                tracemalloc.reset_peak()
                base = tracemalloc.get_traced_memory()[0]
                c.call(method, path, self.tokens[0])
                first_peak = (tracemalloc.get_traced_memory()[1] - base) / 1024 / 1024
                gc.collect()
                tracemalloc.reset_peak()
                base = tracemalloc.get_traced_memory()[0]
                c.call(method, path, self.tokens[0])
                cached_peak = (tracemalloc.get_traced_memory()[1] - base) / 1024 / 1024
                rows[label]["firstPeakMB"] = round(first_peak, 1)
                rows[label]["cachedPeakMB"] = round(cached_peak, 1)
                print(f"  {label}: peak {first_peak:7.1f} / {cached_peak:7.1f} MB", flush=True)
            tracemalloc.stop()
        finally:
            c.close()

    def warm_decisions(self) -> float:
        """Compute every user's visibility decision (10 clients at a time); returns wall s."""
        t0 = time.perf_counter()
        barrier = threading.Barrier(10)

        def worker(n: int) -> None:
            c = Client(self.server.host, self.server.port)
            barrier.wait()
            try:
                for i in range(n, USER_COUNT, 10):
                    status, _, _ = c.call("GET", "/api/me", self.tokens[i])
                    if status != 200:
                        raise RuntimeError(f"/api/me for user {i}: status {status}")
            finally:
                c.close()

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return time.perf_counter() - t0

    def concurrency(self) -> None:
        rows = self.results["routes"]
        for label, method, path in ROUTES:
            if label not in CONC_LABELS:
                continue
            latencies: list[float] = []
            lock = threading.Lock()
            barrier = threading.Barrier(10)

            def worker(n: int, method=method, path=path, lock=lock,
                       barrier=barrier, latencies=latencies) -> None:   # bound: ruff B023
                c = Client(self.server.host, self.server.port)
                barrier.wait()
                mine: list[float] = []
                try:
                    for r in range(20):
                        token = self.tokens[(n * 7 + r) % USER_COUNT]
                        _, _, ms = c.call(method, path, token)
                        mine.append(ms)
                finally:
                    c.close()
                    with lock:
                        latencies.extend(mine)

            t0 = time.perf_counter()
            threads = [threading.Thread(target=worker, args=(n,)) for n in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            wall = time.perf_counter() - t0
            rows[label].update({
                "concWallS": round(wall, 2), "concReqS": round(len(latencies) / wall, 1),
                "concP50Ms": round(pctl(latencies, 0.50), 1),
                "concP95Ms": round(pctl(latencies, 0.95), 1),
                "concMaxMs": round(max(latencies), 1)})
            print(f"  {label}: 10x20 req in {wall:.2f} s "
                  f"({len(latencies) / wall:.0f} req/s, p95 {pctl(latencies, 0.95):.0f} ms)",
                  flush=True)

    # -- driver ----------------------------------------------------------------

    def run(self) -> None:
        print(f"== mode {self.mode} ==", flush=True)
        if MODES[self.mode].get("AUTH_VISIBILITY") == "access-review":
            cold = self.cold_decision()
            self.results.update(cold)
            print(f"  cold decision (first /api/me of a new user): {cold['coldDecisionMs']} ms",
                  flush=True)
        self.timing_pass()
        self.memory_pass()
        if MODES[self.mode].get("AUTH_VISIBILITY") == "access-review":
            warm_s = self.warm_decisions()
            self.results["decisionWarmupS"] = round(warm_s, 1)
            print(f"  decision warmup for all {USER_COUNT} users: {warm_s:.1f} s", flush=True)
        self.concurrency()
        self.results["rssMB"] = round(rss_mb(), 1)
        self.out.mkdir(parents=True, exist_ok=True)
        path = self.out / f"results-{self.mode}.json"
        path.write_text(json.dumps(self.results, indent=1))
        self.server.stop()
        print(f"  results: {path}", flush=True)


def summary(out: Path) -> None:
    lines = ["# Benchmark summary (fake cluster: 300 ns, 200 GW, 5,000 routes x3 rules, "
             "5,000 svc, 2,000 policies)", ""]
    files = sorted(out.glob("results-*.json"))
    machines = {json.dumps(json.loads(f.read_text())["machine"]) for f in files}
    for m in sorted(machines):
        lines += [f"- machine: {m}", ""]
    for f in files:
        data = json.loads(f.read_text())
        lines += [f"## AUTH_VISIBILITY={data['mode']} (review {data['reviewLatencyMs']:.0f} ms)",
                  ""]
        if "coldDecisionMs" in data:
            lines += [f"- cold visibility decision (new user, first /api/me): "
                      f"{data['coldDecisionMs']} ms; warmup all {USER_COUNT} users: "
                      f"{data.get('decisionWarmupS')} s", ""]
        lines += ["| route | first ms | cached ms | bytes | peak MB first/cached | "
                  "conc p50/p95 ms (req/s) |",
                  "|---|---:|---:|---:|---|---|"]
        for label, row in data["routes"].items():
            conc = (f"{row.get('concP50Ms', '-')}/{row.get('concP95Ms', '-')} "
                    f"({row.get('concReqS', '-')})")
            lines.append(f"| {label} | {row['firstMs']} | {row['cachedMs']} | "
                         f"{row['bytes']:,} | {row['firstPeakMB']}/{row['cachedPeakMB']} | "
                         f"{conc} |")
        lines += ["", f"- process RSS at end: {data.get('rssMB')} MB", ""]
    (out / "summary.md").write_text("\n".join(lines))
    print(f"summary: {out / 'summary.md'}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--modes", default="all,static,review5,review200")
    ap.add_argument("--out", default="bench-out")
    args = ap.parse_args()
    out = Path(args.out)
    for mode in args.modes.split(","):
        latency = 0.2 if mode == "review200" else 0.005
        Bench(mode, latency, out).run()
    summary(out)


if __name__ == "__main__":
    main()
