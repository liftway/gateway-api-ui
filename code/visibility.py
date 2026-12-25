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

import contextvars
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from auth import MAX_IDENTITY_LEN, MODE_JWT, AuthConfig, ConfigError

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


# ---------------------------------------------------------------------------
# identity mapping (kubectl --oidc-* style)
# ---------------------------------------------------------------------------

# A token claiming thousands of groups must not turn into thousands of reviews; anything
# beyond this is treated as hostile and truncated (logged).
MAX_GROUPS = 64
SYSTEM_AUTHENTICATED = "system:authenticated"
SYSTEM_PREFIX = "system:"


@dataclass(frozen=True)
class Identity:
    """The review identity of one request: prefixed username plus prefixed groups."""

    username: str | None
    groups: tuple[str, ...]


class IdentityMapper:
    """Maps verified token claims to the identity the visibility decision uses.

    Mirrors the API server's --oidc-username-claim/--oidc-username-prefix and
    --oidc-groups-claim/--oidc-groups-prefix: the review name is prefix + claim value,
    so the names match the cluster's RBAC bindings. Groups starting with system: AFTER
    the prefix are dropped (that prefix is reserved for built-in groups; keeping them
    could let a crafted token pose as a cluster group). Every identity gains
    system:authenticated, exactly like a real API server request.
    """

    def __init__(self, cfg: VisibilityConfig) -> None:
        self.cfg = cfg

    def identity(self, claims: Mapping) -> Identity:
        cfg = self.cfg
        raw_user = claims.get(cfg.username_claim)
        username = _clean_id(raw_user)
        if username and cfg.username_prefix:
            username = cfg.username_prefix + username
        groups: list[str] = []
        for g in _claim_groups(claims.get(cfg.groups_claim)):
            name = cfg.groups_prefix + g
            if name.startswith(SYSTEM_PREFIX):
                log.info("dropping claimed group %r: names with the %s* prefix are reserved",
                         name, SYSTEM_PREFIX)
                continue
            groups.append(name)
        unique = list(dict.fromkeys(groups))[:MAX_GROUPS]
        if len(unique) < len(groups):
            log.warning("token claims more than %d groups; the excess are ignored", MAX_GROUPS)
        unique.append(SYSTEM_AUTHENTICATED)
        return Identity(username, tuple(unique))


def _clean_id(value) -> str | None:
    """Normalise an identity string: printable, stripped, bounded (like auth._clean)."""
    if value is None:
        return None
    text = "".join(ch for ch in str(value) if ch.isprintable()).strip()
    return text[:MAX_IDENTITY_LEN] or None


def _claim_groups(value) -> tuple[str, ...]:
    """Groups from a token claim: a JSON array of strings (nested lists are ignored) or
    a comma/semicolon/line-break separated string. Same shapes auth._claim_groups accepts."""
    if isinstance(value, list):
        return tuple(str(x).strip() for x in value
                     if isinstance(x, (str, int)) and str(x).strip())
    if isinstance(value, str):
        text = value.strip().replace("\r", ",").replace("\n", ",")
        return tuple(p.strip() for p in text.replace(";", ",").split(",") if p.strip())
    return ()


# ---------------------------------------------------------------------------
# the decision
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Decision:
    """Which namespaces a user may see.

    `namespaces` is None when the user may read the whole cluster (access-review said
    yes cluster-wide, or the default `all` mode). Otherwise it is the set of visible
    namespace names — possibly empty. `complete` is False when some reviews failed or
    timed out, so the answer may be too small (fail closed); such answers are cached
    only briefly.
    """

    namespaces: frozenset[str] | None
    complete: bool = True

    @classmethod
    def everything(cls) -> Decision:
        return cls(None, True)

    @classmethod
    def nothing(cls, complete: bool = True) -> Decision:
        return cls(frozenset(), complete)

    def allows(self, namespace: str | None) -> bool:
        """Whether `namespace` is visible. None (cluster-scoped objects) is decided by
        the caller by kind — the wrapper shows GatewayClasses to everyone."""
        if self.namespaces is None:
            return True
        return namespace is not None and namespace in self.namespaces

    @property
    def limited(self) -> bool:
        """True when the user sees a subset rather than the whole cluster."""
        return self.namespaces is not None


VISIBLE = Decision.everything()
HIDDEN = Decision.nothing()              # complete "nothing" (e.g. no usable identity)
HIDDEN_INCOMPLETE = Decision.nothing(complete=False)


def selector_matches(sel: Selector, labels: Mapping[str, str]) -> bool:
    """Kubernetes LabelSelector semantics (labels.Requirement.Matches)."""
    for key, value in sel.match_labels:
        if labels.get(key) != value:
            return False
    for key, op, values in sel.match_expressions:
        actual = labels.get(key)
        if op == "In":
            if actual is None or actual not in values:
                return False
        elif op == "NotIn":
            # a missing key satisfies NotIn, like the API server
            if actual is not None and actual in values:
                return False
        elif op == "Exists":
            if actual is None:
                return False
        elif op == "DoesNotExist" and actual is not None:
            return False
    return True


@dataclass(frozen=True)
class Sources:
    """The cluster facts the decision needs, as callables so tests can fake them.

    candidates: namespaces that hold dashboard objects (access-review reviews those one
    by one); None when the list itself cannot be read.
    namespace_labels: {namespace: labels} for static selectors; None when unreadable.
    namespace_names: all namespace names, for intersecting static name entries; None
    when unreadable (the configured names are then used as-is).
    """

    candidates: Callable[[], tuple[str, ...] | None] = lambda: ()
    namespace_labels: Callable[[], dict[str, dict[str, str]] | None] = lambda: {}
    namespace_names: Callable[[], tuple[str, ...] | None] = lambda: ()


Reviewer = Callable[[dict], bool]  # runs one SubjectAccessReview; raises on failure


class Resolver:
    """Caches per-user visibility decisions; singleflies concurrent computations.

    Fail-closed everywhere: an error, a timeout or an unusable identity hides
    namespaces, it never shows them. Complete decisions live cache_seconds; incomplete
    ones only a few seconds so a recovered API server is noticed quickly.
    """

    INCOMPLETE_SECONDS = 5.0
    MAX_CACHE_ENTRIES = 512
    MAX_LOCKS = 1024

    def __init__(self, cfg: VisibilityConfig, sources: Sources, reviewer: Reviewer | None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self.sources = sources
        self.reviewer = reviewer
        self._clock = clock
        self._mapper = IdentityMapper(cfg)
        self._cache: OrderedDict[tuple, tuple[Decision, float]] = OrderedDict()
        self._mu = threading.Lock()
        self._locks: OrderedDict[tuple, threading.Lock] = OrderedDict()
        # Budget for ONE full decision (all its reviews), not per review.
        self.deadline_seconds = 10.0
        self.parallel = 8

    # -- identity / cache key ------------------------------------------------

    def identity_of(self, principal) -> Identity:
        return self._mapper.identity(getattr(principal, "claims", None) or {})

    @staticmethod
    def key_of(identity: Identity) -> tuple:
        return (identity.username, identity.groups)

    # -- public API ------------------------------------------------------------

    def visible(self, principal) -> Decision:
        """The cached (or freshly computed) decision for this principal."""
        identity = self.identity_of(principal)
        key = self.key_of(identity)
        with self._mu:
            entry = self._cache.get(key)
            if entry and entry[1] > self._clock():
                self._cache.move_to_end(key)
                return entry[0]
        lock = self._lock_for(key)
        if not lock.acquire(timeout=self.deadline_seconds + 5.0):
            # The owner is still computing (or stuck): fail closed, cache nothing.
            return HIDDEN_INCOMPLETE
        try:
            with self._mu:
                entry = self._cache.get(key)
                if entry and entry[1] > self._clock():
                    self._cache.move_to_end(key)
                    return entry[0]
            decision = self._compute(identity)
            ttl = self.cfg.cache_seconds if decision.complete else self.INCOMPLETE_SECONDS
            with self._mu:
                self._cache[key] = (decision, self._clock() + ttl)
                self._cache.move_to_end(key)
                while len(self._cache) > self.MAX_CACHE_ENTRIES:
                    self._cache.popitem(last=False)
            return decision
        finally:
            lock.release()

    def refresh(self, principal) -> None:
        """Drop the caller's cached decision (used by /api/refresh)."""
        key = self.key_of(self.identity_of(principal))
        with self._mu:
            self._cache.pop(key, None)

    def _lock_for(self, key: tuple) -> threading.Lock:
        with self._mu:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
                self._locks.move_to_end(key)
                while len(self._locks) > self.MAX_LOCKS:
                    self._locks.popitem(last=False)
            return lock

    # -- computation -----------------------------------------------------------

    def _compute(self, identity: Identity) -> Decision:
        if self.cfg.mode == VISIBILITY_STATIC:
            return self._static(identity)
        return self._access_review(identity)

    # -- static mode -----------------------------------------------------------

    def _static(self, identity: Identity) -> Decision:
        groups = set(identity.groups)
        names: set[str] = set()
        selectors: list[Selector] = []
        matched = False
        for group, entries in self.cfg.static_groups.items():
            if group not in groups:
                continue
            matched = True
            for entry in entries:
                if isinstance(entry, str):
                    names.add(entry)
                else:
                    selectors.append(entry)
        if not matched:
            return Decision.nothing()
        if selectors:
            labels = self.sources.namespace_labels()   # None = unreadable: fail closed
            if labels is None:
                log.warning("cannot read namespace labels; static selectors stay unresolved")
                return Decision(frozenset(names), complete=False)
            for sel in selectors:
                for ns, ns_labels in labels.items():
                    if selector_matches(sel, ns_labels):
                        names.add(ns)
        known = self.sources.namespace_names()
        if known:   # None (unreadable) or empty (listing refused) leaves the names as-is
            names &= set(known)
        return Decision(frozenset(names), complete=True)

    # -- access-review mode ----------------------------------------------------

    def _access_review(self, identity: Identity) -> Decision:
        if not identity.username or self.reviewer is None:
            # No usable review identity (e.g. a token without the configured claim):
            # nothing is visible; complete, because retrying cannot change it.
            return Decision.nothing()
        try:
            cluster_wide = self._review(identity, None)
        except Exception as exc:  # any failure hides namespaces, never shows them
            log.info("cluster-wide review failed: %s: %s", type(exc).__name__, exc)
            return HIDDEN_INCOMPLETE
        if cluster_wide:
            return Decision.everything()          # cluster-wide list permission
        candidates = self.sources.candidates()
        if candidates is None:
            log.warning("cannot list candidate namespaces; visibility stays undetermined")
            return HIDDEN_INCOMPLETE
        if not candidates:
            return Decision.nothing()
        allowed, complete = self._review_namespaces(identity, candidates)
        return Decision(frozenset(allowed), complete=complete)

    def _review(self, identity: Identity, namespace: str | None) -> bool:
        """One SubjectAccessReview; raises on transport/authority errors."""
        attributes: dict = {"verb": "list", "group": "gateway.networking.k8s.io",
                            "resource": "httproutes"}
        if namespace:
            attributes["namespace"] = namespace
        spec = {"apiVersion": "authorization.k8s.io/v1", "kind": "SubjectAccessReview",
                "spec": {"user": identity.username, "groups": list(identity.groups),
                         "resourceAttributes": attributes}}
        return self.reviewer(spec)

    def _review_namespaces(self, identity: Identity,
                           candidates: tuple[str, ...]) -> tuple[set[str], bool]:
        """Review candidate namespaces in parallel under one overall deadline."""
        deadline = self._clock() + self.deadline_seconds
        allowed: set[str] = set()
        failures = 0
        with ThreadPoolExecutor(max_workers=min(self.parallel, max(len(candidates), 1))) as pool:
            futures = {pool.submit(self._review_one, identity, ns, deadline): ns
                       for ns in candidates}
            for future in as_completed(futures):
                ok, error = future.result()
                if ok:
                    allowed.add(futures[future])
                elif error:
                    failures += 1
        if failures:
            log.warning("%d namespace review(s) failed or timed out; "
                        "those namespaces stay hidden", failures)
        return allowed, failures == 0

    def _review_one(self, identity: Identity, ns: str,
                    deadline: float) -> tuple[bool, str | None]:
        """(allowed, error) for one namespace; errors are reported, never raised."""
        if self._clock() >= deadline:
            return False, "deadline passed"
        try:
            return self._review(identity, ns), None
        except Exception as exc:
            log.info("review for namespace %s failed: %s: %s", ns, type(exc).__name__, exc)
            return False, f"{type(exc).__name__}: {exc}"


def write_review_spec(identity: Identity, group: str, resource: str, verb: str,
                      namespace: str | None) -> dict:
    """One SubjectAccessReview spec for a WRITE verb (the read reviews always ask `list`).

    app.py runs this fresh for every apply/delete so a user cannot write into a
    namespace their (cached) read decision shows; `namespace` is omitted for
    cluster-scoped kinds, where the apiserver answers for the cluster-wide permission."""
    attributes: dict = {"verb": verb, "group": group, "resource": resource}
    if namespace:
        attributes["namespace"] = namespace
    return {"apiVersion": "authorization.k8s.io/v1", "kind": "SubjectAccessReview",
            "spec": {"user": identity.username, "groups": list(identity.groups),
                     "resourceAttributes": attributes}}


# ---------------------------------------------------------------------------
# the principal of the running request
# ---------------------------------------------------------------------------

_principal: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "visibility_principal", default=None)


def set_principal(principal) -> contextvars.Token:
    """Make `principal` visible to ScopedKube for the rest of this execution context.

    GuardMiddleware sets it for /api/* only and resets it in a finally, so /metrics,
    the metrics-server thread and any background work never see a principal."""
    return _principal.set(principal)


def reset_principal(token: contextvars.Token) -> None:
    _principal.reset(token)


def current_principal():
    """The principal of the running request, or None outside one (threads, tests)."""
    return _principal.get()


class WriteNotAllowed(Exception):
    """A write the caller's (cached) visibility decision does not allow.

    Raised by ScopedKube as the second line of defence behind the fresh reviews in
    app.py; the endpoints translate it into the same 403 as any other write refusal."""


# ---------------------------------------------------------------------------
# conflict findings as seen by a limited user
# ---------------------------------------------------------------------------

HIDDEN_NS_TEXT = "a namespace you cannot see"
HIDDEN_ROUTE_TEXT = "a route in a namespace you cannot see"
# Characters that continue a namespace or object name ("ns/name", hyphenated names):
# a token only counts when it stands alone, so "team-b" never matches inside "team-b-web".
_NAME_CHARS = "A-Za-z0-9_./-"


def _token_pattern(name: str) -> str:
    return rf"(?<![{_NAME_CHARS}]){re.escape(name)}(?![{_NAME_CHARS}])"


def _rewrite(text: str | None, tokens: list[tuple[str, str]]) -> str | None:
    """Replace every standalone occurrence of the given names in free text.

    Longer tokens first, so "team-b/web" is rewritten before its "team-b" prefix.
    """
    if not text or not tokens:
        return text
    for token, replacement in sorted(tokens, key=lambda pair: len(pair[0]), reverse=True):
        text = re.sub(_token_pattern(token), replacement.replace("\\", "\\\\"), text)
    return text


def sanitize_findings(value: dict, decision: Decision) -> dict:
    """The conflict analysis as seen by a user with a limited decision.

    Findings that name no visible object are dropped; in the rest, hidden object
    references are removed and every mention of a hidden route or namespace in the free
    text becomes "a route in a namespace you cannot see", so mixed findings (a visible
    and a hidden route in conflict) are still reported without naming the hidden side.
    Copies everything it touches: the memoized raw analysis stays intact for other users.

    The result carries no counts/byObject/byObjectAll — the caller recomputes them from
    `findings` (they belong to the conflicts module, which this module does not import).
    """
    def visible(ns: str | None) -> bool:
        return ns is None or decision.allows(ns)

    kept: list[dict] = []
    for f in value.get("findings") or []:
        objs = f.get("objects") or []
        if not any(visible(o.get("namespace")) for o in objs):
            continue
        gns = (f.get("gateway") or "").split("/", 1)[0] or None
        tokens: list[tuple[str, str]] = []
        for o in objs:
            if not visible(o.get("namespace")):
                tokens.append((f"{o.get('namespace')}/{o.get('name')}", HIDDEN_ROUTE_TEXT))
        if not visible(gns):
            tokens.append((gns, HIDDEN_NS_TEXT))
        for ns in f.get("namespaces") or []:
            if not visible(ns):
                tokens.append((ns, HIDDEN_NS_TEXT))
        out = {**f, "objects": [o for o in objs if visible(o.get("namespace"))]}
        for text_field in ("message", "title", "tieBreak"):
            out[text_field] = _rewrite(out.get(text_field), tokens)
        # any namespace list (e.g. cross-namespace hostname claims) shows only the visible ones
        if f.get("namespaces"):
            out["namespaces"] = [ns for ns in f["namespaces"] if visible(ns)]
        if not visible(gns):
            # the tester link carries the hidden gateway's listener hostname and port
            out["tester"] = None
        kept.append(out)
    return {**value, "findings": kept,
            "skippedListeners": [s for s in value.get("skippedListeners") or []
                                 if visible((s.get("gateway") or "").split("/", 1)[0] or None)]}


# ---------------------------------------------------------------------------
# the per-user client wrapper
# ---------------------------------------------------------------------------

# Plurals of the route kinds: visible routes can reference a hidden Gateway, and those
# references are what the reduced Gateway view is built from.
_ROUTE_PLURALS = ("httproutes", "grpcroutes", "tlsroutes", "tcproutes", "udproutes")


def _reduced_gateway(g: dict, used: set[tuple]) -> dict:
    """A Gateway cut down to what a visible route reveals about it.

    Kept: name, class and the listeners the route uses (name, port, protocol). Cut: every
    listener hostname, TLS material, allowedRoutes, addresses, conditions (so no controller
    messages) and attached-route counts. `_reduced` marks it; model.gateway_view surfaces
    that as `reduced: true`.
    """
    md = g.get("metadata") or {}
    listeners = [
        {"name": ls.get("name"), "port": ls.get("port"), "protocol": ls.get("protocol")}
        for ls in (g.get("spec") or {}).get("listeners") or []
        if any((sec is None or sec == ls.get("name")) and (port is None or port == ls.get("port"))
               for sec, port in used)
    ]
    return {
        "apiVersion": g.get("apiVersion"),
        "kind": g.get("kind") or "Gateway",
        "metadata": {"name": md.get("name"), "namespace": md.get("namespace"),
                     "uid": md.get("uid"), "creationTimestamp": md.get("creationTimestamp"),
                     "resourceVersion": md.get("resourceVersion")},
        "spec": {"gatewayClassName": (g.get("spec") or {}).get("gatewayClassName"),
                 "listeners": listeners},
        "status": {"conditions": []},
        "_reduced": True,
    }


class ScopedKube:
    """The KubeClient a request sees: every listing filtered to the caller's decision.

    Wraps the shared KubeClient and offers the same surface, so app.py needs no per-call
    checks. Objects in namespaces the principal cannot read are not listed at all;
    cluster-scoped kinds (GatewayClass) are visible to everyone. A Gateway in a hidden
    namespace that a VISIBLE route attaches to is listed in reduced form (see
    `_reduced_gateway`) by cluster-wide `list_gateway("gateways")` only, so graphs and
    topology stay connected without leaking its details; `list_kind("Gateway")` never
    serves reduced objects, so /api/object answers 404 for them.

    Fail-closed everywhere: with no principal in the context (a background thread, a
    wiring mistake) nothing is visible.
    """

    def __init__(self, inner, resolver: Resolver) -> None:
        self._inner = inner
        self._resolver = resolver

    # -- decision ------------------------------------------------------------

    def _decision(self) -> Decision:
        p = current_principal()
        if p is None:
            return HIDDEN
        return self._resolver.visible(p)

    @staticmethod
    def _ns_of(o: dict) -> str | None:
        return (o.get("metadata") or {}).get("namespace")

    def _check_write(self, obj: dict) -> None:
        """Second line of defence behind the fresh reviews in app.py: even a stale cached
        decision must allow the namespace, or the write is refused here."""
        d = self._decision()
        if d.namespaces is not None and not d.allows((obj.get("metadata") or {}).get("namespace")):
            raise WriteNotAllowed("namespace not visible to this user")

    # -- listings ------------------------------------------------------------

    def list_gateway(self, plural: str, namespace: str | None = None) -> list[dict]:
        d = self._decision()
        if d.namespaces is None or plural == "gatewayclasses":
            return self._inner.list_gateway(plural, namespace)
        if namespace is not None:
            return self._inner.list_gateway(plural, namespace) if d.allows(namespace) else []
        items = [o for o in self._inner.list_gateway(plural) if d.allows(self._ns_of(o))]
        if plural == "gateways":
            items.extend(self._referenced_reduced(d))
        return items

    def list_kind(self, kind: str, namespace: str | None = None) -> list[dict]:
        d = self._decision()
        if d.namespaces is None or kind == "GatewayClass":
            return self._inner.list_kind(kind, namespace)
        if namespace is not None:
            return self._inner.list_kind(kind, namespace) if d.allows(namespace) else []
        return [o for o in self._inner.list_kind(kind) if d.allows(self._ns_of(o))]

    def list_ai(self, plural: str, namespace: str | None = None) -> list[dict]:
        d = self._decision()
        if d.namespaces is None:
            return self._inner.list_ai(plural, namespace)
        if namespace is not None:
            return self._inner.list_ai(plural, namespace) if d.allows(namespace) else []
        return [o for o in self._inner.list_ai(plural) if d.allows(self._ns_of(o))]

    def list_namespaces(self) -> list[str]:
        d = self._decision()
        if d.namespaces is None:
            return self._inner.list_namespaces()
        return [ns for ns in self._inner.list_namespaces() if ns in d.namespaces]

    def namespace_labels(self) -> dict[str, dict[str, str]] | None:
        """Labels of the visible namespaces only (selector checks on hidden ones must
        not match); None stays None (unreadable)."""
        d = self._decision()
        raw = self._inner.namespace_labels()
        if d.namespaces is None or raw is None:
            return raw
        return {ns: labels for ns, labels in raw.items() if ns in d.namespaces}

    def certificates(self, namespace: str | None = None) -> tuple[list[dict], str]:
        d = self._decision()
        if d.namespaces is None:
            return self._inner.certificates(namespace)
        if namespace is not None:
            return ([], "ok") if not d.allows(namespace) else self._inner.certificates(namespace)
        items, state = self._inner.certificates()
        return ([c for c in items if d.allows(self._ns_of(c))], state)

    def list_services(self, namespace: str | None = None) -> dict[str, dict]:
        return self._visible_map(self._inner.list_services(namespace), namespace)

    def endpoint_counts(self, namespace: str | None = None) -> dict[str, int]:
        return self._visible_map(self._inner.endpoint_counts(namespace), namespace)

    def conflicts_seed(self) -> tuple:
        """The FULL lists for the conflict analysis — no filtering here. Findings are
        computed cluster-wide and sanitized per user afterwards (app._conflicts), so a
        conflict between a visible and a hidden route is still reported to the user who
        may see one of the two."""
        return self._inner.conflicts_seed()

    def _referenced_reduced(self, d: Decision) -> list[dict]:
        """Reduced raw objects for hidden Gateways that visible routes attach to."""
        used: dict[tuple[str, str], set[tuple]] = {}
        for plural in _ROUTE_PLURALS:
            for r in self._inner.list_gateway(plural):
                rns = self._ns_of(r)
                if not d.allows(rns):
                    continue
                for p in (r.get("spec") or {}).get("parentRefs") or []:
                    if (p.get("kind") or "Gateway") != "Gateway" or \
                            (p.get("group") or "gateway.networking.k8s.io") != "gateway.networking.k8s.io":
                        continue          # a parentRef of another group/kind is not this Gateway
                    gns = p.get("namespace") or rns
                    gname = p.get("name")
                    if not gname or d.allows(gns):
                        continue          # visible gateways are listed in full anyway
                    used.setdefault((gns, gname), set()).add((p.get("sectionName"), p.get("port")))
        if not used:
            return []
        by_key = {(self._ns_of(g), (g.get("metadata") or {}).get("name")): g
                  for g in self._inner.list_gateway("gateways")}
        return [_reduced_gateway(g, used[key]) for key, g in by_key.items() if key in used]

    def _visible_map(self, mapping: dict, namespace: str | None) -> dict:
        """{ns/name: value} mappings (services, endpoint counts) filtered like listings."""
        d = self._decision()
        if d.namespaces is None:
            return mapping
        if namespace is not None:
            return mapping if d.allows(namespace) else {}
        return {k: v for k, v in mapping.items() if d.allows(k.split("/", 1)[0])}

    # -- writes (double-checked; the fresh reviews live in app.py) ------------

    def apply_object(self, obj: dict, dry_run: bool = False) -> dict:
        self._check_write(obj)
        return self._inner.apply_object(obj, dry_run)

    def delete_object(self, kind: str, name: str, namespace: str | None) -> None:
        self._check_write({"kind": kind, "metadata": {"name": name, "namespace": namespace}})
        self._inner.delete_object(kind, name, namespace)

    # -- everything else -------------------------------------------------------

    def __getattr__(self, name: str):
        """Attributes and methods without object data (in_cluster, invalidate,
        incomplete, private client state such as _resolved_version) go straight to
        the wrapped client; protocol dunders are not forwarded."""
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return getattr(self._inner, name)
