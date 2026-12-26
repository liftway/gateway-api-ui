"""Runtime settings, read once from the environment at startup."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from auth import AuthConfig, ConfigError, env_bool, env_csv
from certs import DEFAULT_WARN_DAYS, MAX_WARN_DAYS, MIN_WARN_DAYS
from visibility import VisibilityConfig

log = logging.getLogger("gateway-api-ui")

DEFAULT_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

DEFAULT_PERMISSIONS_POLICY = (
    "accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), "
    "microphone=(), payment=(), usb=()"
)

MAIN_PORT = 8000
MAX_MANIFEST_BYTES = 256 * 1024
MAX_MANIFEST_DOCS = 20


def _port(value: str | None) -> int:
    """METRICS_PORT: empty/0 = off; otherwise a TCP port other than the main one (8000)."""
    raw = (value or "").strip()
    if not raw:
        return 0
    try:
        port = int(raw)
    except ValueError:
        raise ValueError(f"METRICS_PORT must be a port number, got {raw!r}") from None
    if port != 0 and (not 1 <= port <= 65535 or port == MAIN_PORT):
        raise ValueError(f"METRICS_PORT must be 1-65535 and not {MAIN_PORT}, got {port}")
    return port


CACHE_MODES = ("watch", "ttl")


def cache_mode(raw: str | None) -> str:
    """CACHE_MODE: "watch" (informer-backed store, the default) or "ttl" (the previous
    LIST-and-expire behaviour). Anything else refuses to start, so a typo cannot silently
    pick a cache mode the operator did not mean."""
    mode = (raw or "").strip().lower() or "watch"
    if mode not in CACHE_MODES:
        raise ConfigError(
            f"CACHE_MODE must be one of {', '.join(CACHE_MODES)}, got {raw!r}")
    return mode


def cert_warn_days(raw: str | None) -> int:
    """CERT_EXPIRY_WARN_DAYS: whole days, 1 to 3650. Anything else refuses to start, so a typo
    cannot silently turn the expiry warning off."""
    text = (raw or "").strip()
    if not text:
        return DEFAULT_WARN_DAYS
    try:
        days = int(text)
    except ValueError:
        raise ConfigError(f"CERT_EXPIRY_WARN_DAYS must be a whole number of days, got {text!r}") from None
    if not MIN_WARN_DAYS <= days <= MAX_WARN_DAYS:
        raise ConfigError(
            f"CERT_EXPIRY_WARN_DAYS must be between {MIN_WARN_DAYS} and {MAX_WARN_DAYS}, got {days}")
    return days


@dataclass(frozen=True)
class Settings:
    auth: AuthConfig = field(default_factory=AuthConfig)
    cache_ttl: float = 5.0
    cache_mode: str = "watch"
    write_enabled: bool = False
    write_allow_unauthenticated: bool = False
    trusted_origins: frozenset[str] = frozenset()
    csp: str = DEFAULT_CSP
    api_docs_enabled: bool = False
    allowed_hosts: tuple[str, ...] = ()
    refresh_min_interval: float = 1.0
    max_manifest_bytes: int = MAX_MANIFEST_BYTES
    max_manifest_docs: int = MAX_MANIFEST_DOCS
    metrics_port: int = 0
    cert_warn_days: int = DEFAULT_WARN_DAYS
    bundle_file: str | None = None
    visibility: VisibilityConfig = field(default_factory=VisibilityConfig)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        bundle_file = (env.get("BUNDLE_FILE") or "").strip() or None
        if bundle_file and env_bool(env.get("WRITE_ENABLED")):
            raise ConfigError("BUNDLE_FILE opens a read-only diagnostics bundle "
                              "and cannot be combined with WRITE_ENABLED.")
        auth = AuthConfig.from_env(env)
        visibility = VisibilityConfig.from_env(env)
        # A per-user mode without a verified identity would either leak or lock out:
        # refuse to start instead (VisibilityConfig.from_env already validated its own values).
        visibility.validate(auth)
        if bundle_file and visibility.per_user:
            raise ConfigError(f"AUTH_VISIBILITY={visibility.mode} cannot be combined with BUNDLE_FILE: "
                              "a bundle has no cluster that could say who may see what.")
        return cls(
            auth=auth,
            visibility=visibility,
            cache_ttl=float(env.get("CACHE_TTL_SECONDS") or "5"),
            cache_mode=cache_mode(env.get("CACHE_MODE")),
            write_enabled=env_bool(env.get("WRITE_ENABLED")),
            write_allow_unauthenticated=env_bool(env.get("WRITE_ALLOW_UNAUTHENTICATED")),
            trusted_origins=frozenset(o.lower().rstrip("/") for o in env_csv(env.get("TRUSTED_ORIGINS"))),
            csp=(env.get("CONTENT_SECURITY_POLICY") or "").strip() or DEFAULT_CSP,
            api_docs_enabled=env_bool(env.get("API_DOCS_ENABLED")),
            allowed_hosts=tuple(env_csv(env.get("ALLOWED_HOSTS"))),
            metrics_port=_port(env.get("METRICS_PORT")),
            cert_warn_days=cert_warn_days(env.get("CERT_EXPIRY_WARN_DAYS")),
            bundle_file=bundle_file,
        )

    @property
    def write_effective(self) -> bool:
        """Write mode as actually in force (WRITE_ENABLED plus its safety gate)."""
        return self.write_enabled and (self.auth.enabled or self.write_allow_unauthenticated)

    def startup_warnings(self) -> list[str]:
        out: list[str] = []
        a = self.auth
        if a.enabled and a.mode == "headers":
            out.append(
                "AUTH_MODE=headers: identity is read from request headers that this app "
                "cannot verify. This is only safe when nothing but the trusted proxy can "
                "reach the pod (enable the NetworkPolicy) - otherwise use AUTH_MODE=jwt.")
        if a.enabled and a.mode == "jwt" and not a.jwt_audience:
            out.append(
                "AUTH_MODE=jwt without AUTH_JWT_AUDIENCE: any token from the issuer is accepted, "
                "including tokens issued to other applications. Set AUTH_JWT_AUDIENCE to this "
                "application's client id.")
        if self.write_enabled and not self.write_effective:
            out.append(
                "WRITE_ENABLED=true is ignored because AUTH_ENABLED=false: write mode needs "
                "authentication. Set WRITE_ALLOW_UNAUTHENTICATED=true to allow it anyway "
                "(local kubeconfig use only).")
        if self.write_effective and not a.enabled:
            out.append(
                "Write mode is on WITHOUT authentication (WRITE_ALLOW_UNAUTHENTICATED=true): "
                "anyone who can reach this port can modify Gateway API objects.")
        if self.write_effective and a.enabled and not a.write_groups:
            out.append(
                "WRITE_ENABLED=true but AUTH_WRITE_GROUPS is empty: all write requests will "
                "be denied with 403.")
        if not a.enabled and not self.write_enabled:
            log.info("authentication is disabled; the app is open to anyone who can reach it")
        out.extend(self.visibility.startup_warnings())
        return out
