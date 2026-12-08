"""The licence files: the Apache-2.0 text is unmodified and NOTICE names the holder."""

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# SHA-256 of https://www.apache.org/licenses/LICENSE-2.0.txt (11358 bytes), the text published by the ASF.
APACHE_2_0_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"


def test_license_is_the_unmodified_apache_text():
    data = (ROOT / "LICENSE").read_bytes()
    assert len(data) == 11358
    assert hashlib.sha256(data).hexdigest() == APACHE_2_0_SHA256


def test_notice_names_the_product_and_the_holder():
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert notice.startswith("Gateway API UI\nCopyright 2026 The Liftway Authors\n")
    assert "THIRD_PARTY_NOTICES.md" in notice


def test_chart_declares_the_license():
    chart = (ROOT / "charts" / "gateway-api-ui" / "Chart.yaml").read_text(encoding="utf-8")
    assert "artifacthub.io/license: Apache-2.0" in chart
