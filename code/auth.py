"""Authentication and authorization.

Two authentication modes, selected with AUTH_MODE (only used when AUTH_ENABLED=true):

``headers`` (default, kept for compatibility)
    A trusted reverse proxy (Envoy Gateway, oauth2-proxy, ...) has already
    authenticated the user and forwards the identity as request headers. The app
    cannot verify those headers: this mode is only safe when nothing except that
    proxy can reach the pod (use the chart's NetworkPolicy).

``jwt``
    The app itself verifies a bearer JWT on every request: signature (against a
    JWKS fetched over HTTPS), ``exp``, issuer, optional audience, and an allowlist
    of asymmetric algorithms. Forged headers are worthless, so this mode does not
    depend on network isolation. Works with Envoy Gateway's OIDC
    ``forwardAccessToken`` and with oauth2-proxy.

Authorization is the same for both modes: ``AUTH_ALLOWED_GROUPS`` gates read access
and ``AUTH_WRITE_GROUPS`` gates mutations.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import re
import ssl
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any
from urllib.parse import urlsplit

import certifi
import jwt
import urllib3
from groupnames import fold_group

log = logging.getLogger("gateway-api-ui.auth")

_B64_RE = re.compile(r"^[A-Za-z0-9_\-+/]+={0,2}$")

MODE_HEADERS = "headers"
MODE_JWT = "jwt"

# Asymmetric algorithms only. Never "none", never HS* (an HS256 token "signed" with
# the public key as the secret is the classic algorithm-confusion attack).
ALLOWED_JWT_ALGORITHMS = (
    "RS256", "RS384", "RS512",
    "ES256", "ES384", "ES512",
    "PS256", "PS384", "PS512",
)
DEFAULT_JWT_ALGORITHMS = ("RS256", "RS384", "RS512", "ES256", "ES384", "ES512")

MAX_TOKEN_BYTES = 16 * 1024
MAX_JWKS_BYTES = 1024 * 1024
MAX_IDENTITY_LEN = 256


class ConfigError(Exception):
    """Invalid configuration; the app refuses to start rather than run unsafely."""


def env_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def env_csv(value: str | None) -> list[str]:
    return [x.strip() for x in (value or "").replace(";", ",").split(",") if x.strip()]


def _str_list(value) -> list[str] | None:
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return None


def parse_groups(raw: str | None) -> list[str]:
    """Parse the forwarded groups header into a clean list of group names.

    Envoy Gateway's JWT `claimToHeaders` forwards a *list* claim as base64-encoded
    JSON (e.g. base64('["admins","devs"]')) and a *string* claim verbatim. Handle
    both, plus a bare JSON array and the simple delimited-string case.
    """
    if not raw:
        return []
    s = raw.strip()

    # 1. bare JSON array
    if s.startswith("["):
        try:
            out = _str_list(json.loads(s))
            if out is not None:
                return out
        except ValueError:
            pass

    # 2. base64-encoded JSON array (Envoy Gateway list-claim encoding)
    if _B64_RE.match(s):
        compact = s.rstrip("=")
        padded = compact + "=" * (-len(compact) % 4)
        for decoder in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                txt = decoder(padded).decode("utf-8").strip()
            except (binascii.Error, ValueError):
                continue
            if txt.startswith("["):
                try:
                    out = _str_list(json.loads(txt))
                    if out is not None:
                        return out
                except ValueError:
                    continue

    # 3. delimited string ("a,b" / "/a;/b") or a single group name
    return env_csv(s)


def norm_group(group: str) -> str:
    # Keycloak group claims may be "/gateway-admins" or "gateway-admins". The fold
    # stops at ASCII on purpose: str.lower() also folds Unicode look-alikes onto
    # letters (the Kelvin sign K onto k, for example), and a token group spelled with
    # one would pass the allow-list or the write gate of a group it was never meant
    # to name.
    return fold_group(group)


def _clean(value: Any) -> str | None:
    """Normalise an identity string: stripped, bounded, no control characters."""
    if value is None:
        return None
    s = "".join(ch for ch in str(value) if ch.isprintable()).strip()
    return s[:MAX_IDENTITY_LEN] or None


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AuthConfig:
    enabled: bool = False
    mode: str = MODE_HEADERS
    allowed_groups: tuple[str, ...] = ()
    write_groups: tuple[str, ...] = ()
    logout_path: str = "/logout"
    # headers mode
    name_header: str = "X-Auth-Request-User"
    username_header: str = "X-Auth-Request-Preferred-Username"
    email_header: str = "X-Auth-Request-Email"
    groups_header: str = "X-Auth-Request-Groups"
    # jwt mode
    jwt_header: str = "Authorization"
    jwt_jwks_url: str = ""
    jwt_issuer: str = ""
    jwt_audience: tuple[str, ...] = ()
    jwt_algorithms: tuple[str, ...] = DEFAULT_JWT_ALGORITHMS
    jwt_groups_claim: str = "groups"
    jwt_name_claim: str = "name"
    jwt_username_claim: str = "preferred_username"
    jwt_email_claim: str = "email"
    jwt_leeway: int = 10
    jwt_jwks_ttl: int = 300
    jwt_jwks_timeout: float = 5.0
    jwt_jwks_ca_file: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> AuthConfig:
        env = os.environ if env is None else env
        raw_enabled = env.get("AUTH_ENABLED")
        enabled = env_bool(raw_enabled, False)
        raw_mode = (env.get("AUTH_MODE") or "").strip().lower()
        mode = raw_mode or MODE_HEADERS
        if mode not in (MODE_HEADERS, MODE_JWT):
            raise ConfigError(f"AUTH_MODE must be 'headers' or 'jwt', got {mode!r}")
        if mode == MODE_JWT and not enabled:
            # An operator who asks for JWT verification must never end up with an
            # open app because one switch was missed.
            raise ConfigError("AUTH_MODE=jwt requires AUTH_ENABLED=true")

        algs = tuple(a.upper() for a in env_csv(env.get("AUTH_JWT_ALGORITHMS"))) \
            or DEFAULT_JWT_ALGORITHMS
        bad = [a for a in algs if a not in ALLOWED_JWT_ALGORITHMS]
        if bad:
            raise ConfigError(
                f"AUTH_JWT_ALGORITHMS contains unsupported algorithm(s) {bad}; "
                f"allowed: {', '.join(ALLOWED_JWT_ALGORITHMS)}")

        def s(name: str, default: str) -> str:
            return (env.get(name) or "").strip() or default

        cfg = cls(
            enabled=enabled,
            mode=mode,
            allowed_groups=tuple(env_csv(env.get("AUTH_ALLOWED_GROUPS"))),
            write_groups=tuple(env_csv(env.get("AUTH_WRITE_GROUPS"))),
            logout_path=s("AUTH_LOGOUT_PATH", "/logout"),
            name_header=s("AUTH_NAME_HEADER", "X-Auth-Request-User"),
            username_header=s("AUTH_USERNAME_HEADER", "X-Auth-Request-Preferred-Username"),
            email_header=s("AUTH_EMAIL_HEADER", "X-Auth-Request-Email"),
            groups_header=s("AUTH_GROUPS_HEADER", "X-Auth-Request-Groups"),
            jwt_header=s("AUTH_JWT_HEADER", "Authorization"),
            jwt_jwks_url=s("AUTH_JWT_JWKS_URL", ""),
            jwt_issuer=s("AUTH_JWT_ISSUER", ""),
            jwt_audience=tuple(env_csv(env.get("AUTH_JWT_AUDIENCE"))),
            jwt_algorithms=algs,
            jwt_groups_claim=s("AUTH_JWT_GROUPS_CLAIM", "groups"),
            jwt_name_claim=s("AUTH_JWT_NAME_CLAIM", "name"),
            jwt_username_claim=s("AUTH_JWT_USERNAME_CLAIM", "preferred_username"),
            jwt_email_claim=s("AUTH_JWT_EMAIL_CLAIM", "email"),
            jwt_leeway=int(s("AUTH_JWT_LEEWAY_SECONDS", "10")),
            jwt_jwks_ttl=int(s("AUTH_JWT_JWKS_TTL_SECONDS", "300")),
            jwt_jwks_timeout=float(s("AUTH_JWT_JWKS_TIMEOUT_SECONDS", "5")),
            jwt_jwks_ca_file=s("AUTH_JWT_JWKS_CA_FILE", ""),
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if self.enabled and self.mode == MODE_JWT:
            if not self.jwt_jwks_url:
                raise ConfigError("AUTH_MODE=jwt requires AUTH_JWT_JWKS_URL")
            if urlsplit(self.jwt_jwks_url).scheme != "https":
                raise ConfigError("AUTH_JWT_JWKS_URL must be an https:// URL")
            if not self.jwt_issuer:
                raise ConfigError("AUTH_MODE=jwt requires AUTH_JWT_ISSUER")
            if self.jwt_jwks_ca_file:
                _check_ca_file(self.jwt_jwks_ca_file)


def _check_ca_file(path: str) -> None:
    """Refuse to start when AUTH_JWT_JWKS_CA_FILE is unusable (never fall back silently)."""
    if not os.path.isfile(path):
        raise ConfigError("AUTH_JWT_JWKS_CA_FILE must be an existing file")
    if not os.access(path, os.R_OK):
        raise ConfigError("AUTH_JWT_JWKS_CA_FILE is not readable")
    try:
        ssl.create_default_context(cafile=path)
    except (ssl.SSLError, OSError, ValueError) as exc:
        raise ConfigError(
            "AUTH_JWT_JWKS_CA_FILE is not a valid PEM CA bundle "
            f"({type(exc).__name__})") from exc


# ---------------------------------------------------------------------------
# identity
# ---------------------------------------------------------------------------

class AuthError(Exception):
    """Authentication failed. `status` is the HTTP status to answer with."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Principal:
    authenticated: bool = False
    name: str | None = None
    username: str | None = None
    email: str | None = None
    groups: tuple[str, ...] = ()
    error: AuthError | None = field(default=None, compare=False)
    # Stable identity from the verified token's `sub` (jwt mode only; headers mode has none).
    subject: str | None = None
    # The verified token payload (jwt mode only). Per-user visibility re-reads it with its
    # own claim names and prefixes, independent of the display identity above.
    # repr=False: a logged Principal must not spill the token.
    claims: Mapping[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def display(self) -> str | None:
        return self.name or self.username or self.email

    @property
    def actor(self) -> str:
        return self.username or self.email or self.name or "anonymous"


ANONYMOUS = Principal(authenticated=True, name="anonymous")


class HeaderAuthenticator:
    """Reads identity from headers set by a trusted reverse proxy."""

    def __init__(self, cfg: AuthConfig) -> None:
        self.cfg = cfg

    def authenticate(self, headers) -> Principal:
        cfg = self.cfg
        username = _clean(headers.get(cfg.username_header))
        name = _clean(headers.get(cfg.name_header)) or username
        email = _clean(headers.get(cfg.email_header))
        groups = tuple(parse_groups(headers.get(cfg.groups_header)))
        # A non-empty user identity is required: a bare groups header (or any other
        # stray header) must not make a request "authenticated".
        if not (name or username or email):
            return Principal(error=AuthError(401, "not_authenticated", "not authenticated"))
        return Principal(True, name, username, email, groups)


def _claim(claims: Mapping[str, Any], path: str) -> Any:
    if path in claims:
        return claims[path]
    cur: Any = claims
    for part in path.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _claim_groups(value: Any) -> tuple[str, ...]:
    if isinstance(value, list):
        return tuple(str(x).strip() for x in value if isinstance(x, (str, int)) and str(x).strip())
    if isinstance(value, str):
        return tuple(env_csv(value))
    return ()


class JwksUnavailable(Exception):
    pass


class UnknownKey(Exception):
    pass


def fetch_jwks(url: str, timeout: float, ca_file: str | None = None) -> dict:
    """GET the JWKS document over HTTPS (no redirects, bounded).

    Trusts `ca_file` when given, else the certifi bundle. Verification is always on.
    """
    pool = urllib3.PoolManager(
        retries=False, timeout=urllib3.Timeout(connect=timeout, read=timeout),
        cert_reqs="CERT_REQUIRED", ca_certs=ca_file or certifi.where(),
    )
    resp = pool.request("GET", url, redirect=False, preload_content=False,
                        headers={"Accept": "application/json"})
    try:
        if resp.status != 200:
            raise JwksUnavailable(f"JWKS endpoint answered HTTP {resp.status}")
        data = resp.read(MAX_JWKS_BYTES + 1)
    finally:
        resp.release_conn()
        pool.clear()
    if len(data) > MAX_JWKS_BYTES:
        raise JwksUnavailable("JWKS document too large")
    doc = json.loads(data)
    if not isinstance(doc, dict) or not isinstance(doc.get("keys"), list):
        raise JwksUnavailable("malformed JWKS document")
    return doc


class JwksCache:
    """Caches signing keys; fails closed when keys cannot be obtained.

    * keys are refreshed after `ttl` seconds;
    * a token with an unknown `kid` triggers at most one refresh per
      `min_refresh_interval` (so garbage tokens cannot hammer the IdP);
    * after a failed refresh the previous keys keep working for at most `max_stale`
      seconds, then requests get 503 (never "allow").
    """

    def __init__(self, url: str, fetcher: Callable[[str, float], dict] = fetch_jwks,
                 ttl: float = 300, timeout: float = 5.0, min_refresh_interval: float = 30,
                 retry_backoff: float = 5, max_stale: float = 3600,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.url = url
        self._fetch = fetcher
        self.ttl = ttl
        self.timeout = timeout
        self.min_refresh_interval = min_refresh_interval
        self.retry_backoff = retry_backoff
        self.max_stale = max_stale
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str | None, Any] = {}
        self._fetched_at: float | None = None
        self._failed_at: float | None = None

    def _refresh(self) -> None:
        now = self._clock()
        try:
            doc = self._fetch(self.url, self.timeout)
        except Exception as exc:
            self._failed_at = now
            log.warning("JWKS fetch failed: %s", type(exc).__name__)
            return
        keys: dict[str | None, Any] = {}
        for jwk in doc.get("keys", []):
            if not isinstance(jwk, dict) or jwk.get("kty") not in ("RSA", "EC"):
                continue
            if jwk.get("use") not in (None, "sig"):
                continue
            try:
                keys[jwk.get("kid")] = jwt.PyJWK(jwk)
            except Exception as exc:
                log.warning("ignoring unusable JWK (kid=%r): %s", jwk.get("kid"), type(exc).__name__)
        self._keys = keys
        self._fetched_at = now
        self._failed_at = None

    def get(self, kid: str | None) -> Any:
        with self._lock:
            now = self._clock()
            age = None if self._fetched_at is None else now - self._fetched_at
            backing_off = self._failed_at is not None and now - self._failed_at < self.retry_backoff
            if (age is None or age > self.ttl) and not backing_off:
                self._refresh()
                now = self._clock()
                age = None if self._fetched_at is None else now - self._fetched_at
            if age is None or age > self.max_stale:
                raise JwksUnavailable("no usable signing keys")
            key = self._lookup(kid)
            if key is None and not backing_off and age is not None \
                    and age >= self.min_refresh_interval:
                self._refresh()  # possible key rotation
                key = self._lookup(kid)
            if key is None:
                if self._fetched_at is None:
                    raise JwksUnavailable("no usable signing keys")
                raise UnknownKey(kid or "")
            return key

    def _lookup(self, kid: str | None):
        if kid is not None:
            return self._keys.get(kid)
        # No kid in the token: only unambiguous when the set has a single key.
        return next(iter(self._keys.values())) if len(self._keys) == 1 else None


class JwtAuthenticator:
    """Verifies a bearer JWT and maps its claims to an identity."""

    def __init__(self, cfg: AuthConfig,
                 fetcher: Callable[[str, float], dict] = fetch_jwks,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self.jwks = JwksCache(cfg.jwt_jwks_url, fetcher, ttl=cfg.jwt_jwks_ttl,
                              timeout=cfg.jwt_jwks_timeout, clock=clock)

    def _token(self, headers) -> str:
        raw = (headers.get(self.cfg.jwt_header) or "").strip()
        if raw[:7].lower() == "bearer ":
            raw = raw[7:].strip()
        if not raw:
            raise AuthError(401, "not_authenticated", "not authenticated")
        if len(raw) > MAX_TOKEN_BYTES:
            raise AuthError(401, "invalid_token", "invalid token")
        return raw

    def authenticate(self, headers) -> Principal:
        cfg = self.cfg
        try:
            token = self._token(headers)
            try:
                header = jwt.get_unverified_header(token)
            except jwt.PyJWTError as exc:
                raise AuthError(401, "invalid_token", "invalid token") from exc
            alg = header.get("alg")
            if alg not in cfg.jwt_algorithms:
                raise AuthError(401, "invalid_token", "invalid token")
            kid = header.get("kid")
            if kid is not None and not isinstance(kid, str):
                raise AuthError(401, "invalid_token", "invalid token")
            try:
                key = self.jwks.get(kid)
            except JwksUnavailable as exc:
                raise AuthError(503, "auth_unavailable",
                                "authentication backend unavailable") from exc
            except UnknownKey as exc:
                raise AuthError(401, "invalid_token", "invalid token") from exc
            audience = list(cfg.jwt_audience) or None
            try:
                claims = jwt.decode(
                    token, key.key, algorithms=list(cfg.jwt_algorithms),
                    issuer=cfg.jwt_issuer, audience=audience, leeway=cfg.jwt_leeway,
                    options={"require": ["exp", "iss"], "verify_aud": audience is not None},
                )
            except (jwt.PyJWTError, TypeError) as exc:
                # PyJWT raises a plain TypeError (not a PyJWTError) when the token's
                # alg does not match the key type its kid selected; reject the token,
                # never answer 500.
                log.info("rejected token: %s", type(exc).__name__)
                raise AuthError(401, "invalid_token", "invalid token") from exc
        except AuthError as err:
            return Principal(error=err)

        username = _clean(_claim(claims, cfg.jwt_username_claim))
        name = _clean(_claim(claims, cfg.jwt_name_claim)) or username
        email = _clean(_claim(claims, cfg.jwt_email_claim))
        groups = _claim_groups(_claim(claims, cfg.jwt_groups_claim))
        if not (name or username or email):
            # A valid token without any usable identity claim (e.g. a client
            # credentials token) is not a user session.
            return Principal(error=AuthError(401, "invalid_token", "token carries no user identity"))
        return Principal(True, name, username, email, groups,
                         subject=_clean(claims.get("sub")), claims=claims)


class OpenAuthenticator:
    """AUTH_ENABLED=false: everybody is an anonymous, allowed user."""

    def authenticate(self, headers) -> Principal:
        return ANONYMOUS


def build_authenticator(cfg: AuthConfig, jwks_fetcher: Callable[[str, float], dict] | None = None):
    if not cfg.enabled:
        return OpenAuthenticator()
    if cfg.mode == MODE_JWT:
        fetcher = jwks_fetcher or partial(fetch_jwks, ca_file=cfg.jwt_jwks_ca_file or None)
        return JwtAuthenticator(cfg, fetcher)
    return HeaderAuthenticator(cfg)


# ---------------------------------------------------------------------------
# authorization
# ---------------------------------------------------------------------------

def _in_any(groups, wanted) -> bool:
    return bool({norm_group(w) for w in wanted} & {norm_group(g) for g in groups})


def is_allowed(cfg: AuthConfig, principal: Principal) -> bool:
    """May the principal use the app at all (read access)?"""
    if not cfg.enabled:
        return True
    if not principal.authenticated:
        return False
    if not cfg.allowed_groups:
        return True  # enabled, no allowlist: any authenticated user
    return _in_any(principal.groups, cfg.allowed_groups)


def has_write_group(cfg: AuthConfig, principal: Principal) -> bool:
    """Is the principal in AUTH_WRITE_GROUPS? (Empty list: nobody.)"""
    if not cfg.enabled:
        return True
    if not principal.authenticated or not cfg.write_groups:
        return False
    return _in_any(principal.groups, cfg.write_groups)


def identity_view(cfg: AuthConfig, principal: Principal, can_write: bool) -> dict:
    """The /api/me view model."""
    authenticated = not (cfg.enabled and not principal.authenticated)
    return {
        "authEnabled": cfg.enabled,
        "authMode": cfg.mode if cfg.enabled else None,
        "authenticated": authenticated,
        "allowed": is_allowed(cfg, principal),
        "canWrite": can_write,
        "name": principal.display if cfg.enabled else None,
        "username": principal.username,
        "email": principal.email,
        "groups": list(principal.groups),
        # The allow-list is not disclosed to callers who are not signed in.
        "allowedGroups": list(cfg.allowed_groups) if authenticated else [],
        "logoutUrl": cfg.logout_path,
    }
