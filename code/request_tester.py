"""Request tester: which listener, route, rule and backend would answer a request.

A pure module over the view models of `model.py` (gateways from `gateway_view`, routes
from `route_view`, policies from `policy_view`) plus three plain lookups (namespace
labels, services, ready endpoint counts). It performs no I/O and sends no traffic: the
request is only described, and every Gateway, listener and route is judged against it.
Issue #18 (conflicting and shadowed routes, conflicts.py) reuses `hostname_intersection`,
`attach_static`, `static_rank` and `_epoch` from here.

Specification followed: Gateway API v1.7.0 (gateway-api.sigs.k8s.io, API specification,
`apis/v1` types of that tag), quoted where it matters:

* Listener `hostname`: HTTP/HTTPS listeners match the Host header; a missing hostname
  matches everything. A `*.` hostname is a suffix match on one or more labels
  (`*.example.com` matches `a.example.com` and `a.b.example.com`, not `example.com`).
* HTTPRouteSpec `hostnames`: the port in the Host header is ignored; a route attaches
  to a listener only if at least one hostname intersects the listener's; route hostnames
  that do not intersect are ignored; with no intersection the route is not Accepted.
  Precedence between routes with intersecting hostnames goes to the largest number of
  characters in a matching non-wildcard hostname, then in a matching hostname (judged
  here on the original route hostnames, the extended
  `GatewayRouteHostnameIntersectionPrecedence` behaviour).
* HTTPRouteRule `matches` precedence, "across all rules specified on applicable
  Routes": Exact path, then Prefix path with the largest number of characters, method
  match, largest number of header matches, largest number of query param matches;
  then the oldest Route by creationTimestamp, then `{namespace}/{name}` alphabetical;
  within one Route the first matching rule (list order). A request with no matching
  rule gets a 404.
* GRPCRouteRule precedence: characters in a matching non-wildcard hostname, in a
  matching hostname, in the matching service, in the matching method, number of header
  matches; then route age and name as above.
* AllowedRoutes: `namespaces.from` All, Same (default), Selector or None; `kinds`
  defaults to what the listener protocol carries.
* Header names are case-insensitive and only the first entry with an equivalent name
  counts; query param names are exact and the first value of a repeated param is used.

Where the specification leaves a choice, the choice is made here and named in a comment
(search for "Choice:"). `RegularExpression` matches are implementation-specific, so they
are evaluated with a bounded engine (see `evaluate_regexes`) and every verdict that
depends on one is marked `approximate`.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import parse_qsl

from model import gateway_parent_refs

SPEC_VERSION = "v1.7.0"

# ---------------------------------------------------------------------------
# Limits. The endpoint refuses anything above them (400), the matcher enforces them again.
# ---------------------------------------------------------------------------
MAX_HOST = 253
MAX_PATH = 2048
MAX_HEADERS = 20
MAX_HEADER_NAME = 100
MAX_HEADER_VALUE = 1024
MAX_QUERY_PARAMS = 100
MAX_REGEX_PATTERN = 512        # longer patterns are not evaluated
MAX_REGEX_JOBS = 200           # (pattern, text) pairs per trace; the rest is not evaluated
REGEX_ITEM_TIMEOUT = 0.1       # seconds per pair (SIGALRM inside the sandbox process)
REGEX_TOTAL_TIMEOUT = 1.5      # seconds for the whole sandbox process (hard kill)
MAX_ROUTES_PER_GATEWAY = 500   # routes listed per Gateway; the rest is only counted

HTTP_METHODS = ("GET", "HEAD", "POST", "PUT", "DELETE", "CONNECT", "OPTIONS", "TRACE", "PATCH")
GATEWAY_GROUP = "gateway.networking.k8s.io"

_HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?\.?(:[0-9]{1,5})?$")
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~\-]{1,100}$")
_HEADER_VALUE_RE = re.compile(r"^[\x20-\x7e]{0,1024}$")
_PATH_RE = re.compile(r"^/[\x21-\x22\x24-\x7e]{0,2047}$")  # printable, no space, no "#"
_GRPC_PATH_RE = re.compile(r"^/([^/?]+)/([^/?]+)$")


class RequestError(ValueError):
    """The request description is invalid; `param` names the offending parameter."""

    def __init__(self, param: str) -> None:
        super().__init__(param)
        self.param = param


# ---------------------------------------------------------------------------
# The request
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Request:
    host: str
    path: str = "/"
    method: str = "GET"
    scheme: str = "http"
    port: int | None = None
    headers: tuple[tuple[str, str], ...] = ()
    query: tuple[tuple[str, str], ...] = ()

    @property
    def header_map(self) -> dict[str, str]:
        """Lowercased name -> value. A repeated header is joined with ", " (RFC 7230 3.2.2)."""
        out: dict[str, str] = {}
        for name, value in self.headers:
            key = name.lower()
            out[key] = f"{out[key]}, {value}" if key in out else value
        return out

    @property
    def query_map(self) -> dict[str, str]:
        """Name -> FIRST value (the specification recommends matching the first value)."""
        out: dict[str, str] = {}
        for name, value in self.query:
            out.setdefault(name, value)
        return out

    @property
    def is_grpc(self) -> bool:
        return self.header_map.get("content-type", "").lower().startswith("application/grpc")

    def describe(self) -> dict:
        return {"host": self.host, "path": self.path, "query": [list(q) for q in self.query],
                "method": self.method, "scheme": self.scheme, "port": self.port,
                "headers": [list(h) for h in self.headers], "grpc": self.is_grpc}


def parse_request(host: str | None, path: str | None = None, method: str | None = None,
                  scheme: str | None = None, port: int | str | None = None,
                  headers: Iterable[str] = ()) -> Request:
    """Validate and normalise the tester inputs. Raises `RequestError(param)`."""
    h = (host or "").strip()
    if not h or len(h) > MAX_HOST + 6 or not _HOST_RE.match(h):
        raise RequestError("host")
    h = h.lower()
    if ":" in h:  # the port in the Host header is ignored by the specification
        h = h.rsplit(":", 1)[0]
    h = h.rstrip(".")
    if not h or len(h) > MAX_HOST:
        raise RequestError("host")

    p = "/" if path in (None, "") else path
    if not _PATH_RE.match(p):
        raise RequestError("path")
    path_only, _, qs = p.partition("?")
    try:
        query = tuple(parse_qsl(qs, keep_blank_values=True, max_num_fields=MAX_QUERY_PARAMS))
    except ValueError:
        raise RequestError("path") from None

    m = (method or "GET").upper()
    if m not in HTTP_METHODS:
        raise RequestError("method")
    s = (scheme or "http").lower()
    if s not in ("http", "https"):
        raise RequestError("scheme")
    port_n: int | None = None
    if port not in (None, ""):
        try:
            port_n = int(port)
        except (TypeError, ValueError):
            raise RequestError("port") from None
        if not 1 <= port_n <= 65535:
            raise RequestError("port")

    hdrs = []
    for raw in headers:
        name, sep, value = raw.partition(":")
        name, value = name.strip(), value.strip()
        if not sep or not _HEADER_NAME_RE.match(name) or not _HEADER_VALUE_RE.match(value):
            raise RequestError("header")
        hdrs.append((name, value))
    if len(hdrs) > MAX_HEADERS:
        raise RequestError("header")
    return Request(host=h, path=path_only, method=m, scheme=s, port=port_n,
                   headers=tuple(hdrs), query=query)


# ---------------------------------------------------------------------------
# Hostnames (shared with issue #18)
# ---------------------------------------------------------------------------

def norm_host(value: str | None) -> str | None:
    if value is None:
        return None
    v = value.strip().lower().rstrip(".")
    return v or None


def host_matches(pattern: str | None, host: str) -> bool:
    """Does `host` match a listener or route hostname? None/empty matches everything.

    `*.example.com` is a suffix match on one or more labels: it does not match
    `example.com` itself.
    """
    pat = norm_host(pattern)
    if pat is None:
        return True
    host = host.lower().rstrip(".")
    if pat.startswith("*."):
        suffix = pat[1:]  # ".example.com"
        return host.endswith(suffix) and len(host) > len(suffix)
    return pat == host


def hostname_intersection(a: str | None, b: str | None) -> str | None:
    """The hostname both sides accept, or None when they do not intersect.

    None on one side means "any hostname", so the other side is the intersection. Two
    exact names intersect when equal; a wildcard and an exact name when the wildcard
    matches it; two wildcards when one is a suffix of the other (the longer wins).
    Returns "*" when both sides are "any".
    """
    x, y = norm_host(a), norm_host(b)
    if x is None and y is None:
        return "*"
    if x is None:
        return y
    if y is None:
        return x
    xw, yw = x.startswith("*."), y.startswith("*.")
    if not xw and not yw:
        return x if x == y else None
    if xw and not yw:
        return y if host_matches(x, y) else None
    if yw and not xw:
        return x if host_matches(y, x) else None
    if x == y:
        return x
    if x.endswith(y[1:]):
        return x
    if y.endswith(x[1:]):
        return y
    return None


def host_score(pattern: str | None) -> tuple[int, int]:
    """(characters in a non-wildcard hostname, characters in the hostname), larger wins."""
    pat = norm_host(pattern)
    if not pat:
        return (0, 0)
    return (0 if pat.startswith("*.") else len(pat), len(pat))


# ---------------------------------------------------------------------------
# Label selectors (allowedRoutes.namespaces.selector)
# ---------------------------------------------------------------------------

def selector_matches(selector: dict | None, labels: dict[str, str]) -> bool:
    """metav1.LabelSelector: matchLabels and matchExpressions are ANDed; empty matches all."""
    sel = selector or {}
    for k, v in (sel.get("matchLabels") or {}).items():
        if labels.get(k) != v:
            return False
    for expr in sel.get("matchExpressions") or []:
        key, op, values = expr.get("key"), expr.get("operator"), expr.get("values") or []
        present = key in labels
        if op == "In":
            ok = present and labels[key] in values
        elif op == "NotIn":
            ok = not present or labels[key] not in values
        elif op == "Exists":
            ok = present
        elif op == "DoesNotExist":
            ok = not present
        else:
            return False
        if not ok:
            return False
    return True


# ---------------------------------------------------------------------------
# Bounded regular-expression engine
# ---------------------------------------------------------------------------

RegexJob = tuple[str, str]  # (pattern, text)

_SANDBOX = r"""
import json, re, signal, sys
class _T(Exception):
    pass
def _alarm(*_):
    raise _T()
signal.signal(signal.SIGALRM, _alarm)
try:
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (4, 4))
except Exception:
    pass
for pat, text in json.load(sys.stdin):
    try:
        signal.setitimer(signal.ITIMER_REAL, __ITEM__)
        try:
            res = re.fullmatch(pat, text) is not None
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
    except BaseException:
        res = None
    sys.stdout.write(json.dumps(res) + "\n")
    sys.stdout.flush()
""".replace("__ITEM__", str(REGEX_ITEM_TIMEOUT))


def evaluate_regexes(jobs: list[RegexJob]) -> dict[RegexJob, bool | None]:
    """Evaluate (pattern, text) pairs with Python `re`, bounded.

    The engine is Python `re` (backtracking, full match), NOT the dialect of the data
    plane (RE2 for Envoy, POSIX or PCRE elsewhere), so every result is approximate. To
    survive catastrophic patterns that come from the cluster, all pairs run in ONE
    short-lived `python -I -S` child process: each pair has a 0.1 s timer, the process a
    hard 1.5 s limit and a CPU rlimit; nothing but the pairs goes in, only booleans come
    out. Patterns above 512 characters, pairs beyond 200 and anything that errors,
    times out or cannot run give `None` ("could not be evaluated").
    """
    out: dict[RegexJob, bool | None] = {}
    runnable: list[RegexJob] = []
    for job in dict.fromkeys(jobs):
        pat, text = job
        if len(pat) > MAX_REGEX_PATTERN or len(text) > MAX_PATH or len(runnable) >= MAX_REGEX_JOBS:
            out[job] = None
        else:
            runnable.append(job)
    if not runnable:
        return out
    results: list[bool | None] = []
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, data only via stdin
            [sys.executable, "-I", "-S", "-c", _SANDBOX],
            input=json.dumps(runnable), capture_output=True, text=True,
            timeout=REGEX_TOTAL_TIMEOUT, check=False, env={"PYTHONIOENCODING": "utf-8"})
        stdout = proc.stdout
    except subprocess.TimeoutExpired as exc:
        raw = exc.stdout
        stdout = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else (raw or "")
    except OSError:
        stdout = ""
    for line in stdout.splitlines():
        try:
            val = json.loads(line)
        except ValueError:
            break
        results.append(val if isinstance(val, bool) else None)
    for i, job in enumerate(runnable):
        out[job] = results[i] if i < len(results) else None
    return out


RegexEngine = Callable[[list[RegexJob]], dict[RegexJob, "bool | None"]]


class _Rx:
    """Two-pass regex helper: pass 1 records which pairs are needed, pass 2 answers them."""

    def __init__(self, results: dict[RegexJob, bool | None] | None = None) -> None:
        self.results = results
        self.jobs: dict[RegexJob, None] = {}

    def test(self, pattern: str, text: str) -> bool | None:
        job = (pattern, text)
        if self.results is None:
            self.jobs[job] = None
            return None
        return self.results.get(job)


# ---------------------------------------------------------------------------
# Rule matching
# ---------------------------------------------------------------------------

_PATH_RANK = {"Exact": 3, "RegularExpression": 2, "PathPrefix": 1}
_PATH_RANK_NAME = {3: "Exact", 2: "RegularExpression", 1: "PathPrefix", 0: "none"}


@dataclass
class MatchResult:
    ok: bool
    checks: list[dict] = field(default_factory=list)
    rank: tuple = ()
    regex: bool = False      # a RegularExpression decided (part of) this verdict
    unknown: bool = False    # a regex could not be evaluated

    def why_not(self) -> str:
        bad = [c["detail"] for c in self.checks if not c["ok"]]
        return "; ".join(bad) if bad else ""


def _check(what: str, ok: bool, detail: str) -> dict:
    return {"what": what, "ok": ok, "detail": detail}


def _prefix_matches(prefix: str, path: str) -> bool:
    """PathPrefix: element-by-element, case-sensitive, a trailing "/" in the value is ignored."""
    p = prefix.rstrip("/")
    return p == "" or path == p or path.startswith(p + "/")


def _kv_checks(kind: str, specs: list[dict], actual: dict[str, str], rx: _Rx,
               fold_names: bool) -> tuple[list[dict], int, bool, bool]:
    """Header / query param matches. Returns (checks, counted matches, regex used, unknown).

    Only the first entry with an equivalent name counts (case-insensitive for headers,
    exact for query params); later duplicates are ignored.
    """
    checks, seen, count, used, unknown = [], set(), 0, False, False
    for s in specs:
        name, want, mtype = s.get("name") or "", s.get("value") or "", s.get("type") or "Exact"
        key = name.lower() if fold_names else name
        if key in seen:
            checks.append(_check(kind, True, f"{kind} {name!r}: duplicate name ignored (first entry counts)"))
            continue
        seen.add(key)
        have = actual.get(key)
        if have is None:
            checks.append(_check(kind, False, f"{kind} {name!r} is not in the request"))
            continue
        if mtype == "RegularExpression":
            used = True
            res = rx.test(want, have)
            if res is None:
                unknown = True
                checks.append(_check(kind, False, f"{kind} {name!r}: regular expression {want!r} could not be evaluated"))
            elif res:
                count += 1
                checks.append(_check(kind, True, f"{kind} {name!r}={have!r} matches regular expression {want!r}"))
            else:
                checks.append(_check(kind, False, f"{kind} {name!r}={have!r} does not match regular expression {want!r}"))
        elif mtype == "Exact":
            if have == want:
                count += 1
                checks.append(_check(kind, True, f"{kind} {name!r}={want!r} matches"))
            else:
                checks.append(_check(kind, False, f"{kind} {name!r} is {have!r}, the rule needs {want!r}"))
        else:
            checks.append(_check(kind, False, f"{kind} {name!r}: unsupported match type {mtype!r}"))
    return checks, count, used, unknown


def match_http(spec: dict, req: Request, rx: _Rx) -> MatchResult:
    """One `HTTPRouteMatch` (path, method, headers, queryParams are ANDed) against the request.

    `rank` (larger wins): (path type, path length, method match, header matches, query matches).
    """
    checks: list[dict] = []
    used = unknown = False
    path = spec.get("path") or {"type": "PathPrefix", "value": "/"}
    ptype, pval = path.get("type") or "PathPrefix", path.get("value") or "/"
    p_ok, rank_t, rank_l = False, 0, 0
    if ptype == "Exact":
        p_ok, rank_t, rank_l = req.path == pval, 3, len(pval)
        checks.append(_check("path", p_ok, f"path Exact {pval!r} " + ("matches" if p_ok else f"does not match {req.path!r}")))
    elif ptype == "PathPrefix":
        p_ok, rank_t, rank_l = _prefix_matches(pval, req.path), 1, len(pval.rstrip("/") or "/")
        checks.append(_check("path", p_ok, f"path PathPrefix {pval!r} " + ("matches" if p_ok else f"does not match {req.path!r}")))
    elif ptype == "RegularExpression":
        used = True
        res = rx.test(pval, req.path)
        rank_t, rank_l = 2, len(pval)
        if res is None:
            unknown = True
            checks.append(_check("path", False, f"path regular expression {pval!r} could not be evaluated"))
        else:
            p_ok = res
            checks.append(_check("path", res, f"path regular expression {pval!r} " + ("matches" if res else f"does not match {req.path!r}")))
    else:
        checks.append(_check("path", False, f"path: unsupported match type {ptype!r}"))
    method = spec.get("method")
    m_ok = True
    if method:
        m_ok = method.upper() == req.method
        checks.append(_check("method", m_ok, f"method {method} " + ("matches" if m_ok else f"does not match the request method {req.method}")))
    h_checks, h_count, h_used, h_unk = _kv_checks("header", spec.get("headers") or [], req.header_map, rx, True)
    q_checks, q_count, q_used, q_unk = _kv_checks("query param", spec.get("queryParams") or [], req.query_map, rx, False)
    checks += h_checks + q_checks
    ok = p_ok and m_ok and all(c["ok"] for c in h_checks + q_checks)
    return MatchResult(ok, checks, (rank_t, rank_l, 1 if method else 0, h_count, q_count),
                       used or h_used or q_used, unknown or h_unk or q_unk)


def match_grpc(spec: dict, req: Request, rx: _Rx) -> MatchResult:
    """One `GRPCRouteMatch` (service/method and headers ANDed). The gRPC method is the path
    `/{service}/{method}`. `rank` (larger wins): (service chars, method chars, header matches)."""
    checks: list[dict] = []
    used = unknown = False
    parts = _GRPC_PATH_RE.match(req.path)
    meth = spec.get("method")
    ok_m, s_len, m_len = True, 0, 0
    if meth:
        if not parts:
            ok_m = False
            checks.append(_check("method", False, f"path {req.path!r} is not a gRPC method path (/service/method)"))
        else:
            svc, mth = parts.group(1), parts.group(2)
            want_s, want_m = meth.get("service") or "", meth.get("method") or ""
            mtype = meth.get("type") or "Exact"
            if mtype == "Exact":
                ok_m = (not want_s or want_s == svc) and (not want_m or want_m == mth)
                s_len, m_len = len(want_s), len(want_m)
                checks.append(_check("method", ok_m, f"gRPC {svc}/{mth} " + ("matches" if ok_m else f"does not match service {want_s!r} method {want_m!r}")))
            elif mtype == "RegularExpression":
                used = True
                rs = rx.test(want_s, svc) if want_s else True
                rm = rx.test(want_m, mth) if want_m else True
                if rs is None or rm is None:
                    unknown, ok_m = True, False
                    checks.append(_check("method", False, "gRPC method regular expression could not be evaluated"))
                else:
                    ok_m = rs and rm
                    s_len, m_len = len(want_s), len(want_m)
                    checks.append(_check("method", ok_m, f"gRPC {svc}/{mth} " + ("matches" if ok_m else f"does not match regular expression service {want_s!r} method {want_m!r}")))
            else:
                ok_m = False
                checks.append(_check("method", False, f"gRPC method: unsupported match type {mtype!r}"))
    h_checks, h_count, h_used, h_unk = _kv_checks("header", spec.get("headers") or [], req.header_map, rx, True)
    checks += h_checks
    ok = ok_m and all(c["ok"] for c in h_checks)
    return MatchResult(ok, checks, (s_len, m_len, h_count), used or h_used, unknown or h_unk)


# ---------------------------------------------------------------------------
# Listener and route attachment
# ---------------------------------------------------------------------------

def static_rank(spec: dict, grpc: bool = False) -> tuple:
    """The rank `match_http` / `match_grpc` give a match that matches, computed without a request.

    Used by the conflict finder (conflicts.py), which compares matches with each other.
    Header and query counts are the entries with a distinct name (later duplicates are
    ignored), as in `_kv_checks`.
    """
    def distinct(items: list[dict], fold: bool) -> int:
        return len({(i.get("name") or "").lower() if fold else (i.get("name") or "") for i in items or []})

    if grpc:
        meth = spec.get("method") or {}
        s_len, m_len = (len(meth.get("service") or ""), len(meth.get("method") or "")) if meth else (0, 0)
        return (s_len, m_len, distinct(spec.get("headers"), True))
    path = spec.get("path") or {"type": "PathPrefix", "value": "/"}
    ptype, pval = path.get("type") or "PathPrefix", path.get("value") or "/"
    if ptype == "Exact":
        rank_t, rank_l = 3, len(pval)
    elif ptype == "RegularExpression":
        rank_t, rank_l = 2, len(pval)
    else:
        rank_t, rank_l = 1, len(pval.rstrip("/") or "/")
    return (rank_t, rank_l, 1 if spec.get("method") else 0, distinct(spec.get("headers"), True),
            distinct(spec.get("queryParams"), False))


def _epoch(ts: str | None) -> float:
    if not ts:
        return float("inf")  # Choice: a route without a creation time ranks as the newest
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return float("inf")


def _listener_verdict(lst: dict, req: Request) -> tuple[bool, str, str]:
    """(candidate, code, reason) for one listener against the request's port/protocol/host."""
    proto = (lst.get("protocol") or "").upper()
    want = req.scheme.upper()
    if proto != want:
        return False, "protocol", f"listener protocol is {proto or 'unset'}; a {req.scheme} request needs {want}"
    if req.port is not None and lst.get("port") != req.port:
        return False, "port", f"listener port is {lst.get('port')}, the request is for port {req.port}"
    hn = lst.get("hostname")
    if hn and not host_matches(hn, req.host):
        return False, "hostname", f"listener hostname {hn} does not match host {req.host}"
    return True, "candidate", ("listener accepts this port, protocol and host"
                               + (f" (hostname {hn})" if hn else " (any hostname)"))


def _allowed_kinds(lst: dict) -> set[str]:
    kinds = lst.get("allowedKinds") or []
    if kinds:
        return {k["kind"] for k in kinds if k.get("group", GATEWAY_GROUP) == GATEWAY_GROUP}
    # Choice: HTTP and HTTPS listeners carry HTTPRoute and GRPCRoute when `kinds` is unset.
    return {"HTTPRoute", "GRPCRoute"} if (lst.get("protocol") or "").upper() in ("HTTP", "HTTPS") else set()


def _namespace_verdict(gw: dict, lst: dict, route: dict,
                       ns_labels: dict[str, dict[str, str]] | None) -> tuple[bool, str, bool]:
    """(allowed, reason, approximate) for `allowedRoutes.namespaces`."""
    ns = lst.get("allowedRoutes") or {}
    frm = ns.get("from") or "Same"
    rns = route.get("namespace")
    if frm == "All":
        return True, "listener allows routes from all namespaces", False
    if frm == "None":
        return False, "listener allows no routes (allowedRoutes.namespaces.from is None)", False
    if frm == "Same":
        ok = rns == gw.get("namespace")
        return ok, (f"route is in the Gateway's namespace {rns}" if ok else
                    f"listener allows only the Gateway's namespace ({gw.get('namespace')}); the route is in {rns}"), False
    if frm == "Selector":
        approx = False
        if ns_labels is not None and rns in ns_labels:
            labels = ns_labels[rns]
        else:
            labels, approx = {"kubernetes.io/metadata.name": rns}, True
        ok = selector_matches(ns.get("selector"), labels)
        note = " (namespace labels are not readable: only kubernetes.io/metadata.name was known)" if approx else ""
        return ok, (f"namespace {rns} matches the listener's namespace selector" if ok else
                    f"namespace {rns} does not match the listener's namespace selector") + note, approx
    return False, f"unsupported allowedRoutes.namespaces.from {frm!r}", False


@dataclass
class _Attach:
    listener: dict
    rank: int
    code: str
    reason: str
    hostnames: list[str] = field(default_factory=list)  # route hostnames that matched the request
    approximate: bool = False


def _attempt(gw: dict, lst: dict, cand: tuple[bool, str, str], route: dict, pref: dict, req: Request,
             ns_labels: dict[str, dict[str, str]] | None) -> _Attach:
    """Try to attach `route` to `lst` through parentRef `pref`; rank 7 = attached."""
    ok, _code, why = cand
    if not ok:
        return _Attach(lst, 0, "listener_rejected", f"listener {lst.get('name')}: {why}")
    static = attach_static(gw, lst, route, pref, ns_labels)
    if static.rank != 7 or not static.hostnames:
        return static  # rejected earlier, or the route has no hostnames and takes the listener's
    matching = [h for h in static.hostnames if host_matches(h, req.host)]
    if not matching:
        return _Attach(lst, 6, "host_not_matching",
                       f"host {req.host} matches none of the route hostnames ({', '.join(static.hostnames)})",
                       approximate=static.approximate)
    return _Attach(lst, 7, "attached", f"hostname {', '.join(matching)} intersects the listener; {static.reason}",
                   matching, static.approximate)


def attach_static(gw: dict, lst: dict, route: dict, pref: dict,
                  ns_labels: dict[str, dict[str, str]] | None) -> _Attach:
    """The request-independent part of attachment, shared with the conflict finder (conflicts.py).

    Rank 7 means attached: `hostnames` then holds the route hostnames that intersect the
    listener's (empty when the route has no hostnames and takes the listener's), and `reason`
    holds the namespace verdict. Ranks 1 to 5 are the first failed step, as in `_attempt`.
    """
    section = pref.get("sectionName")
    if section and section != lst.get("name"):
        return _Attach(lst, 1, "section_mismatch", f"parentRef sectionName {section!r} selects another listener than {lst.get('name')!r}")
    pport = pref.get("port")
    if pport and pport != lst.get("port"):
        return _Attach(lst, 2, "port_mismatch", f"parentRef port {pport} does not match listener port {lst.get('port')}")
    if route.get("kind") not in _allowed_kinds(lst):
        return _Attach(lst, 3, "kind_not_allowed", f"listener {lst.get('name')} does not allow {route.get('kind')} routes")
    allowed, ns_reason, approx = _namespace_verdict(gw, lst, route, ns_labels)
    if not allowed:
        return _Attach(lst, 4, "namespace_not_allowed", ns_reason, approximate=approx)
    lhost = lst.get("hostname")
    rhosts = route.get("hostnames") or []
    if not rhosts:
        return _Attach(lst, 7, "attached", f"route has no hostnames, so it takes the listener's ({lhost or 'any'}); {ns_reason}", [], approx)
    inter = [h for h in rhosts if hostname_intersection(lhost, h)]
    if not inter:
        return _Attach(lst, 5, "no_hostname_intersection",
                       f"none of the route hostnames ({', '.join(rhosts)}) intersects the listener hostname {lhost}: the route is not Accepted", approximate=approx)
    return _Attach(lst, 7, "attached", ns_reason, inter, approx)


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------

_HTTP_LABELS = ("hostname (non-wildcard characters)", "hostname (characters)", "path match type",
                "path length", "method match", "number of header matches",
                "number of query param matches")
_GRPC_LABELS = ("hostname (non-wildcard characters)", "hostname (characters)", "service characters",
                "method characters", "number of header matches")


def _rank_display(label: str, value) -> str:
    if label == "path match type":
        return _PATH_RANK_NAME.get(value, str(value))
    if label == "method match":
        return "yes" if value else "no"
    return str(value)


@dataclass
class _Cand:
    route: dict
    rank: tuple           # larger wins, component by component (labels above)
    created: float
    name: str
    rule: int
    match: int
    attach: _Attach
    result: MatchResult

    def sort_key(self):
        return (tuple(-x for x in self.rank), self.created, self.name, self.rule, self.match)


def _explain_loss(win: _Cand, lose: _Cand, labels: tuple[str, ...]) -> str:
    for label, w, lo in zip(labels, win.rank, lose.rank, strict=True):
        if w != lo:
            return (f"outranked by {win.name}: {label} {_rank_display(label, w)} beats "
                    f"{_rank_display(label, lo)}")
    if win.created != lose.created:
        return f"outranked by {win.name}: it is older (route creationTimestamp)"
    if win.name != lose.name:
        return f"outranked by {win.name}: same specificity and age, it comes first alphabetically by namespace/name"
    return f"outranked by an earlier rule of {win.name}"


def _rule_matches(rule: dict) -> list[dict]:
    """matchSpecs, or the API default (a single match on PathPrefix "/") when there are none."""
    return rule.get("matchSpecs") or [{}]


def _evaluate_route(route: dict, attach: _Attach, req: Request, rx: _Rx,
                    ) -> tuple[list[dict], _Cand | None, bool]:
    """Rule-by-rule verdicts of one attached route and its best matching (rule, match)."""
    grpc = route.get("routeType") == "grpc"
    nw, chars = (0, 0)
    for h in attach.hostnames:
        nw, chars = max((nw, chars), host_score(h))
    best: _Cand | None = None
    rules_out: list[dict] = []
    used = False
    name = f"{route.get('namespace')}/{route.get('name')}"
    for ri, rule in enumerate(route.get("rules") or []):
        matches_out, rule_ok = [], False
        for mi, spec in enumerate(_rule_matches(rule)):
            res = match_grpc(spec, req, rx) if grpc else match_http(spec, req, rx)
            used = used or res.regex
            matches_out.append({"index": mi, "matched": res.ok, "checks": res.checks,
                                "approximate": res.regex, "summary": _match_summary(spec, grpc)})
            if res.ok:
                rule_ok = True
                cand = _Cand(route, (nw, chars, *res.rank), _epoch(route.get("createdAt")), name, ri, mi, attach, res)
                if best is None or cand.sort_key() < best.sort_key():
                    best = cand
        rules_out.append({"index": ri, "name": rule.get("name"), "matched": rule_ok, "matches": matches_out,
                          "backends": [b.get("name") for b in rule.get("backendRefs") or []]})
    return rules_out, best, used


def _match_summary(spec: dict, grpc: bool) -> str:
    if not spec:
        return "PathPrefix /"
    bits = []
    if grpc:
        m = spec.get("method")
        if m:
            bits.append(f"{m.get('type') or 'Exact'} {m.get('service') or '*'}/{m.get('method') or '*'}")
    else:
        p = spec.get("path") or {"type": "PathPrefix", "value": "/"}
        bits.append(f"{p.get('type')} {p.get('value')}")
        if spec.get("method"):
            bits.append(f"method {spec['method']}")
    for h in spec.get("headers") or []:
        bits.append(f"header {h.get('name')}{'~' if h.get('type') == 'RegularExpression' else '='}{h.get('value')}")
    for q in spec.get("queryParams") or []:
        bits.append(f"query {q.get('name')}{'~' if q.get('type') == 'RegularExpression' else '='}{q.get('value')}")
    return ", ".join(bits) or "any request"


# ---------------------------------------------------------------------------
# Outcome details: backends and policies
# ---------------------------------------------------------------------------

def _backends(rule: dict, route_ns: str, services: dict[str, dict], endpoints: dict[str, int],
              ports_known: bool = True, can_see: Callable[[str | None], bool] = lambda ns: True) -> list[dict]:
    refs = rule.get("backendRefs") or []
    total = sum(max(b.get("weight") if b.get("weight") is not None else 1, 0) for b in refs)
    out = []
    for b in refs:
        w = b.get("weight") if b.get("weight") is not None else 1
        key = f"{b.get('namespace')}/{b.get('name')}"
        is_svc = (b.get("kind") or "Service") == "Service" and not b.get("group")
        notes, health = [], "unknown"
        svc = services.get(key) if is_svc else None
        ready = endpoints.get(key) if is_svc else None
        hidden = is_svc and not can_see(b.get("namespace"))
        if hidden:
            notes.append("in a namespace you cannot see: not checked")
        elif is_svc:
            if svc is None:
                health = "error"
                notes.append("Service not found")
            else:
                ports = {p.get("port") for p in svc.get("ports") or []}
                if b.get("port") in ports:
                    # the Service exposes the port; the endpoints say how healthy it is
                    if ready is None:
                        health = "warn"
                        notes.append("no EndpointSlice found")
                    elif ready == 0:
                        health = "error"
                        notes.append("no ready endpoints")
                    else:
                        health = "ok"
                elif ports_known:
                    health = "error"
                    notes.append(f"Service does not expose port {b.get('port')}")
                else:
                    # a diagnostics bundle names the Service but holds no port list: the
                    # port cannot be judged here, and must not look like a defect. The
                    # exported endpoints (if any were seen) stand in for the health.
                    notes.append("the bundle does not hold the Service's ports")
                    if ready is None:
                        health = "unknown"
                    elif ready <= 0:
                        health = "error"
                        notes.append("no ready endpoints were exported for this Service")
                    else:
                        health = "ok"
        else:
            notes.append(f"{b.get('kind')} backend: not resolved by the dashboard")
        if w == 0:
            notes.append("weight 0: receives no traffic")
        if b.get("namespace") != route_ns:
            notes.append("cross-namespace reference: ReferenceGrant is not checked")
        out.append({"kind": b.get("kind") or "Service", "name": b.get("name"), "namespace": b.get("namespace"),
                    "port": b.get("port"), "weight": w,
                    "share": round(100 * w / total, 1) if total > 0 and w > 0 else 0.0,
                    "readyEndpoints": ready, "serviceFound": svc is not None if is_svc and not hidden else None,
                    "health": health, "notes": notes})
    return out


def _policies_in_effect(policies: Iterable[dict], gw: dict, lst: dict, route: dict, rule: dict,
                        rule_name: str | None, backends: list[dict]) -> list[dict]:
    out = []
    bnames = {(b["namespace"], b["name"]) for b in backends}
    for p in policies:
        for t in p.get("targetRefs") or []:
            tk, tn, tns, sec = t.get("kind"), t.get("name"), t.get("namespace"), t.get("sectionName")
            scope = None
            if tk == "Gateway" and (tns, tn) == (gw.get("namespace"), gw.get("name")) and sec in (None, lst.get("name")):
                scope = "gateway"
            elif tk == route.get("kind") and (tns, tn) == (route.get("namespace"), route.get("name")) \
                    and (sec is None or sec == rule_name):
                scope = "route"
            elif tk in ("Service", "Backend", "AIServiceBackend") and (tns, tn) in bnames:
                scope = "backend"
            if scope:
                out.append({"kind": p.get("kind"), "name": p.get("name"), "namespace": p.get("namespace"),
                            "health": p.get("health"), "scope": scope,
                            "target": f"{tk} {tns}/{tn}" + (f" ({sec})" if sec else "")})
                break
    return out


# ---------------------------------------------------------------------------
# The trace
# ---------------------------------------------------------------------------

def _gw_key(g: dict) -> str:
    return f"{g.get('namespace')}/{g.get('name')}"


def _summ(route: dict) -> dict:
    return {"kind": route.get("kind"), "namespace": route.get("namespace"), "name": route.get("name"),
            "createdAt": route.get("createdAt")}


def trace(req: Request, gateways: list[dict], routes: list[dict], *,
          namespace_labels: dict[str, dict[str, str]] | None = None,
          services: dict[str, dict] | None = None,
          endpoints: dict[str, int] | None = None,
          policies: Iterable[dict] = (),
          engine: RegexEngine = evaluate_regexes,
          ports_known: bool = True,
          can_see: Callable[[str | None], bool] = lambda ns: True) -> dict:
    """Judge `req` against every Gateway, listener and route. Never touches the network.

    Returns the verdict of every listener and route per Gateway and, where a rule matched,
    the winning rule with its backends and policies. See the module docstring for the
    precedence rules; `approximate` is true when a RegularExpression or an unreadable
    namespace label influenced the result.
    """
    services, endpoints, policies = services or {}, endpoints or {}, list(policies)
    notes: list[str] = []
    http_routes = [r for r in routes if r.get("routeType") in ("http", "grpc")]
    skipped: dict[str, int] = {}
    for r in routes:
        if r.get("routeType") not in ("http", "grpc"):
            skipped[r.get("kind")] = skipped.get(r.get("kind"), 0) + 1
    gw_by = {_gw_key(g): g for g in gateways}

    # ---- phase A: listeners and attachment (no regex involved) ----
    listener_info: dict[str, list[dict]] = {}
    cands: dict[str, list[tuple[dict, tuple[bool, str, str]]]] = {}
    for g in sorted(gateways, key=_gw_key):
        infos, cl = [], []
        for lst in g.get("listeners") or []:
            v = _listener_verdict(lst, req)
            warn = [f"{c.get('type')}={c.get('status')}" + (f" ({c.get('reason')})" if c.get("reason") else "")
                    for c in lst.get("conditions") or [] if c.get("status") != "True"]
            infos.append({"name": lst.get("name"), "port": lst.get("port"), "protocol": lst.get("protocol"),
                          "hostname": lst.get("hostname"), "verdict": "candidate" if v[0] else "rejected",
                          "code": v[1], "reason": v[2], "warnings": warn, "attachedRoutes": 0,
                          "specificity": list(host_score(lst.get("hostname")))})
            if v[0]:
                cl.append((lst, v))
        infos.sort(key=lambda i: (i["verdict"] != "candidate", [-x for x in i["specificity"]], i["name"] or ""))
        listener_info[_gw_key(g)] = infos
        cands[_gw_key(g)] = sorted(cl, key=lambda lv: tuple(-x for x in host_score(lv[0].get("hostname"))))

    orphans: list[dict] = []
    per_gw_routes: dict[str, list[tuple[dict, _Attach | None, dict]]] = {k: [] for k in gw_by}
    for route in sorted(http_routes, key=lambda r: (r.get("namespace") or "", r.get("name") or "")):
        refs = gateway_parent_refs(route.get("parentRefs"))
        if not refs:
            orphans.append({**_summ(route), "verdict": "rejected", "code": "no_gateway_parent",
                            "reason": "route has no Gateway parentRef"})
            continue
        found = False
        for pref in refs:
            key = f"{pref.get('namespace')}/{pref.get('name')}"
            g = gw_by.get(key)
            if g is None:
                continue
            found = True
            attempts = [_attempt(g, lst, _listener_verdict(lst, req), route, pref, req, namespace_labels)
                        for lst in g.get("listeners") or []]
            best = max(attempts, key=lambda a: a.rank, default=None)
            per_gw_routes[key].append((route, best, pref))
            if best is not None and best.rank == 7:
                for a in attempts:
                    if a.rank == 7:
                        for info in listener_info[key]:
                            if info["name"] == a.listener.get("name"):
                                info["attachedRoutes"] += 1
        if not found:
            names = ", ".join(f"{p.get('namespace')}/{p.get('name')}" for p in refs)
            hidden = any(not can_see(p.get("namespace")) for p in refs)
            orphans.append({**_summ(route), "verdict": "rejected", "code": "gateway_not_found",
                            "reason": f"parent Gateway {names} " + ("is in a namespace you cannot see" if hidden
                                                                    else "was not found")})

    # ---- phase B: regex pairs of attached routes, one bounded engine call ----
    def active(route: dict) -> bool:
        return (route.get("routeType") == "grpc") == req.is_grpc

    first = _Rx()
    for items in per_gw_routes.values():
        for route, best, _pref in items:
            if best is not None and best.rank == 7 and active(route):
                for rule in route.get("rules") or []:
                    for spec in _rule_matches(rule):
                        (match_grpc if route.get("routeType") == "grpc" else match_http)(spec, req, first)
    results = engine(list(first.jobs)) if first.jobs else {}
    rx = _Rx(results)

    # ---- phase C: rule matching and precedence, per Gateway ----
    out_gateways, any_matched, approx_all = [], False, False
    for g in sorted(gateways, key=_gw_key):
        key = _gw_key(g)
        infos = listener_info[key]
        route_entries: list[dict] = []
        cand_list: list[_Cand] = []
        attached_no_rule: list[dict] = []
        used_regex = False
        for route, best, _pref in per_gw_routes[key]:
            entry = {**_summ(route), "health": route.get("health")}
            if best is None or best.rank < 7:
                entry.update(verdict="rejected", code=best.code if best else "no_listener",
                             reason=best.reason if best else "Gateway has no listeners",
                             approximate=bool(best and best.approximate))
                if best and best.rank == 0:
                    entry["reason"] = "no listener of this Gateway accepts the request, so the route is not reached"
                approx_all = approx_all or entry["approximate"]
                route_entries.append(entry)
                continue
            if not active(route):
                why = ("the request is gRPC (Content-Type application/grpc): only GRPCRoutes are evaluated, they are not merged with HTTPRoutes"
                       if req.is_grpc else
                       "the request is not gRPC (no Content-Type: application/grpc header), so GRPCRoutes are not evaluated")
                entry.update(verdict="not_evaluated", code="route_kind_not_evaluated", reason=why,
                             listeners=[best.listener.get("name")], approximate=False)
                route_entries.append(entry)
                continue
            rules_out, cand, used = _evaluate_route(route, best, req, rx)
            used_regex = used_regex or used
            entry.update(listeners=[best.listener.get("name")], attachReason=best.reason,
                         rules=rules_out, approximate=used or best.approximate, hostnames=route.get("hostnames") or [])
            if cand is None:
                entry.update(verdict="no_match", code="no_rule_matches",
                             reason="attached to a listener, but no rule matches this request")
                attached_no_rule.append(entry)
            else:
                entry.update(verdict="matched", code="matched", reason="a rule matches", _cand=cand)
                cand_list.append(cand)
            route_entries.append(entry)

        cand_list.sort(key=_Cand.sort_key)
        winner_out = None
        labels = _HTTP_LABELS
        if cand_list:
            win = cand_list[0]
            labels = _GRPC_LABELS if win.route.get("routeType") == "grpc" else _HTTP_LABELS
            rule = (win.route.get("rules") or [])[win.rule]
            backends = _backends(rule, win.route.get("namespace"), services, endpoints,
                                 ports_known=ports_known, can_see=can_see)
            lst = win.attach.listener
            winner_out = {
                "listener": {"name": lst.get("name"), "port": lst.get("port"), "protocol": lst.get("protocol"),
                             "hostname": lst.get("hostname")},
                "route": _summ(win.route), "ruleIndex": win.rule, "ruleName": rule.get("name"), "matchIndex": win.match,
                "matchSummary": _match_summary(_rule_matches(rule)[win.match], win.route.get("routeType") == "grpc"),
                "filters": rule.get("filters") or [], "backends": backends,
                "policies": _policies_in_effect(policies, g, lst, win.route, rule, rule.get("name"), backends),
                "precedence": [{"label": lb, "value": _rank_display(lb, v)} for lb, v in zip(labels, win.rank, strict=True)],
                "approximate": win.result.regex,
            }
            if not backends:
                winner_out["backendNote"] = ("the rule has no backendRefs: a request that matches it gets a 500 unless "
                                             "a filter (for example RequestRedirect) answers")
        for e in route_entries:
            cand = e.pop("_cand", None)
            if cand is None:
                continue
            if cand_list and cand is cand_list[0]:
                e.update(verdict="winner", code="winner", reason="this route's rule wins")
            else:
                e.update(verdict="outranked", code="outranked", reason=_explain_loss(cand_list[0], cand, labels))
        order = {"winner": 0, "outranked": 1, "no_match": 2, "not_evaluated": 3, "rejected": 4}
        route_entries.sort(key=lambda e: (order.get(e["verdict"], 9), e["namespace"] or "", e["name"] or ""))
        truncated = max(len(route_entries) - MAX_ROUTES_PER_GATEWAY, 0)
        route_entries = route_entries[:MAX_ROUTES_PER_GATEWAY]

        # Choice: the specification ranks hostname specificity first but does not say whether rules of a
        # more specific hostname that did not match may be skipped for a less specific one. We follow the text
        # literally (fall back) and tell the user, because some data planes answer 404 instead.
        if cand_list and attached_no_rule:
            win_host = cand_list[0].rank[:2]
            deeper = [e for e in attached_no_rule
                      if max((host_score(h) for h in e.get("hostnames") or []), default=(0, 0)) > win_host]
            if deeper:
                notes.append(f"{_gw_key(g)}: {deeper[0]['namespace']}/{deeper[0]['name']} has a more specific hostname but no "
                             "matching rule; the winner comes from a less specific hostname. Some controllers answer 404 here.")

        has_cand = any(i["verdict"] == "candidate" for i in infos)
        attached_total = sum(i["attachedRoutes"] for i in infos)
        if winner_out:
            outcome, summary = "matched", (f"{winner_out['route']['kind']} {winner_out['route']['namespace']}/"
                                           f"{winner_out['route']['name']} rule {winner_out['ruleIndex'] + 1} answers")
        elif not has_cand:
            outcome, summary = "no_listener", "no listener of this Gateway accepts the request's scheme, port and host"
        elif not attached_total:
            outcome, summary = "no_route", "a listener accepts the request but no route is attached to it for this host (404)"
        else:
            outcome, summary = "no_rule", "routes are attached but no rule matches the request (404)"
        any_matched = any_matched or bool(winner_out)
        approx_all = approx_all or used_regex or any(e.get("approximate") for e in route_entries)
        out_gateways.append({"namespace": g.get("namespace"), "name": g.get("name"),
                             "gatewayClassName": g.get("gatewayClassName"), "health": g.get("health"),
                             "outcome": outcome, "summary": summary, "listeners": infos,
                             "routes": route_entries, "routesTruncated": truncated, "winner": winner_out})

    reachable = [x for x in out_gateways if x["outcome"] != "no_listener"]
    if any_matched:
        outcome = "matched"
    elif reachable:
        outcome = "no_rule" if any(x["outcome"] == "no_rule" for x in reachable) else "no_route"
    else:
        outcome = "no_listener" if gateways else "no_gateway"
    summary = {
        "matched": next((x["summary"] for x in out_gateways if x["winner"]), ""),
        "no_rule": "routes are attached but no rule matches this request (404)",
        "no_route": "a listener accepts the request but no route is attached to it for this host (404)",
        "no_listener": "no listener of any Gateway accepts this scheme, port and host",
        "no_gateway": "there are no Gateways in the cluster" if can_see(None) else
                      "there are no Gateways in the namespaces you can see",
    }[outcome]
    if sum(1 for x in out_gateways if x["winner"]) > 1:
        notes.append("More than one Gateway would answer this request (they have different addresses); "
                     "each is evaluated on its own.")
    if skipped:
        notes.append("Not evaluated (not HTTP): " + ", ".join(f"{n} {k}" for k, n in sorted(skipped.items())) + ".")
    if namespace_labels is None:
        why = "no permission to list namespaces" if ports_known else "a bundle does not hold them"
        notes.append(f"Namespace labels are not readable ({why}): allowedRoutes selectors "
                     "were evaluated with kubernetes.io/metadata.name only.")
    notes.append("The port is the Gateway listener port; load balancer or NodePort mappings are not applied. "
                 "ReferenceGrants, filters and policy merging are not evaluated.")
    return {"specVersion": SPEC_VERSION, "request": req.describe(), "outcome": outcome, "summary": summary,
            "approximate": approx_all, "gateways": out_gateways, "otherRoutes": orphans[:MAX_ROUTES_PER_GATEWAY],
            "notes": notes}
