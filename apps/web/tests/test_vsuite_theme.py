"""vPages' copy of vSuite's shared theme (static/vendor/vsuite-theme/).

The copy matches what SOURCE.json says came from vJournal, app.css does not
redefine shared tokens, and base.html loads the shared tokens before app.css.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import vsuite_theme  # noqa: E402

DECLARED = re.compile(r"^\s*(--[\w-]+)\s*:", re.MULTILINE)


def test_the_copy_is_what_vjournal_made():
    assert vsuite_theme.problems() == []


def test_app_css_does_not_redefine_shared_tokens():
    shared = set(DECLARED.findall((vsuite_theme.VENDOR / "tokens.css").read_text()))
    app = (ROOT / "static" / "web" / "app.css").read_text()
    redefined = set(DECLARED.findall(app)) & shared
    assert redefined == set(), sorted(redefined)


def test_base_loads_shared_tokens_before_app_css():
    base = (ROOT / "templates" / "base.html").read_text()
    tokens = base.index("vendor/vsuite-theme/tokens.css")
    assert tokens < base.index("'web/app.css'")


def test_templates_have_no_inline_styles_for_strict_csp():
    for path in sorted((ROOT / "templates").rglob("*.html")):
        content = path.read_text()
        assert 'style="' not in content and "style='" not in content, f"Inline style in {path.relative_to(ROOT)}"
