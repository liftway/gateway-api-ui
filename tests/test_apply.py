import json

import pytest
from fakes import api_exception

ENV = {"WRITE_ENABLED": "true", "WRITE_ALLOW_UNAUTHENTICATED": "true"}
ROUTE = "apiVersion: gateway.networking.k8s.io/v1\nkind: HTTPRoute\nmetadata:\n  name: {n}\n  namespace: team-a\nspec: {{}}\n"


def apply(c, text, **kw):
    return c.post("/api/apply", json={"yaml": text}, **kw)


def test_apply_multi_document(make):
    c = make.client(ENV)
    text = "---\n".join(ROUTE.format(n=f"r{i}") for i in range(3))
    r = apply(c, text)
    assert r.status_code == 200
    assert [x["name"] for x in r.json()["results"]] == ["r0", "r1", "r2"]
    assert r.json()["results"][0] == {"kind": "HTTPRoute", "name": "r0", "namespace": "team-a",
                                      "action": "created"}


def test_document_limit(make):
    c = make.client(ENV)
    assert apply(c, "---\n".join(ROUTE.format(n=f"r{i}") for i in range(20))).status_code == 200
    r = apply(c, "---\n".join(ROUTE.format(n=f"r{i}") for i in range(21)))
    assert r.status_code == 400 and r.json()["code"] == "too_many_documents"
    assert len(make.kube.applied) == 20  # nothing from the rejected request


def test_size_limit(make):
    c = make.client(ENV)
    pad = "# " + "x" * (256 * 1024) + "\n"
    r = apply(c, pad + ROUTE.format(n="a"))
    assert r.status_code == 413 and r.json()["code"] == "payload_too_large"
    ok = "# " + "x" * (200 * 1024) + "\n" + ROUTE.format(n="a")
    assert apply(c, ok).status_code == 200


def test_huge_body_rejected_before_parsing(make):
    c = make.client(ENV)
    r = c.post("/api/apply", content=b"{" + b" " * (2 * 1024 * 1024) + b"}",
               headers={"content-type": "application/json"})
    assert r.status_code == 413


def test_lying_content_length_cannot_smuggle_a_huge_body(make):
    # a proxy (or a hand-rolled client) can declare a small body; the streamed cap must hold
    c = make.client(ENV)
    envelope = json.dumps({"yaml": ROUTE.format(n="liar"), "pad": "x" * (600 * 1024)}).encode()
    r = c.post("/api/apply", content=envelope,
               headers={"content-type": "application/json", "content-length": "17"})
    assert r.status_code == 413 and r.json()["code"] == "payload_too_large"


def test_unicode_counts_bytes(make):
    c = make.client(ENV)
    text = "# " + "ж" * (140 * 1024) + "\n" + ROUTE.format(n="a")   # 2 bytes per char > 256 KiB
    assert apply(c, text).status_code == 413


def test_yaml_aliases_rejected(make):
    bomb = "a: &a [x,x,x,x,x,x,x,x,x]\nb: &b [*a,*a,*a,*a,*a,*a,*a,*a,*a]\nc: &c [*b,*b,*b,*b,*b,*b,*b,*b,*b]\n"
    r = apply(make.client(ENV), bomb)
    assert r.status_code == 400 and r.json()["code"] == "invalid_manifest"


def test_alias_in_an_otherwise_valid_manifest_is_rejected(make):
    # the object must be applyable, so the alias rule is the only possible rejection reason
    text = ("apiVersion: gateway.networking.k8s.io/v1\nkind: HTTPRoute\n"
            "metadata:\n  name: alias-route\n  namespace: team-a\n"
            "spec:\n  parentRefs: &p\n    - name: gw\n  hostnames: *p\n")
    r = apply(make.client(ENV), text)
    assert r.status_code == 400 and r.json()["detail"] == "YAML aliases are not supported"
    assert make.kube.applied == []


@pytest.mark.parametrize("payload,status", [
    ("", 400), ("   \n", 400), ("---\n---\n", 400),
    ("- a\n- b\n", 400),              # not a mapping
    ("just a string", 400),
    ("kind: HTTPRoute\n", 400),       # no name
    ("kind: HTTPRoute\nmetadata:\n  name: A_b\n", 400),   # invalid name
    ("kind: HTTPRoute\nmetadata:\n  name: ok\n  namespace: 'a/b'\n", 400),
    ("key: [unclosed", 400),
    ("kind: 5\nmetadata:\n  name: x\n", 400),
])
def test_bad_manifests(make, payload, status):
    r = apply(make.client(ENV), payload)
    assert r.status_code == status, r.text
    assert make.kube.applied == []


def test_invalid_yaml_error_does_not_echo_content(make):
    r = apply(make.client(ENV), "key: [unclosed: SENTINEL_VALUE")
    assert "SENTINEL_VALUE" not in r.text


@pytest.mark.parametrize("body", [b"not json", b"[1,2]", b"null"])
def test_bad_json_body(make, body):
    r = make.client(ENV).post("/api/apply", content=body, headers={"content-type": "application/json"})
    assert r.status_code == 400


def test_content_type_required(make):
    r = make.client(ENV).post("/api/apply", content=json.dumps({"yaml": ROUTE.format(n="a")}),
                              headers={"content-type": "text/plain"})
    assert r.status_code == 415


def test_non_string_yaml_field(make):
    assert make.client(ENV).post("/api/apply", json={"yaml": {"a": 1}}).status_code == 400
    assert make.client(ENV).post("/api/apply", json={}).status_code == 400


def test_apiserver_error_returns_reason_and_message_only(make):
    make.kube.apply_error = api_exception(403, "Forbidden", 'httproutes "web" is forbidden')
    r = apply(make.client(ENV), ROUTE.format(n="web"))
    body = r.json()
    assert r.status_code == 422
    assert body["code"] == "apply_failed" and body["reason"] == "Forbidden"
    assert body["detail"] == 'apply failed: httproutes "web" is forbidden'
    assert "do-not-leak" not in r.text and "details" not in body and "Status" not in r.text


def test_non_api_exception_is_redacted(make, caplog):
    make.kube.apply_error = RuntimeError("connect to https://admin:hunter2@10.1.2.3:6443 failed")
    with caplog.at_level("WARNING"):
        r = apply(make.client(ENV), ROUTE.format(n="web"))
    assert r.status_code == 422 and r.json()["detail"] == "apply failed"
    assert "hunter2" not in r.text and "10.1.2.3" not in r.text
    assert "hunter2" not in caplog.text


def test_partial_failure_reports_what_was_applied(make):
    kube = make.kube
    original = kube.apply_object

    def flaky(obj):
        if obj["metadata"]["name"] == "r1":
            raise api_exception(409, "Conflict", "conflict")
        return original(obj)

    kube.apply_object = flaky
    r = apply(make.client(ENV), "---\n".join(ROUTE.format(n=f"r{i}") for i in range(3)))
    assert r.status_code == 422
    assert [x["name"] for x in r.json()["applied"]] == ["r0"]


def test_delete_error_is_redacted(make):
    make.kube.apply_error = api_exception(404, "NotFound", 'httproutes "x" not found')
    r = make.client(ENV).delete("/api/object", params={"kind": "HTTPRoute", "name": "x", "namespace": "n"})
    assert r.status_code == 422 and r.json()["code"] == "delete_failed"
    assert r.json()["detail"] == 'delete failed: httproutes "x" not found'
