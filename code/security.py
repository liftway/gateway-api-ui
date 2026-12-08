"""HTTP-level security: response headers and cross-site request checks."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from urllib.parse import urlsplit

import settings as cfg
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger("gateway-api-ui")

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


# ---------------------------------------------------------------------------
# CSRF / cross-site request defence
# ---------------------------------------------------------------------------

def _strip_default_port(netloc: str) -> str:
    netloc = netloc.lower()
    for suffix in (":443", ":80"):
        if netloc.endswith(suffix):
            return netloc[: -len(suffix)]
    return netloc


def csrf_violation(headers, trusted_origins: Iterable[str]) -> str | None:
    """Return a reason string when a mutating request looks cross-site, else None.

    1. Fetch Metadata: when the browser sends `Sec-Fetch-Site`, only `same-origin`
       (our own page) and `none` (user-initiated, e.g. typed URL) are accepted.
       `same-site` and `cross-site` are rejected.
    2. Origin (or, failing that, Referer) must name the host the request was sent
       to. Scheme is ignored (TLS is usually terminated in front of the app) and
       default ports are treated as absent.
    3. `TRUSTED_ORIGINS` adds exceptions for step 2 (for proxies that rewrite
       `Host`). An entry containing `://` is a full origin and must equal the
       request's `scheme://host[:port]`; an entry without it is a bare `host[:port]`
       and matches regardless of scheme.

    A request with no Sec-Fetch-Site, Origin or Referer is not a browser request
    (curl, kubectl-style tooling): a browser cannot be made to omit all three.
    """
    site = headers.get("sec-fetch-site")
    if site is not None and site.strip().lower() not in ("same-origin", "none"):
        return "cross-site request blocked (Sec-Fetch-Site)"

    src = headers.get("origin")
    if src is None:
        src = headers.get("referer")
    if src is None:
        return None
    try:
        parts = urlsplit(src.strip())
    except ValueError:
        return "unparseable Origin/Referer"
    if not parts.scheme or not parts.netloc:  # e.g. Origin: null
        return "opaque Origin/Referer"

    host = _strip_default_port(parts.netloc)
    if host == _strip_default_port(headers.get("host") or ""):
        return None
    origin = f"{parts.scheme.lower()}://{host}"
    for entry in trusted_origins:
        e = entry.strip().lower().rstrip("/")
        if "://" in e:
            ep = urlsplit(e)
            if f"{ep.scheme}://{_strip_default_port(ep.netloc)}" == origin:
                return None
        elif _strip_default_port(e) == host:
            return None
    return "cross-origin request blocked (Origin/Referer)"


# ---------------------------------------------------------------------------
# security response headers (pure ASGI so that they land on *every* response,
# including static files, framework errors and unhandled exceptions)
# ---------------------------------------------------------------------------

class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp, csp: str = cfg.DEFAULT_CSP,
                 permissions_policy: str = cfg.DEFAULT_PERMISSIONS_POLICY) -> None:
        self.app = app
        self._static = [
            (b"content-security-policy", csp.encode("latin-1")),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (b"cross-origin-opener-policy", b"same-origin"),
            (b"permissions-policy", permissions_policy.encode("latin-1")),
        ]
        self._names = {n for n, _ in self._static} | {b"cache-control"}

    def _decorate(self, headers: list, path: str) -> list:
        is_api = path.startswith("/api/")
        out = [(k, v) for k, v in headers
               if k.lower() not in self._names or (k.lower() == b"cache-control" and not is_api)]
        out.extend(self._static)
        if is_api:
            out.append((b"cache-control", b"no-store"))
        return out

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message = {**message, "headers": self._decorate(list(message.get("headers", [])), path)}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            log.exception("unhandled error on %s %s", scope.get("method"), path)
            if started:
                raise
            resp = JSONResponse({"detail": "internal server error", "code": "internal_error"},
                                status_code=500)
            await resp(scope, receive, send_wrapper)


class AllowedHostsMiddleware:
    """Reject requests whose Host header is not in ALLOWED_HOSTS (400).

    A thin wrapper over Starlette's TrustedHostMiddleware that exempts the liveness
    probe path: kubelet probes address the pod IP, which is never in the list.
    """

    def __init__(self, app: ASGIApp, allowed_hosts, exempt_paths=("/healthz",)) -> None:
        self.app = app
        self.exempt = frozenset(exempt_paths)
        self.checked = TrustedHostMiddleware(app, allowed_hosts=list(allowed_hosts))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path") in self.exempt:
            await self.app(scope, receive, send)
        else:
            await self.checked(scope, receive, send)
