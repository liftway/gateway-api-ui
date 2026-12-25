"""values.schema.json rules: helm refuses wrong types and unknown keys, naming the key.

Every --set combination the tests and the README use must still render, passthrough
fragments must stay free, and each mistyped value below must fail with its key in the
message. Skipped when helm is absent, like the other chart tests.
"""

import shutil
import subprocess

import pytest
from test_chart import CHART, render

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")

DIGEST = "sha256:" + "ab" * 32
JWT = ("auth.enabled=true", "auth.mode=jwt", "auth.jwt.jwksUrl=https://idp.example/jwks",
       "auth.jwt.issuer=https://idp.example")
PROXY = "networkPolicy.from[0].namespaceSelector.matchLabels.kubernetes\\.io/metadata\\.name=envoy"


def failed(*sets: str) -> str:
    """Render that must fail; returns helm's stderr for message checks."""
    proc = render(*sets, check=False)
    assert proc.returncode != 0, f"expected a failure for {sets}"
    return proc.stderr


# ---------------------------------------------------------------------------
# Values the tests and the README use must all validate (as they are used).
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("sets", [
    (),                                       # defaults: networkPolicy.enabled and pdb.minAvailable are null
    ("write.enabled=true", "auth.enabled=true", "auth.writeGroups={ops,admins}"),
    ("write.enabled=true", "write.allowUnauthenticated=true"),
    ("auth.enabled=true",),
    JWT,
    (*JWT, "auth.jwt.audience={gateway-api-ui}", "auth.allowedGroups={viewers}"),
    ("auth.jwt.jwksCaFile=/etc/idp-ca/ca.crt", *JWT),
    ("networkPolicy.enabled=true",),
    ("networkPolicy.enabled=false", "auth.enabled=true"),
    ("auth.enabled=true", "networkPolicy.acknowledgeHeaderModeRisk=true"),
    ("auth.enabled=true", PROXY),
    ("auth.enabled=true", "networkPolicy.strict=true", PROXY),
    (*JWT, "networkPolicy.strict=true"),
    ("networkPolicy.enabled=true", "networkPolicy.allowSameNamespace=false", PROXY),
    ("networkPolicy.enabled=true", "metrics.separatePort=true"),
    ("config.apiDocsEnabled=true", "config.contentSecurityPolicy=default-src 'none'",
     "config.trustedOrigins={https://ui.example.com,other.example}",
     "prometheus.url=https://prom:9090", "prometheus.caFile=/ca/ca.crt"),
    ("config.allowedHosts={dash.example.com,*.corp.test}", "auth.enabled=true",
     "write.enabled=true", "auth.writeGroups={ops}"),
    ("config.certExpiryWarnDays=1",), ("config.certExpiryWarnDays=21",),
    ("config.certExpiryWarnDays=45",), ("config.certExpiryWarnDays=3650",),
    ("image.tag=9.9.9",),
    (f"image.digest={DIGEST}",),
    (f"image.digest={DIGEST}", "image.tag=9.9.9"),
    ("podDisruptionBudget.enabled=true",),
    ("podDisruptionBudget.enabled=true", "podDisruptionBudget.minAvailable=0"),
    ("metrics.prometheusRule.enabled=true",),
    ("metrics.prometheusRule.enabled=true", "metrics.prometheusRule.for=3m",
     "metrics.prometheusRule.severity=critical", "metrics.prometheusRule.labels.release=prom",
     "metrics.prometheusRule.extraRules[0].alert=Extra", "metrics.prometheusRule.extraRules[0].expr=vector(1)"),
    ("metrics.separatePort=true",),
    ("metrics.separatePort=true", "metrics.serviceMonitor.enabled=true"),
    ("metrics.prometheusRule.enabled=true",),           # README
    ("httpRoute.enabled=true", "httpRoute.parentRefs[0].name=gw"),
    ("httpRoute.enabled=true", "httpRoute.parentRefs[0].name=gw", "httpRoute.hostnames={ui.example.com}"),
    ("ingress.enabled=true", "ingress.className=nginx"),
    ("autoscaling.enabled=true",),
    ("topologySpreadConstraints[0].maxSkew=1",
     "topologySpreadConstraints[0].topologyKey=kubernetes.io/hostname",
     "topologySpreadConstraints[0].whenUnsatisfiable=ScheduleAnyway",
     "priorityClassName=system-cluster-critical"),
    ("global.imageRegistry=registry.example",),
    ("enabled=true",),                        # the switch of a parent chart (dependency condition)
    ("config.cacheTtlSeconds=2.5",),
    ("resources=null", "affinity=null", "securityContext=null", "image.tag=null", "ingress.annotations=null"),
])
def test_values_sets_from_tests_and_readme_validate(sets):
    render(*sets)


# ---------------------------------------------------------------------------
# Free (passthrough) values must stay free.
# ---------------------------------------------------------------------------

def test_passthrough_fragments_stay_free():
    render("podAnnotations.prometheus\\.io/scrape=abc",
           "podLabels.team=platform",
           "serviceAccount.annotations.vault\\.io/role=dash",
           "nodeSelector.kubernetes\\.io/os=linux",
           "extraEnv[0].name=KUBE_CONTEXT", "extraEnv[0].value=ctx",
           "networkPolicy.from[0].ipBlock.cidr=10.0.0.0/8",
           "httpRoute.parentRefs[0].group=gateway.networking.k8s.io",
           "resources.limits.cpu=2",
           "ingress.tls[0].secretName=tls-secret", "ingress.tls[0].hosts[0]=ui.example.com",
           "metrics.prometheusRule.extraRules[0].alert=A", "metrics.prometheusRule.extraRules[0].expr=vector(1)")


def test_whole_numbers_may_come_as_strings():
    # --set-string and Argo CD parameters give strings; the rendered manifest is the same
    values = ["--set-string", "service.port=8080", "--set-string", "replicaCount=2",
              "--set-string", "config.cacheTtlSeconds=5"]
    cmd = ["helm", "template", "x", str(CHART), *values]
    proc = subprocess.run(cmd, capture_output=True, text=True)  # noqa: S603
    assert proc.returncode == 0, proc.stderr
    assert "port: 8080" in proc.stdout and "replicas: 2" in proc.stdout


def test_annotation_values_must_be_strings():
    # Kubernetes rejects non-string annotation values; better to hear it from helm.
    assert "/podAnnotations" in failed("podAnnotations.port=8080")


# ---------------------------------------------------------------------------
# Unknown keys and wrong types are refused, with the key named.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("set_,key", [
    ("replicaCounts=3", "replicaCounts"),                 # typo'd top-level key
    ("imag.repository=quay.io/example", "imag"),          # typo'd top-level key
    ("image.repositor=quay.io/example", "repositor"),     # typo inside a strict object
    ("serviceAccount.creat=true", "creat"),
    ("replicaCount=three", "replicaCount"),               # string for an integer
    ("serviceAccount.create=tru", "create"),              # string for a boolean
    ("service.port=eighty", "port"),
    ("config.cacheTtlSeconds=soon", "cacheTtlSeconds"),
    ("autoscaling.minReplicas=many", "minReplicas"),
    ("auth.allowedGroups=viewer", "allowedGroups"),       # string for an array
    ("httpRoute.hostnames=ui.example.com", "hostnames"),  # string for an array
])
def test_typos_are_refused_with_the_key_named(set_, key):
    assert key in failed(set_)


# ---------------------------------------------------------------------------
# Values the chart's own validate helper rules on keep their precise messages,
# so the schema lets those types through on purpose.
# ---------------------------------------------------------------------------

def test_helper_messages_survive_the_schema():
    assert "config.certExpiryWarnDays must be a whole number of days from 1 to 3650" in failed(
        "config.certExpiryWarnDays=abc")
    assert "config.certExpiryWarnDays must be a whole number of days from 1 to 3650" in failed(
        "config.certExpiryWarnDays=1.5")
    assert "config.certExpiryWarnDays must be a whole number of days from 1 to 3650" in failed(
        "config.certExpiryWarnDays=null")
    assert "auth.mode must be" in failed("auth.enabled=true", "auth.mode=oauth")
    assert "metrics.port must be a port number" in failed("metrics.separatePort=true", "metrics.port=abc")
    assert "podDisruptionBudget.minAvailable or" in failed(
        "podDisruptionBudget.enabled=true", "podDisruptionBudget.maxUnavailable=null")
