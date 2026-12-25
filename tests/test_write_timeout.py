"""A write that outlives WRITE_TIMEOUT must not be reported as "failed".

The apiserver may still have applied the change after the client gave up waiting, so the
answer says that the object may have changed and points at it; the audit line records
"unknown:timeout". A dry run cannot change anything, so there a timeout stays a plain
failure. Every apiserver call of the write path carries the timeout, and a timeout on the
underlying client (urllib3.exceptions.ReadTimeoutError, verified against this stack)
becomes k8s.WriteTimeout.
"""

import json
import logging
import socket
import threading

import k8s
import pytest
import urllib3
from fakes import api_exception
from kubernetes import client
from test_k8s_reads import Recorder, make_client

ENV = {"WRITE_ENABLED": "true", "WRITE_ALLOW_UNAUTHENTICATED": "true"}
MANIFEST = {"yaml": "apiVersion: gateway.networking.k8s.io/v1\nkind: HTTPRoute\n"
                    "metadata:\n  name: web\n  namespace: team-a\nspec: {}\n"}
ROUTE_OBJ = {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute",
             "metadata": {"name": "web", "namespace": "team-a"}, "spec": {}}


def audit_lines(caplog):
    return [json.loads(r.message.removeprefix("audit ")) for r in caplog.records
            if r.name == "gateway-api-ui.audit"]


def hang_apply(make, exc):
    make.kube.apply_error = exc


# ---------------------------------------------------------------------------
# the API answers honestly
# ---------------------------------------------------------------------------

def test_apply_timeout_answers_result_unknown(make, caplog):
    hang_apply(make, k8s.WriteTimeout("read timed out"))
    c = make.client(ENV)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        r = c.post("/api/apply", json=MANIFEST)
    assert r.status_code == 504
    body = r.json()
    assert body["code"] == "result_unknown"
    assert "may have" in body["detail"] and "failed" not in body["detail"]
    assert make.kube.invalidations  # the next look at the object is a fresh one
    (line,) = audit_lines(caplog)
    assert line["verb"] == "apply" and line["result"] == "unknown:timeout"
    assert line["name"] == "web" and line["namespace"] == "team-a"


def test_apply_timeout_after_partial_success_lists_what_was_applied(make, caplog):
    kube = make.kube
    real_apply = kube.apply_object

    def flaky(obj, dry_run=False):
        if obj["metadata"]["name"] == "r1":
            raise k8s.WriteTimeout("read timed out")
        return real_apply(obj, dry_run=dry_run)

    kube.apply_object = flaky
    text = "---\n".join(
        "apiVersion: gateway.networking.k8s.io/v1\nkind: HTTPRoute\n"
        f"metadata:\n  name: r{i}\n  namespace: team-a\nspec: {{}}\n" for i in range(2))
    c = make.client(ENV)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        r = c.post("/api/apply", json={"yaml": text})
    assert r.status_code == 504 and [x["name"] for x in r.json()["applied"]] == ["r0"]
    assert [line["result"] for line in audit_lines(caplog)] == ["ok", "unknown:timeout"]


def test_dry_run_timeout_is_a_plain_failure_not_unknown(make, caplog):
    hang_apply(make, k8s.WriteTimeout("read timed out"))
    c = make.client(ENV)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        r = c.post("/api/apply", params={"dryRun": "true"}, json=MANIFEST)
    assert r.status_code == 422 and r.json()["code"] == "apply_failed"
    assert "nothing was written" in r.json()["detail"]
    assert "unknown" not in r.json()["detail"]
    (line,) = audit_lines(caplog)
    assert line["result"] == "error:timeout"


def test_delete_timeout_answers_result_unknown(make, caplog):
    hang_apply(make, k8s.WriteTimeout("read timed out"))
    c = make.client(ENV)
    with caplog.at_level(logging.INFO, logger="gateway-api-ui.audit"):
        r = c.delete("/api/object", params={"kind": "HTTPRoute", "name": "web",
                                            "namespace": "team-a"})
    assert r.status_code == 504 and r.json()["code"] == "result_unknown"
    assert "may have been deleted" in r.json()["detail"] and make.kube.invalidations
    (line,) = audit_lines(caplog)
    assert line["verb"] == "delete" and line["result"] == "unknown:timeout"


# ---------------------------------------------------------------------------
# every write call is bounded; a client timeout becomes WriteTimeout
# ---------------------------------------------------------------------------

def test_create_and_delete_calls_carry_the_timeout():
    k = make_client()
    k.apply_object(ROUTE_OBJ)
    kws = k.custom.kwargs_of("create_namespaced_custom_object")
    assert kws and all(kw["_request_timeout"] == k8s.WRITE_TIMEOUT for kw in kws)
    k.delete_object("HTTPRoute", "web", "team-a")
    kws = k.custom.kwargs_of("delete_namespaced_custom_object")
    assert kws and all(kw["_request_timeout"] == k8s.WRITE_TIMEOUT for kw in kws)


def test_replace_path_carries_the_timeout_too():
    # create hits 409 -> get the current object -> replace: all three calls are bounded
    k = make_client(custom=Recorder(raises={
        "create_namespaced_custom_object": api_exception(409, "Conflict", "exists")}))
    k.apply_object(ROUTE_OBJ)
    for m in ("create_namespaced_custom_object", "get_namespaced_custom_object",
              "replace_namespaced_custom_object"):
        kws = k.custom.kwargs_of(m)
        assert kws and all(kw["_request_timeout"] == k8s.WRITE_TIMEOUT for kw in kws), m


def test_cluster_scoped_calls_carry_the_timeout():
    k = make_client()
    k.apply_object({"apiVersion": "gateway.networking.k8s.io/v1", "kind": "GatewayClass",
                    "metadata": {"name": "eg"}, "spec": {}})
    kws = k.custom.kwargs_of("create_cluster_custom_object")
    assert kws and all(kw["_request_timeout"] == k8s.WRITE_TIMEOUT for kw in kws)
    k.delete_object("GatewayClass", "eg", None)
    kws = k.custom.kwargs_of("delete_cluster_custom_object")
    assert kws and all(kw["_request_timeout"] == k8s.WRITE_TIMEOUT for kw in kws)


def test_read_timeout_of_the_client_becomes_write_timeout():
    # urllib3.exceptions.ReadTimeoutError is what this stack really raises on
    # _request_timeout (verified against a silent local apiserver socket)
    timeout = urllib3.exceptions.ReadTimeoutError(None, "apiserver", "read timed out")
    k = make_client(custom=Recorder(raises={"create_namespaced_custom_object": timeout}))
    with pytest.raises(k8s.WriteTimeout):
        k.apply_object(ROUTE_OBJ)
    k = make_client(custom=Recorder(raises={"delete_namespaced_custom_object": timeout}))
    with pytest.raises(k8s.WriteTimeout):
        k.delete_object("HTTPRoute", "web", "team-a")


@pytest.fixture
def silent_server():
    """Accepts connections and never answers; yields its URL and the list of connections."""
    sock = socket.create_server(("127.0.0.1", 0))
    seen = []

    def accept():
        while True:
            try:
                seen.append(sock.accept()[0])
            except OSError:
                return

    threading.Thread(target=accept, daemon=True).start()
    yield f"http://127.0.0.1:{sock.getsockname()[1]}", seen
    sock.close()
    for conn in seen:
        conn.close()


@pytest.mark.parametrize("call, args", [
    ("create_namespaced_custom_object", ({},)),
    ("get_namespaced_custom_object", ("web",)),
    ("replace_namespaced_custom_object", ("web", {})),
    ("delete_namespaced_custom_object", ("web",)),
])
def test_a_call_without_an_answer_is_sent_once(silent_server, monkeypatch, call, args):
    # with the default retries of urllib3 all but the create are sent four times
    url, seen = silent_server
    monkeypatch.setattr(k8s, "WRITE_TIMEOUT", 0.2)
    before = client.Configuration.get_default_copy()

    def load(self):
        configuration = client.Configuration()
        configuration.host = url
        client.Configuration.set_default(configuration)

    monkeypatch.setattr(k8s.KubeClient, "_load_config", load)
    try:
        kube = k8s.KubeClient()
        with pytest.raises(k8s.WriteTimeout):
            k8s._bounded(getattr(kube.custom, call), "g", "v1", "team-a", "p", *args)
    finally:
        client.Configuration.set_default(before)
    assert len(seen) == 1
