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


def test_namespace_picker_returns_focus_to_its_trigger():
    html, js, _css = _ui()
    # Reproduced in Firefox: Escape in the namespace pop dropped the focus on BODY,
    # and so did choosing an option, because the pop is hidden under the focused element.
    assert "closeNsPicker() {" in js and "this.$refs.nsBtn" in js
    assert '@keydown.escape.stop="closeNsPicker()"' in html             # Escape in the pop
    assert "this.namespace = ns; this.closeNsPicker(); this.reload();" in js   # choose option
    assert 'x-ref="nsBtn"' in html


def test_menu_escape_returns_focus_to_its_trigger():
    html, js, _css = _ui()
    # Reproduced in Firefox: Escape in the auto-refresh or the account menu closed the
    # menu and dropped the focus on BODY, stranding keyboard users at the document top.
    assert "closeMenu(name) {" in js and "this.$refs[name + 'Btn']" in js
    assert "@keydown.escape.stop=\"closeMenu('refresh')\"" in html      # Escape in the menu
    assert "@keydown.escape.stop=\"closeMenu('account')\"" in html
    assert 'x-ref="refreshBtn"' in html and 'x-ref="accountBtn"' in html


def _tag(html: str, marker: str) -> str:
    """Return the whole element tag that contains `marker`."""
    i = html.index(marker)
    start = html.rindex("<", 0, i)
    end = html.index(">", i)
    return html[start:end + 1]


def test_search_controls_expose_the_active_option_to_assistive_tech():
    html, _js, _css = _ui()
    # Reproduced in Firefox: arrow keys moved the visual highlight, but the palette
    # combobox had no aria-activedescendant and the option elements had no ids, so a
    # screen reader announced nothing; the namespace pop even was a role="listbox"
    # that contained the filter textbox and the footer text.
    # palette: the combobox points at the highlighted option
    assert ':aria-activedescendant="paletteResults().length ? \'pal-\' + palette.sel : null"' in _tag(html, 'x-ref="paletteInput"')
    assert ':id="\'pal-\' + i"' in _tag(html, 'class="palette-item"')
    # namespace picker: the listbox owns only options, the filter input drives it as a combobox
    ns_input = _tag(html, 'x-ref="nsInput"')
    assert 'role="combobox"' in ns_input and 'aria-controls="ns-list"' in ns_input
    assert ':aria-activedescendant="\'ns-o-\' + nsPicker.sel"' in ns_input
    assert '<div class="ns-list" role="listbox" id="ns-list" aria-label="Namespaces">' in html
    assert 'id="ns-o-0"' in html and ':id="\'ns-o-\' + (i + 1)"' in html
    assert '<div class="pop ns-pop" x-show="nsPicker.open" x-cloak role="listbox" aria-label="Namespaces"' not in html


def test_refresh_status_is_not_a_per_second_live_region():
    html, _js, _css = _ui()
    # Reproduced in Firefox: the top-bar span is a role="status" live region whose text
    # ("Updated 5s ago" ...) changes every second, so a screen reader announced it every
    # second. The ticking text must not be live; a visually hidden live region announces
    # the refresh itself (its text only changes when data was actually reloaded).
    fresh = _tag(html, 'class="fresh hide-sm"')
    assert 'role="status"' not in fresh and "updatedLabel()" in fresh
    assert '<span class="sr-only" role="status" x-text="updatedExact()"></span>' in html


def test_access_denied_dialog_takes_and_keeps_the_focus():
    html, js, _css = _ui()
    # Reproduced in Firefox (header auth, user not in an allowed group): the full-screen
    # alertdialog took no focus on load and Tab cycled through the skip link and the
    # sidebar links behind the opaque card.
    assert 'role="alertdialog" aria-modal="true" aria-labelledby="denied-h" @keydown.tab="trapTab($event)"' in html
    assert 'x-ref="deniedBtn"' in html
    # boot-time focus races the x-show flush, so it retries until the card has rendered
    assert "const focusDenied" in js and "requestAnimationFrame(focusDenied)" in js
    assert "this.$refs.deniedBtn" in js
