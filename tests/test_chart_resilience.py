"""Chart rules for availability and alerting, checked with `helm template` (skipped without helm)."""

import shutil

import pytest
from test_chart import kinds, render

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")

DIGEST = "sha256:" + "ab" * 32
FULLNAME = "t-gateway-api-ui"


def deployment(docs):
    return next(d for d in docs if d["kind"] == "Deployment")


def pod_spec(docs):
    return deployment(docs)["spec"]["template"]["spec"]


def image(docs):
    return pod_spec(docs)["containers"][0]["image"]


def test_defaults_render_none_of_the_new_objects():
    docs = render()
    assert "PodDisruptionBudget" not in kinds(docs)
    assert "PrometheusRule" not in kinds(docs)
    spec = pod_spec(docs)
    assert "topologySpreadConstraints" not in spec
    assert "priorityClassName" not in spec
    assert image(docs) == "ghcr.io/liftway/gateway-api-ui:2.4.1"


def test_digest_replaces_tag():
    assert image(render(f"image.digest={DIGEST}")) == f"ghcr.io/liftway/gateway-api-ui@{DIGEST}"


def test_digest_wins_over_tag():
    docs = render(f"image.digest={DIGEST}", "image.tag=9.9.9")
    assert image(docs) == f"ghcr.io/liftway/gateway-api-ui@{DIGEST}"


def test_tag_still_works_without_digest():
    assert image(render("image.tag=9.9.9")) == "ghcr.io/liftway/gateway-api-ui:9.9.9"


@pytest.mark.parametrize("bad", ["abc", "sha256:abc", "sha256:" + "A" * 64, "sha256:" + "a" * 63])
def test_malformed_digest_fails(bad):
    proc = render(f"image.digest={bad}", check=False)
    assert proc.returncode != 0 and "image.digest must look like sha256" in proc.stderr


def test_pdb_defaults_to_max_unavailable_one():
    docs = render("podDisruptionBudget.enabled=true")
    pdb = next(d for d in docs if d["kind"] == "PodDisruptionBudget")
    assert pdb["apiVersion"] == "policy/v1"
    assert pdb["spec"]["maxUnavailable"] == 1
    assert "minAvailable" not in pdb["spec"]


def test_pdb_min_available_replaces_max_unavailable():
    docs = render("podDisruptionBudget.enabled=true", "podDisruptionBudget.minAvailable=1")
    pdb = next(d for d in docs if d["kind"] == "PodDisruptionBudget")
    assert pdb["spec"]["minAvailable"] == 1
    assert "maxUnavailable" not in pdb["spec"]


def test_pdb_min_available_zero_is_honoured():
    docs = render("podDisruptionBudget.enabled=true", "podDisruptionBudget.minAvailable=0")
    pdb = next(d for d in docs if d["kind"] == "PodDisruptionBudget")
    assert pdb["spec"]["minAvailable"] == 0
    assert "maxUnavailable" not in pdb["spec"]


def test_pdb_selector_matches_deployment():
    docs = render("podDisruptionBudget.enabled=true")
    pdb = next(d for d in docs if d["kind"] == "PodDisruptionBudget")
    assert pdb["spec"]["selector"]["matchLabels"] == deployment(docs)["spec"]["selector"]["matchLabels"]


def test_pdb_without_any_budget_fails():
    proc = render("podDisruptionBudget.enabled=true", "podDisruptionBudget.maxUnavailable=null", check=False)
    assert proc.returncode != 0 and "podDisruptionBudget.minAvailable or" in proc.stderr


def rule(docs):
    rules = [d for d in docs if d["kind"] == "PrometheusRule"]
    assert len(rules) == 1
    return rules[0]


def test_prometheus_rule_alerts_and_scope():
    r = rule(render("metrics.prometheusRule.enabled=true"))
    assert r["apiVersion"] == "monitoring.coreos.com/v1"
    assert len(r["spec"]["groups"]) == 1
    group = r["spec"]["groups"][0]
    assert group["name"] == "gateway-api-ui"
    assert [x["alert"] for x in group["rules"]] == [
        "GatewayApiUiScrapeFailing", "GatewayApiGatewaysInError", "GatewayApiRoutesInError"]
    for x in group["rules"]:
        assert f'job="{FULLNAME}"' in x["expr"]
        assert 'namespace="default"' in x["expr"]
        assert x["for"] == "10m"
        assert x["labels"]["severity"] == "warning"
        assert x["annotations"]["summary"] and x["annotations"]["description"]


def test_prometheus_rule_options():
    r = rule(render(
        "metrics.prometheusRule.enabled=true",
        "metrics.prometheusRule.for=3m",
        "metrics.prometheusRule.severity=critical",
        "metrics.prometheusRule.labels.release=prom",
        "metrics.prometheusRule.extraRules[0].alert=Extra",
        "metrics.prometheusRule.extraRules[0].expr=vector(1)",
    ))
    assert r["metadata"]["labels"]["release"] == "prom"
    rules = r["spec"]["groups"][0]["rules"]
    assert len(rules) == 4
    assert all(x["for"] == "3m" and x["labels"]["severity"] == "critical" for x in rules[:3])
    assert rules[3] == {"alert": "Extra", "expr": "vector(1)"}


def test_topology_spread_and_priority_class_pass_through():
    spec = pod_spec(render(
        "topologySpreadConstraints[0].maxSkew=1",
        "topologySpreadConstraints[0].topologyKey=kubernetes.io/hostname",
        "topologySpreadConstraints[0].whenUnsatisfiable=ScheduleAnyway",
        "priorityClassName=system-cluster-critical",
    ))
    assert spec["topologySpreadConstraints"] == [{
        "maxSkew": 1, "topologyKey": "kubernetes.io/hostname", "whenUnsatisfiable": "ScheduleAnyway"}]
    assert spec["priorityClassName"] == "system-cluster-critical"
