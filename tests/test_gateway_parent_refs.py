"""A parentRef of another group or kind is not this Gateway, everywhere.

ParentRef.group and ParentRef.kind default to gateway.networking.k8s.io and Gateway. The
Request tester and the conflicts finder already ignore refs of another group or kind; the
topology graph and /api/related must do the same, and all four places share one filter
(`model.gateway_parent_refs`).
"""

from __future__ import annotations

import model
from fakes import CLASS, GW


def raw_route(name: str, parent_refs: list[dict]) -> dict:
    return {
        "metadata": {"name": name, "namespace": "team-a"},
        "spec": {"parentRefs": parent_refs, "hostnames": ["a.example"],
                 "rules": [{"backendRefs": [{"name": "svc", "port": 80}]}]},
        "status": {"parents": []},
    }


def set_routes(make, *routes: dict) -> None:
    """Replace the HTTPRoute list of the fake cluster; Gateways and the class stay."""
    def list_gateway(plural, namespace=None):
        data = {"gateways": [GW], "gatewayclasses": [CLASS],
                "httproutes": list(routes)}.get(plural, [])
        return [o for o in data if namespace in (None, o["metadata"].get("namespace"))]
    make.kube.list_gateway = list_gateway


def graph_edges(make) -> set[tuple[str, str]]:
    g = make.client().get("/api/graph").json()
    return {(e["source"], e["target"]) for e in g["edges"]}


CORE = [{"name": "gw"}]                                  # group and kind at their defaults
FOREIGN_GROUP = [{"name": "gw", "group": "example.com"}]
FOREIGN_KIND = [{"name": "gw", "kind": "Service"}]
MIXED = [{"name": "gw", "group": "example.com"}, {"name": "gw"}]

GW_EDGE = ("gateway/team-a/gw", "route/team-a/web")


# ---------------------------------------------------------------------------
# the shared filter
# ---------------------------------------------------------------------------

def test_gateway_parent_refs_keeps_only_gateway_refs():
    refs = [{"name": "a"},                                  # defaults
            {"name": "b", "kind": "Service"},
            {"name": "c", "group": "example.com"},
            {"name": "d", "group": "gateway.networking.k8s.io", "kind": "Gateway"}]
    assert [r["name"] for r in model.gateway_parent_refs(refs)] == ["a", "d"]
    assert model.gateway_parent_refs(None) == []
    # refs stamped by route_view (defaults already applied) pass unchanged
    stamped = [{"name": "s", "namespace": "team-a", "sectionName": None, "port": None,
                "kind": "Gateway", "group": "gateway.networking.k8s.io"},
               {"name": "t", "namespace": "team-a", "sectionName": None, "port": None,
                "kind": "TCPRoute", "group": "gateway.networking.k8s.io"}]
    assert [r["name"] for r in model.gateway_parent_refs(stamped)] == ["s"]


# ---------------------------------------------------------------------------
# topology graph
# ---------------------------------------------------------------------------

def test_graph_ignores_parent_refs_of_other_groups_and_kinds(make):
    set_routes(make, raw_route("web", FOREIGN_GROUP))
    assert GW_EDGE not in graph_edges(make)
    set_routes(make, raw_route("web", FOREIGN_KIND))
    assert GW_EDGE not in graph_edges(make)


def test_graph_keeps_gateway_refs(make):
    set_routes(make, raw_route("web", CORE))
    assert GW_EDGE in graph_edges(make)
    set_routes(make, raw_route("web", MIXED))
    assert GW_EDGE in graph_edges(make)                     # the core ref still attaches


# ---------------------------------------------------------------------------
# /api/related, both directions
# ---------------------------------------------------------------------------

def related(make, query: str) -> list[dict]:
    return make.client().get(f"/api/related?{query}").json()["items"]


def test_related_gateway_skips_routes_of_other_groups(make):
    set_routes(make, raw_route("web", CORE), raw_route("fg", FOREIGN_GROUP))
    items = related(make, "kind=Gateway&name=gw&namespace=team-a")
    routes = [i["name"] for i in items if i["relation"] == "route"]
    assert routes == ["web"]


def test_related_route_skips_parents_of_other_groups(make):
    set_routes(make, raw_route("fg", FOREIGN_GROUP))
    items = related(make, "kind=HTTPRoute&name=fg&namespace=team-a")
    assert all(i["relation"] != "parent" for i in items)
    set_routes(make, raw_route("web", CORE))
    items = related(make, "kind=HTTPRoute&name=web&namespace=team-a")
    assert [(i["kind"], i["name"], i["relation"]) for i in items
            if i["relation"] == "parent"] == [("Gateway", "gw", "parent")]
