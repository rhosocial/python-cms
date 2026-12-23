# tests/test_a11y_markup.py
"""Accessibility semantics of the rendered markup, without a browser.

The renderer assertions are pure (blocks in, one allowlisted fragment out).
The page assertions go through the existing SQLite/ASGI fixtures and read the
one document a browser would receive: one main landmark with a skip link,
exactly one h1, table scope/caption, per-block language, named media and
copilot live-region markup.
"""

from __future__ import annotations

import json
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from test_web_surface import WebShell, sqlite_shell

from rhosocial.cms.adapters.web.forms import BlockEditorForm
from rhosocial.cms.adapters.web.render import BlockRenderer, HtmlAllowlist
from rhosocial.cms.controllers.web import BlockEditor
from rhosocial.cms.domain import (
    AudioBlock,
    BlockList,
    CaptionTrack,
    ChemistryBlock,
    ChemistryKind,
    CodeBlock,
    DocumentBlock,
    FileBlock,
    ParagraphBlock,
    TableBlock,
    TextNode,
    VideoBlock,
)
from rhosocial.cms.domain.numbering import NumberingPlan, ReferenceResolution

MEDIA = UUID("018f4a1e-0000-7000-8000-000000000301")
URL = "/media/blocks/asset.bin"
STATIC = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web/static"


class Elements:
    """The start tags, attributes and ids of one HTML document."""

    def __init__(self) -> None:
        self.tags: list[tuple[str, dict[str, str]]] = []

    @classmethod
    def of(cls, text: str) -> Elements:
        parser = _Collector()
        parser.feed(text)
        parser.close()
        return parser.elements

    def named(self, tag: str) -> list[dict[str, str]]:
        return [attrs for name, attrs in self.tags if name == tag]

    def attributes(self, tag: str, name: str) -> list[str]:
        return [attrs[name] for attrs in self.named(tag) if name in attrs]

    @property
    def ids(self) -> list[str]:
        return [attrs["id"] for _, attrs in self.tags if "id" in attrs]


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements = Elements()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.tags.append((tag, {name: value or "" for name, value in attrs}))


def table_block(caption: str | None = None, *, name: str | None = None) -> TableBlock:
    return TableBlock(
        id="t1",
        name=name,
        header=("Name", "Role"),
        rows=(("Ada", "Author"),),
        caption=caption,
    )


def paragraph(text: str = "Prose.", *, lang: str | None = None) -> ParagraphBlock:
    return ParagraphBlock(id="p1", content=(TextNode(text=text),), lang=lang)


class TestTableSemantics:
    """Header cells name their axis; an authored caption is visible."""

    def test_every_header_cell_carries_a_column_scope(self) -> None:
        markup = str(BlockRenderer().render_blocks(BlockList(root=(table_block(),))))

        assert '<th scope="col">Name</th>' in markup
        assert '<th scope="col">Role</th>' in markup

    def test_an_unnumbered_authored_caption_is_the_whole_caption(self) -> None:
        markup = str(
            BlockRenderer().render_blocks(BlockList(root=(table_block("Quarterly results"),)))
        )

        assert "<caption>Quarterly results</caption>" in markup

    def test_a_numbered_table_keeps_the_number_before_the_authored_caption(self) -> None:
        block = table_block("Quarterly results", name="results")
        plan = NumberingPlan.build((block,))
        references = ReferenceResolution.resolve((block,), plan)

        markup = str(
            BlockRenderer(Sample.MEDIA_URLS, plan, references).render_blocks(
                BlockList(root=(block,))
            )
        )

        assert "<caption>Table 1: Quarterly results</caption>" in markup

    def test_caption_stays_inside_a_table_only(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            "<table><caption>ok</caption><tbody><tr><td>x</td></tr></tbody></table>"
            "<caption>loose</caption>"
        )

        assert sanitized.count("<caption>") == 1
        assert "<caption>ok</caption>" in sanitized


class TestPerBlockLanguage:
    """A mixed-language block declares its language and direction."""

    def test_a_block_in_the_article_language_stays_bare(self) -> None:
        markup = str(
            BlockRenderer(article_language="en").render_blocks(
                BlockList(root=(paragraph(lang="en"),))
            )
        )

        assert markup == "<p>Prose.</p>"

    def test_a_block_in_another_language_gets_lang_and_auto_direction(self) -> None:
        markup = str(
            BlockRenderer(article_language="en").render_blocks(
                BlockList(root=(paragraph(lang="fr"),))
            )
        )

        assert markup == '<p lang="fr" dir="auto">Prose.</p>'

    def test_language_is_set_on_a_list_and_a_table_not_a_code_block(self) -> None:
        blocks = BlockList(
            root=(
                TableBlock(id="t1", header=("A",), rows=(("1",),), lang="de"),
                CodeBlock(
                    id="c1",
                    language="python",
                    content=(TextNode(text="print('x')"),),
                    lang="de",
                ),
            )
        )

        markup = str(BlockRenderer(article_language="en").render_blocks(blocks))

        assert '<table lang="de" dir="auto" class="cms-table">' in markup
        assert "lang=" not in markup[markup.index("<pre>") :]

    def test_the_allowlist_admits_lang_only_on_wrapper_tags(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<p lang="fr" dir="auto">ok</p>'
            '<span lang="fr">inline</span>'
            '<p lang="not a tag">bad</p>'
            '<p dir="sideways">bad direction</p>'
        )

        assert 'lang="fr" dir="auto"' in sanitized
        assert "<span>inline</span>" in sanitized
        assert "not a tag" not in sanitized
        assert "sideways" not in sanitized


class TestEditorFields:
    """The new optional fields survive the no-JavaScript form and its build."""

    def test_block_language_and_table_caption_round_trip(self) -> None:
        form = BlockEditorForm.from_values(
            {
                "block_id": ["t1", "p1"],
                "block_type": ["table", "paragraph"],
                "block_text": ["", "Bonjour."],
                "block_extra": [
                    json.dumps({"header": ["A"], "rows": [["1"]]}),
                    "{}",
                ],
                "block_table_header": ["A", ""],
                "block_table_rows": ["1", ""],
                "block_table_caption": ["Quarterly results", ""],
                "block_lang": ["de", "fr"],
            }
        )

        blocks = BlockEditor.apply(form)

        table, paragraph = blocks.root
        assert table.caption == "Quarterly results"
        assert table.lang == "de"
        assert paragraph.lang == "fr"


class Sample:
    """Media and chemistry blocks shared by the renderer tests."""

    MEDIA_URLS = {str(MEDIA): URL}

    @staticmethod
    def audio(**updates: Any) -> AudioBlock:
        values: dict[str, Any] = {"id": "a1", "media_id": MEDIA, "title": "Interview"}
        return AudioBlock.model_validate(values | updates)

    @staticmethod
    def video(**updates: Any) -> VideoBlock:
        values: dict[str, Any] = {
            "id": "v1",
            "media_id": MEDIA,
            "title": "Lecture",
            "captions": CaptionTrack(language="en", label="English"),
        }
        return VideoBlock.model_validate(values | updates)

    @staticmethod
    def file() -> FileBlock:
        return FileBlock(
            id="f1",
            media_id=MEDIA,
            display_name="Bundle",
            mime_type="application/zip",
            byte_size=2048,
        )

    @staticmethod
    def document() -> DocumentBlock:
        return DocumentBlock(
            id="d1",
            media_id=MEDIA,
            display_name="Manual",
            page_count=3,
            description="How to use it.",
        )


class TestMediaNames:
    """Players, files and frames carry an accessible name."""

    def render(self, block: Any, **kwargs: Any) -> str:
        return str(
            BlockRenderer(Sample.MEDIA_URLS, **kwargs).render_blocks(BlockList(root=(block,)))
        )

    def test_audio_names_the_player_and_keeps_the_transcript(self) -> None:
        markup = self.render(Sample.audio(transcript="A short interview."))

        assert 'aria-label="Interview"' in markup
        assert 'aria-describedby="transcript-a1"' in markup
        assert 'class="cms-media-transcript">A short interview.</p>' in markup

    def test_video_without_a_track_names_the_player_and_shows_its_transcript(self) -> None:
        markup = self.render(Sample.video(transcript="The spoken lecture."))

        assert 'aria-label="Lecture"' in markup
        assert '<details class="cms-media-transcript">' in markup
        assert "<summary>Transcript</summary>" in markup
        assert "<p>The spoken lecture.</p>" in markup

    def test_a_resolved_caption_track_replaces_the_transcript_disclosure(self) -> None:
        markup = self.render(
            Sample.video(transcript="The spoken lecture."),
            caption_urls={"en": "/media/captions/en.vtt"},
        )

        assert '<track kind="captions" default srclang="en"' in markup
        assert "<details" not in markup

    def test_a_file_card_is_a_named_group(self) -> None:
        markup = self.render(Sample.file())

        assert 'class="cms-file-card" role="group" aria-label="Bundle"' in markup

    def test_the_pdf_frame_title_names_the_document_and_its_pages(self) -> None:
        markup = self.render(Sample.document())

        assert 'title="Manual — 3 pages"' in markup
        assert 'aria-describedby="description-d1"' in markup
        assert 'class="cms-block-description">How to use it.</p>' in markup


class TestChemistryNames:
    """A reaction or formula has a name; a structure keeps its alt."""

    def test_a_reaction_uses_its_compound_name(self) -> None:
        block = ChemistryBlock(
            id="c1",
            kind=ChemistryKind.REACTION,
            source="2H2 + O2 -> 2H2O",
            compound_name="Water synthesis",
        )

        markup = str(BlockRenderer().render_blocks(BlockList(root=(block,))))

        assert 'role="math"' in markup
        assert 'aria-label="Water synthesis"' in markup

    def test_conditions_and_source_fill_in_when_no_name_exists(self) -> None:
        reaction = ChemistryBlock(
            id="c1", kind=ChemistryKind.REACTION, source="A + B -> C", conditions="298 K"
        )
        formula = ChemistryBlock(id="c2", kind=ChemistryKind.FORMULA, source="H2O")

        markup = str(BlockRenderer().render_blocks(BlockList(root=(reaction, formula))))

        assert 'aria-label="Chemical reaction: 298 K"' in markup
        assert 'aria-label="Chemical formula: H2O"' in markup

    def test_a_structure_keeps_one_image_role_and_its_alt(self) -> None:
        block = ChemistryBlock.model_validate(
            {
                "id": "c3",
                "kind": "structure",
                "source": "CC(=O)O",
                "notation": "smiles",
                "alt": "Acetic acid",
            }
        )

        markup = str(BlockRenderer().render_blocks(BlockList(root=(block,))))

        assert markup.count('role="img"') == 1
        assert 'aria-label="Acetic acid"' in markup

    def test_the_drawer_follows_the_event_scheme_and_adds_no_second_role(self) -> None:
        script = (STATIC / "smiles-init.js").read_text(encoding="utf-8")

        assert '="light"' not in script
        assert "dataset.scheme" in script
        assert "(prefers-color-scheme: dark)" in script
        assert 'svg.setAttribute("aria-hidden", "true")' in script
        assert 'svg.setAttribute("role", "img")' not in script


class Documents:
    """Create documents through the same REST input a client posts."""

    @staticmethod
    async def create(
        shell: WebShell,
        client: httpx.AsyncClient,
        *,
        locale: str,
        title: str,
        blocks: list[dict[str, Any]],
    ) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/documents",
            json={
                "slug": f"a11y-{uuid4().hex[:8]}",
                "locale": locale,
                "title": title,
                "visibility": {},
                "blocks": blocks,
            },
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return response.json()


class TestReadingPageMarkup:
    """One main, one h1, skippable content and real block semantics."""

    async def test_the_reading_page_has_one_main_and_a_skip_link(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Documents.create(
                    shell,
                    client,
                    locale="ar",
                    title="مقال",
                    blocks=[
                        {"id": "h1", "type": "heading", "level": 2, "text": "قسم"},
                        {
                            "id": "t1",
                            "type": "table",
                            "header": ["الاسم", "الدور"],
                            "rows": [["آدا", "كاتبة"]],
                            "caption": "النتائج",
                        },
                        {"id": "p1", "type": "paragraph", "text": "Bonjour.", "lang": "fr"},
                    ],
                )
                page = await client.get(
                    f"{shell.base}/documents/{document['document']['id']}",
                    cookies=shell.cookies(),
                )

        html = page.text
        elements = Elements.of(html)
        assert page.status_code == 200
        assert len(elements.named("main")) == 1
        assert elements.named("main")[0].get("id") == "cms-main"
        assert html.index('class="cms-skip"') < html.index('class="cms-topbar"')
        assert elements.named("a")[0].get("href") == "#cms-main"
        assert len(elements.named("h1")) == 1
        assert len(elements.ids) == len(set(elements.ids))
        assert all("alt" in attrs for attrs in elements.named("img"))
        assert all(attrs.get("title") for attrs in elements.named("iframe"))

        article = elements.named("article")[0]
        assert article["lang"] == "ar"
        assert article["dir"] == "rtl"
        assert '<p lang="fr" dir="auto">' in html
        assert '<th scope="col">الاسم</th>' in html
        assert "<caption>" in html
        assert "النتائج" in html


class TestEditorMarkup:
    """The editor keeps one main, one h1 and contextual control names."""

    async def test_the_editor_has_one_main_one_h1_and_named_controls(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Documents.create(
                    shell,
                    client,
                    locale="en",
                    title="Draft title",
                    blocks=[
                        {"id": "p1", "type": "paragraph", "text": "One."},
                        {"id": "p2", "type": "paragraph", "text": "Two."},
                    ],
                )
                page = await client.get(
                    f"{shell.base}/edit/{document['document']['id']}",
                    cookies=shell.cookies(),
                )

        html = page.text
        elements = Elements.of(html)
        assert page.status_code == 200
        assert len(elements.named("main")) == 1
        assert elements.named("main")[0].get("id") == "cms-main"
        assert len(elements.named("h1")) == 1
        assert "Draft title" in html
        canvas = [
            attrs
            for attrs in elements.named("section")
            if "editor-canvas" in attrs.get("class", "")
        ]
        assert canvas and canvas[0].get("aria-labelledby") == "doc-title-heading"

        canvas_html = html[html.index("data-block-list") : html.index('id="block-palette"')]
        canvas_elements = Elements.of(canvas_html)
        views = [
            attrs
            for attrs in canvas_elements.named("div")
            if "cms-block-view" in attrs.get("class", "")
        ]
        assert len(views) == 2
        assert all("block 1 of 2" in attrs["aria-label"] for attrs in views[:1])
        assert all("block 2 of 2" in attrs["aria-label"] for attrs in views[1:])
        assert all(attrs["aria-label"] != "View block" for attrs in views)

        inserters = [
            attrs["aria-label"]
            for attrs in canvas_elements.named("button")
            if "cms-inserter-button" in attrs.get("class", "")
        ]
        assert len(inserters) == 2
        assert inserters[0] != inserters[1]
        assert "block 1" in inserters[0] and "block 2" in inserters[1]

        buttons = [
            attrs["aria-label"]
            for attrs in canvas_elements.named("button")
            if "aria-label" in attrs
        ]
        assert any("Move Paragraph block 1 up" == label for label in buttons)
        assert 'aria-live="polite"' in html
        assert "data-assist-complete" not in html


class TestHiddenControlStyles:
    """Hover-only editor controls leave the tab order and the a11y tree."""

    def test_the_enhanced_toolbar_and_inserter_are_not_focusable_at_rest(self) -> None:
        sheet = (STATIC / "cms.css").read_text(encoding="utf-8")

        toolbar = sheet[sheet.index('[data-enhanced="true"] .cms-block-toolbar {') :]
        toolbar = toolbar[: toolbar.index("}")]
        assert "visibility: hidden" in toolbar
        assert "pointer-events: none" in toolbar

        inserter = sheet[sheet.index(".cms-inserter-button {") :]
        inserter = inserter[: inserter.index("}")]
        assert "visibility: hidden" in inserter

        revealed = sheet[sheet.index('[data-enhanced="true"] .cms-block:focus-within') :]
        assert "visibility: visible" in revealed[: revealed.index("}")]
        assert ".cms-block:focus-within + .cms-block-inserter" in sheet

    def test_the_title_keeps_a_visible_focus_ring(self) -> None:
        sheet = (STATIC / "cms.css").read_text(encoding="utf-8")

        rule = sheet[sheet.index(".doc-title:focus-visible {") :]
        rule = rule[: rule.index("}")]
        assert "outline: 2px solid var(--accent)" in rule
        assert "outline: none" not in rule

    def test_the_skip_link_is_visible_when_focused(self) -> None:
        sheet = (STATIC / "cms.css").read_text(encoding="utf-8")

        rule = sheet[sheet.index(".cms-skip:focus") :]
        rule = rule[: rule.index("}")]
        assert "transform: translateY(0)" in rule


class TestOneRenderer:
    """The block-rendering macros are gone; suggestions use the renderer."""

    def test_the_macros_carry_no_second_block_renderer(self) -> None:
        macros = (
            Path(__file__).resolve().parent.parent
            / "src/rhosocial/cms/adapters/web/templates/_macros.html"
        ).read_text(encoding="utf-8")

        assert "render_block" not in macros
        assert "render_blocks" not in macros
        assert "render_diff" not in macros

    async def test_a_suggestion_renders_with_the_real_heading_and_table_semantics(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Documents.create(
                    shell,
                    client,
                    locale="en",
                    title="Suggestion",
                    blocks=[
                        {"id": "h1", "type": "heading", "level": 3, "text": "Before"},
                        {
                            "id": "t1",
                            "type": "table",
                            "header": ["A"],
                            "rows": [["1"]],
                            "caption": "Old caption",
                        },
                    ],
                )
                proposal = await client.post(
                    f"{shell.base}/api/v1/documents/{document['document']['id']}/suggestions",
                    json={
                        "base_version_id": document["head"]["id"],
                        "proposed_blocks": [
                            {"id": "h1", "type": "heading", "level": 3, "text": "After"},
                            {
                                "id": "t1",
                                "type": "table",
                                "header": ["A"],
                                "rows": [["2"]],
                                "caption": "New caption",
                            },
                        ],
                    },
                    headers=shell.bearer,
                )
                assert proposal.status_code == 201, proposal.text
                page = await client.get(
                    f"{shell.base}/edit/{document['document']['id']}/suggestions",
                    cookies=shell.cookies(),
                )

        html = page.text
        elements = Elements.of(html)
        assert page.status_code == 200
        assert "<h3>Before</h3>" in html
        assert "<h3>After</h3>" in html
        assert '<h2 class="cms-heading' not in html
        assert '<th scope="col">A</th>' in html
        assert "Old caption" in html and "New caption" in html
        assert len(elements.named("main")) == 1
