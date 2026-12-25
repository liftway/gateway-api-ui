"""Structural checks for the diagnostics bundle export UI.

The SPA has no JS test runner, so the UI assertions are structural (same style as
test_ui_keyboard.py): they read index.html and app.js as text and pin the wiring of
the two entry points, the dialog behaviour (focus trap, Escape, focus return) and
the download path. That a button sits in the right corner of the screen, and that
the downloaded file really is the ZIP the endpoint produced, is for a person to
look at: see the task report.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "code" / "static"


def _ui():
    return (STATIC / "index.html").read_text(), (STATIC / "app.js").read_text()


def _drawer_block(html: str) -> str:
    """The drawer markup, so assertions only hold inside it."""
    start = html.index('class="drawer-actions"')
    end = html.index("</aside>", start)
    return html[start:end]


def test_drawer_has_a_download_button_for_gateways():
    html, _js = _ui()
    drawer = _drawer_block(html)
    assert "Download diagnostics" in drawer
    # the drawer button is the gateway scope and only shows for Gateway drawers
    assert "openDiagExport('gateway')" in drawer
    assert "drawer.kind==='Gateway'" in drawer


def test_gateways_page_has_a_download_button_hidden_for_all_namespaces():
    html, _js = _ui()
    actions = html[html.index('class="page-actions"'):html.index("</div>", html.index('class="page-actions"'))]
    assert "Download diagnostics" in actions
    assert "openDiagExport('namespace')" in actions
    assert "view==='gateways'" in actions
    assert "namespace!=='all'" in actions


def test_the_export_dialog_is_a_trapped_dialog_that_escape_closes():
    html, js = _ui()
    assert 'aria-labelledby="dx-h"' in html
    # same dialog machinery as the other dialogs: tab trap, scrim click, close ref
    assert '@keydown.tab="trapTab($event)"' in html.split('aria-labelledby="dx-h"')[1].split("</div>")[0]
    assert 'x-ref="diagExportClose"' in html
    assert 'x-show="diagExport.open"' in html
    # Escape closes it, and while it is open the global shortcuts stay off
    assert "else if (this.diagExport.open) this.closeDiagExport();" in js
    assert "this.diagExport.open || this.accessDenied()" in js


def test_the_redact_switch_defaults_to_on_and_reaches_the_endpoint():
    html, js = _ui()
    # the switch is a checkbox bound to the state, and the state starts redacted
    assert 'x-model="diagExport.redact"' in html
    assert "redact: true" in js
    # the request carries the switch as the query parameter the backend reads
    assert "'&redact=' + (d.redact ? 'true' : 'false')" in js
    assert "'/api/diagnostics?'" in js


def test_the_download_goes_through_a_blob_named_by_the_server():
    js = (STATIC / "app.js").read_text()
    start = js.index("async runDiagExport()")
    body = js[start:js.index("\n    openShortcuts()", start)]
    assert "URL.createObjectURL" in body and "URL.revokeObjectURL" in body
    assert "Content-Disposition" in body  # the server redacts the name
    # a refusal (413, 400) is not downloaded but shown in the dialog
    assert "detail" in body and "d.error" in body


def test_closing_the_dialog_returns_focus():
    js = (STATIC / "app.js").read_text()
    assert "this._diagReturn = document.activeElement" in js
    close = js[js.index("closeDiagExport() {"):]
    close = close[:close.index("\n    },")]
    assert "back.focus" in close
