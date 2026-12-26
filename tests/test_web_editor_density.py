# tests/test_web_editor_density.py
"""The editor canvas reads as a document, not as a stack of bordered cards.

Static and rendered checks only, like the rest of the editor tests: the
stylesheet is read as text, the page is rendered on SQLite with the fake
browser identity, and the no-JavaScript form is the same markup a browser
without the script would use.
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest
from test_web_editor import Editor, Samples
from test_web_surface import WebShell, sqlite_shell

from rhosocial.cms.domain import BlockList, HeadingBlock, ParagraphBlock, TableBlock, TextNode

WEB = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web"
STATIC = WEB / "static"
LOCALES = WEB.parent.parent / "locales/web"
CSS = STATIC / "cms.css"
SCRIPT = STATIC / "editor.js"

#: Declarations that would turn a block back into a card or a panel.
CHROME = ("border", "background", "box-shadow")

#: The repeated fields the no-JavaScript form posts: one complete inventory,
#: so a lost control fails loudly instead of silently disappearing.
FORM_FIELDS = frozenset(
    {
        "csrf_token",
        "draft_revision",
        "base_version_id",
        "operation",
        "title",
        "block_id",
        "block_type",
        "block_parent",
        "block_extra",
        "block_text",
        "block_content",
        "session_id",
        "block_layout",
        "block_level",
        "block_language",
        "block_display",
        "block_ordered",
        "block_items",
        "block_table_header",
        "block_table_rows",
        "block_table_source",
        "block_table_format",
        "block_table_has_header",
        "block_table_caption",
        "block_media_id",
        "block_alt",
        "block_caption",
        "block_decorative",
        "block_attribution",
        "block_url",
        "block_embed_title",
        "block_title",
        "block_display_name",
        "block_transcript",
        "block_duration",
        "block_poster_media_id",
        "block_captions_language",
        "block_captions_label",
        "block_captions_media_id",
        "block_speech",
        "block_alternative_id",
        "block_style_foreground",
        "block_style_background",
        "block_style_gradient_direction",
        "block_style_gradient_start",
        "block_style_gradient_end",
        "block_style_border_color",
        "block_style_border_weight",
        "block_style_radius",
        "block_style_align",
        "new_style_foreground",
        "new_style_background",
        "new_style_gradient_direction",
        "new_style_gradient_start",
        "new_style_gradient_end",
        "new_style_border_color",
        "new_style_border_weight",
        "new_style_radius",
        "new_style_align",
        "block_mime_type",
        "block_byte_size",
        "block_page_count",
        "block_description",
        "block_chem_kind",
        "block_source",
        "block_notation",
        "block_compound_name",
        "block_conditions",
        "block_eyebrow",
        "block_link_url",
        "block_link_label",
        "block_width",
        "block_align",
        "block_lang",
        "block_table_column_align",
        "block_table_emphasis_rows",
        "new_type",
        "insert_position",
        "new_layout",
        "new_text",
        "new_level",
        "new_language",
        "new_lang",
        "new_display",
        "new_ordered",
        "new_items",
        "new_table_source",
        "new_table_format",
        "new_table_has_header",
        "new_table_caption",
        "new_media_id",
        "new_alt",
        "new_caption",
        "new_attribution",
        "new_url",
        "new_embed_title",
        "new_title",
        "new_display_name",
        "new_transcript",
        "new_duration",
        "new_poster_media_id",
        "new_captions_language",
        "new_captions_label",
        "new_mime_type",
        "new_byte_size",
        "new_page_count",
        "new_description",
        "new_chem_kind",
        "new_source",
        "new_notation",
        "new_compound_name",
        "new_conditions",
        "new_eyebrow",
        "new_link_url",
        "new_link_label",
        "new_table_column_align",
        "new_table_emphasis_rows",
    }
)

#: The six shipped interface languages, in the order the catalogues list them.
LANGUAGES = ("en", "zh_CN", "ar", "fr", "ru", "es")

DISCLAIMER = "The assistant can make mistakes; verify important information."


class Stylesheet:
    """Just enough of a CSS reader for the canvas contract.

    Comments are stripped, rules are matched at the innermost level (so rules
    inside an ``@media`` block are read too), and a selector list is split so
    one selector can be asked for its declarations.
    """

    RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")

    def __init__(self, text: str) -> None:
        self.text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)

    def rules(self) -> list[tuple[str, dict[str, str]]]:
        found: list[tuple[str, dict[str, str]]] = []
        for selectors, body in self.RULE.findall(self.text):
            declarations: dict[str, str] = {}
            for statement in body.split(";"):
                if ":" not in statement:
                    continue
                name, value = statement.split(":", 1)
                declarations[" ".join(name.split())] = " ".join(value.split())
            for selector in selectors.split(","):
                normalized = " ".join(selector.split())
                if normalized:
                    found.append((normalized, declarations))
        return found

    def declarations(self, selector: str) -> dict[str, str]:
        merged: dict[str, str] = {}
        for candidate, declarations in self.rules():
            if candidate == selector:
                merged.update(declarations)
        return merged

    def selectors(self) -> set[str]:
        return {selector for selector, _ in self.rules()}

    def chrome(self, selector: str) -> list[str]:
        """Declarations of ``selector`` that would draw a card or a panel."""
        return [
            f"{name}: {value}"
            for name, value in self.declarations(selector).items()
            if any(name.startswith(prefix) for prefix in CHROME) and value != "0"
        ]


class Canvas:
    """The rendered canvas pieces a density test looks at."""

    @staticmethod
    async def page(
        shell: WebShell,
        client: httpx.AsyncClient,
        blocks: BlockList,
        *,
        locale: str | None = None,
    ) -> tuple[str, str]:
        """Create a document, then return its id and rendered editor page."""
        created = await Editor.create(shell, client, blocks)
        document_id = str(created["document"]["id"])
        cookies = shell.cookies()
        if locale is not None:
            cookies = {**cookies, "RHOSOCIAL_LOCALE": locale}
        response = await client.get(
            f"{shell.base}/edit/{document_id}",
            cookies=cookies,
        )
        assert response.status_code == 200
        return document_id, response.text

    @staticmethod
    def block_list(html: str) -> str:
        return html[html.index("data-block-list") : html.index('id="block-palette"')]

    @staticmethod
    def chat_panel(html: str) -> str:
        return html[html.index('id="panel-chat"') : html.index('id="panel-inspector"')]

    @staticmethod
    def form(html: str) -> str:
        start = html.index('<form id="cms-editor-form"')
        return html[start : html.index("</form>", start)]

    @staticmethod
    def row_tags(canvas: str) -> list[str]:
        return re.findall(r"<li [^>]*data-block-row[^>]*>", canvas)

    @staticmethod
    def toolbars(canvas: str) -> list[str]:
        return re.findall(r'<div class="cms-block-toolbar"[^>]*>.*?</div>', canvas, flags=re.S)

    @staticmethod
    def field_names(form: str) -> set[str]:
        return set(re.findall(r'name="([A-Za-z0-9_-]+)"', form))


class TestRestingBlocks:
    """At rest a block is only its rendered content."""

    async def test_a_block_carries_no_card_class(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=Samples.every_type())
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, html = await Canvas.page(shell, client, blocks)

        canvas = Canvas.block_list(html)
        tags = Canvas.row_tags(canvas)
        assert tags
        for tag in tags:
            match = re.search(r'class="([^"]*)"', tag)
            assert match is not None, tag
            names = match.group(1).split()
            # The wrapper plus, at most, the selection state.
            assert names[0] == "cms-block", tag
            assert "block-card" not in names, tag
            assert not any("card" in name or "panel" in name for name in names), tag
        assert "block-card" not in html

    def test_the_resting_block_selectors_declare_no_chrome(self) -> None:
        sheet = Stylesheet(CSS.read_text(encoding="utf-8"))

        for selector in (
            ".cms-block",
            ".doc-blocks > [data-block-row]",
            ".cms-block-view",
        ):
            assert sheet.chrome(selector) == [], selector
            assert sheet.declarations(selector).get("padding", "0") == "0", selector

        # No card or panel class is styled at all any more.
        assert not any("block-card" in selector for selector in sheet.selectors())

    def test_hover_and_selection_draw_one_thin_outline(self) -> None:
        sheet = Stylesheet(CSS.read_text(encoding="utf-8"))

        for selector in (
            ".doc-blocks > [data-block-row]:hover",
            ".doc-blocks > [data-block-row].is-selected",
        ):
            declarations = sheet.declarations(selector)
            assert declarations.get("outline", "").startswith("var(--border-width) solid"), selector
            assert "outline-offset" in declarations, selector
            assert "background" not in declarations, selector
            assert "box-shadow" not in declarations, selector

    def test_every_block_shares_one_rhythm_and_headings_open_a_section(self) -> None:
        sheet = Stylesheet(CSS.read_text(encoding="utf-8"))

        rhythm = sheet.declarations(".doc-blocks")
        assert rhythm.get("--cms-block-gap"), rhythm
        assert rhythm.get("--cms-block-gap-section"), rhythm
        # No negative margin may hide in the rhythm: a collapsed negative margin
        # is exactly what makes one side of a heading look tighter than the other.
        assert "--cms-block-gap-tight" not in CSS.read_text(encoding="utf-8")

        rows = sheet.declarations(".doc-blocks > [data-block-row]")
        assert rows.get("margin-block", "").startswith("var(--cms-block-gap)"), rows

        heading = sheet.declarations('.doc-blocks > [data-block-row][data-block-type="heading"]')
        assert "var(--cms-block-gap-section)" in heading.get("margin-block-start", ""), heading
        assert not heading.get("margin-block-end"), heading

    async def test_a_heading_row_is_recognized_in_the_canvas(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(
            root=(
                ParagraphBlock(id="p0", content=(TextNode(text="Before."),)),
                HeadingBlock(id="h1", level=2, content=(TextNode(text="A heading"),)),
                ParagraphBlock(id="p1", content=(TextNode(text="After."),)),
            )
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, html = await Canvas.page(shell, client, blocks)

        canvas = Canvas.block_list(html)
        assert 'data-block-type="heading"' in canvas


class TestFloatingChrome:
    """The toolbar floats and the inserter is a small affordance."""

    async def test_the_toolbar_carries_the_type_and_the_block_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=Samples.every_type())
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, html = await Canvas.page(shell, client, blocks)

        canvas = Canvas.block_list(html)
        toolbars = Canvas.toolbars(canvas)
        assert toolbars
        for markup in toolbars:
            assert "cms-block-toolbar__type" in markup
            assert "cms-block-toolbar__id" in markup
            assert "data-block-done" in markup
        # The block body keeps its view and edit hooks; the toolbar is not a
        # second bordered row in the prose.
        assert "data-block-view" in canvas
        assert "data-block-edit" in canvas
        assert 'data-edit-mode="inline"' in canvas
        assert "data-editor-undo" in html
        assert "data-editor-redo" in html

        sheet = Stylesheet(CSS.read_text(encoding="utf-8"))
        toolbar_rule = sheet.declarations('[data-enhanced="true"] .cms-block-toolbar')
        assert toolbar_rule.get("position") == "absolute", toolbar_rule
        assert toolbar_rule.get("opacity") == "0", toolbar_rule
        assert toolbar_rule.get("background"), toolbar_rule

    async def test_the_inserter_is_a_small_plus_between_blocks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A", "B")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, html = await Canvas.page(shell, client, blocks)

        canvas = Canvas.block_list(html)
        assert canvas.count("data-block-row") == 2
        assert canvas.count("data-inserter") == 2
        assert canvas.count("data-insert-open") == 2
        assert 'data-position="1"' in canvas

        sheet = Stylesheet(CSS.read_text(encoding="utf-8"))
        inserter = sheet.declarations('[data-enhanced="true"] .cms-block-inserter')
        assert inserter.get("position") == "absolute", inserter
        assert inserter.get("block-size") == "0", inserter

        button = sheet.declarations(".cms-inserter-button")
        assert button.get("inline-size") == "1.5rem", button
        assert button.get("block-size") == "1.5rem", button
        assert button.get("opacity") == "0", button

        # The script still opens the palette from the inserter hook.
        assert "[data-insert-open]" in SCRIPT.read_text(encoding="utf-8")


class TestEditTypography:
    """The edit layer keeps the article's own type."""

    def test_the_projection_is_never_a_text_input(self) -> None:
        """The view renders; the panel edits. There is no contenteditable path."""
        sheet = Stylesheet(CSS.read_text(encoding="utf-8"))

        prose = sheet.declarations(".cms-block-view")
        assert "contenteditable" not in CSS.read_text(encoding="utf-8"), prose
        assert prose.get("cursor") == "text", prose

    def test_every_block_edits_one_monospace_source_field(self) -> None:
        sheet = Stylesheet(CSS.read_text(encoding="utf-8"))

        source = sheet.declarations('[data-enhanced="true"] .cms-block-edit .cms-block-source')
        assert source.get("font-family") == "var(--font-mono)", source
        assert source.get("font-size") == "0.8125rem", source
        assert source.get("line-height") == "1.55", source

    async def test_the_settings_panel_lives_in_the_selected_edit_layer(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(
            root=(
                ParagraphBlock(id="p1", content=(TextNode(text="Prose."),)),
                TableBlock(id="t1", header=("H",), rows=(("C",),)),
            )
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, html = await Canvas.page(shell, client, blocks)

        canvas = Canvas.block_list(html)
        row = canvas[canvas.index('data-block-id="t1"') :]
        view = row[row.index("data-block-view") : row.index("data-block-toolbar")]
        edit = row[row.index("data-block-edit") :]
        assert "data-block-settings" not in view
        assert "data-block-settings" in edit

        sheet = Stylesheet(CSS.read_text(encoding="utf-8"))
        resting = sheet.declarations('[data-enhanced="true"] .cms-block-edit')
        assert resting.get("display") == "none", resting
        editing = sheet.declarations(
            '[data-enhanced="true"] .cms-block.is-editing > .cms-block-edit'
        )
        assert editing.get("display") == "grid", editing
        # The layer floats over the following blocks instead of lengthening
        # the row, and its geometry is logical so Arabic mirrors it.
        assert editing.get("position") == "absolute", editing
        assert editing.get("inset-block-start") == "calc(100% + 6px)", editing
        assert editing.get("inset-inline-start") == "0", editing

        settings = sheet.declarations(".cms-block-settings")
        assert "background" not in settings, settings
        assert settings.get("border", "0") == "0", settings
        assert settings.get("border-block-start"), settings


class TestNoJavascriptInventory:
    """The no-JavaScript form posts exactly the fields it did before."""

    async def test_the_form_field_inventory_is_unchanged(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=Samples.every_type())
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, html = await Canvas.page(shell, client, blocks)

        names = Canvas.field_names(Canvas.form(html))
        assert names == FORM_FIELDS, sorted(names ^ FORM_FIELDS)
        assert '<textarea class="textarea cms-block-source" name="block_text"' in html
        assert "data-enhanced" not in html

    async def test_the_canvas_keeps_csrf_and_the_edit_hooks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id, html = await Canvas.page(shell, client, blocks)

        assert 'name="csrf_token"' in html
        assert f'action="/edit/{document_id}/autosave"' in html
        for hook in (
            "data-block-id",
            "data-block-type",
            "data-block-parent",
            "data-block-depth",
            "data-edit-mode",
            "data-block-view",
            "data-block-edit",
            "data-block-settings",
            "data-block-toolbar",
            "data-inserter",
        ):
            assert hook in html, hook


class TestCopilotDisclaimer:
    """The copilot panel carries the same one-line reminder as the chat UI."""

    async def test_the_disclaimer_is_static_text_in_the_chat_panel(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id, html = await Canvas.page(shell, client, blocks)
                reading = await client.get(
                    f"{shell.base}/documents/{document_id}", cookies=shell.cookies()
                )

        panel = Canvas.chat_panel(html)
        assert 'class="cms-assist-disclaimer"' in panel
        assert DISCLAIMER in panel
        # Below the send row, inside the chat panel, and present without the
        # script (it is static text, not a JS decoration).
        assert panel.index("composer__bar") < panel.index("cms-assist-disclaimer")
        assert "data-enhanced" not in html
        # The reading page and other rendered output never show it.
        assert reading.status_code == 200
        assert DISCLAIMER not in reading.text
        assert "cms-assist-disclaimer" not in reading.text

    def test_the_stylesheet_keeps_the_disclaimer_chromeless(self) -> None:
        sheet = Stylesheet(CSS.read_text(encoding="utf-8"))
        declarations = sheet.declarations(".cms-assist-disclaimer")

        assert "background" not in declarations, declarations
        assert declarations.get("border", "0") == "0", declarations
        assert declarations.get("margin-block"), declarations
        assert declarations.get("text-align") == "start", declarations

    def test_the_key_is_in_all_six_catalogues_and_the_pot(self) -> None:
        for language in LANGUAGES:
            path = LOCALES / language / "LC_MESSAGES/messages.po"
            source = path.read_text(encoding="utf-8")
            match = re.search(r'msgid "web\.assist\.disclaimer"\nmsgstr "([^"]*)"', source)
            assert match is not None, language
            assert match.group(1).strip(), language
            if language == "en":
                assert match.group(1) == DISCLAIMER
            else:
                assert match.group(1) != DISCLAIMER, language

        template = LOCALES / "messages.pot"
        assert 'msgid "web.assist.disclaimer"' in template.read_text(encoding="utf-8")

    async def test_the_disclaimer_is_translated_on_the_arabic_page(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, html = await Canvas.page(shell, client, blocks, locale="ar")

        panel = Canvas.chat_panel(html)
        assert "cms-assist-disclaimer" in panel
        assert "قد يخطئ المساعد؛ تحقق من المعلومات المهمة." in panel


class TestRightToLeft:
    """The chromeless canvas still mirrors for Arabic."""

    async def test_the_arabic_canvas_is_right_to_left_and_translated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, html = await Canvas.page(shell, client, blocks, locale="ar")

        assert 'lang="ar" dir="rtl"' in html
        assert "إجراءات الكتلة" in html
        assert "إعدادات الكتلة" in html

        source = CSS.read_text(encoding="utf-8")
        for physical in (
            "margin-left",
            "margin-right",
            "padding-left",
            "padding-right",
            "text-align: left",
            "text-align: right",
        ):
            assert physical not in source, physical

        sheet = Stylesheet(source)
        assert "margin-inline-start" in sheet.declarations(".cms-block-toolbar__actions")


class TestComposerLayout:
    """The copilot composer keeps one structure in every interface language.

    The bar is a two-row grid: the model chip and the actions share the first
    row, the hint owns the second. Only the hint may wrap, so a longer
    translation never moves the send button to another line or another side.
    """

    async def test_every_language_renders_the_same_composer_structure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = str(created["document"]["id"])
                for language in LANGUAGES:
                    cookies = {**shell.cookies(), "RHOSOCIAL_LOCALE": language}
                    response = await client.get(f"{shell.base}/edit/{document_id}", cookies=cookies)
                    assert response.status_code == 200, language
                    panel = Canvas.chat_panel(response.text)

                    assert 'aria-describedby="composer-hint"' in panel, language
                    model = panel.index('<span class="chip composer__model">')
                    actions = panel.index('<div class="composer__actions">')
                    hint = panel.index('<p class="composer__hint small muted" id="composer-hint">')
                    assert model < actions < hint, language
                    # The hint is the second row and carries the key cap; the
                    # send button is inside the fixed actions cell.
                    assert '<kbd class="kbd">' in panel[hint:], language
                    cell = panel[actions : panel.index("</div>", actions)]
                    assert 'type="submit"' in cell, language
                    assert "data-assist-stop" in cell, language
                    if language == "ar":
                        assert 'lang="ar" dir="rtl"' in response.text

    def test_the_stylesheet_pins_the_composer_tracks(self) -> None:
        sheet = Stylesheet(CSS.read_text(encoding="utf-8"))

        bar = sheet.declarations(".composer__bar")
        assert bar.get("display") == "grid"
        assert bar.get("grid-template-columns") == "minmax(0, 1fr) auto"
        assert bar.get("grid-template-areas") == '"model actions" "hint hint"'
        assert "flex-wrap" not in bar

        assert sheet.declarations(".composer__actions").get("flex") == "none"
        hint = sheet.declarations(".composer__hint")
        assert hint.get("min-inline-size") == "0"
        assert hint.get("overflow-wrap") == "anywhere"

    def test_the_rail_track_is_fixed_and_reserves_its_scrollbar(self) -> None:
        source = CSS.read_text(encoding="utf-8")
        shell = source[source.index(".article-shell {") :]
        shell = shell[: shell.index("}")]
        assert (
            "grid-template-columns: var(--editor-outline-width) minmax(0, 1fr) "
            "var(--editor-rail-width);" in shell
        )

        sheet = Stylesheet(source)
        assert sheet.declarations(".rail-panel").get("scrollbar-gutter") == "stable"
        assert sheet.declarations(".editor-canvas").get("scrollbar-gutter") == "stable"
