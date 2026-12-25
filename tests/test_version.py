"""The dashboard version the diagnostics bundle reports must be the released one."""

from pathlib import Path

from version import DASHBOARD_VERSION

ROOT = Path(__file__).resolve().parent.parent


def test_dashboard_version_matches_the_chart():
    text = (ROOT / "charts" / "gateway-api-ui" / "Chart.yaml").read_text()
    app_version = None
    for line in text.splitlines():
        if line.startswith("appVersion:"):
            app_version = line.split(":", 1)[1].strip().strip('"')
            break
    assert app_version, "the chart has no appVersion"
    assert DASHBOARD_VERSION == app_version
