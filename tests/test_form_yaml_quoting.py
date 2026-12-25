"""formToYaml (code/static/app.js) must quote every value it serializes.

The form is pre-filled from the object under edit (objToForm), so hostile object
fields reach it. YAML plain scalars have no escapes: a newline or ": " in a value
injects keys, `---` a whole second manifest (proven in Firefox; see the audit
report). Structural check only — the SPA has no JS test runner (see the same
convention in test_access_diagnostics.py).
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# value interpolations formToYaml must not do (raw concatenation into YAML)
_RAW = ("': ' + (f.name", "': ' + f.parent.", "'- ' + h)", "': ' + rule.path.",
        "': ' + rule.rewritePrefix", "': ' + h.name", "': ' + (h.value",
        "': ' + rule.timeout", "': ' + b.name", "' + (b.port", "' + b.weight")


def test_form_to_yaml_quotes_every_interpolated_value():
    js = (ROOT / "code" / "static" / "app.js").read_text()
    body = js[js.index("formToYaml() {"):js.index("addHostname()")]
    assert body.count("_yq(") >= 13, "values must pass through the _yq() quoting helper"
    for raw in _RAW:
        assert raw not in body, f"unquoted value interpolated into generated YAML: {raw!r}"
