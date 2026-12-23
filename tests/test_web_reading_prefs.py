# tests/test_web_reading_prefs.py
"""Reader display preferences: interface state, static, cookie-backed.

Nothing here needs a browser. The panel is server-rendered markup, the axes are
a table in one script, and the effect is a set of CSS rules keyed on the html
element -- so each test asserts one of those pieces, including that every rule
uses logical properties (an Arabic article must mirror).
"""

from __future__ import annotations

import re
from pathlib import Path

from rhosocial.cms.i18n import SUPPORTED_LOCALES, translations

WEB = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web"
SHELL_CSS = WEB / "static/shell.css"
CONTENT_CSS = WEB / "static/content.css"
PREFERENCES_JS = WEB / "static/preferences.js"
BASE = WEB / "templates/base.html"

READING_AXES = ("reading-size", "reading-spacing", "reading-letters", "reading-measure")
READING_KEYS = (
    "web.shell.reading",
    "web.shell.reading_size",
    "web.shell.reading_size_md",
    "web.shell.reading_size_sm",
    "web.shell.reading_size_lg",
    "web.shell.reading_size_xl",
    "web.shell.reading_spacing",
    "web.shell.reading_spacing_normal",
    "web.shell.reading_spacing_relaxed",
    "web.shell.reading_spacing_loose",
    "web.shell.reading_letters",
    "web.shell.reading_letters_normal",
    "web.shell.reading_letters_wide",
    "web.shell.reading_measure",
    "web.shell.reading_measure_normal",
    "web.shell.reading_measure_narrow",
    "web.shell.reading_reset",
)


class TestPreferencesScript:
    def test_every_reading_axis_is_declared_with_a_cookie(self) -> None:
        script = PREFERENCES_JS.read_text(encoding="utf-8")
        for axis in READING_AXES:
            assert f'"{axis}":' in script, axis
        for cookie in (
            "RHOSOCIAL_READING_SIZE",
            "RHOSOCIAL_READING_SPACING",
            "RHOSOCIAL_READING_LETTERS",
            "RHOSOCIAL_READING_MEASURE",
        ):
            assert cookie in script, cookie

    def test_reset_clears_only_the_reading_axes(self) -> None:
        script = PREFERENCES_JS.read_text(encoding="utf-8")
        reset = script[script.index("data-reading-reset") :]
        assert 'startsWith("reading-")' in reset
        assert "clear()" in reset
        assert "theme" not in reset.split("});")[0]

    def test_a_hyphenated_axis_becomes_a_camel_case_dataset_key(self) -> None:
        # `dataset["reading-size"]` throws a DOMStringMap SyntaxError, so the
        # axis key and the dataset property cannot be the same string.
        script = PREFERENCES_JS.read_text(encoding="utf-8")
        assert "this.property = key.replace(/-([a-z])/g" in script
        assert "root.dataset[this.property]" in script
        assert "root.dataset[this.key]" not in script


class TestPanel:
    def test_the_panel_is_hidden_until_the_script_runs(self) -> None:
        template = BASE.read_text(encoding="utf-8")
        panel = template[template.index("data-reading-panel") :]
        opening = panel[: panel.index(">")]
        assert "hidden" in opening
        script = PREFERENCES_JS.read_text(encoding="utf-8")
        assert "[data-reading-panel]" in script
        assert "panel.hidden = false" in script

    def test_one_select_per_axis(self) -> None:
        template = BASE.read_text(encoding="utf-8")
        for axis in READING_AXES:
            assert f'data-preference="{axis}"' in template, axis

    def test_the_high_contrast_theme_and_the_dyslexic_font_are_offered(self) -> None:
        template = BASE.read_text(encoding="utf-8")
        assert 'id="theme-high-contrast"' in template
        assert '("high-contrast",' in template
        assert '("dyslexic",' in template
        assert '[data-font="dyslexic"]' in SHELL_CSS.read_text(encoding="utf-8")


class TestReadingCss:
    def test_each_axis_has_rules_keyed_on_the_html_element(self) -> None:
        sheet = CONTENT_CSS.read_text(encoding="utf-8")
        assert ':root[data-reading-size="lg"]' in sheet
        assert ':root[data-reading-spacing="relaxed"]' in sheet
        assert ':root[data-reading-letters="wide"]' in sheet
        assert ':root[data-reading-measure="narrow"]' in sheet

    def test_letter_spacing_never_reaches_code_or_math(self) -> None:
        sheet = CONTENT_CSS.read_text(encoding="utf-8")
        wide = sheet[sheet.index('[data-reading-letters="wide"]') :]
        assert ":is(pre, code, .cms-math, .cms-mermaid, .cms-chemistry)" in wide
        assert "letter-spacing: normal" in wide

    def test_the_reading_rules_name_no_physical_side(self) -> None:
        sheet = CONTENT_CSS.read_text(encoding="utf-8")
        section = sheet[sheet.index("reader display preferences") : sheet.index("--- formulas")]
        for physical in ("left:", "right:", "margin-left", "margin-right", "width:"):
            assert physical not in section, physical
        assert re.search(r"max-inline-size|margin-block|letter-spacing", section)


class TestCatalogues:
    def test_every_catalogued_locale_translates_the_reading_labels(self) -> None:
        locales = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/locales/web"
        checked = 0
        for locale in SUPPORTED_LOCALES:
            if not (locales / locale / "LC_MESSAGES" / "messages.po").exists():
                continue
            checked += 1
            catalogue = translations("web", locale)
            for key in READING_KEYS:
                assert catalogue.gettext(key) != key, f"{locale} is missing {key}"
        assert checked >= 6
