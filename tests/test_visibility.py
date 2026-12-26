"""AUTH_VISIBILITY: configuration, decisions and start-up refusal (issue #23)."""

import json
import threading
import time

import pytest
from auth import ConfigError, Principal
from settings import Settings
from visibility import (
    MAX_GROUPS,
    Decision,
    IdentityMapper,
    Resolver,
    Selector,
    Sources,
    VisibilityConfig,
    selector_matches,
)

JWT = {"AUTH_ENABLED": "true", "AUTH_MODE": "jwt",
       "AUTH_JWT_JWKS_URL": "https://idp/jwks", "AUTH_JWT_ISSUER": "https://idp"}


# ---------------------------------------------------------------------------
# modes and configuration
# ---------------------------------------------------------------------------

def test_default_mode_is_all():
    s = Settings.from_env({})
    assert s.visibility.mode == "all" and not s.visibility.per_user
    assert s.visibility.username_claim == "sub"
    assert s.visibility.groups_claim == "groups"
    assert s.visibility.username_prefix == "" and s.visibility.groups_prefix == ""


def test_mode_is_case_insensitive_and_trimmed():
    v = Settings.from_env({**JWT, "AUTH_VISIBILITY": " Access-Review "}).visibility
    assert v.mode == "access-review" and v.per_user


def test_access_review_mode_parses_identity_mapping():
    env = {**JWT, "AUTH_VISIBILITY": "access-review",
           "AUTH_VISIBILITY_USERNAME_CLAIM": "email",
           "AUTH_VISIBILITY_USERNAME_PREFIX": "oidc:",
           "AUTH_VISIBILITY_GROUPS_PREFIX": "oidc:",
           "AUTH_VISIBILITY_CACHE_SECONDS": "30"}
    v = Settings.from_env(env).visibility
    assert v.mode == "access-review"
    assert v.username_claim == "email" and v.username_prefix == "oidc:"
    assert v.groups_prefix == "oidc:" and v.cache_seconds == 30.0


@pytest.mark.parametrize("env", [
    {"AUTH_VISIBILITY": "everything"},                       # unknown mode
    {"AUTH_VISIBILITY": "access-review"},                    # authentication off
    {"AUTH_ENABLED": "true", "AUTH_VISIBILITY": "static"},   # headers mode: no verified token
    {**JWT, "AUTH_ENABLED": "false", "AUTH_VISIBILITY": "access-review"},
    {**JWT, "AUTH_VISIBILITY": "access-review", "AUTH_VISIBILITY_CACHE_SECONDS": "0"},
    {**JWT, "AUTH_VISIBILITY": "access-review", "AUTH_VISIBILITY_CACHE_SECONDS": "nope"},
    {**JWT, "AUTH_VISIBILITY": "access-review", "AUTH_VISIBILITY_CACHE_SECONDS": "nan"},
])
def test_bad_config_refuses_to_start(env):
    with pytest.raises(ConfigError):
        Settings.from_env(env)


def test_static_mode_parses_names_and_selectors():
    groups = {"team-a": ["ns1", "ns2"],
              "team-b": [{"matchLabels": {"team": "b"}},
                         {"matchExpressions": [{"key": "tier", "operator": "In",
                                               "values": ["gold", "silver"]}]}]}
    env = {**JWT, "AUTH_VISIBILITY": "static",
           "AUTH_VISIBILITY_STATIC_GROUPS": json.dumps(groups)}
    v = Settings.from_env(env).visibility
    assert v.mode == "static" and v.per_user
    assert v.static_groups["team-a"] == ("ns1", "ns2")
    sel = v.static_groups["team-b"]
    assert sel[0].match_labels == (("team", "b"),) and not sel[0].match_expressions
    assert sel[1].match_expressions == (("tier", "In", ("gold", "silver")),)


def test_static_entries_are_trimmed():
    groups = {"team": [" ns1 ", {"matchLabels": {"weight": "5"}}]}
    env = {**JWT, "AUTH_VISIBILITY": "static",
           "AUTH_VISIBILITY_STATIC_GROUPS": json.dumps(groups)}
    v = Settings.from_env(env).visibility
    assert v.static_groups["team"][0] == "ns1"
    assert v.static_groups["team"][1].match_labels == (("weight", "5"),)


@pytest.mark.parametrize("raw", [
    "{",                                                       # not JSON
    "[]",                                                      # not an object
    '{"team": "ns1"}',                                         # value not a list
    '{"team": []}',                                            # empty list
    '{"": ["ns1"]}',                                           # empty group name
    '{"team": ["UPPER"]}',                                     # namespaces are lower case
    '{"team": ["ns_1"]}',                                      # underscore is not a DNS label
    '{"team": [42]}',                                          # entry of no known shape
    '{"team": [{"matchLabels": {"a": "b"}, "extra": 1}]}',     # unknown selector key
    '{"team": [{"matchExpressions": []}]}',                    # empty matchExpressions
    '{"team": [{"matchExpressions": [{"key": "a", "operator": "Between", "values": ["x"]}]}]}',
    '{"team": [{"matchExpressions": [{"key": "a", "operator": "In", "values": []}]}]}',
    '{"team": [{"matchExpressions": [{"key": "a", "operator": "Exists", "values": ["x"]}]}]}',
    '{"team": [{"matchExpressions": [{"operator": "In", "values": ["x"]}]}]}',   # no key
    '{"team": [{"matchExpressions": [{"key": "a", "operator": "In", "values": {"x": 1}}]}]}',
    '{"team": [{"matchLabels": "a=b"}]}',
    '{"team": [{"matchLabels": {"": "a"}}]}',
    '{"team": [{"matchLabels": {"a": ["b"]}}]}',
    '{"team": [{"matchLabels": {"a": true}}]}',                # label values are strings
    '{"team": [{"matchLabels": {"a": 1.0}}]}',
    '{"team": [{"matchLabels": {}}]}',                         # would match every namespace
    '{"team": ["ns1"], "/Team": ["ns2"]}',                     # one group, written twice
])
def test_bad_static_groups_refuse_to_start(raw):
    env = {**JWT, "AUTH_VISIBILITY": "static", "AUTH_VISIBILITY_STATIC_GROUPS": raw}
    with pytest.raises(ConfigError):
        Settings.from_env(env)


def test_bad_static_groups_refuse_even_when_mode_is_not_static():
    # A broken value must never be silently ignored just because the mode changed.
    with pytest.raises(ConfigError, match="AUTH_VISIBILITY_STATIC_GROUPS"):
        Settings.from_env({**JWT, "AUTH_VISIBILITY_STATIC_GROUPS": "{"})


def test_static_without_groups_warns():
    s = Settings.from_env({**JWT, "AUTH_VISIBILITY": "static"})
    assert any("AUTH_VISIBILITY_STATIC_GROUPS is empty" in w for w in s.startup_warnings())


def test_access_review_needs_no_visibility_warning():
    s = Settings.from_env({**JWT, "AUTH_VISIBILITY": "access-review"})
    assert not any("AUTH_VISIBILITY" in w for w in s.startup_warnings())


# ---------------------------------------------------------------------------
# identity mapping (token claims -> review identity)
# ---------------------------------------------------------------------------

MAPPER = IdentityMapper(VisibilityConfig())


def principal(claims: dict) -> Principal:
    return Principal(authenticated=True, name="u", username="u", claims=claims)


def test_identity_defaults_to_sub_and_groups_claims():
    ident = MAPPER.identity({"sub": "alice", "groups": ["team-a", "team-b"]})
    assert ident.username == "alice"
    assert ident.groups == ("team-a", "team-b", "system:authenticated")


def test_identity_prefixes_are_applied():
    mapper = IdentityMapper(VisibilityConfig(
        username_prefix="oidc:", groups_prefix="oidc:",
        username_claim="email", groups_claim="roles"))
    ident = mapper.identity({"email": "a@x.y", "roles": ["team-a"]})
    assert ident.username == "oidc:a@x.y"
    assert ident.groups == ("oidc:team-a", "system:authenticated")


@pytest.mark.parametrize("claim_value,expected", [
    (["a", "b"], ("a", "b")),
    ("a,b", ("a", "b")),                       # string form: comma separated
    ("a; b", ("a", "b")),
    ("a\nb", ("a", "b")),                      # line breaks are separators, not group text
    (["a", ["nested"], 5, ""], ("a", "5")),    # nested lists and non-strings are ignored
    (None, ()),
    ({}, ()),
])
def test_identity_group_shapes(claim_value, expected):
    ident = MAPPER.identity({"sub": "u", "groups": claim_value})
    assert ident.groups == (*expected, "system:authenticated")


def test_identity_drops_system_groups_and_logs(caplog):
    with caplog.at_level("INFO", logger="gateway-api-ui"):
        ident = MAPPER.identity({"sub": "u", "groups": ["team-a", "system:masters", "system:x"]})
    assert "system:masters" not in ident.groups and "system:x" not in ident.groups
    assert any("system:masters" in r.getMessage() for r in caplog.records)


def test_identity_drops_system_after_prefix():
    mapper = IdentityMapper(VisibilityConfig(groups_prefix="oidc:"))
    ident = mapper.identity({"sub": "u", "groups": ["system:masters"]})
    # the system: check runs on the PREFIXED name, so "oidc:system:masters" survives
    assert "oidc:system:masters" in ident.groups


def test_identity_caps_hostile_group_lists(caplog):
    with caplog.at_level("WARNING", logger="gateway-api-ui"):
        ident = MAPPER.identity({"sub": "u", "groups": [f"g{i}" for i in range(5000)]})
    assert len(ident.groups) == MAX_GROUPS + 1     # capped, plus system:authenticated
    assert any(f"more than {MAX_GROUPS} groups" in r.getMessage() for r in caplog.records)


def test_identity_without_usable_claims_fails_closed():
    assert MAPPER.identity({}).username is None
    assert MAPPER.identity({"sub": ""}).username is None
    assert MAPPER.identity({"sub": "  \x01\x02  "}).username is None   # control chars only


@pytest.mark.parametrize("name", [
    "a" * 257,               # cut to 256 characters it could be somebody else
    "admin\u200b",           # a zero-width space: looks like admin, is not admin
    " admin", "admin\n", 7, ["admin"], True,
    "system:kube-controller-manager", "system:serviceaccount:kube-system:x", "system:",
])
def test_a_user_name_is_taken_exactly_or_refused(name):
    assert MAPPER.identity({"sub": name}).username is None


def test_a_prefix_cannot_complete_a_system_name():
    mapper = IdentityMapper(VisibilityConfig(username_prefix="sys"))
    assert mapper.identity({"sub": "tem:admin"}).username is None


def test_groups_with_invisible_characters_are_dropped():
    assert MAPPER.identity({"sub": "u", "groups": ["ops\u200b", "dev", "x" * 300]}).groups == (
        "dev", "system:authenticated")


def test_the_cap_counts_different_groups_only(caplog):
    with caplog.at_level("WARNING", logger="gateway-api-ui"):
        MAPPER.identity({"sub": "u", "groups": ["dev", "dev"]})
    assert not caplog.records


def test_static_groups_ignore_case_and_a_leading_slash():
    env = {**JWT, "AUTH_VISIBILITY": "static",
           "AUTH_VISIBILITY_STATIC_GROUPS": json.dumps({"/Platform-Team": ["ns1"]})}
    r = Resolver(Settings.from_env(env).visibility, Sources(namespace_names=lambda: ("ns1", "ns2")), None)
    assert r.visible(principal({"sub": "u", "groups": ["platform-team"]})).namespaces == {"ns1"}


def test_static_decision_without_a_first_namespace_answer_is_incomplete():
    """namespace_names None = the namespace list has no first answer yet (or is
    unreadable): the configured names are used as-is, but the decision must not be
    cached as complete — a warm-up start must not pin the narrowing away for 60s."""
    env = {**JWT, "AUTH_VISIBILITY": "static",
           "AUTH_VISIBILITY_STATIC_GROUPS": json.dumps({"/readers": ["ns1"]})}
    r = Resolver(Settings.from_env(env).visibility,
                 Sources(namespace_names=lambda: None), None)
    d = r.visible(principal({"sub": "u", "groups": ["readers"]}))
    assert d.namespaces == {"ns1"} and d.complete is False


def test_the_claims_of_a_token_are_not_in_the_repr():
    assert "s3cret-claim" not in repr(principal({"sub": "u", "note": "s3cret-claim"}))


def test_a_bundle_cannot_be_opened_with_per_user_visibility():
    with pytest.raises(ConfigError, match="BUNDLE_FILE"):
        Settings.from_env({**JWT, "AUTH_VISIBILITY": "access-review", "BUNDLE_FILE": "/x.zip"})


# ---------------------------------------------------------------------------
# decisions and selectors
# ---------------------------------------------------------------------------

def test_decision_allows():
    all_ns = Decision.everything()
    assert all_ns.allows("any") and all_ns.allows(None) and all_ns.limited is False
    some = Decision(frozenset({"a"}))
    assert some.allows("a") and not some.allows("b")
    assert not some.allows(None)          # cluster-scoped is decided by the caller by kind
    assert some.limited is True
    assert not Decision.nothing().allows("a")


def test_selector_matches_kubernetes_semantics():
    labels = {"team": "a", "tier": "gold"}
    assert selector_matches(Selector((("team", "a"),)), labels)
    assert not selector_matches(Selector((("team", "b"),)), labels)
    assert not selector_matches(Selector((("missing", "a"),)), labels)

    def expr(op, values, key="tier"):
        return selector_matches(Selector((), ((key, op, values),)), labels)

    assert expr("In", ("gold", "silver"))
    assert not expr("In", ("bronze",))
    assert not expr("In", ("gold",), key="missing")
    assert expr("NotIn", ("bronze",))
    assert not expr("NotIn", ("gold",))
    assert expr("NotIn", ("gold",), key="missing")     # a missing key satisfies NotIn
    assert expr("Exists", ())
    assert not expr("Exists", (), key="missing")
    assert expr("DoesNotExist", (), key="missing")
    assert not expr("DoesNotExist", ())


# ---------------------------------------------------------------------------
# resolver: static mode
# ---------------------------------------------------------------------------

STATIC_CFG = VisibilityConfig(
    mode="static",
    static_groups={"team-a": ("ns1", "ns2"),
                   "team-b": (Selector((("team", "b"),)),)},
)


def static_resolver(labels=None, names=(), cfg=STATIC_CFG):
    # names=None is the "no first answer" case (incomplete decision) and has its
    # own test; the default here is the definitive empty list
    return Resolver(cfg, Sources(
        candidates=lambda: (),
        namespace_labels=lambda: labels,
        namespace_names=lambda: names,
    ), reviewer=None)


def test_static_matches_groups_and_selectors():
    r = static_resolver(labels={"ns3": {"team": "b"}, "ns4": {"team": "c"}})
    d = r.visible(principal({"sub": "u", "groups": ["team-a", "team-b"]}))
    assert d.namespaces == frozenset({"ns1", "ns2", "ns3"})
    assert d.complete


def test_static_without_matching_group_sees_nothing():
    r = static_resolver(labels={"ns3": {"team": "b"}})
    d = r.visible(principal({"sub": "u", "groups": ["team-c"]}))
    assert d.namespaces == frozenset() and d.complete


def test_static_unreadable_labels_fail_closed():
    r = static_resolver(labels=None)
    d = r.visible(principal({"sub": "u", "groups": ["team-a", "team-b"]}))
    assert d.namespaces == frozenset({"ns1", "ns2"})   # name entries survive
    assert not d.complete                              # selector entries stay unresolved


def test_static_names_are_intersected_with_real_namespaces():
    r = static_resolver(labels={}, names=("ns1", "gone"))
    d = r.visible(principal({"sub": "u", "groups": ["team-a"]}))
    assert d.namespaces == frozenset({"ns1"})


def test_static_keeps_names_when_namespace_list_is_unavailable():
    r = static_resolver(labels={}, names=None)
    d = r.visible(principal({"sub": "u", "groups": ["team-a"]}))
    assert d.namespaces == frozenset({"ns1", "ns2"})


# ---------------------------------------------------------------------------
# resolver: access-review mode
# ---------------------------------------------------------------------------

class Reviewer:
    """Fake SAR responder: answers from a function and records the calls."""

    def __init__(self, answer):
        self.answer = answer
        self.calls: list[dict] = []

    def __call__(self, spec: dict) -> bool:
        self.calls.append(spec)
        return self.answer(spec)


def review_resolver(answer, candidates=("ns1", "ns2", "ns3"), clock=time.monotonic):
    cfg = VisibilityConfig(mode="access-review")
    rev = Reviewer(answer)
    r = Resolver(cfg, Sources(candidates=lambda: candidates,
                              namespace_labels=lambda: {}, namespace_names=lambda: ()),
                 reviewer=rev, clock=clock)
    return r, rev


def test_access_review_cluster_wide_permission_shows_everything():
    r, rev = review_resolver(lambda spec: True)
    d = r.visible(principal({"sub": "u"}))
    assert d.namespaces is None and d.complete
    assert len(rev.calls) == 1                       # no per-namespace reviews needed
    attrs = rev.calls[0]["spec"]["resourceAttributes"]
    assert attrs["verb"] == "list" and attrs["resource"] == "httproutes"
    assert attrs["group"] == "gateway.networking.k8s.io"
    assert "namespace" not in attrs


def test_access_review_reviews_each_namespace():
    # cluster-wide is denied (no namespace key), ns1/ns3 allowed, ns2 denied
    r, rev = review_resolver(
        lambda spec: spec["spec"]["resourceAttributes"].get("namespace") in ("ns1", "ns3"))
    d = r.visible(principal({"sub": "u"}))
    assert d.namespaces == frozenset({"ns1", "ns3"})
    assert d.complete
    # first the cluster-wide review (no namespace), then one review per candidate
    # namespace; the per-namespace order is not deterministic (parallel pool)
    assert rev.calls[0]["spec"]["resourceAttributes"].get("namespace") is None
    assert sorted(c["spec"]["resourceAttributes"].get("namespace")
                  for c in rev.calls[1:]) == ["ns1", "ns2", "ns3"]


def test_access_review_errors_fail_closed_and_incomplete():
    def boom(spec):
        raise RuntimeError("apiserver down")
    r, _ = review_resolver(boom)
    d = r.visible(principal({"sub": "u"}))
    assert d.namespaces == frozenset() and not d.complete


def test_access_review_partial_failure_is_incomplete():
    def flaky(spec):
        if "namespace" not in spec["spec"]["resourceAttributes"]:
            return False                        # cluster-wide denied -> per-namespace reviews
        if spec["spec"]["resourceAttributes"]["namespace"] == "ns2":
            raise RuntimeError("timeout")
        return True
    r, _ = review_resolver(flaky)
    d = r.visible(principal({"sub": "u"}))
    assert d.namespaces == frozenset({"ns1", "ns3"}) and not d.complete


def test_access_review_unreadable_candidates_fail_closed():
    r, _ = review_resolver(lambda spec: False, candidates=None)
    d = r.visible(principal({"sub": "u"}))
    assert d.namespaces == frozenset() and not d.complete


def test_access_review_without_username_sees_nothing():
    r, rev = review_resolver(lambda spec: True)
    assert r.visible(principal({})).namespaces == frozenset()
    assert rev.calls == []                           # never reviewed


def test_access_review_deadline_hides_namespaces():
    r, _ = review_resolver(lambda spec: "namespace" in spec["spec"]["resourceAttributes"])
    r.deadline_seconds = 0.0                         # every namespace review is already too late
    d = r.visible(principal({"sub": "u"}))
    assert d.namespaces == frozenset() and not d.complete


# ---------------------------------------------------------------------------
# resolver: cache, singleflight, refresh
# ---------------------------------------------------------------------------

def test_resolver_caches_per_identity():
    n = {"calls": 0}
    def answer(spec):
        n["calls"] += 1
        return True
    r, _ = review_resolver(answer)
    p = principal({"sub": "u"})
    first = r.visible(p)
    assert r.visible(p) == first
    assert n["calls"] == 1                           # the second call came from the cache


def test_resolver_cache_distinguishes_users_and_groups():
    r, rev = review_resolver(lambda spec: "team-a" in spec["spec"]["groups"])
    alice = principal({"sub": "alice", "groups": ["team-a"]})
    mallory = principal({"sub": "alice", "groups": ["team-b"]})   # same sub, other groups
    assert r.visible(alice).namespaces is None
    assert r.visible(mallory).namespaces == frozenset()
    assert r.visible(alice).namespaces is None
    # alice: 1 cluster-wide review; mallory: 1 cluster-wide + 3 per-namespace reviews;
    # the final alice call is served from the cache without any review
    assert len(rev.calls) == 5


def test_resolver_expiry_and_incomplete_ttl():
    clock = {"now": 1000.0}
    n = {"calls": 0}
    def answer(spec):
        n["calls"] += 1
        return True
    r, _ = review_resolver(answer, clock=lambda: clock["now"])
    p = principal({"sub": "u"})
    r.visible(p)
    clock["now"] += 59.0
    r.visible(p)
    assert n["calls"] == 1                           # complete decisions live 60 s
    clock["now"] += 2.0
    r.visible(p)
    assert n["calls"] == 2                           # ... and then expire


def test_resolver_incomplete_answers_are_cached_only_briefly():
    clock = {"now": 1000.0}
    n = {"calls": 0}
    def flaky(spec):
        n["calls"] += 1
        raise RuntimeError("down")
    r, _ = review_resolver(flaky, clock=lambda: clock["now"])
    p = principal({"sub": "u"})
    r.visible(p)
    clock["now"] += 4.0
    r.visible(p)
    assert n["calls"] == 1                           # incomplete answers stay cached 5 s
    clock["now"] += 2.0
    r.visible(p)
    assert n["calls"] == 2                           # ... and are then re-asked


def test_resolver_refresh_drops_the_callers_entry():
    r, rev = review_resolver(lambda spec: True)
    p = principal({"sub": "u"})
    r.visible(p)
    r.refresh(p)
    r.visible(p)
    assert len(rev.calls) == 2


def test_resolver_refresh_of_one_user_leaves_the_other_cached():
    r, rev = review_resolver(lambda spec: True)
    a, b = principal({"sub": "a"}), principal({"sub": "b"})
    r.visible(a)
    r.visible(b)
    r.refresh(a)
    r.visible(b)
    assert len(rev.calls) == 2                       # b stayed cached


def test_resolver_singleflight_computes_once():
    gate = threading.Event()
    n = {"calls": 0}
    def slow(spec):
        n["calls"] += 1
        gate.wait(5.0)
        return True
    r, _ = review_resolver(slow)
    p = principal({"sub": "u"})
    results: list = []

    def first():
        results.append(r.visible(p))

    t = threading.Thread(target=first)
    t.start()
    time.sleep(0.1)                                  # let the owner enter the review
    second = r.visible(p)                            # must wait for, and reuse, the owner
    t.join(10.0)
    assert second.namespaces is None and results[0].namespaces is None
    assert n["calls"] == 1


def test_resolver_two_users_compute_concurrently():
    gates = {"a": threading.Event(), "b": threading.Event()}
    def slow(spec):
        gates[spec["spec"]["user"]].wait(5.0)
        return spec["spec"]["user"] == "a"
    r, _ = review_resolver(slow)
    pa, pb = principal({"sub": "a"}), principal({"sub": "b"})
    out: dict = {}

    def go(user, p):
        out[user] = r.visible(p)

    ta = threading.Thread(target=go, args=("a", pa))
    tb = threading.Thread(target=go, args=("b", pb))
    ta.start()
    time.sleep(0.1)
    tb.start()
    time.sleep(0.2)
    gates["a"].set()
    gates["b"].set()
    ta.join(10.0)
    tb.join(10.0)
    assert out["a"].namespaces is None
    assert out["b"].namespaces == frozenset()


def test_resolver_namespace_created_while_cached():
    names = {"cands": ("ns1",)}
    # cluster-wide denied, every concrete namespace allowed
    r, _ = review_resolver(lambda spec: "namespace" in spec["spec"]["resourceAttributes"])
    r.sources = Sources(candidates=lambda: names["cands"],
                        namespace_labels=lambda: {}, namespace_names=lambda: ())
    p = principal({"sub": "u"})
    r.visible(p)
    names["cands"] = ("ns1", "ns2")                  # a namespace appears ...
    d = r.visible(p)
    assert d.namespaces is not None and len(d.namespaces) == 1    # ... but stays hidden (cache)
    r.refresh(p)
    assert r.visible(p).namespaces == frozenset({"ns1", "ns2"})   # /api/refresh re-asks


def test_resolver_evicts_oldest_cache_entries(monkeypatch):
    r, _ = review_resolver(lambda spec: True)
    monkeypatch.setattr(type(r), "MAX_CACHE_ENTRIES", 4)
    for i in range(6):
        r.visible(principal({"sub": f"u{i}"}))
    assert len(r._cache) <= 4
