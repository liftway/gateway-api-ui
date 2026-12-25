"""Structural checks for the keyboard and screen-reader repairs.

The SPA has no JS test runner, so the UI assertions are structural (same style as
test_listener_certificates.py); every defect here was first reproduced in Firefox
with Playwright against the real app, see the task report.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "code" / "static"


def _ui():
    return ((STATIC / "index.html").read_text(), (STATIC / "app.js").read_text(),
            (STATIC / "app.css").read_text())


def _media_block(css: str, header: str) -> str:
    """Return the body of the first `@media(header){...}` block."""
    start = css.index(header)
    body = css[start:]
    depth, i = 0, 0
    result = []
    while i < len(body):
        if body[i] == "{":
            depth += 1
            if depth > 1:
                result.append(body[i])
        elif body[i] == "}":
            depth -= 1
            if depth == 0:
                return "".join(result)
            result.append(body[i])
        elif depth >= 1:
            result.append(body[i])
        i += 1
    raise AssertionError("unbalanced media block for " + header)


def test_closed_phone_sidebar_is_out_of_the_tab_order_and_escape_restores_focus():
    html, js, css = _ui()
    # Reproduced in Firefox at 390px: with the menu closed, Tab walked straight into the
    # off-screen sidebar links, and Escape left the focus stranded on one of them.
    phone = _media_block(css, "@media(max-width:900px)")
    assert "visibility:hidden" in phone.split(".sidebar.open{")[0]      # closed: unfocusable
    assert "visibility:visible" in ".sidebar.open{" + phone.split(".sidebar.open{")[1]
    # closing (Escape, scrim) puts the focus back on the menu button instead of stranding it
    assert "closeSidebar() {" in js and "this.$refs.menuBtn" in js
    assert "sidebarOpen) this.closeSidebar()" in js                     # Escape path
    assert '@click="closeSidebar()"' in html                            # scrim click path
    assert 'x-ref="menuBtn"' in html
