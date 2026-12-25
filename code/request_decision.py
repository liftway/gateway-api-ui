"""One visibility decision per request, asked from the resolver at most once.

Every listing through ScopedKube and every object check through `can_see` asks
for the caller's decision; each ask went through `Resolver.visible`, which maps
the token claims and takes the resolver's lock again. On a graph with a
backendRef per rule that is one ask per reference — thousands per request — all
for the same answer. The first ask in a request's execution context computes the
Decision through the resolver; every later ask in the same context is served
that same object. Each request runs in its own context, so a decision never
leaks to another request or another user; `forget` drops the snapshot, the same
way `Resolver.refresh` drops the resolver's own cache.
"""

from __future__ import annotations

import contextvars

from visibility import HIDDEN, Decision

# (resolver, principal, decision) of the ask this context already made, or None.
# Compared by identity: the principal object is pinned for the request by the
# middleware, the resolver lives as long as the app.
_memo: contextvars.ContextVar[tuple[object, object, Decision] | None] = contextvars.ContextVar(
    "request_decision", default=None)


class RequestDecision:
    """A decision source with the resolver's `.visible` surface, asked once per request."""

    def __init__(self, resolver) -> None:
        self._resolver = resolver

    def visible(self, principal) -> Decision:
        if principal is None:
            return HIDDEN
        memo = _memo.get()
        if memo is not None and memo[0] is self._resolver and memo[1] is principal:
            return memo[2]
        decision = self._resolver.visible(principal)
        _memo.set((self._resolver, principal, decision))
        return decision

    def forget(self, principal) -> None:
        """Drop the snapshot, e.g. after POST /api/refresh dropped the resolver's cache."""
        memo = _memo.get()
        if memo is not None and memo[0] is self._resolver and memo[1] is principal:
            _memo.set(None)
