"""Read LISTs ask the apiserver watch cache (resource_version="0"); probes and writes do not."""

import json
import threading

import k8s
import pytest
from fakes import api_exception


class Resp:
    def __init__(self, items):
        self.data = json.dumps({"items": items}).encode()


class Recorder:
    """Records every call as (method, args, kwargs); `raises` maps a method to an exception."""

    def __init__(self, raises=None, items=None):
        self.calls: list[tuple] = []
        self.raises = raises or {}
        self.items = items or []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            exc = self.raises.get(name)
            if exc is not None:
                exc = exc() if callable(exc) else exc
                raise exc
            if kwargs.get("_preload_content") is False:
                return Resp(self.items)
            if name == "list_namespace":
                return type("NsList", (), {"items": []})()
            if name.startswith("list_"):
                return {"items": self.items}
            return {"metadata": {"resourceVersion": "42"}}
        return call

    def kwargs_of(self, method):
        return [kw for name, _, kw in self.calls if name == method]


def make_client(custom=None, core=None):
    k = k8s.KubeClient.__new__(k8s.KubeClient)
    k._cache_ttl = 5.0
    k._cache = {}
    k._lock = threading.Lock()
    k._keylocks = {}
    k._resolved_version = {}
    k._exact_until = 0.0
    k.access = k8s.AccessLedger()
    k.in_cluster = False
    k.context_name = "fake"
    k.core = core or Recorder()
    k.custom = custom or Recorder()
    k.version_api = Recorder()
    k.apiext = Recorder()
    return k


def test_watch_cache_constant():
    assert k8s.WATCH_CACHE == {"resource_version": "0"}


def test_list_custom_cluster_scoped_uses_watch_cache():
    k = make_client()
    k.list_gateway("gatewayclasses")
    assert k.custom.kwargs_of("list_cluster_custom_object") == [{"resource_version": "0", "_request_timeout": k8s.READ_TIMEOUT}]


def test_list_custom_all_namespaces_uses_watch_cache():
    k = make_client()
    k.list_gateway("gateways")
    assert k.custom.kwargs_of("list_cluster_custom_object") == [{"resource_version": "0", "_request_timeout": k8s.READ_TIMEOUT}]


def test_list_custom_namespaced_uses_watch_cache():
    k = make_client()
    k.list_gateway("gateways", "team-a")
    name, args, kwargs = k.custom.calls[0]
    assert name == "list_namespaced_custom_object"
    assert args[2:] == ("team-a", "gateways")
    assert kwargs == {"resource_version": "0", "_request_timeout": k8s.READ_TIMEOUT}


def test_list_custom_404_still_tries_next_version():
    custom = Recorder(raises={"list_cluster_custom_object": lambda: api_exception(404, "Not Found")})
    k = make_client(custom=custom)
    assert k.list_gateway("gateways") == []
    versions = [args[1] for _, args, _ in custom.calls]
    assert versions == k8s.GATEWAY_RESOURCES["gateways"]
    assert all(kw == {"resource_version": "0", "_request_timeout": k8s.READ_TIMEOUT} for _, _, kw in custom.calls)
    assert k._resolved_version["gateways"] is None


def test_list_namespaces_uses_watch_cache():
    k = make_client()
    assert k.list_namespaces() == []
    assert k.core.kwargs_of("list_namespace") == [{"resource_version": "0", "_request_timeout": k8s.READ_TIMEOUT}]


def test_list_services_uses_watch_cache_and_raw_json():
    svc = {"metadata": {"name": "s", "namespace": "n"}, "spec": {"type": "ClusterIP", "ports": []}}
    k = make_client(core=Recorder(items=[svc]))
    assert "n/s" in k.list_services()
    k.list_services("n")
    assert k.core.calls[0][0] == "list_service_for_all_namespaces"
    assert k.core.calls[0][2] == {"_preload_content": False, "resource_version": "0",
        "_request_timeout": k8s.READ_TIMEOUT}
    assert k.core.calls[1][0] == "list_namespaced_service"
    assert k.core.calls[1][1] == ("n",)
    assert k.core.calls[1][2] == {"_preload_content": False, "resource_version": "0",
        "_request_timeout": k8s.READ_TIMEOUT}


def test_endpoint_counts_uses_watch_cache(monkeypatch):
    sl = {"metadata": {"name": "s-x", "namespace": "n", "labels": {"kubernetes.io/service-name": "s"}},
          "endpoints": [{"addresses": ["10.0.0.1"], "conditions": {"ready": True}}]}
    disc = Recorder(items=[sl])
    monkeypatch.setattr(k8s.client, "DiscoveryV1Api", lambda: disc)
    k = make_client()
    assert k.endpoint_counts() == {"n/s": 1}
    k.endpoint_counts("n")
    assert disc.calls[0][0] == "list_endpoint_slice_for_all_namespaces"
    assert disc.calls[0][2] == {"_preload_content": False, "resource_version": "0",
        "_request_timeout": k8s.READ_TIMEOUT}
    assert disc.calls[1][0] == "list_namespaced_endpoint_slice"
    assert disc.calls[1][1] == ("n",)
    assert disc.calls[1][2] == {"_preload_content": False, "resource_version": "0",
        "_request_timeout": k8s.READ_TIMEOUT}


def test_probe_version_keeps_limit_and_skips_watch_cache():
    k = make_client()
    assert k.probe_version("g", ["v1"], "gateways") == "v1"
    assert k.custom.kwargs_of("list_cluster_custom_object") == [{"limit": 1, "_request_timeout": k8s.READ_TIMEOUT}]


@pytest.mark.parametrize("obj,get", [
    ({"kind": "Gateway", "apiVersion": "gateway.networking.k8s.io/v1",
      "metadata": {"name": "gw", "namespace": "n"}}, "get_namespaced_custom_object"),
    ({"kind": "GatewayClass", "apiVersion": "gateway.networking.k8s.io/v1",
      "metadata": {"name": "eg"}}, "get_cluster_custom_object"),
])
def test_read_before_replace_is_exact(obj, get):
    custom = Recorder(raises={
        "create_namespaced_custom_object": lambda: api_exception(409, "Conflict"),
        "create_cluster_custom_object": lambda: api_exception(409, "Conflict"),
    })
    k = make_client(custom=custom)
    assert k.apply_object(obj)["action"] == "updated"
    # no resource_version: the read must be exact; it is still bounded by the write timeout
    assert custom.kwargs_of(get) == [{"_request_timeout": k8s.WRITE_TIMEOUT}]
    assert not any("resource_version" in kw for _, _, kw in custom.calls)


def test_reads_are_exact_right_after_an_invalidation(monkeypatch):
    """A write (or a requested refresh) must be visible in the next read."""
    now = [1000.0]
    monkeypatch.setattr(k8s.time, "monotonic", lambda: now[0])
    k = make_client()
    k.invalidate()
    k.list_gateway("gateways")
    k.list_services()
    assert k.custom.kwargs_of("list_cluster_custom_object") == [{"_request_timeout": k8s.READ_TIMEOUT}]
    assert k.core.calls[0][2] == {"_preload_content": False, "_request_timeout": k8s.READ_TIMEOUT}

    now[0] += k8s.EXACT_READS_AFTER_INVALIDATE + k._cache_ttl + 1
    k.list_gateway("gateways")
    assert k.custom.kwargs_of("list_cluster_custom_object")[-1] == {"resource_version": "0", "_request_timeout": k8s.READ_TIMEOUT}


def test_a_write_makes_the_following_reads_exact():
    k = make_client()
    k.apply_object({"kind": "Gateway", "apiVersion": "gateway.networking.k8s.io/v1",
                    "metadata": {"name": "gw", "namespace": "n"}})
    k.list_gateway("gateways")
    assert k.custom.kwargs_of("list_cluster_custom_object") == [{"_request_timeout": k8s.READ_TIMEOUT}]


def test_list_custom_items_null_is_empty():
    class NullItems:
        @staticmethod
        def list_cluster_custom_object(*args, **kwargs):
            return {"items": None}

    k = make_client(custom=NullItems())
    assert k.list_gateway("gateways") == []


def test_raw_json_lists_tolerate_null_fields(monkeypatch):
    # Services and EndpointSlices are parsed from raw JSON; nulls there must degrade
    # to "nothing found" instead of raising out of the read.
    k = make_client(core=Recorder(items=[{"metadata": None, "spec": None}]))
    assert k.list_services() == {}
    disc = Recorder(items=[{"metadata": None, "endpoints": None}])
    monkeypatch.setattr(k8s.client, "DiscoveryV1Api", lambda: disc)
    assert k.endpoint_counts() == {}


def test_namespace_labels_degrade_on_any_read_error():
    """namespace_labels promises None when namespaces cannot be listed; a dropped
    connection or a read timeout is the same "cannot list" condition as the RBAC
    refusal and must not 500 the views that only use the labels as a hint."""
    class Refused:
        @staticmethod
        def list_namespace(*args, **kwargs):
            raise TimeoutError("read timed out")

    k = make_client(core=Refused())
    assert k.namespace_labels() is None


def test_list_reads_are_bounded_by_a_timeout(monkeypatch):
    """Every LIST read carries _request_timeout: a hung apiserver must not wedge the UI.
    The CRD GET behind capabilities sits under the same singleflight key, so it is
    bounded too."""
    disc = Recorder(items=[])
    monkeypatch.setattr(k8s.client, "DiscoveryV1Api", lambda: disc)

    class CrdOk:
        """apiext stand-in: a readable CRD object, recording the kwargs of every read."""

        def __init__(self) -> None:
            self.calls: list[tuple] = []

        def read_custom_resource_definition(self, name, **kwargs):
            from types import SimpleNamespace as NS
            self.calls.append((name, (name,), kwargs))
            return NS(metadata=NS(annotations={}),
                      spec=NS(versions=[NS(name="v1", served=True)]))

    crd = CrdOk()
    k = make_client()
    k.apiext = crd
    k.list_gateway("gateways")
    k.list_namespaces()
    k.list_services()
    k.endpoint_counts()
    k.namespace_labels()
    k.server_version()
    k.probe_access()
    k.capabilities()
    calls = [(n, kw) for n, _, kw in k.custom.calls + k.core.calls + k.version_api.calls
             + crd.calls + disc.calls]
    assert calls and all(kw.get("_request_timeout") == k8s.READ_TIMEOUT for _, kw in calls)


def test_a_delete_makes_the_following_reads_exact():
    k = make_client()
    k.delete_object("Gateway", "gw", "n")
    k.list_gateway("gateways")
    assert k.custom.kwargs_of("list_cluster_custom_object") == [{"_request_timeout": k8s.READ_TIMEOUT}]


def test_replace_carries_the_current_resource_version():
    # without it two concurrent applies silently lose one update (no optimistic concurrency)
    custom = Recorder(raises={
        "create_namespaced_custom_object": lambda: api_exception(409, "Conflict")})
    k = make_client(custom=custom)
    obj = {"kind": "Gateway", "apiVersion": "gateway.networking.k8s.io/v1",
           "metadata": {"name": "gw", "namespace": "n"}}
    assert k.apply_object(obj)["action"] == "updated"
    name, args, _kw = custom.calls[-1]
    assert name == "replace_namespaced_custom_object"
    assert args[5]["metadata"]["resourceVersion"] == "42"


def test_endpoints_without_a_ready_condition_count_as_ready(monkeypatch):
    # Kubernetes semantics: a missing `ready` condition means ready (host port, etc.)
    sl = {"metadata": {"name": "s-x", "namespace": "n", "labels": {"kubernetes.io/service-name": "s"}},
          "endpoints": [{"addresses": ["10.0.0.1"]}]}
    disc = Recorder(items=[sl])
    monkeypatch.setattr(k8s.client, "DiscoveryV1Api", lambda: disc)
    assert make_client().endpoint_counts() == {"n/s": 1}


def test_namespace_labels_report_unreadable_not_empty():
    core = Recorder(raises={"list_namespace": lambda: api_exception(403, "Forbidden")})
    k = make_client(core=core)
    assert k.namespace_labels() is None   # None = cannot check; {} would deny by selector
