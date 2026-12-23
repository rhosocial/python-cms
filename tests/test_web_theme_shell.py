# tests/test_web_theme_shell.py
"""The interface-only shell controls: language, theme, scheme and font.

Static render checks on the real templates -- no browser and no login flow.
They cover the html element's interface attributes, the topbar menus, the
webui theme and font stylesheets, where preferences are persisted (before
first paint), the language policy (an exact catalogue ahead of a neighbour
language), the Arabic right-to-left page, and that a preference never changes
the article fields.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_web_shell_controls import Menus
from test_web_surface import Calls, sqlite_shell

from rhosocial.cms import i18n


class Page:
    """Regex reads over one rendered page."""

    HTML = re.compile(r"<html[^>]*>")
    ATTRIBUTE = re.compile(r'([\w-]+)="([^"]*)"')

    @staticmethod
    async def get(client: httpx.AsyncClient, url: str, **kwargs: Any) -> str:
        """One successful page render."""
        response = await client.get(url, **kwargs)
        assert response.status_code == 200, response.text
        return response.text

    @classmethod
    def html_attributes(cls, text: str) -> dict[str, str]:
        """The attributes of the opening html element."""
        match = cls.HTML.search(text)
        assert match is not None
        return dict(cls.ATTRIBUTE.findall(match.group(0)))

    @classmethod
    def head(cls, text: str) -> str:
        """Everything before the first paint, i.e. the head element."""
        return text[: text.index("</head>")]

    @classmethod
    def editor_form(cls, text: str) -> str:
        """The article form only: title, block rows and their fields."""
        start = text.index('id="cms-editor-form"')
        return text[start : text.index("</form>", start)]


class TestHtmlElement:
    """The interface axes live on the html element."""

    async def test_the_defaults_are_english_left_to_right_auto_and_sans(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Page.get(client, f"{shell.base}/documents", cookies=shell.cookies())

        attributes = Page.html_attributes(text)
        assert attributes["lang"] == "en"
        assert attributes["dir"] == "ltr"
        assert attributes["data-scheme"] == "auto"
        assert attributes["data-font"] == "sans"

    async def test_the_arabic_interface_mirrors(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Page.get(
                    client,
                    f"{shell.base}/documents",
                    cookies={**shell.cookies(), i18n.LOCALE_COOKIE: "ar"},
                )

        attributes = Page.html_attributes(text)
        assert attributes["lang"] == "ar"
        assert attributes["dir"] == "rtl"


class TestTopbarControls:
    """The demo's interface pickers, server-rendered with translated labels."""

    @staticmethod
    def assert_controls(text: str) -> None:
        assert len(Menus.languages(text)) >= 20
        assert list(Menus.options(text, "theme")) == [
            "default",
            "terminal",
            "synthwave",
            "paper",
            "nord",
            "solarized",
            "dracula",
            "high-contrast",
        ]
        assert Menus.select_options(text, "cms-scheme-select") == ["auto", "light", "dark"]
        assert list(Menus.options(text, "font")) == [
            "sans",
            "serif",
            "mono",
            "humanist",
            "dyslexic",
        ]

    async def test_the_documents_topbar_offers_language_theme_and_font(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Page.get(client, f"{shell.base}/documents", cookies=shell.cookies())

        self.assert_controls(text)
        english = i18n.translations("web", "en")
        for key in ("web.shell.theme", "web.shell.font", "web.common.language"):
            assert english.gettext(key) in text

    async def test_the_editor_topbar_offers_the_same_controls(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Calls.create_document(shell, client)
                text = await Page.get(
                    client,
                    f"{shell.base}/edit/{created['document']['id']}",
                    cookies=shell.cookies(),
                )

        self.assert_controls(text)


class TestWebuiAssets:
    """Theme and font stylesheets come from the webui mount, as in the demo."""

    async def test_theme_and_font_links_follow_the_demo(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Page.get(client, f"{shell.base}/documents", cookies=shell.cookies())
                webui = f"{shell.base}/static/webui"

        head = Page.head(text)
        assert f"{webui}/themes/default.css" in head
        assert 'id="theme-default"' in head
        for font in ("serif", "mono", "humanist"):
            assert f"{webui}/fonts/{font}.css" in head
            assert f'id="font-{font}" disabled' in head
        assert head.index(f"{webui}/webui.css") < head.index(f"{shell.base}/web-assets/cms.css")

    async def test_the_theme_and_font_stylesheets_are_served(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                assets = {
                    name: await client.get(f"{shell.base}/static/webui/{path}")
                    for name, path in {
                        "theme": "themes/default.css",
                        "serif": "fonts/serif.css",
                        "mono": "fonts/mono.css",
                        "humanist": "fonts/humanist.css",
                    }.items()
                }

        assert all(response.status_code == 200 for response in assets.values())
        assert ':root[data-scheme="dark"]' in assets["theme"].text
        assert ':root[data-font="serif"]' in assets["serif"].text
        assert ':root[data-font="mono"]' in assets["mono"].text
        assert ':root[data-font="humanist"]' in assets["humanist"].text


class TestPreferences:
    """Scheme and font persist in the browser and apply before first paint."""

    SCRIPT = (
        Path(__file__).resolve().parent.parent
        / "src/rhosocial/cms/adapters/web/static/preferences.js"
    )

    async def test_the_pre_paint_script_reads_and_writes_all_three_axes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Page.get(client, f"{shell.base}/documents", cookies=shell.cookies())

        head = Page.head(text)
        # A blocking script after the theme and font links can enable one
        # before paint, and set the html element's attributes.
        assert head.index('id="theme-dracula"') < head.index("preferences.js")
        assert head.index('id="font-humanist"') < head.index("preferences.js")
        source = self.SCRIPT.read_text(encoding="utf-8")
        for token in (
            "localStorage",
            '"cms-theme"',
            '"cms-scheme"',
            '"cms-font"',
            "RHOSOCIAL_THEME",
            "RHOSOCIAL_SCHEME",
            "RHOSOCIAL_FONT",
        ):
            assert token in source, token

    async def test_the_controls_are_wired_to_the_persisted_axes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Page.get(client, f"{shell.base}/documents", cookies=shell.cookies())

        assert 'data-preference="scheme"' in text
        assert 'data-preference-menu="theme"' in text
        assert 'data-preference-menu="font"' in text
        assert "data-language-menu" in text
        source = self.SCRIPT.read_text(encoding="utf-8")
        assert 'data-preference-option="' in source
        assert "dataset[this.property]" in source
        assert "[data-preference-option=" in source


class TestLanguageChoices:
    """A catalogue the deployment ships outranks a neighbour language."""

    def test_an_exact_catalogue_wins_over_the_neighbour_table(self) -> None:
        # Portuguese used to map to Spanish because no catalogue existed; now
        # one ships, so choosing Português must show Portuguese.
        assert i18n.resolve_locale("pt", None) == "pt"
        assert i18n.resolve_locale(None, "pt-BR") == "pt"
        assert i18n.resolve_locale("de", None) == "de"
        assert i18n.resolve_locale(None, "de-DE") == "de"

    def test_languages_without_a_catalogue_keep_the_house_mapping(self) -> None:
        assert i18n.resolve_locale(None, "gl-ES") == "es"
        assert i18n.resolve_locale(None, "uk-UA") == "ru"
        assert i18n.resolve_locale(None, "fa-IR") == "ar"

    def test_a_chinese_variant_still_normalises_to_the_simplified_catalogue(self) -> None:
        assert i18n.resolve_locale(None, "zh-TW") == "zh_CN"
        assert i18n.resolve_locale("zh-Hant", None) == "zh_CN"

    def test_english_remains_the_fallback(self) -> None:
        assert i18n.resolve_locale(None, None) == "en"
        assert i18n.resolve_locale("nl", None) == "en"
        assert i18n.resolve_locale(None, "ja-JP") == "ja"

    def test_the_catalogue_only_switcher_still_names_the_six(self) -> None:
        choices = dict(i18n.switcher())

        assert set(choices) == {"en", "zh-CN", "ar", "fr", "ru", "es"}
        assert choices["zh-CN"] == "简体中文"


class TestContentIsUntouched:
    """A preference cookie changes the shell, never the article fields."""

    async def test_preference_cookies_do_not_change_the_editor_form(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Calls.create_document(shell, client, text="Body stays.")
                url = f"{shell.base}/edit/{created['document']['id']}"
                plain = await Page.get(client, url, cookies=shell.cookies())
                themed = await Page.get(
                    client,
                    url,
                    cookies={
                        **shell.cookies(),
                        "RHOSOCIAL_SCHEME": "dark",
                        "RHOSOCIAL_FONT": "serif",
                    },
                )

        assert Page.editor_form(plain) == Page.editor_form(themed)
        assert "Body stays." in plain
