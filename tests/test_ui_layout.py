"""Structural checks for the UI layout repairs found in the Firefox audit (2.4.0 new look).

The SPA has no browser test runner in this repo (see tests/test_access_diagnostics.py): these
checks pin the exact CSS/HTML rules that keep long names, the topology select, control target
sizes and the breadcrumb title from regressing. Each rule was measured in Firefox; the numbers
are in the task journal, not here.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "code" / "static" / "app.css").read_text()
HTML = (ROOT / "code" / "static" / "index.html").read_text()


def _rule(css: str, selector: str) -> str:
    """Body of the first rule whose selector list contains `selector` exactly."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)  # comments sit between rules, not inside
    for body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        selectors = [s.strip() for s in body[0].split(",")]
        if selector in selectors:
            return body[1]
    return ""


def test_catalogue_table_first_column_cannot_force_page_overflow():
    # A long object name must not push the whole page wide: the first column's intrinsic
    # contribution is capped and the name link is a block so it tracks the cell it is in.
    td = _rule(CSS, ".panel.list-flat .data-table td:first-child")
    assert re.search(r"max-width:\s*min\(", td), "first catalogue column must cap its intrinsic width"
    link = _rule(CSS, ".panel.list-flat .data-table a.cell-link")
    assert re.search(r"display:\s*block", link), "cell link must track the capped cell"


def test_topology_gateway_select_cannot_widen_the_page():
    # A <select> sizes to its widest option: with a long gateway name it must shrink instead
    # of pushing the page wide (measured +176px at 390px viewport). The base 11rem floor of
    # .select-native stays: with the cap it only holds the short-option width.
    lbl = _rule(CSS, ".ctl-select")
    assert re.search(r"max-width:\s*100%", lbl), "select label must be shrinkable"
    sel = _rule(CSS, ".ctl-select .select-native")
    assert re.search(r"max-width:\s*100%", sel), "select must not exceed its label"
    assert not re.search(r"min-width:\s*0\b", sel), "the 11rem floor must not be dropped here"
    assert re.search(r"min-width:\s*11rem", _rule(CSS, ".select-native")), "base 11rem floor must stay"


def test_table_sort_buttons_meet_the_24px_target_minimum():
    # The root font is scaled to 93.334%, so the 24px target minimum must be pinned in px.
    m = re.search(r"min-height:\s*([\d.]+)px", _rule(CSS, ".th-btn"))
    assert m and float(m.group(1)) >= 24, "sort buttons measured 16px tall"


def test_header_badge_button_meets_the_24px_target_minimum():
    # The root font is scaled to 93.334%, so the 24px target minimum must be pinned in px.
    m = re.search(r"min-height:\s*([\d.]+)px", _rule(CSS, ".badge-btn"))
    assert m and float(m.group(1)) >= 24, "badge button measured 21px tall"


def test_breadcrumb_title_carries_a_tooltip_when_truncated():
    # In authenticated mode the topbar leaves the crumb ~17px at 1024px: the title is cut
    # with no way to read it (app convention for cut text: a title attribute).
    crumb = re.search(r'<strong x-text="meta\(\)\.title"[^>]*>', HTML)
    assert crumb, "breadcrumb strong not found"
    assert ":title=" in crumb.group(0), "truncated crumb needs a title tooltip"
