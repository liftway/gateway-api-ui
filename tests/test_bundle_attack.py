"""The bundle attacks: what a redacted export still tells, and what the reader does
with hostile files that the export never writes.

Attack 1 (field-name markers): every string field of every object kind carries a
string that names its field (`mark-spec-listeners-0-name`). Dashes, no dots: the
marker must not look like a hostname, or the redactor would replace it and hide
exactly the field we are looking at. Fields whose content is pattern-redacted
(hostnames, addresses, mail) carry the real marker host and address instead, so the
redaction rules themselves are exercised. A redacted export may then only contain
markers the documentation names as kept; every other survivor is a leak.

Attack 2 (hostile files): inputs a bundle reader must survive - YAML that is a list
where an object belongs, numbers where text belongs, deep indentation, control
bytes, encodings the export never writes, near-miss entry names, JSON of the wrong
shape - must end in one sentence or work, never a traceback and never a false page.
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from app import create_app
from fakes import FakeKube
from fastapi.testclient import TestClient
from settings import Settings

ENV = {"AUTH_ENABLED": "true", "AUTH_ALLOWED_GROUPS": "readers"}
READER = {"X-Auth-Request-User": "alice", "X-Auth-Request-Groups": "readers"}
NS = "team-a"

# Pattern-shaped markers: the redactor must find and replace these.
MARKER_HOST = "backend.attacker.test"
MARKER_HOST_2 = "shop.corp.internal"
MARKER_ADDR = "198.51.100.77"
MARKER_ADDR_6 = "fd00:1234:5678::abcd"
MARKER_MAIL = "boss@example.com"


def mark(path: str) -> str:
    return "mark-" + path.replace(".", "-").replace("[", "-").replace("]", "")


def cond(prefix: str) -> dict:
    return {"type": mark(f"{prefix}.type"), "status": mark(f"{prefix}.status"),
            "reason": mark(f"{prefix}.reason"), "message": mark(f"{prefix}.message"),
            "lastTransitionTime": mark(f"{prefix}.lastTransitionTime"),
            "observedGeneration": mark(f"{prefix}.observedGeneration")}


META = {"uid": mark("metadata.uid"),
        "resourceVersion": mark("metadata.resourceVersion"),
        "generation": mark("metadata.generation"),
        "creationTimestamp": mark("metadata.creationTimestamp"),
        "finalizers": [mark("metadata.finalizers[0]")],
        "ownerReferences": [{"apiVersion": mark("metadata.ownerReferences[0].apiVersion"),
                             "kind": mark("metadata.ownerReferences[0].kind"),
                             "name": mark("metadata.ownerReferences[0].name"),
                             "uid": mark("metadata.ownerReferences[0].uid")}],
        "labels": {"app.kubernetes.io/name": mark("metadata.labels.allowed"),
                   "vendor.example.com/one": mark("metadata.labels.outside")},
        "annotations": {"gateway.networking.k8s.io/note": mark("metadata.annotations.allowed"),
                        "vendor.example.com/two": mark("metadata.annotations.outside"),
                        "kubectl.kubernetes.io/last-applied-configuration":
                            mark("metadata.annotations.lastApplied")}}

GATEWAYCLASS = {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "GatewayClass",
                "metadata": {"name": "attack-class", **META},
                "spec": {"controllerName": MARKER_HOST,
                         "description": mark("spec.description"),
                         "parametersRef": {"group": mark("spec.parametersRef.group"),
                                           "kind": mark("spec.parametersRef.kind"),
                                           "name": mark("spec.parametersRef.name")}},
                "status": {"conditions": [cond("status.conditions[0]")],
                           "supportedFeatures": [{"name": mark("status.supportedFeatures[0].name")}]}}

GATEWAY = {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "Gateway",
           "metadata": {"name": "attack-gw", "namespace": NS, **META},
           "spec": {"gatewayClassName": "attack-class",
                    "listeners": [{"name": mark("spec.listeners[0].name"),
                                   "hostname": MARKER_HOST,
                                   "port": 80, "protocol": mark("spec.listeners[0].protocol"),
                                   "tls": {"mode": mark("spec.listeners[0].tls.mode"),
                                           "certificateRefs": [
                                               {"group": mark("certificateRefs[0].group"),
                                                "kind": mark("certificateRefs[0].kind"),
                                                "name": mark("certificateRefs[0].name")}]},
                                   "allowedRoutes": {"namespaces": {
                                       "from": mark("allowedRoutes.namespaces.from"),
                                       "selector": {
                                           "matchLabels": {"kubernetes.io/metadata.name": NS},
                                           "matchExpressions": [
                                               {"key": "kubernetes.io/metadata.name",
                                                "operator": "In", "values": [NS, "team-b"]}]}}}}],
                    "addresses": [{"type": mark("spec.addresses[0].type"),
                                   "value": MARKER_ADDR}]},
           "status": {"addresses": [{"type": mark("status.addresses[0].type"),
                                     "value": MARKER_HOST_2}],
                      "conditions": [cond("status.conditions[0]")],
                      "listeners": [{"name": mark("status.listeners[0].name"),
                                     "conditions": [cond("status.listeners[0].conditions[0]")],
                                     "supportedKinds": [
                                         {"group": mark("supportedKinds[0].group"),
                                          "kind": mark("supportedKinds[0].kind")}]}]}}

BACKEND_REF = {"group": mark("backendRefs[0].group"), "kind": mark("backendRefs[0].kind"),
               "name": mark("backendRefs[0].name"), "namespace": NS, "port": 80, "weight": 1}
PARENT_REF = {"group": mark("parentRefs[0].group"), "kind": mark("parentRefs[0].kind"),
              "name": "attack-gw", "namespace": NS,
              "sectionName": mark("parentRefs[0].sectionName")}

ROUTE_SPEC = {
    "parentRefs": [PARENT_REF],
    "hostnames": [MARKER_HOST, MARKER_HOST_2],
    "rules": [{
        "matches": [{"path": {"type": mark("matches[0].path.type"),
                              "value": mark("matches[0].path.value")},
                     "headers": [{"type": mark("matches[0].headers[0].type"),
                                  "name": mark("matches[0].headers[0].name"),
                                  "value": mark("matches[0].headers[0].value")}]}],
        "filters": [
            {"type": mark("filters[0].type"),
             "requestHeaderModifier": {"set": [{"name": mark("rhm.set[0].name"),
                                                "value": MARKER_MAIL}]}},
            {"type": mark("filters[1].type"),
             "requestRedirect": {"scheme": mark("requestRedirect.scheme"),
                                 "hostname": MARKER_HOST_2, "port": 443, "statusCode": 301,
                                 "path": {"type": mark("rr.path.type"),
                                          "replacePrefixMatch": mark("rr.path.replacePrefixMatch")}}},
            {"type": mark("filters[2].type"),
             "urlRewrite": {"hostname": MARKER_HOST,
                            "path": {"type": mark("ur.path.type"),
                                     "replaceFullPath": mark("ur.path.replaceFullPath")}}},
            {"type": mark("filters[3].type"),
             "requestMirror": {"backendRef": {"kind": "Service", "name": mark("mirror.name"),
                                              "namespace": NS}}}],
        "backendRefs": [BACKEND_REF],
        "timeouts": {"request": mark("timeouts.request"),
                     "backendRequest": mark("timeouts.backendRequest")},
        "sessionPersistence": {"type": mark("sessionPersistence.type"),
                               "cookieName": mark("sessionPersistence.cookieName")},
        "retry": {"codes": [500], "backoff": mark("retry.backoff"), "attempts": 3}}],
}
ROUTE_STATUS = {"parents": [{"parentRef": {"name": "attack-gw", "namespace": NS},
                             "controllerName": MARKER_HOST,
                             "conditions": [cond("status.parents[0].conditions[0]")]}]}


def route(kind: str, name: str, spec: dict) -> dict:
    return {"apiVersion": "gateway.networking.k8s.io/v1", "kind": kind,
            "metadata": {"name": name, "namespace": NS, **META},
            "spec": spec, "status": ROUTE_STATUS}


HTTPROUTE = route("HTTPRoute", "attack-route", ROUTE_SPEC)
GRPCROUTE = route("GRPCRoute", "attack-grpc",
                  {"parentRefs": [PARENT_REF], "hostnames": [MARKER_HOST],
                   "rules": [{"matches": [{"method": {
                       "service": mark("matches[0].method.service"),
                       "method": mark("matches[0].method.method")}}],
                       "backendRefs": [BACKEND_REF]}]})
TLSROUTE = route("TLSRoute", "attack-tls",
                 {"parentRefs": [PARENT_REF], "hostnames": [MARKER_HOST],
                  "rules": [{"backendRefs": [BACKEND_REF]}]})
TCPROUTE = route("TCPRoute", "attack-tcp", TLSROUTE["spec"])

POLICY = {"apiVersion": "gateway.envoyproxy.io/v1alpha1", "kind": "SecurityPolicy",
          "metadata": {"name": "attack-policy", "namespace": NS, **META},
          "spec": {"targetRefs": [{"group": "gateway.networking.k8s.io", "kind": "Gateway",
                                   "name": "attack-gw"}],
                   "apiKey": mark("spec.apiKey"),
                   "oauth2": {"clientSecret": mark("oauth2.clientSecret"),
                              "tokenUrl": mark("oauth2.tokenUrl")},
                   "header": {"set": [{"name": "Authorization",
                                       "value": mark("header.set[0].value")}],
                              "note": mark("header.note")}},
          "status": {"conditions": [cond("status.conditions[0]")]}}

CERT = {"apiVersion": "cert-manager.io/v1", "kind": "Certificate",
        "metadata": {"name": "attack-cert", "namespace": NS},
        "spec": {"secretName": mark("spec.secretName"), "dnsNames": [MARKER_HOST],
                 "commonName": mark("spec.commonName"),
                 "issuerRef": {"group": mark("issuerRef.group"), "kind": mark("issuerRef.kind"),
                               "name": mark("issuerRef.name")}},
        "status": {"conditions": [cond("status.conditions[0]")],
                   "notAfter": mark("status.notAfter"), "notBefore": mark("status.notBefore"),
                   "renewalTime": mark("status.renewalTime")}}

OBJECTS = [GATEWAYCLASS, GATEWAY, HTTPROUTE, GRPCROUTE, TLSROUTE, TCPROUTE, POLICY, CERT]


class AttackKube(FakeKube):
    """The filled objects as the whole cluster."""

    def list_kind(self, kind, namespace=None):
        data = {o["kind"]: [o] for o in OBJECTS}
        if kind == "GatewayClass":          # cluster-scoped: no namespace filter
            return list(data.get(kind, []))
        return [o for o in data.get(kind, []) if namespace in (None, o["metadata"].get("namespace"))]

    def list_gateway(self, plural, namespace=None):
        data = {"gateways": [GATEWAY], "httproutes": [HTTPROUTE], "gatewayclasses": [GATEWAYCLASS]}
        return [o for o in data.get(plural, []) if namespace in (None, o["metadata"].get("namespace"))]

    def policy_available(self, kind):
        return kind == "SecurityPolicy"

    def certificates(self, namespace=None):
        return ([CERT] if namespace in (None, NS) else []), "ok"

    def capabilities(self):
        return {"upstreamRelease": "v1.7.0", "resources": [
            {"kind": "Gateway", "group": "gateway.networking.k8s.io", "version": "v1",
             "channel": "standard", "installedChannel": "standard", "servedVersions": ["v1"]}]}


def markers_of(node):
    if isinstance(node, dict):
        for v in node.values():
            yield from markers_of(v)
    elif isinstance(node, list):
        for v in node:
            yield from markers_of(v)
    elif isinstance(node, str) and (node.startswith("mark-")
                                    or node in (MARKER_HOST, MARKER_HOST_2, MARKER_ADDR,
                                                MARKER_ADDR_6, MARKER_MAIL)):
        yield node


def _cond_markers(*prefixes: str) -> set[str]:
    fields = ("type", "status", "reason", "message", "lastTransitionTime", "observedGeneration")
    return {mark(f"{p}.{f}") for p in prefixes for f in fields}


# Every marker a redacted export may still carry, each with the sentence that names
# it as kept. README "Diagnostics bundles" and SECURITY.md "Diagnostics bundles" hold
# the same three lines: names of objects, listeners, Secrets and references stay;
# free text (the specification's own words) stays; allow-listed label and annotation
# values stay; domains of known controllers and API groups stay. The metadata time
# fields and the generation stay because the views judge ages and staleness from
# them (named by the docs commit that accompanies this test).
ALLOWED = {
    # names of objects and of the things they reference
    mark("spec.gatewayClassName"), mark("parentRefs[0].name"),
    mark("parentRefs[0].sectionName"), mark("backendRefs[0].name"), mark("mirror.name"),
    mark("spec.listeners[0].name"), mark("status.listeners[0].name"),
    mark("certificateRefs[0].name"), mark("spec.parametersRef.name"),
    mark("issuerRef.name"), mark("spec.secretName"), mark("spec.commonName"),
    # the owner reference keeps the owner's identity (apiVersion, kind, name);
    # only its uid is server bookkeeping and is stripped
    mark("metadata.ownerReferences[0].apiVersion"), mark("metadata.ownerReferences[0].kind"),
    mark("metadata.ownerReferences[0].name"),
    # free text: the specification's own words the supporter needs
    mark("spec.description"), mark("spec.listeners[0].protocol"),
    mark("spec.listeners[0].tls.mode"), mark("allowedRoutes.namespaces.from"),
    mark("spec.addresses[0].type"), mark("status.addresses[0].type"),
    mark("supportedKinds[0].group"), mark("supportedKinds[0].kind"),
    mark("status.supportedFeatures[0].name"),
    mark("parentRefs[0].group"), mark("parentRefs[0].kind"),
    mark("backendRefs[0].group"), mark("backendRefs[0].kind"),
    mark("certificateRefs[0].group"), mark("certificateRefs[0].kind"),
    mark("spec.parametersRef.group"), mark("spec.parametersRef.kind"),
    mark("issuerRef.group"), mark("issuerRef.kind"),
    mark("matches[0].path.type"), mark("matches[0].path.value"),
    mark("matches[0].headers[0].type"), mark("matches[0].headers[0].name"),
    mark("matches[0].headers[0].value"), mark("matches[0].method.service"),
    mark("matches[0].method.method"),
    mark("filters[0].type"), mark("filters[1].type"), mark("filters[2].type"),
    mark("filters[3].type"), mark("rhm.set[0].name"), mark("requestRedirect.scheme"),
    mark("rr.path.type"), mark("rr.path.replacePrefixMatch"), mark("ur.path.type"),
    mark("ur.path.replaceFullPath"), mark("timeouts.request"),
    mark("timeouts.backendRequest"), mark("sessionPersistence.type"),
    mark("sessionPersistence.cookieName"), mark("retry.backoff"),
    mark("oauth2.tokenUrl"), mark("header.note"),
    # allow-listed label and annotation values (README + SECURITY: they stay)
    mark("metadata.labels.allowed"), mark("metadata.annotations.allowed"),
    # metadata times and the generation the views judge ages and staleness from
    mark("metadata.creationTimestamp"), mark("metadata.generation"),
    # certificate validity times
    mark("status.notAfter"), mark("status.notBefore"), mark("status.renewalTime"),
} | _cond_markers("status.conditions[0]", "status.parents[0].conditions[0]",
                  "status.listeners[0].conditions[0]")

# Fields the export empties in BOTH exports; SECURITY.md names each removal and the
# export tests in test_bundle.py prove it. Their markers are absent even from the
# unredacted control, so they are accounted for here once.
SCRUBBED = {
    mark("metadata.labels.outside"),           # label key outside the allow-list
    mark("metadata.annotations.outside"),      # annotation key outside the allow-list
    mark("metadata.annotations.lastApplied"),  # kubectl last-applied, always removed
    mark("spec.apiKey"),                       # credential-like value, by key name
    mark("oauth2.clientSecret"),               # credential-like value, by key name
    mark("header.set[0].value"),               # credential-like value, named header
}

# Fields the export removes outright in BOTH exports - the server bookkeeping of the
# first attack, named by SECURITY.md. The key is gone, so the marker is gone.
STRIPPED = {
    mark("metadata.uid"), mark("metadata.resourceVersion"),
    mark("metadata.finalizers[0]"), mark("metadata.ownerReferences[0].uid"),
}


def export_zip(kube, redact: bool = True) -> zipfile.ZipFile:
    import bundle
    data, _count, _stem = bundle.build(kube, namespace=NS, redact=redact)
    return zipfile.ZipFile(io.BytesIO(data))


def test_every_surviving_marker_is_named_by_the_docs():
    """Attack 1: fill every field, export redacted, and account for every marker that
    is still in the archive - in a file body or in an entry name."""
    zf = export_zip(AttackKube(), redact=True)
    bodies = " ".join(zf.read(n).decode("utf-8", errors="replace") for n in zf.namelist())
    names = " ".join(zf.namelist())
    wanted = sorted({m for o in OBJECTS for m in markers_of(o)})
    survivors = sorted({m for m in wanted if m in bodies or m in names})
    extra = [m for m in survivors if m not in ALLOWED]
    assert not extra, ("fields a redacted bundle carries that no document names as "
                       f"kept: {extra}")
    # and the redaction patterns did their work on the shaped markers
    for gone in (MARKER_HOST, MARKER_HOST_2, MARKER_ADDR, MARKER_ADDR_6, MARKER_MAIL):
        assert gone not in bodies, gone


def test_the_standard_namespace_label_survives_redaction():
    """F2: `kubernetes.io/metadata.name` is a field name, not a host. The redactor
    keeps the domain kubernetes.io but then went on to mangle the name behind the
    slash into a host placeholder, in the key and in the expression value."""
    zf = export_zip(AttackKube(), redact=True)
    body = zf.read("objects/gateways/namespace-1/attack-gw.yaml").decode()
    assert body.count("kubernetes.io/metadata.name") == 2   # matchLabels key + expression key
    assert "kubernetes.io/host-" not in body, body


def test_the_unredacted_export_carries_every_marker():
    """The same cluster, `redact=false`: every marker is there except the ones the
    export always scrubs, so the redacted assertions cannot pass for an empty check."""
    zf = export_zip(AttackKube(), redact=False)
    bodies = " ".join(zf.read(n).decode("utf-8", errors="replace") for n in zf.namelist())
    for o in OBJECTS:
        for m in markers_of(o):
            assert m in bodies or m in SCRUBBED or m in STRIPPED, m


def test_manifest_holds_only_the_fields_the_docs_name():
    """README names the manifest fields: dashboard version, time, scope, object counts,
    removals, unreadable entries, redaction counts; the reader adds formatVersion,
    certificatesRead and limits, and the server version is named there too."""
    zf = export_zip(AttackKube(), redact=True)
    manifest = json.loads(zf.read("manifest.json"))
    assert set(manifest) == {
        "kind", "formatVersion", "dashboardVersion", "kubernetesVersion", "generatedAt",
        "scope", "redacted", "objectCounts", "removed", "unreadable", "certificatesRead",
        "redaction", "limits"}


def test_the_attack_cluster_exports_its_objects():
    """Sanity for the fixtures themselves: the filled cluster exports all eight objects."""
    zf = export_zip(AttackKube(), redact=True)
    assert len([n for n in zf.namelist() if n.startswith("objects/")]) == len(OBJECTS)


# --------------------------------------------------------------------- attack 2


def load(tmp_path, data: bytes):
    import bundle_source
    path = tmp_path / "bundle.zip"
    path.write_bytes(data)
    return bundle_source.load_bundle(str(path))


def base_entries(**overrides: bytes) -> dict[str, bytes]:
    import bundle
    data, _count, _stem = bundle.build(FakeKube(), namespace=NS, redact=False)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        entries = {n: zf.read(n) for n in zf.namelist()}
    entries.update(overrides)
    return entries


def as_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def bundle_app(tmp_path, entries: dict[str, bytes]) -> TestClient:
    path = tmp_path / "bundle.zip"
    path.write_bytes(as_zip(entries))
    return TestClient(create_app(Settings.from_env({**ENV, "BUNDLE_FILE": str(path)})))


HEAD = b"apiVersion: gateway.networking.k8s.io/v1\nkind: Gateway\nmetadata: {name: gw, namespace: team-a}\n"
OBJECT = "objects/gateways/team-a/gw.yaml"


def test_a_yaml_list_where_an_object_belongs_is_skipped(tmp_path):
    entries = base_entries(**{OBJECT: b"- a\n- b\n"})
    b = load(tmp_path, as_zip(entries))
    assert len(b.objects) == 2 and len(b.skipped) == 1


@pytest.mark.parametrize("name", ["123", "true", "null", "~", "[a, b]", "{a: b}"])
def test_a_value_where_the_name_belongs_is_skipped(tmp_path, name):
    body = f"kind: Gateway\nmetadata:\n  name: {name}\n".encode()
    b = load(tmp_path, as_zip(base_entries(**{OBJECT: body})))
    assert len(b.objects) == 2 and len(b.skipped) == 1


def test_deeply_indented_yaml_is_one_sentence(tmp_path):
    body = HEAD
    for i in range(2000):
        body += b" " * (2 * i + 2) + f"k{i}:\n".encode()
    with pytest.raises(Exception) as err:
        load(tmp_path, as_zip(base_entries(**{OBJECT: body})))
    assert "\n" not in str(err.value)


def test_a_control_byte_in_a_yaml_object_is_one_sentence(tmp_path):
    with pytest.raises(Exception) as err:
        load(tmp_path, as_zip(base_entries(**{OBJECT: HEAD + b"spec: a\x00b\n"})))
    assert "\n" not in str(err.value)


def test_a_utf16_yaml_object_is_one_sentence(tmp_path):
    with pytest.raises(Exception) as err:
        load(tmp_path, as_zip(base_entries(**{OBJECT: HEAD.decode().encode("utf-16")})))
    assert "\n" not in str(err.value)


def test_a_manifest_with_a_byte_order_mark_opens(tmp_path):
    manifest = base_entries()["manifest.json"]
    b = load(tmp_path, as_zip(base_entries(**{"manifest.json": b"\xef\xbb\xbf" + manifest})))
    assert b.objects


def test_invalid_utf8_in_the_manifest_is_one_sentence(tmp_path):
    with pytest.raises(Exception) as err:
        load(tmp_path, as_zip(base_entries(**{"manifest.json": b'{"a": "\xff\xfe"}'})))
    assert "\n" not in str(err.value)


@pytest.mark.parametrize("name", [" manifest.json", "manifest.json ", "Manifest.json",
                                  "objects/gateways/team-a/GW.yaml",
                                  "objects/gateways/team-a/gw yaml"])
def test_near_miss_entry_names_are_refused(tmp_path, name):
    from bundle_source import BundleError
    with pytest.raises(BundleError, match="not part of a diagnostics bundle"):
        load(tmp_path, as_zip(base_entries(**{name: b"{}"})))


def test_an_entry_name_with_a_control_byte_is_refused(tmp_path):
    # zipfile cuts an entry name at the first NUL byte, so the archive really holds
    # a second manifest.json; the reader must refuse it, with its duplicate sentence
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        data = as_zip(base_entries(**{"manifest.json\x00": b"{}"}))
    from bundle_source import BundleError
    with pytest.raises(BundleError, match="appears twice"):
        load(tmp_path, data)


@pytest.mark.parametrize("payload", [b"[]", b'"x"', b"5", b"null"])
def test_config_json_of_the_wrong_shape_does_not_break_the_start(tmp_path, payload):
    client = bundle_app(tmp_path, base_entries(**{"config.json": payload}))
    r = client.get("/api/context", headers=READER)
    assert r.status_code == 200
    assert r.json()["bundle"]["skipped"] == 0


def test_services_json_of_the_wrong_shape_is_treated_as_absent(tmp_path):
    entries = base_entries(**{"services.json": b'{"not": "a list"}'})
    client = bundle_app(tmp_path, entries)
    assert client.get(f"/api/services?namespace={NS}", headers=READER).status_code == 200


def test_entry_order_does_not_matter(tmp_path):
    entries = base_entries()
    ordered = {"health.json": entries.pop("health.json"), **entries}
    b = load(tmp_path, as_zip(ordered))
    assert b.objects


def test_a_health_entry_that_is_not_an_object_does_not_break_views(tmp_path):
    entries = base_entries(**{"health.json": b'[3, "x", null]'})
    client = bundle_app(tmp_path, entries)
    assert client.get(f"/api/overview?namespace={NS}", headers=READER).status_code == 200
