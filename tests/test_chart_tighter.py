"""Opt-in tighter defaults: /metrics on a second port, strict header-mode trust (helm template)."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml
from test_chart import CHART, JWT, env, kinds, render

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")

PROXY = "networkPolicy.from[0].namespaceSelector.matchLabels.kubernetes\\.io/metadata\\.name=envoy"
ROUTE = ["httpRoute.enabled=true", "httpRoute.parentRefs[0].name=gw"]
SEP = ["metrics.separatePort=true"]


def notes(*sets: str) -> str:
    """Render NOTES.txt with `helm template`: since helm 3.19, `helm install --dry-run=client`
    contacts the API server for capabilities, but the tests must run without a cluster. NOTES.txt
    is only rendered by `helm install`, so a copy of the chart re-exposes it as a ConfigMap
    whose data field carries the rendered text."""
    with tempfile.TemporaryDirectory() as tmp:
        chart = Path(tmp) / CHART.name
        shutil.copytree(CHART, chart)
        source = (chart / "templates" / "NOTES.txt").read_text()
        (chart / "templates" / "NOTES.txt").unlink()
        (chart / "templates" / "zz-notes-configmap.yaml").write_text(
            '{{ define "gateway-api-ui.notes" }}' + source + "{{ end }}\n"
            "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: notes\ndata:\n"
            '  notes: |\n{{ include "gateway-api-ui.notes" . | indent 4 }}\n')
        cmd = ["helm", "template", "t", str(chart)]
        for s in sets:
            cmd += ["--set", s]
        proc = subprocess.run(cmd, capture_output=True, text=True)  # noqa: S603
        assert proc.returncode == 0, proc.stderr
        docs = [d for d in yaml.safe_load_all(proc.stdout) if d]
        return next(d for d in docs if d["kind"] == "ConfigMap")["data"]["notes"]


def pick(docs, kind):
    return next(d for d in docs if d["kind"] == kind)


def container(docs):
    return pick(docs, "Deployment")["spec"]["template"]["spec"]["containers"][0]


def np_ports(docs):
    return [p["port"] for p in pick(docs, "NetworkPolicy")["spec"]["ingress"][0]["ports"]]


def np_peers(docs):
    return pick(docs, "NetworkPolicy")["spec"]["ingress"][0]["from"]


# ---- /metrics on a second port ----

def test_default_has_single_port_and_no_metrics_port_env():
    docs = render(*ROUTE, "ingress.enabled=true", "metrics.serviceMonitor.enabled=true")
    assert [p["name"] for p in container(docs)["ports"]] == ["http"]
    assert [p["name"] for p in pick(docs, "Service")["spec"]["ports"]] == ["http"]
    assert "METRICS_PORT" not in {e["name"] for e in container(docs)["env"]}
    assert pick(docs, "ServiceMonitor")["spec"]["endpoints"][0]["port"] == "http"


def test_separate_port_adds_container_and_service_port_and_env():
    docs = render(*SEP)
    assert {p["name"]: p["containerPort"] for p in container(docs)["ports"]} == {"http": 8000, "metrics": 8081}
    ports = pick(docs, "Service")["spec"]["ports"]
    assert {p["name"]: (p["port"], p["targetPort"]) for p in ports} == {
        "http": (80, "http"), "metrics": (8081, "metrics")}
    assert {e["name"]: e.get("value") for e in container(docs)["env"]}["METRICS_PORT"] == "8081"


def test_separate_port_custom_number():
    docs = render(*SEP, "metrics.port=9100")
    assert {p["name"]: p["containerPort"] for p in container(docs)["ports"]}["metrics"] == 9100


def test_route_and_ingress_never_reference_the_metrics_port():
    docs = render(*SEP, *ROUTE, "ingress.enabled=true")
    ref = pick(docs, "HTTPRoute")["spec"]["rules"][0]["backendRefs"][0]
    assert ref["port"] == 80
    backend = pick(docs, "Ingress")["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]
    assert backend["port"]["number"] == 80
    assert "8081" not in str([d for d in docs if d["kind"] in ("HTTPRoute", "Ingress")])


def test_service_monitor_follows_the_port_in_use():
    docs = render(*SEP, "metrics.serviceMonitor.enabled=true")
    ep = pick(docs, "ServiceMonitor")["spec"]["endpoints"][0]
    assert ep["port"] == "metrics" and ep["path"] == "/metrics"
    svc_ports = {p["name"] for p in pick(docs, "Service")["spec"]["ports"]}
    assert ep["port"] in svc_ports


def test_network_policy_opens_the_metrics_port_only_when_separate():
    assert np_ports(render("networkPolicy.enabled=true")) == ["http"]
    assert np_ports(render("networkPolicy.enabled=true", *SEP)) == ["http", "metrics"]


@pytest.mark.parametrize("port", ["0", "70000", "8000", "80", "abc"])
def test_bad_metrics_port_fails(port):
    proc = render(*SEP, f"metrics.port={port}", check=False)
    assert proc.returncode != 0 and "metrics.port must be a port number" in proc.stderr


def test_bad_metrics_port_ignored_when_not_separate():
    render("metrics.port=8000")


# ---- strict header-mode trust ----

def test_default_header_mode_still_trusts_the_namespace():
    peers = np_peers(render("auth.enabled=true"))
    assert peers[0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] == "default"


def test_strict_drops_same_namespace_and_keeps_only_from():
    docs = render("auth.enabled=true", "networkPolicy.strict=true", PROXY)
    peers = np_peers(docs)
    assert len(peers) == 1
    assert peers[0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] == "envoy"


def test_strict_overrides_allow_same_namespace_true():
    docs = render("auth.enabled=true", "networkPolicy.strict=true", "networkPolicy.allowSameNamespace=true", PROXY)
    assert len(np_peers(docs)) == 1


def test_strict_with_empty_from_fails_with_a_clear_message():
    proc = render("auth.enabled=true", "networkPolicy.strict=true", check=False)
    assert proc.returncode != 0
    assert "networkPolicy.strict=true" in proc.stderr and "networkPolicy.from" in proc.stderr


def test_strict_with_policy_disabled_fails():
    proc = render("auth.enabled=true", "networkPolicy.strict=true", "networkPolicy.enabled=false", PROXY, check=False)
    assert proc.returncode != 0 and "networkPolicy.enabled=false" in proc.stderr


def test_strict_is_inert_in_jwt_mode_and_without_auth():
    jwt = ["auth.enabled=true", "auth.mode=jwt", "auth.jwt.jwksUrl=https://idp.example/jwks",
           "auth.jwt.issuer=https://idp.example"]
    assert "NetworkPolicy" not in kinds(render(*jwt, "networkPolicy.strict=true"))
    assert "NetworkPolicy" not in kinds(render("networkPolicy.strict=true"))
    docs = render(*jwt, "networkPolicy.strict=true", "networkPolicy.enabled=true")
    assert len(np_peers(docs)) == 1      # forced-on policy keeps its same-namespace peer


def test_strict_does_not_change_the_default_when_false():
    docs = render("auth.enabled=true", "networkPolicy.strict=false", PROXY)
    assert len(np_peers(docs)) == 2


@pytest.mark.parametrize("sets", [
    ["auth.enabled=true"],                    # header mode: policy rendered by default
    ["networkPolicy.enabled=true"],           # no auth: policy forced on
])
def test_no_peer_left_fails_instead_of_admitting_everyone(sets):
    # In the NetworkPolicy API an ingress rule with an empty 'from' matches ALL sources,
    # so allowSameNamespace=false with empty networkPolicy.from would render a policy that
    # restricts nothing (NOTES would claim it restricts to networkPolicy.from).
    proc = render(*sets, "networkPolicy.allowSameNamespace=false", check=False)
    assert proc.returncode != 0
    assert "networkPolicy.from" in proc.stderr and "every" in proc.stderr


# ---- NOTES.txt warnings ----

def test_notes_warn_about_same_namespace_trust_in_header_mode():
    text = notes("auth.enabled=true")
    assert "every pod in namespace default" in text and "networkPolicy.strict=true" in text


def test_notes_quiet_when_strict():
    text = notes("auth.enabled=true", "networkPolicy.strict=true", PROXY)
    assert "every pod in namespace" not in text
    assert "networkPolicy.from only" in text


def test_notes_no_namespace_warning_in_jwt_mode():
    text = notes("auth.enabled=true", "auth.mode=jwt", "auth.jwt.jwksUrl=https://i/jwks",
                 "auth.jwt.issuer=x")
    assert "every pod in namespace" not in text


def test_notes_warn_about_public_metrics_only_with_a_route():
    assert "/metrics is served on the same port" in notes(*ROUTE)
    assert "/metrics is served on the same port" in notes("ingress.enabled=true")
    assert "/metrics is served on the same port" not in notes()          # port-forward only
    assert "/metrics is served on the same port" not in notes(*ROUTE, *SEP)
    assert "main port answers 404" in notes(*ROUTE, *SEP)


# ---------------------------------------------------------------------------
# per-user namespace visibility (auth.visibility)
# ---------------------------------------------------------------------------

def role(docs):
    """The chart's single ClusterRole."""
    return next(d for d in docs if d["kind"] == "ClusterRole")


def has_sar_rule(docs) -> bool:
    return any(r["apiGroups"] == ["authorization.k8s.io"] for r in role(docs)["rules"])


def test_visibility_defaults_change_nothing():
    docs = render(*JWT)
    e = env(docs)
    assert "AUTH_VISIBILITY" not in e
    assert not has_sar_rule(docs)


def test_access_review_mode_grants_the_subject_access_review_rule():
    docs = render(*JWT, "auth.visibility=access-review")
    e = env(docs)
    assert e["AUTH_VISIBILITY"] == "access-review"
    assert e["AUTH_VISIBILITY_USERNAME_CLAIM"] == "sub"
    sar = [r for r in role(docs)["rules"] if r["apiGroups"] == ["authorization.k8s.io"]]
    assert sar == [{"apiGroups": ["authorization.k8s.io"],
                    "resources": ["subjectaccessreviews"], "verbs": ["create"]}]


def test_static_mode_sets_the_group_map_and_no_sar_rule():
    docs = render(*JWT, "auth.visibility=static",
                  "auth.visibilityStaticGroups./readers[0]=team-a")
    e = env(docs)
    assert e["AUTH_VISIBILITY"] == "static"
    assert json.loads(e["AUTH_VISIBILITY_STATIC_GROUPS"]) == {"/readers": ["team-a"]}
    assert not has_sar_rule(docs)


def test_visibility_prefixes_and_cache_reach_the_deployment():
    e = env(render(*JWT, "auth.visibility=access-review",
                   "auth.visibilityUsernamePrefix=oidc:",
                   "auth.visibilityGroupsPrefix=oidc:",
                   "auth.visibilityCacheSeconds=30"))
    assert e["AUTH_VISIBILITY_USERNAME_PREFIX"] == "oidc:"
    assert e["AUTH_VISIBILITY_GROUPS_PREFIX"] == "oidc:"
    assert e["AUTH_VISIBILITY_CACHE_SECONDS"] == "30"


def test_visibility_requires_jwt_authentication():
    proc = render("auth.enabled=true", "auth.visibility=access-review", check=False)
    assert proc.returncode != 0 and "auth.mode=jwt" in proc.stderr
    proc = render("auth.visibility=static", check=False)          # auth off entirely
    assert proc.returncode != 0 and "auth.enabled=true" in proc.stderr


def test_visibility_rejects_unknown_modes():
    proc = render(*JWT, "auth.visibility=everybody", check=False)
    assert proc.returncode != 0 and "auth.visibility must be" in proc.stderr
