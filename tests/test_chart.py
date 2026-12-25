"""Chart rendering rules, checked with `helm template` (skipped when helm is absent)."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parent.parent / "charts" / "gateway-api-ui"

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")

JWT = ["auth.enabled=true", "auth.mode=jwt", "auth.jwt.jwksUrl=https://idp.example/jwks",
       "auth.jwt.issuer=https://idp.example"]


def render(*sets: str, check: bool = True):
    cmd = ["helm", "template", "t", str(CHART)]
    for s in sets:
        cmd += ["--set", s]
    proc = subprocess.run(cmd, capture_output=True, text=True)  # noqa: S603
    if check:
        assert proc.returncode == 0, proc.stderr
        return [d for d in yaml.safe_load_all(proc.stdout) if d]
    return proc


def kinds(docs):
    return [d["kind"] for d in docs]


def env(docs) -> dict:
    dep = next(d for d in docs if d["kind"] == "Deployment")
    return {e["name"]: e.get("value") for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]}


def test_defaults_render_read_only_and_open():
    docs = render()
    assert "NetworkPolicy" not in kinds(docs)
    e = env(docs)
    assert e["WRITE_ENABLED"] == "false" and e["AUTH_ENABLED"] == "false"
    assert "WRITE_ALLOW_UNAUTHENTICATED" not in e and "AUTH_MODE" not in e
    rbac = next(d for d in docs if d["kind"] == "ClusterRole")
    assert all(set(r["verbs"]) <= {"get", "list", "watch"} for r in rbac["rules"])


def test_image_defaults_to_ghcr_and_app_version():
    docs = render()
    dep = next(d for d in docs if d["kind"] == "Deployment")
    assert dep["spec"]["template"]["spec"]["containers"][0]["image"] == "ghcr.io/liftway/gateway-api-ui:2.4.1"
    chart = yaml.safe_load((CHART / "Chart.yaml").read_text())
    assert chart["version"] == chart["appVersion"] == "2.4.1"
    assert "email" not in yaml.dump(chart)


def test_write_without_auth_fails():
    proc = render("write.enabled=true", check=False)
    assert proc.returncode != 0 and "requires auth.enabled=true" in proc.stderr


def test_write_without_auth_can_be_acknowledged():
    docs = render("write.enabled=true", "write.allowUnauthenticated=true")
    assert env(docs)["WRITE_ALLOW_UNAUTHENTICATED"] == "true"


def test_write_with_auth_renders_write_verbs_and_groups():
    docs = render("write.enabled=true", "auth.enabled=true", "auth.writeGroups={ops,admins}")
    e = env(docs)
    assert e["WRITE_ENABLED"] == "true" and e["AUTH_WRITE_GROUPS"] == "ops,admins"
    rbac = next(d for d in docs if d["kind"] == "ClusterRole")
    assert "delete" in rbac["rules"][0]["verbs"]
    # the app only POSTs (create), PUTs (replace) and DELETEs: no patch anywhere in code/
    assert rbac["rules"][0]["verbs"] == ["get", "list", "watch", "create", "update", "delete"]


def test_header_mode_renders_network_policy_by_default():
    docs = render("auth.enabled=true")
    assert "NetworkPolicy" in kinds(docs)
    e = env(docs)
    assert e["AUTH_MODE"] == "headers" and e["AUTH_GROUPS_HEADER"] == "X-Auth-Request-Groups"
    assert "AUTH_JWT_JWKS_URL" not in e


def test_explicit_opt_out_without_acknowledgement_still_renders():
    assert "NetworkPolicy" in kinds(render("auth.enabled=true", "networkPolicy.enabled=false"))


def test_opt_out_with_acknowledgement_skips_network_policy():
    docs = render("auth.enabled=true", "networkPolicy.enabled=false",
                  "networkPolicy.acknowledgeHeaderModeRisk=true")
    assert "NetworkPolicy" not in kinds(docs)


def test_acknowledgement_alone_does_not_disable_it():
    docs = render("auth.enabled=true", "networkPolicy.acknowledgeHeaderModeRisk=true")
    assert "NetworkPolicy" in kinds(docs)


def test_network_policy_can_be_forced_on():
    assert "NetworkPolicy" in kinds(render("networkPolicy.enabled=true"))


def test_network_policy_peers():
    docs = render("auth.enabled=true",
                  "networkPolicy.from[0].namespaceSelector.matchLabels.kubernetes\\.io/metadata\\.name=envoy-gateway-system")
    np = next(d for d in docs if d["kind"] == "NetworkPolicy")
    peers = np["spec"]["ingress"][0]["from"]
    assert len(peers) == 2 and peers[0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] == "default"


def test_jwt_mode_env_and_no_network_policy():
    docs = render(*JWT, "auth.jwt.audience={gateway-api-ui}", "auth.allowedGroups={viewers}")
    e = env(docs)
    assert e["AUTH_MODE"] == "jwt"
    assert e["AUTH_JWT_JWKS_URL"] == "https://idp.example/jwks"
    assert e["AUTH_JWT_ISSUER"] == "https://idp.example"
    assert e["AUTH_JWT_AUDIENCE"] == "gateway-api-ui"
    assert e["AUTH_JWT_HEADER"] == "Authorization" and e["AUTH_JWT_GROUPS_CLAIM"] == "groups"
    assert e["AUTH_ALLOWED_GROUPS"] == "viewers"
    assert "AUTH_GROUPS_HEADER" not in e
    assert "NetworkPolicy" not in kinds(docs)


@pytest.mark.parametrize("sets,message", [
    (["auth.enabled=true", "auth.mode=jwt"], "auth.jwt.jwksUrl"),
    (["auth.enabled=true", "auth.mode=jwt", "auth.jwt.jwksUrl=http://idp/jwks", "auth.jwt.issuer=x"], "https://"),
    (["auth.enabled=true", "auth.mode=jwt", "auth.jwt.jwksUrl=https://idp/jwks"], "auth.jwt.issuer"),
    (["auth.enabled=true", "auth.mode=oauth"], "auth.mode must be"),
])
def test_jwt_misconfiguration_fails(sets, message):
    proc = render(*sets, check=False)
    assert proc.returncode != 0 and message in proc.stderr


def test_optional_settings_render():
    docs = render("config.apiDocsEnabled=true", "config.contentSecurityPolicy=default-src 'none'",
                  "config.trustedOrigins={https://ui.example.com,other.example}",
                  "prometheus.url=https://prom:9090", "prometheus.caFile=/ca/ca.crt")
    e = env(docs)
    assert e["API_DOCS_ENABLED"] == "true"
    assert e["CONTENT_SECURITY_POLICY"] == "default-src 'none'"
    assert e["TRUSTED_ORIGINS"] == "https://ui.example.com,other.example"
    assert e["PROMETHEUS_CA_FILE"] == "/ca/ca.crt"


def test_allowed_hosts_and_backend_tls_policy_rbac():
    docs = render("config.allowedHosts={dash.example.com,*.corp.test}", "auth.enabled=true",
                  "write.enabled=true", "auth.writeGroups={ops}")
    assert env(docs)["ALLOWED_HOSTS"] == "dash.example.com,*.corp.test"
    assert "ALLOWED_HOSTS" not in env(render())
    rules = next(d for d in docs if d["kind"] == "ClusterRole")["rules"]
    btp = [r for r in rules if "backendtlspolicies" in r["resources"]]
    assert len(btp) == 1 and btp[0]["verbs"] == ["get", "list", "watch"]    # never write verbs
    assert not any("backendtlspolicies" in r["resources"] and "delete" in r["verbs"] for r in rules
                   if r is not btp[0])
    assert set(btp[0]["resources"]) == {"backendtlspolicies", "listenersets"}


def test_crd_read_is_get_only_and_restricted_by_name():
    for sets in ([], ["write.enabled=true", "auth.enabled=true", "auth.writeGroups={ops}"]):
        rules = next(d for d in render(*sets) if d["kind"] == "ClusterRole")["rules"]
        crd = [r for r in rules if "customresourcedefinitions" in r["resources"]]
        assert len(crd) == 1 and crd[0]["verbs"] == ["get"]
        names = set(crd[0]["resourceNames"])
        assert {"gateways.gateway.networking.k8s.io", "listenersets.gateway.networking.k8s.io"} <= names
        groups = {n.split(".", 1)[1] for n in names}
        assert groups <= {"gateway.networking.k8s.io", "gateway.envoyproxy.io", "aigateway.envoyproxy.io"}
        assert "*" not in names


def test_everything_enabled_renders():
    docs = render("ingress.enabled=true", "httpRoute.enabled=true", "httpRoute.parentRefs[0].name=gw",
                  "autoscaling.enabled=true", "metrics.serviceMonitor.enabled=true", *JWT)
    assert {"Ingress", "HTTPRoute", "HorizontalPodAutoscaler", "ServiceMonitor"} <= set(kinds(docs))


def test_pod_security_context_is_restricted():
    dep = next(d for d in render() if d["kind"] == "Deployment")
    pod = dep["spec"]["template"]["spec"]
    c = pod["containers"][0]["securityContext"]
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert c["readOnlyRootFilesystem"] is True and c["allowPrivilegeEscalation"] is False
    assert c["capabilities"]["drop"] == ["ALL"]
