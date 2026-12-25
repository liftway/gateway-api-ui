"""Per-user namespace visibility (issue #23).

Three modes, chosen with AUTH_VISIBILITY:

- `all` (default): everyone who passes authentication sees the whole cluster — the
  behaviour of every release before this feature.
- `access-review`: the dashboard asks the API server (SubjectAccessReview) whether this
  user may `list` HTTPRoutes cluster-wide; when not, it reviews every namespace that
  holds dashboard objects and keeps the allowed ones.
- `static`: a configured group -> namespaces map decides what each user sees.

This module owns the configuration and the decision logic. It never talks to the cluster
itself: access-review reviews go through a reviewer callable and static mode reads
namespace labels through a small adapter, so tests can fake both. The request path is
filtered in exactly one place — the ScopedKube wrapper further down, which stands in
front of KubeClient for every /api/* request.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from auth import MODE_JWT, AuthConfig, ConfigError

log = logging.getLogger("gateway-api-ui")

VISIBILITY_ALL = "all"
VISIBILITY_ACCESS_REVIEW = "access-review"
VISIBILITY_STATIC = "static"
VISIBILITY_MODES = (VISIBILITY_ALL, VISIBILITY_ACCESS_REVIEW, VISIBILITY_STATIC)

# Kubernetes namespace names are DNS labels.
_NS_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

# LabelSelector operators the API server accepts (Kubernetes semantics).
SELECTOR_OPERATORS = ("In", "NotIn", "Exists", "DoesNotExist")


@dataclass(frozen=True)
class Selector:
    """A Kubernetes LabelSelector: every matchLabel and every matchExpression must hold."""

    match_labels: tuple[tuple[str, str], ...] = ()
    match_expressions: tuple[tuple[str, str, tuple[str, ...]], ...] = ()


def _label_value(group: str, value) -> str:
    """Selector values arrive as JSON scalars; Kubernetes label values are strings."""
    if isinstance(value, str):
        return value
    if isinstance(value, (bool, int, float)):
        return str(value)
    raise ConfigError(
        f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: label values must be strings, got {value!r}")


def _parse_selector(group: str, raw) -> Selector:
    if not isinstance(raw, dict):
        raise ConfigError(
            f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: a selector must be a JSON object")
    unknown = sorted(set(raw) - {"matchLabels", "matchExpressions"})
    if unknown:
        raise ConfigError(
            f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: unknown selector key(s) {unknown}; "
            "expected matchLabels and/or matchExpressions")
    ml = raw.get("matchLabels")
    me = raw.get("matchExpressions")
    if ml is None and me is None:
        raise ConfigError(
            f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: a selector needs matchLabels "
            "or matchExpressions")
    labels: list[tuple[str, str]] = []
    if ml is not None:
        if not isinstance(ml, dict):
            raise ConfigError(
                f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: matchLabels must be a JSON object")
        for key, value in ml.items():
            name = str(key).strip()
            if not name:
                raise ConfigError(
                    f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: label keys must not be empty")
            labels.append((name, _label_value(group, value)))
    exprs: list[tuple[str, str, tuple[str, ...]]] = []
    if me is not None:
        if not isinstance(me, list) or not me:
            raise ConfigError(
                f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: matchExpressions must be a "
                "non-empty JSON array")
        for item in me:
            if not isinstance(item, dict):
                raise ConfigError(
                    f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: every matchExpression "
                    "must be a JSON object")
            op = item.get("operator")
            if not isinstance(op, str) or op not in SELECTOR_OPERATORS:
                raise ConfigError(
                    f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: operator must be one of "
                    f"{', '.join(SELECTOR_OPERATORS)}, got {op!r}")
            key = item.get("key")
            if not isinstance(key, str) or not key.strip():
                raise ConfigError(
                    f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: every matchExpression "
                    "needs a non-empty key")
            raw_values = item.get("values")
            if raw_values is not None and not isinstance(raw_values, list):
                raise ConfigError(
                    f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: expression values must be "
                    "a JSON array")
            values = tuple(_label_value(group, v) for v in (raw_values or []))
            if op in ("In", "NotIn") and not values:
                raise ConfigError(
                    f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: operator {op} needs at "
                    "least one value")
            if op in ("Exists", "DoesNotExist") and values:
                raise ConfigError(
                    f"AUTH_VISIBILITY_STATIC_GROUPS[{group!r}]: operator {op} takes no values")
            exprs.append((key.strip(), op, values))
    return Selector(tuple(labels), tuple(exprs))


def _parse_static_groups(raw: str | None) -> dict[str, tuple]:
    """Parse AUTH_VISIBILITY_STATIC_GROUPS (JSON).

    Parsed in every mode so a broken value is caught at start-up even when the variable
    is currently unused. Entries are namespace names (strings) or selectors (objects).
    """
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"AUTH_VISIBILITY_STATIC_GROUPS is not valid JSON: {exc.msg} "
            f"(line {exc.lineno}, column {exc.colno})") from None
    if not isinstance(data, dict):
        raise ConfigError(
            "AUTH_VISIBILITY_STATIC_GROUPS must be a JSON object mapping group names to "
            "a list of namespaces or selectors")
    out: dict[str, tuple] = {}
    for group, entries in data.items():
        name = group.strip() if isinstance(group, str) else ""
        if not name:
            raise ConfigError("AUTH_VISIBILITY_STATIC_GROUPS: group names must be non-empty strings")
        if not isinstance(entries, list) or not entries:
            raise ConfigError(
                f"AUTH_VISIBILITY_STATIC_GROUPS[{name!r}] must map to a non-empty JSON "
                "array of namespaces or selectors")
        parsed: list = []
        for entry in entries:
            if isinstance(entry, str):
                ns = entry.strip()
                if not _NS_NAME.match(ns):
                    raise ConfigError(
                        f"AUTH_VISIBILITY_STATIC_GROUPS[{name!r}]: {entry!r} is not a "
                        "valid namespace name (lower-case DNS label)")
                parsed.append(ns)
            else:
                parsed.append(_parse_selector(name, entry))
        out[name] = tuple(parsed)
    return out


def _seconds(env: Mapping[str, str], name: str, default: float, minimum: float) -> float:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number of seconds, got {raw!r}") from None
    if not value >= minimum:  # also rejects NaN, which compares False to everything
        raise ConfigError(f"{name} must be {minimum} or more, got {raw!r}")
    return value


@dataclass(frozen=True)
class VisibilityConfig:
    """Everything AUTH_VISIBILITY* configures; parsed once at start-up."""

    mode: str = VISIBILITY_ALL
    # Username claim/prefix and group prefix, mirroring the API server's --oidc-* flags:
    # the review identity is prefix + claim value, so the names match the RBAC bindings.
    username_claim: str = "sub"
    username_prefix: str = ""
    groups_claim: str = "groups"
    groups_prefix: str = ""
    cache_seconds: float = 60.0
    # group name (after prefix) -> tuple of namespace names / Selector objects
    static_groups: Mapping[str, tuple] = field(default_factory=dict, compare=False)

    @property
    def per_user(self) -> bool:
        """True when visibility is decided per user, i.e. anything but `all`."""
        return self.mode != VISIBILITY_ALL

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> VisibilityConfig:
        env = os.environ if env is None else env
        raw = (env.get("AUTH_VISIBILITY") or "").strip().lower()
        mode = raw or VISIBILITY_ALL
        if mode not in VISIBILITY_MODES:
            raise ConfigError(
                f"AUTH_VISIBILITY must be one of {', '.join(VISIBILITY_MODES)}, got {raw!r}")

        def s(name: str, default: str) -> str:
            return (env.get(name) or "").strip() or default

        return cls(
            mode=mode,
            username_claim=s("AUTH_VISIBILITY_USERNAME_CLAIM", "sub"),
            username_prefix=(env.get("AUTH_VISIBILITY_USERNAME_PREFIX") or "").strip(),
            groups_claim=s("AUTH_VISIBILITY_GROUPS_CLAIM", "groups"),
            groups_prefix=(env.get("AUTH_VISIBILITY_GROUPS_PREFIX") or "").strip(),
            cache_seconds=_seconds(env, "AUTH_VISIBILITY_CACHE_SECONDS", 60.0, 1.0),
            static_groups=_parse_static_groups(env.get("AUTH_VISIBILITY_STATIC_GROUPS")),
        )

    def validate(self, auth: AuthConfig) -> None:
        """Refuse combinations that cannot work; called from Settings.from_env."""
        if self.mode == VISIBILITY_ALL:
            return
        if not (auth.enabled and auth.mode == MODE_JWT):
            raise ConfigError(
                f"AUTH_VISIBILITY={self.mode} requires AUTH_ENABLED=true and AUTH_MODE=jwt: "
                "per-user visibility needs a verified user and group list from a signed token")
        if not self.username_claim:
            raise ConfigError("AUTH_VISIBILITY_USERNAME_CLAIM must not be empty")
        if not self.groups_claim:
            raise ConfigError("AUTH_VISIBILITY_GROUPS_CLAIM must not be empty")

    def startup_warnings(self) -> list[str]:
        out: list[str] = []
        if self.mode == VISIBILITY_STATIC and not self.static_groups:
            out.append(
                "AUTH_VISIBILITY=static but AUTH_VISIBILITY_STATIC_GROUPS is empty: "
                "signed-in users will not see any namespaces.")
        return out
