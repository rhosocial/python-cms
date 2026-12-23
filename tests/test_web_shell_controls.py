# tests/test_web_shell_controls.py
"""The shell's preference menus: language, theme, colour scheme and font.

Static render checks over the real templates -- no browser and no login flow.
They cover the language disclosure menu (twenty-plus entries by their own
names, the current one marked, every choice a plain link, uncatalogued
languages marked with the catalogue that answers), the four new catalogues,
the theme and font previews, the three scheme values, the pre-paint script,
and that the Arabic page still mirrors.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_web_surface import Calls, sqlite_shell

from rhosocial.cms import i18n

STATIC = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web/static"
SHELL = STATIC / "shell.css"
PREFERENCES = STATIC / "preferences.js"

#: The four catalogues this milestone adds, each with sample translations.
#: Three per language, so an empty or copied file cannot pass.
NEW_CATALOGUES = {
    "de": {
        "web.nav.documents": "Dokumente",
        "web.shell.theme": "Design",
        "web.editor.save_version": "Version speichern",
    },
    "ja": {
        "web.nav.documents": "文書",
        "web.shell.theme": "テーマ",
        "web.editor.save_version": "バージョンを保存",
    },
    "pt": {
        "web.nav.documents": "Documentos",
        "web.shell.theme": "Tema",
        "web.editor.save_version": "Salvar versão",
    },
    "ko": {
        "web.nav.documents": "문서",
        "web.shell.theme": "테마",
        "web.editor.save_version": "버전 저장",
    },
}

PLACEHOLDER = re.compile(r"%\((\w+)\)s")


@dataclass(frozen=True)
class LanguageEntry:
    """One link of the language menu."""

    name: str
    href: str
    tag: str
    current: bool
    marker: str
    title: str

    @property
    def falls_back(self) -> bool:
        return bool(self.marker)


class Menus:
    """Reads the disclosure menus out of one rendered page."""

    ITEM = re.compile(r'<li class="cms-menu__item">(.*?)</li>', re.S)
    HREF = re.compile(r'href="([^"]+)"')
    LANG = re.compile(r'lang="([^"]+)"')
    NAME = re.compile(r'<span class="cms-menu__name">(.*?)</span>', re.S)
    MARK = re.compile(r'<span class="cms-menu__fallback" title="(.*?)">(.*?)</span>', re.S)
    BUTTON_VALUE = re.compile(r'data-value="([^"]+)"')
    BUTTON_LABEL = re.compile(r">(.*?)</button>", re.S)
    PREVIEW = re.compile(r'(data-(theme|font)-preview)="([^"]+)"')

    @staticmethod
    def body(text: str, menu: str) -> str:
        """The contents of one details menu: its name, or ``language``."""
        marker = "data-language-menu" if menu == "language" else f'data-preference-menu="{menu}"'
        position = text.index(marker)
        start = text.rindex("<details", 0, position)
        return text[start : text.index("</details>", start)]

    @classmethod
    def languages(cls, text: str) -> list[LanguageEntry]:
        entries: list[LanguageEntry] = []
        for item in cls.ITEM.findall(cls.body(text, "language")):
            marker = cls.MARK.search(item)
            entries.append(
                LanguageEntry(
                    name=html.unescape(cls.NAME.search(item).group(1).strip()),
                    href=html.unescape(cls.HREF.search(item).group(1)),
                    tag=cls.LANG.search(item).group(1),
                    current='aria-current="true"' in item,
                    marker=html.unescape(marker.group(2).strip()) if marker else "",
                    title=html.unescape(marker.group(1).strip()) if marker else "",
                )
            )
        return entries

    @classmethod
    def options(cls, text: str, menu: str) -> dict[str, str]:
        """One theme or font menu as a value -> label map."""
        return {
            cls.BUTTON_VALUE.search(item).group(1): html.unescape(
                cls.BUTTON_LABEL.search(item).group(1).strip()
            )
            for item in cls.ITEM.findall(cls.body(text, menu))
        }

    @classmethod
    def previews(cls, text: str, menu: str) -> dict[str, tuple[str, str]]:
        """One theme or font menu as a value -> (preview attribute, value)."""
        found: dict[str, tuple[str, str]] = {}
        for item in cls.ITEM.findall(cls.body(text, menu)):
            value = cls.BUTTON_VALUE.search(item).group(1)
            preview = cls.PREVIEW.search(item)
            found[value] = (preview.group(1), preview.group(3))
        return found

    @staticmethod
    def select_options(text: str, select_id: str) -> list[str]:
        """One select's option values, in order."""
        start = text.index(f'id="{select_id}"')
        end = text.index("</select>", start)
        return re.findall(r'<option value="([^"]+)"', text[start:end])


class Pages:
    """Request helpers over the SQLite shell."""

    @staticmethod
    async def documents(client: httpx.AsyncClient, base: str, **cookies: str) -> str:
        response = await client.get(f"{base}/documents", cookies=cookies or None)
        assert response.status_code == 200, response.text
        return response.text

    @staticmethod
    async def editor(client: httpx.AsyncClient, shell: Any) -> str:
        created = await Calls.create_document(shell, client)
        url = f"{shell.base}/edit/{created['document']['id']}"
        response = await client.get(url, cookies=shell.cookies())
        assert response.status_code == 200, response.text
        return response.text


def rule(sheet: str, selector: str) -> str:
    """One style rule's declarations, located by its exact selector."""
    start = sheet.index(selector + " {")
    return sheet[start : sheet.index("}", start)]


class TestLanguageMenu:
    """Every selectable language is a plain link in one disclosure menu."""

    async def test_the_menu_lists_twenty_plus_languages_by_their_own_names(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Pages.documents(client, shell.base, **shell.cookies())

        entries = Menus.languages(text)
        tags = [entry.tag for entry in entries]
        assert len(entries) >= 20
        assert len(set(tags)) == len(tags)
        assert {"en", "zh-CN", "ar", "fr", "ru", "es"} <= set(tags)
        assert {"de", "ja", "pt", "ko", "it", "nl", "pl", "tr"} <= set(tags)
        assert {"vi", "id", "hi", "th", "uk", "fa", "bn", "cs", "el", "ro"} <= set(tags)
        # Each language is written in its own spelling, not a translation.
        names = {entry.tag: entry.name for entry in entries}
        assert names["de"] == "Deutsch"
        assert names["ja"] == "日本語"
        assert names["pt"] == "Português"
        assert names["ko"] == "한국어"
        assert names["zh-CN"] == "简体中文"
        assert names["ar"] == "العربية"
        assert names["nl"] == "Nederlands"
        for tag, name in names.items():
            assert name, tag
            assert i18n.LANGUAGE_NAMES[tag.replace("-", "_")] == name, tag

    async def test_the_current_language_is_marked_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                english = await Pages.documents(client, shell.base, **shell.cookies())
                german = await Pages.documents(
                    client,
                    shell.base,
                    **{**shell.cookies(), i18n.LOCALE_COOKIE: "de"},
                )

        for text, tag, name in ((english, "en", "English"), (german, "de", "Deutsch")):
            entries = Menus.languages(text)
            marked = [entry for entry in entries if entry.current]
            assert [entry.tag for entry in marked] == [tag]
            assert marked[0].name == name
            # The trigger shows the current language before the menu is opened.
            assert f"data-language-current>{name}<" in text

    async def test_each_language_is_a_plain_link_to_the_locale_route(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Pages.documents(client, shell.base, **shell.cookies())
                editor = await Pages.editor(client, shell)

        for entry in Menus.languages(text):
            assert entry.href.startswith("/locale?lang="), entry.href
            assert f"lang={entry.tag}" in entry.href
            assert "next=/documents" in entry.href
        body = Menus.body(text, "language")
        assert "<form" not in body
        assert 'type="submit"' not in body
        assert "<summary" in body
        # The editor keeps its own page as ``next``.
        for entry in Menus.languages(editor):
            assert "next=/edit/" in entry.href, entry.href

    def test_the_switcher_lists_every_catalogue_the_web_component_ships(self) -> None:
        tags = {choice.tag for choice in i18n.Locales.selectable()}
        catalogues = (i18n.LOCALES_DIR / "web").glob("*/LC_MESSAGES/messages.po")
        for catalogue in catalogues:
            assert i18n.locale_tag(catalogue.parent.parent.name) in tags

    def test_an_extra_catalogue_is_listed_beyond_the_declared_set(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "locales"
        for code in ("en", "de", "af"):
            catalogue = root / "web" / code / "LC_MESSAGES" / "messages.po"
            catalogue.parent.mkdir(parents=True, exist_ok=True)
            catalogue.write_text("", encoding="utf-8")
        monkeypatch.setattr(i18n, "LOCALES_DIR", root)

        choices = {choice.tag: choice for choice in i18n.Locales.selectable()}

        assert {"en", "de", "af"} <= set(choices)
        assert choices["de"].catalogue == "de"
        assert choices["de"].direct is True
        # An extra catalogue is listed; a declared language with no catalogue
        # in this tree keeps its place and falls back to English.
        assert choices["af"].catalogue == "af"
        assert choices["nl"].direct is False
        assert choices["nl"].catalogue == "en"


class TestNewCatalogues:
    """German, Japanese, Portuguese and Korean are real, complete catalogues."""

    #: One domain message per language: the interface language must never
    #: turn an error into a raw key.
    DOMAIN = {
        "de": "Das Dokument wurde nicht gefunden.",
        "ja": "文書が見つかりません。",
        "pt": "O documento não foi encontrado.",
        "ko": "문서를 찾을 수 없습니다.",
    }

    @pytest.mark.parametrize("locale", sorted(NEW_CATALOGUES))
    def test_each_new_catalogue_translates_its_samples(self, locale: str) -> None:
        translated = i18n.translations("web", locale)

        for key, text in NEW_CATALOGUES[locale].items():
            assert translated.gettext(key) == text, (locale, key)

    @pytest.mark.parametrize("locale", sorted(NEW_CATALOGUES))
    def test_each_new_language_also_translates_the_domain_errors(self, locale: str) -> None:
        domain = i18n.translations("domain", locale)

        assert domain.gettext("domain.document.not_found") == self.DOMAIN[locale]

    @pytest.mark.parametrize("locale", sorted(NEW_CATALOGUES))
    def test_each_new_catalogue_carries_every_english_key_and_placeholder(
        self, locale: str
    ) -> None:
        english = i18n.translations("web", "en")
        translated = i18n.translations("web", locale)
        source = (i18n.LOCALES_DIR / "web" / "en/LC_MESSAGES/messages.po").read_text(
            encoding="utf-8"
        )
        keys = re.findall(r'msgid "((?:web|domain|media|site|copilot)\.[^"]+)"', source)
        for key in keys:
            if key.endswith(".plural"):
                continue
            text = translated.gettext(key)
            assert text != key, (locale, key)
            assert PLACEHOLDER.findall(text) == PLACEHOLDER.findall(english.gettext(key)), (
                locale,
                key,
            )

    @pytest.mark.parametrize("locale", sorted(NEW_CATALOGUES))
    async def test_a_new_language_renders_its_own_interface(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, locale: str
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Pages.documents(
                    client,
                    shell.base,
                    **{**shell.cookies(), i18n.LOCALE_COOKIE: locale},
                )

        attribute = re.search(r'<html[^>]*lang="([^"]+)"', text)
        assert attribute is not None
        assert attribute.group(1) == locale
        expected = {
            "de": "Dokumente",
            "ja": "文書",
            "pt": "Documentos",
            "ko": "문서",
        }[locale]
        assert expected in text


class TestFallback:
    """A language with no catalogue says which catalogue answers for it."""

    async def test_a_language_without_a_catalogue_falls_back_to_english(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Pages.documents(
                    client,
                    shell.base,
                    **{**shell.cookies(), i18n.LOCALE_COOKIE: "nl"},
                )

        attribute = re.search(r'<html[^>]*lang="([^"]+)"', text)
        assert attribute is not None and attribute.group(1) == "en"
        entries = {entry.tag: entry for entry in Menus.languages(text)}

        dutch = entries["nl"]
        assert dutch.name == "Nederlands"
        assert dutch.falls_back
        assert dutch.marker == "EN"
        assert dutch.current is False
        english = i18n.translations("web", "en")
        assert dutch.title == english.gettext("web.shell.fallback") % {"language": "English"}
        assert entries["en"].current is True

    def test_every_uncatalogued_choice_names_the_catalogue_that_serves_it(self) -> None:
        choices = i18n.Locales.selectable()
        catalogues = {
            catalogue.parent.parent.name.replace("-", "_")
            for catalogue in (i18n.LOCALES_DIR / "web").glob("*/LC_MESSAGES/messages.po")
        }

        assert {"en", "de", "ja", "pt", "ko"} <= catalogues
        for choice in choices:
            assert choice.catalogue, choice.tag
            assert choice.catalogue in catalogues, choice.tag
            if choice.direct:
                assert choice.marker == ""
            else:
                assert choice.marker.isupper()
                assert (
                    i18n.translations("web", choice.catalogue).gettext("web.shell.fallback")
                    != "web.shell.fallback"
                )

    def test_an_uncatalogued_choice_switches_the_interface_to_english(self) -> None:
        # The /locale route asks the same policy, so clicking "Nederlands"
        # stores the catalogue that actually answers.
        assert i18n.Locales.policy().match("nl") == "en"
        assert i18n.resolve_locale("nl", None) == "en"


class TestThemeAndScheme:
    """The theme menu previews the theme; the scheme control has three values."""

    async def test_theme_entries_preview_the_theme_itself(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Pages.documents(client, shell.base, **shell.cookies())

        options = Menus.options(text, "theme")
        previews = Menus.previews(text, "theme")
        assert list(options) == [
            "default",
            "terminal",
            "synthwave",
            "paper",
            "nord",
            "solarized",
            "dracula",
            "high-contrast",
        ]
        assert options["default"] == "Default"
        sheet = SHELL.read_text(encoding="utf-8")
        for value in options:
            assert previews[value] == ("data-theme-preview", value), value
            declarations = rule(sheet, f'.cms-theme-option[data-theme-preview="{value}"]')
            assert "--preview-bg" in declarations, value
            assert "--preview-text" in declarations, value
            assert "--preview-accent" in declarations, value
        assert "font-family: var(--preview-font" in sheet

    async def test_each_theme_stylesheet_is_linked_and_only_the_default_is_on(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Pages.documents(client, shell.base, **shell.cookies())
                head = text[: text.index("</head>")]

        for theme in (
            "default",
            "terminal",
            "synthwave",
            "paper",
            "nord",
            "solarized",
            "dracula",
            "high-contrast",
        ):
            assert f"themes/{theme}.css" in head
            if theme == "default":
                assert 'id="theme-default"' in head
            else:
                assert f'id="theme-{theme}" disabled' in head

    async def test_the_scheme_control_is_automatic_light_or_dark(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Pages.documents(client, shell.base, **shell.cookies())

        assert Menus.select_options(text, "cms-scheme-select") == ["auto", "light", "dark"]
        assert 'data-preference="scheme"' in text
        assert "Color scheme" in text


class TestFontMenu:
    """Font entries are set in the family they name."""

    async def test_font_entries_carry_their_family(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Pages.documents(client, shell.base, **shell.cookies())

        options = Menus.options(text, "font")
        previews = Menus.previews(text, "font")
        assert list(options) == ["sans", "serif", "mono", "humanist", "dyslexic"]
        sheet = SHELL.read_text(encoding="utf-8")
        families = {
            "sans": "system-ui",
            "serif": "Georgia",
            "mono": "ui-monospace",
            "humanist": "Seravek",
        }
        for value, family in families.items():
            assert previews[value] == ("data-font-preview", value), value
            declarations = rule(sheet, f'.cms-font-option[data-font-preview="{value}"]')
            assert family in declarations, (value, declarations)
        for font in ("serif", "mono", "humanist"):
            assert f"fonts/{font}.css" in text
            assert f'id="font-{font}" disabled' in text


class TestPrePaint:
    """The chosen theme, scheme and font apply before the first paint."""

    async def test_the_head_applies_the_stylesheets_before_the_body(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Pages.documents(client, shell.base, **shell.cookies())
                head = text[: text.index("</head>")]

        for link in ('id="theme-dracula"', 'id="font-humanist"'):
            assert head.index(link) < head.index("preferences.js"), link
        assert head.index("webui.css") < head.index("/web-assets/cms.css")
        assert "/web-assets/shell.css" in head

    async def test_the_shell_stylesheet_is_served(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                response = await client.get(f"{shell.base}/web-assets/shell.css")

        assert response.status_code == 200
        assert ".cms-menu__list" in response.text
        assert '.cms-theme-option[data-theme-preview="terminal"]' in response.text

    async def test_the_script_reads_and_writes_all_three_axes(self) -> None:
        source = PREFERENCES.read_text(encoding="utf-8")

        for token in (
            '"cms-theme"',
            '"cms-scheme"',
            '"cms-font"',
            "RHOSOCIAL_THEME",
            "RHOSOCIAL_SCHEME",
            "RHOSOCIAL_FONT",
            "root.dataset[this.property]",
            "localStorage",
        ):
            assert token in source, token
        assert source.index("preference.apply(preference.value)") < source.index(
            'addEventListener("DOMContentLoaded"'
        )
        assert 'link[id^="' in source


class TestRightToLeft:
    """Arabic still mirrors; the shell stylesheet uses logical properties."""

    async def test_the_arabic_page_mirrors_and_marks_arabic(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                text = await Pages.documents(
                    client,
                    shell.base,
                    **{**shell.cookies(), i18n.LOCALE_COOKIE: "ar"},
                )

        assert 'lang="ar"' in text
        assert 'dir="rtl"' in text
        entries = Menus.languages(text)
        marked = [entry for entry in entries if entry.current]
        assert [entry.tag for entry in marked] == ["ar"]
        assert marked[0].name == "العربية"

    def test_the_shell_stylesheet_mirrors_without_physical_directions(self) -> None:
        sheet = SHELL.read_text(encoding="utf-8")

        for physical in (
            "margin-left",
            "margin-right",
            "padding-left",
            "padding-right",
            "text-align: left",
            "text-align: right",
            "left:",
            "right:",
        ):
            assert physical not in sheet, physical
        assert "inset-inline-end" in sheet
        assert "padding-inline" in sheet
