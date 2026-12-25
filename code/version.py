"""Dashboard version.

The container image ships only this code directory, so the version cannot be read
from charts/gateway-api-ui/Chart.yaml at runtime. It lives here instead, and
tests/test_version.py fails when the two drift apart.
"""

DASHBOARD_VERSION = "2.5.0"
