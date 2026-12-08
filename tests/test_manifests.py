"""The plain manifests in deploy/ must not drift from the chart."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def deployment():
    docs = yaml.safe_load_all((ROOT / "deploy" / "deployment.yaml").read_text())
    return next(d for d in docs if d and d["kind"] == "Deployment")


def test_image_matches_chart_and_is_not_latest():
    chart = yaml.safe_load((ROOT / "charts/gateway-api-ui/Chart.yaml").read_text())
    values = yaml.safe_load((ROOT / "charts/gateway-api-ui/values.yaml").read_text())
    image = deployment()["spec"]["template"]["spec"]["containers"][0]["image"].split()[0]
    assert image == f"{values['image']['repository']}:{chart['appVersion']}"
    assert not image.endswith(":latest")


def test_security_settings_match_chart_defaults():
    values = yaml.safe_load((ROOT / "charts/gateway-api-ui/values.yaml").read_text())
    pod = deployment()["spec"]["template"]["spec"]
    assert pod["securityContext"] == values["podSecurityContext"]
    assert pod["containers"][0]["securityContext"] == values["securityContext"]
    assert pod["containers"][0]["resources"]["limits"] == values["resources"]["limits"]


def test_no_legacy_account_references():
    for path in ROOT.rglob("*"):
        if path.is_file() and ".git" not in path.parts and path.suffix in {".yaml", ".yml", ".md", ".toml"}:
            text = path.read_text(errors="ignore").lower()
            if path.name == "CHANGELOG.md":  # keeps one migration note about the old locations
                continue
            assert ("wac" + "ken") not in text, path
            assert ("drake" + "0103") not in text, path


def test_plain_rbac_crd_read_is_get_only_with_names():
    docs = [d for d in yaml.safe_load_all((ROOT / "deploy" / "rbac.yaml").read_text()) if d]
    rules = next(d for d in docs if d["kind"] == "ClusterRole")["rules"]
    crd = [r for r in rules if "customresourcedefinitions" in r["resources"]]
    assert len(crd) == 1 and crd[0]["verbs"] == ["get"] and crd[0]["resourceNames"]
    ro = [r for r in rules if "listenersets" in r["resources"]]
    assert ro and ro[0]["verbs"] == ["get", "list", "watch"]
