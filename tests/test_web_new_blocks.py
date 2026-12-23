# tests/test_web_new_blocks.py
"""The media, chemistry, layout and card blocks on the Web surface.

The domain accepts the new members; this suite proves the Web adapter does too:
every one of them renders real markup on a reading page, every one of them has
an editor palette entry and a typed form that round-trips through the ordinary
no-JavaScript submit, and none of them lets hostile content escape the
allowlist. Static checks cover the vendored mhchem extension and SmilesDrawer
build, so the browser path is verified without starting one.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import HttpUrl
from test_web_editor import Editor
from test_web_surface import CSRF_ALICE, sqlite_shell

from rhosocial.cms.adapters.feed import (
    FeedChannel,
    FeedEntry,
    FeedMediaMode,
    FeedMode,
    FeedRenderer,
)
from rhosocial.cms.adapters.web.render import BlockRenderer, HtmlAllowlist
from rhosocial.cms.domain import (
    AudioBlock,
    Block,
    BlockAlign,
    BlockList,
    CaptionTrack,
    CardBlock,
    ChemistryBlock,
    ChemistryKind,
    DocumentBlock,
    FileBlock,
    GroupBlock,
    GroupLayout,
    ParagraphBlock,
    StructureNotation,
    TableBlock,
    TableColumnAlign,
    TextNode,
    VideoBlock,
)

MEDIA = UUID("018f4a1e-0000-7000-8000-000000000301")
POSTER = UUID("018f4a1e-0000-7000-8000-000000000302")
URL = "/media/blocks/018f4a1e-0000-7000-8000-000000000301"
POSTER_URL = "/media/blocks/018f4a1e-0000-7000-8000-000000000302"

STATIC = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web/static"
VENDOR = STATIC / "vendor"
CONTENT_CSS = STATIC / "content.css"
CMS_CSS = STATIC / "cms.css"
LOCALES = STATIC.parent.parent.parent / "locales/web"


def text(value: str) -> tuple[TextNode, ...]:
    return (TextNode(text=value),)


class Sample:
    """One valid block of every new type, with fixed ids."""

    @staticmethod
    def audio(**updates: object) -> AudioBlock:
        values: dict[str, object] = {
            "id": "a1",
            "media_id": MEDIA,
            "title": "Theme song",
            "transcript": "Spoken words.",
            "duration": 30,
        }
        return AudioBlock.model_validate(values | updates)

    @staticmethod
    def video(**updates: object) -> VideoBlock:
        values: dict[str, object] = {
            "id": "v1",
            "media_id": MEDIA,
            "title": "Walkthrough",
            "poster_media_id": POSTER,
            "captions": CaptionTrack(language="en", label="English"),
            "duration": 90,
        }
        return VideoBlock.model_validate(values | updates)

    @staticmethod
    def file(**updates: object) -> FileBlock:
        values: dict[str, object] = {
            "id": "f1",
            "media_id": MEDIA,
            "display_name": "Release bundle",
            "mime_type": "application/zip",
            "byte_size": 12_345,
            "description": "Everything in one archive.",
        }
        return FileBlock.model_validate(values | updates)

    @staticmethod
    def document(**updates: object) -> DocumentBlock:
        values: dict[str, object] = {
            "id": "d1",
            "media_id": MEDIA,
            "display_name": "Manual",
            "page_count": 3,
        }
        return DocumentBlock.model_validate(values | updates)

    @staticmethod
    def reaction(**updates: object) -> ChemistryBlock:
        values: dict[str, object] = {
            "id": "c1",
            "kind": ChemistryKind.REACTION,
            "source": "2H2 + O2 -> 2H2O",
            "conditions": "298 K",
        }
        return ChemistryBlock.model_validate(values | updates)

    @staticmethod
    def structure(**updates: object) -> ChemistryBlock:
        values: dict[str, object] = {
            "id": "c2",
            "kind": ChemistryKind.STRUCTURE,
            "source": "CC(=O)O",
            "notation": StructureNotation.SMILES,
            "alt": "Acetic acid, two carbon atoms",
            "compound_name": "Acetic acid",
        }
        return ChemistryBlock.model_validate(values | updates)

    @staticmethod
    def card(**updates: object) -> CardBlock:
        values: dict[str, object] = {
            "id": "k1",
            "eyebrow": "Pro",
            "title": text("Team plan"),
            "body": text("Everything in Basic, plus reviews."),
            "link_url": "https://example.test/pro",
            "link_label": "Choose Pro",
        }
        return CardBlock.model_validate(values | updates)

    @staticmethod
    def everything() -> BlockList:
        return BlockList(
            root=(
                Sample.audio(),
                Sample.video(),
                Sample.file(),
                Sample.document(),
                Sample.reaction(),
                Sample.structure(),
                Sample.card(),
                Sample.card(id="k3", image_media_id=MEDIA, image_alt="A chart"),
                TableBlock(
                    id="t1",
                    header=("Plan", "Price"),
                    rows=(("Basic", "0"), ("Team", "12")),
                    emphasis_rows=(1,),
                    column_align=(TableColumnAlign.START, TableColumnAlign.END),
                ),
                GroupBlock(
                    id="g1",
                    layout=GroupLayout.ROW,
                    blocks=(
                        Sample.card(id="k2", width=2.0, align=BlockAlign.CENTER),
                        ParagraphBlock(id="p1", content=text("Wide column."), width=1.0),
                    ),
                ),
            )
        )


def render(blocks: BlockList, **kwargs: object) -> str:
    return str(
        BlockRenderer({str(MEDIA): URL, str(POSTER): POSTER_URL}, **kwargs).render_blocks(blocks)
    )


class TestMediaRendering:
    """Each media block renders its native element through the media registry."""

    def test_audio_renders_a_controls_player_with_its_title_and_transcript(self) -> None:
        markup = render(BlockList(root=(Sample.audio(),)))

        assert '<audio controls preload="metadata" src="/media/blocks/' in markup
        assert 'class="cms-media cms-media--audio"' in markup
        assert '<span class="cms-media-title">Theme song</span>' in markup
        assert 'class="cms-media-transcript">Spoken words.</p>' in markup
        assert 'aria-describedby="transcript-a1"' in markup
        assert "30 s" in markup

    def test_video_renders_a_poster_and_a_captions_track_when_resolved(self) -> None:
        markup = render(
            BlockList(root=(Sample.video(),)),
            caption_urls={"en": "/media/captions/en.vtt"},
        )

        assert '<video controls preload="metadata" src="/media/blocks/' in markup
        assert f'poster="{POSTER_URL}"' in markup
        assert (
            '<track kind="captions" default srclang="en" label="English" '
            'src="/media/captions/en.vtt">' in markup
        )

    def test_a_captions_track_is_never_a_broken_element(self) -> None:
        markup = render(BlockList(root=(Sample.video(),)))

        assert "<track" not in markup
        assert "<video controls" in markup

    def test_a_file_renders_a_download_card_with_type_and_size(self) -> None:
        markup = render(BlockList(root=(Sample.file(),)))

        assert 'class="cms-file-card"' in markup
        assert f'class="cms-file-download" href="{URL}" download' in markup
        assert '<p class="cms-file-meta">application/zip · 12.1 KB</p>' in markup
        assert "Everything in one archive." in markup

    def test_a_pdf_renders_a_same_origin_viewer_and_a_download_link(self) -> None:
        markup = render(BlockList(root=(Sample.document(),)))

        assert '<iframe class="cms-pdf" loading="lazy"' in markup
        assert f'src="{URL}"' in markup
        assert 'title="Manual — 3 pages"' in markup
        assert f'class="cms-document-download" href="{URL}" download' in markup
        assert '<span class="cms-file-meta">3 pages</span>' in markup

    def test_missing_media_falls_back_to_a_labelled_placeholder(self) -> None:
        blocks = BlockList(
            root=(
                Sample.audio(),
                Sample.video(),
                Sample.file(),
                Sample.document(),
            )
        )
        markup = str(BlockRenderer({}).render_blocks(blocks))

        for title in ("Theme song", "Walkthrough", "Release bundle", "Manual"):
            assert title in markup
        assert "<audio" not in markup
        assert "<video" not in markup
        assert "<iframe" not in markup
        assert 'href="/media/' not in markup

    def test_hostile_media_text_is_escaped(self) -> None:
        markup = render(
            BlockList(
                root=(
                    Sample.audio(transcript="</p><script>alert(1)</script>"),
                    Sample.file(display_name='Bundle "quote"'),
                )
            )
        )

        assert "&lt;/p&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in markup
        assert "<script>alert(1)</script>" not in markup
        assert 'Bundle "quote"' in markup


class TestChemistryRendering:
    """Reactions use mhchem; structures keep alt and source for the drawer."""

    def test_a_reaction_carries_the_mhchem_source_and_escaped_fallback(self) -> None:
        markup = render(BlockList(root=(Sample.reaction(),)))

        assert 'data-chem="2H2 + O2 -&gt; 2H2O"' in markup
        assert 'data-chem-kind="reaction"' in markup
        assert 'data-latex="\\ce{2H2 + O2 -&gt; 2H2O}"' in markup
        assert "<code>2H2 + O2 -&gt; 2H2O</code>" in markup
        assert "298 K" in markup
        # The server shows source, never a broken KaTeX rendering.
        assert "<math" not in markup

    def test_a_formula_uses_the_same_mhchem_path(self) -> None:
        markup = render(
            BlockList(root=(ChemistryBlock(id="c3", kind=ChemistryKind.FORMULA, source="H2O"),))
        )

        assert 'data-chem-kind="formula"' in markup
        assert 'data-latex="\\ce{H2O}"' in markup

    def test_a_structure_carries_alt_notation_and_source_but_no_svg(self) -> None:
        markup = render(BlockList(root=(Sample.structure(),)))

        assert 'class="cms-chemistry cms-chemistry--structure"' in markup
        assert 'data-chem-source="CC(=O)O"' in markup
        assert 'data-chem-notation="smiles"' in markup
        assert 'data-smiles-source="CC(=O)O"' in markup
        assert 'aria-label="Acetic acid, two carbon atoms"' in markup
        assert "Acetic acid, two carbon atoms" in markup
        assert "<code>smiles: CC(=O)O</code>" in markup
        assert "cms-chem-warning" not in markup
        assert "<svg" not in markup

    def test_a_structure_figure_uses_the_compound_name_as_its_caption(self) -> None:
        markup = render(BlockList(root=(Sample.structure(),)))

        assert "<figcaption>Acetic acid</figcaption>" in markup
        assert 'class="cms-chem-drawing" role="img"' in markup
        assert 'aria-label="Acetic acid, two carbon atoms"' in markup

    def test_a_hostile_structure_source_stays_text(self) -> None:
        markup = render(
            BlockList(
                root=(
                    Sample.structure(
                        source='"></div><script>alert(9)</script>',
                        alt='alt "quote" <script>alert(8)</script>',
                    ),
                )
            )
        )

        assert "<script" not in markup.lower()
        assert "&lt;script&gt;" in markup
        assert "aria-label=" in markup
        assert "&quot;quote&quot;" in markup

    def test_mhchem_is_vendored_offline_and_initialised_on_the_math_path(self) -> None:
        mhchem = VENDOR / "katex" / "mhchem.js"
        assert mhchem.is_file()
        assert mhchem.with_name("LICENSE").is_file()
        source = mhchem.read_text(encoding="utf-8")
        assert "import katex from './katex.js';" in source
        assert '"\\\\ce"' in source or "\\\\ce" in source

        script = (STATIC / "math-init.js").read_text(encoding="utf-8")
        assert 'import "./vendor/katex/mhchem.js";' in script
        assert 'import katex from "./vendor/katex/katex.js";' in script
        assert 'const SOURCE_ATTRIBUTE = "data-latex";' in script

    def test_smiles_drawer_is_vendored_offline_with_its_licence(self) -> None:
        bundle = VENDOR / "smiles-drawer" / "smiles-drawer.min.mjs"
        licence = bundle.with_name("LICENSE")
        assert bundle.is_file() and licence.is_file()
        text = bundle.read_text(encoding="utf-8")
        assert "SvgDrawer" in text
        assert "parse" in text

        script = (STATIC / "smiles-init.js").read_text(encoding="utf-8")
        assert 'from "./vendor/smiles-drawer/smiles-drawer.min.mjs"' in script
        assert "SmilesDrawer.parse" in script
        assert "SmilesDrawer.SvgDrawer" in script
        assert "markFailed" in script
        assert "textContent" in script


class TestLayoutRendering:
    """Group hints, the card's container context and table presentation."""

    def test_a_group_honours_a_childs_width_and_alignment(self) -> None:
        group = GroupBlock(
            id="g1",
            layout=GroupLayout.ROW,
            blocks=(
                Sample.card(id="k1", width=2.5, align=BlockAlign.END),
                ParagraphBlock(id="p1", content=text("Plain.")),
            ),
        )

        markup = render(BlockList(root=(group,)))

        assert 'class="cms-group cms-group--row"' in markup
        assert (
            'style="--cms-child-width: 2.5; --cms-child-span: 2; --cms-child-align: end"' in markup
        )
        # A child with no hint is not wrapped.
        assert markup.count("cms-group-item") == 1

    def test_a_card_is_bordered_inside_a_group_and_plain_at_the_top(self) -> None:
        card = Sample.card(id="k1")
        nested = render(
            BlockList(root=(GroupBlock(id="g1", layout=GroupLayout.ROW, blocks=(card,)),))
        )
        top = render(BlockList(root=(card,)))

        assert 'class="cms-card cms-card--bordered"' in nested
        assert 'class="cms-card cms-card--plain"' in top
        assert 'class="cms-card cms-card--bordered"' not in top

    def test_a_card_renders_its_eyebrow_title_body_image_and_link(self) -> None:
        markup = render(
            BlockList(
                root=(
                    Sample.card(
                        image_media_id=MEDIA,
                        image_alt="A chart",
                    ),
                )
            )
        )

        assert '<p class="cms-card-eyebrow">Pro</p>' in markup
        assert '<h3 class="cms-card-title">Team plan</h3>' in markup
        assert '<p class="cms-card-body">Everything in Basic, plus reviews.</p>' in markup
        assert 'class="cms-card-image" src="/media/blocks/' in markup
        assert 'alt="A chart"' in markup
        assert 'class="cms-card-action"' in markup
        assert 'href="https://example.test/pro"' in markup

    def test_a_table_honours_column_alignment_and_emphasis_rows(self) -> None:
        markup = render(BlockList(root=(Sample.everything().by_id("t1"),)))

        assert '<th scope="col" class="cms-align cms-align--start">Plan</th>' in markup
        assert '<th scope="col" class="cms-align cms-align--end">Price</th>' in markup
        assert '<tr class="cms-row cms-row--emphasis">' in markup
        assert "12" in markup


class TestAllowlist:
    """The widened vocabulary still admits only grammar-checked values."""

    def test_an_iframe_is_same_origin_only(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<iframe src="/media/blocks/x"></iframe>'
            '<iframe src="https://evil.test/x"></iframe>'
            '<iframe src="javascript:alert(1)"></iframe>'
            '<iframe src="//evil.test/x"></iframe>'
        )

        assert '<iframe src="/media/blocks/x">' in sanitized
        assert sanitized.count('src="') == 1
        assert "evil" not in sanitized
        assert "javascript" not in sanitized

    def test_media_urls_refuse_a_javascript_scheme(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<audio controls src="javascript:alert(1)"></audio>'
            '<video controls src="/media/blocks/x"></video>'
            '<source src="javascript:alert(2)">'
        )

        assert "javascript" not in sanitized
        assert "<audio controls></audio>" in sanitized
        assert '<video controls src="/media/blocks/x"></video>' in sanitized
        assert "<source>" in sanitized

    def test_only_the_container_custom_properties_survive_a_style(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<div style="--cms-child-width: 2; --cms-child-align: center">ok</div>'
            '<div style="background:url(javascript:alert(1))">bad</div>'
            '<div style="--cms-child-width: 2; background: red">bad</div>'
        )

        assert 'style="--cms-child-width: 2; --cms-child-align: center"' in sanitized
        assert "javascript" not in sanitized
        assert "background" not in sanitized

    def test_media_vocabularies_are_grammar_bounded(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<video controls preload="evil" src="/x"><track kind="evil" srclang="en_US"></video>'
            '<source type="not-a-mime" src="/x">'
        )

        assert 'preload="evil"' not in sanitized
        assert 'kind="evil"' not in sanitized
        assert 'srclang="en_US"' not in sanitized
        assert 'type="not-a-mime"' not in sanitized
        assert '<video controls src="/x"><track></video>' in sanitized
        assert '<source src="/x">' in sanitized
        assert 'type="not-a-mime"' not in sanitized

    def test_the_structure_attributes_are_grammar_bounded(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<div data-smiles-source="CC(=O)O" data-chem-notation="smiles">x</div>'
            '<figure data-chem="smiles: CC(=O)O">y</figure>'
        )

        assert 'data-smiles-source="CC(=O)O"' in sanitized
        assert 'data-chem-notation="smiles"' in sanitized
        assert 'data-chem="smiles: CC(=O)O"' in sanitized


ROUND_TRIP_FIELDS: tuple[str, ...] = (
    "block_id",
    "block_type",
    "block_parent",
    "block_text",
    "block_content",
    "block_layout",
    "block_level",
    "block_language",
    "block_display",
    "block_ordered",
    "block_items",
    "block_table_header",
    "block_table_rows",
    "block_table_column_align",
    "block_table_emphasis_rows",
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
)


class Form:
    """The repeated fields a no-JavaScript browser posts for a block tree."""

    @staticmethod
    def flatten(blocks: BlockList) -> list[tuple[Block, str, int]]:
        rows: list[tuple[Block, str, int]] = []

        def walk(children: tuple[Block, ...], parent: str, depth: int) -> None:
            for block in children:
                rows.append((block, parent, depth))
                if isinstance(block, GroupBlock):
                    walk(block.blocks, block.id, depth + 1)

        walk(blocks.root, "", 0)
        return rows

    @classmethod
    def of(cls, blocks: BlockList) -> dict[str, list[str]]:
        fields: dict[str, list[str]] = {name: [] for name in ROUND_TRIP_FIELDS}
        for block, parent, _depth in cls.flatten(blocks):
            payload = block.model_dump(mode="json")
            media_id = str(payload.get("media_id", ""))
            width = payload.get("width")
            align = payload.get("align")
            fields["block_id"].append(block.id)
            fields["block_type"].append(block.type)
            fields["block_parent"].append(parent)
            fields["block_text"].append(
                block.body_text
                if isinstance(block, CardBlock)
                else (block.plain_text if hasattr(block, "plain_text") else "")
            )
            fields["block_content"].append("")
            fields["block_layout"].append(
                block.layout.value if isinstance(block, GroupBlock) else ""
            )
            fields["block_level"].append(str(block.level) if hasattr(block, "level") else "")
            fields["block_language"].append(str(payload.get("language") or ""))
            fields["block_display"].append("1" if payload.get("display") else "")
            fields["block_ordered"].append("1" if payload.get("ordered") else "")
            fields["block_items"].append("\n".join(getattr(block, "items", ()) or ()))
            fields["block_table_header"].append(
                " | ".join(block.header) if isinstance(block, TableBlock) else ""
            )
            fields["block_table_rows"].append(
                "\n".join(" | ".join(row) for row in block.rows)
                if isinstance(block, TableBlock)
                else ""
            )
            fields["block_table_column_align"].append(
                ", ".join(align.value for align in block.column_align)
                if isinstance(block, TableBlock)
                else ""
            )
            fields["block_table_emphasis_rows"].append(
                ", ".join(str(index) for index in block.emphasis_rows)
                if isinstance(block, TableBlock)
                else ""
            )
            fields["block_media_id"].append(
                str(block.image_media_id)
                if isinstance(block, CardBlock) and block.image_media_id is not None
                else media_id
            )
            fields["block_alt"].append(
                str(block.image_alt or "")
                if isinstance(block, CardBlock)
                else str(payload.get("alt", ""))
            )
            fields["block_caption"].append(str(payload.get("caption") or ""))
            fields["block_decorative"].append("1" if payload.get("decorative") else "")
            fields["block_attribution"].append(str(payload.get("attribution") or ""))
            fields["block_url"].append(str(payload.get("url") or ""))
            fields["block_embed_title"].append(
                str(payload.get("title") or "") if block.type == "embed" else ""
            )
            fields["block_title"].append(
                block.title_text
                if isinstance(block, CardBlock)
                else str(getattr(block, "title", "") or "")
            )
            fields["block_display_name"].append(str(getattr(block, "display_name", "") or ""))
            fields["block_transcript"].append(str(getattr(block, "transcript", "") or ""))
            fields["block_duration"].append(
                str(payload["duration"]) if payload.get("duration") is not None else ""
            )
            fields["block_poster_media_id"].append(str(payload.get("poster_media_id") or ""))
            captions = payload.get("captions") or {}
            fields["block_captions_language"].append(str(captions.get("language", "")))
            fields["block_captions_label"].append(str(captions.get("label", "")))
            fields["block_mime_type"].append(str(payload.get("mime_type") or ""))
            fields["block_byte_size"].append(
                str(payload["byte_size"]) if payload.get("byte_size") is not None else ""
            )
            fields["block_page_count"].append(
                str(payload["page_count"]) if payload.get("page_count") is not None else ""
            )
            fields["block_description"].append(str(payload.get("description") or ""))
            fields["block_chem_kind"].append(
                str(payload.get("kind", "")) if isinstance(block, ChemistryBlock) else ""
            )
            fields["block_source"].append(block.source if isinstance(block, ChemistryBlock) else "")
            fields["block_notation"].append(str(payload.get("notation") or ""))
            fields["block_compound_name"].append(str(payload.get("compound_name") or ""))
            fields["block_conditions"].append(str(payload.get("conditions") or ""))
            fields["block_eyebrow"].append(
                (block.eyebrow or "") if isinstance(block, CardBlock) else ""
            )
            fields["block_link_url"].append(
                str(block.link_url)
                if isinstance(block, CardBlock) and block.link_url is not None
                else ""
            )
            fields["block_link_label"].append(
                (block.link_label or "") if isinstance(block, CardBlock) else ""
            )
            fields["block_width"].append("" if width is None else f"{width:g}")
            fields["block_align"].append(str(align) if align is not None else "")
        return fields


class TestEditorPaletteAndForms:
    """The palette offers every new kind and its typed form round-trips."""

    async def test_every_new_kind_has_a_palette_entry_template_and_form(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, Sample.everything())
                document_id = str(created["document"]["id"])
                page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())

        html = page.text
        assert page.status_code == 200
        for kind in ("audio", "video", "file", "document", "chemistry", "card"):
            assert f'data-block-template="{kind}"' in html
            assert f'<option value="{kind}">' in html
            assert f'data-insert-type="{kind}"' in html
        start = html.index('<form id="cms-editor-form"')
        form = html[start : html.index("</form>", start)]
        for name in ("block_title", "block_transcript", "block_notation", "block_link_url"):
            assert f'name="{name}"' in form
        assert '<datalist id="cms-media-ids">' in form
        assert "data-enhanced" not in html

    async def test_the_new_blocks_round_trip_through_the_multipart_form(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Sample.everything()
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = str(created["document"]["id"])
                data = {
                    "csrf_token": CSRF_ALICE,
                    "title": "Blocks",
                    "draft_revision": "",
                    "base_version_id": "",
                    **Form.of(blocks),
                }
                response = await client.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data=data,
                    cookies=shell.cookies(),
                )
                draft = await Editor.draft(shell, document_id)

        assert response.status_code == 303, response.text
        assert draft is not None
        assert draft.blocks == blocks

    async def test_a_palette_insert_builds_the_new_blocks_without_javascript(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, BlockList.empty())
                document_id = str(created["document"]["id"])
                blocks = BlockList.empty()
                revision: str = ""
                inserts = (
                    (
                        "audio",
                        {
                            "new_media_id": str(MEDIA),
                            "new_title": "Song",
                            "new_transcript": "Words",
                        },
                    ),
                    (
                        "video",
                        {
                            "new_media_id": str(MEDIA),
                            "new_title": "Walk",
                            "new_poster_media_id": str(POSTER),
                            "new_captions_language": "en",
                            "new_captions_label": "English",
                        },
                    ),
                    (
                        "file",
                        {
                            "new_media_id": str(MEDIA),
                            "new_display_name": "Bundle",
                            "new_mime_type": "application/zip",
                            "new_byte_size": "1234",
                        },
                    ),
                    (
                        "document",
                        {
                            "new_media_id": str(MEDIA),
                            "new_display_name": "Manual",
                            "new_page_count": "3",
                        },
                    ),
                    (
                        "chemistry",
                        {
                            "new_chem_kind": "structure",
                            "new_source": "CC(=O)O",
                            "new_notation": "smiles",
                            "new_alt": "Acetic acid",
                            "new_compound_name": "Acetic acid",
                        },
                    ),
                    (
                        "card",
                        {
                            "new_text": "Body",
                            "new_title": "Card title",
                            "new_eyebrow": "Pro",
                            "new_link_url": "https://example.test/pro",
                            "new_link_label": "Choose",
                        },
                    ),
                )
                for kind, fields in inserts:
                    response = await client.post(
                        f"{shell.base}/edit/{document_id}/autosave",
                        data={
                            "csrf_token": CSRF_ALICE,
                            "title": "Blocks",
                            "draft_revision": revision,
                            "base_version_id": "",
                            "operation": "insert",
                            "insert_position": "0",
                            "new_type": kind,
                            **Form.of(blocks),
                            **fields,
                        },
                        cookies=shell.cookies(),
                    )
                    assert response.status_code == 303, (kind, response.text)
                    draft = await Editor.draft(shell, document_id)
                    assert draft is not None
                    blocks = draft.blocks
                    revision = str(draft.revision)

        kinds = [block.type for block in blocks.blocks()]
        assert kinds == ["card", "chemistry", "document", "file", "video", "audio"]


class TestNoJavascriptInventory:
    """The no-JavaScript form posts the new typed fields and nothing else."""

    async def test_the_new_fields_are_all_in_the_form(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, Sample.everything())
                document_id = str(created["document"]["id"])
                page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())

        start = page.text.index('<form id="cms-editor-form"')
        form = page.text[start : page.text.index("</form>", start)]
        names = set(re.findall(r'name="([A-Za-z0-9_-]+)"', form))
        assert set(ROUND_TRIP_FIELDS) <= names
        for name in ("new_title", "new_source", "new_notation", "new_link_url"):
            assert name in names


class TestPageRendering:
    """The reading page really shows each new block and loads its modules."""

    async def test_the_reading_page_renders_every_new_block(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Sample.everything()
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = str(created["document"]["id"])
                page = await client.get(
                    f"{shell.base}/documents/{document_id}", cookies=shell.cookies()
                )

        html = page.text
        assert page.status_code == 200
        content = html[html.index('<div class="cms-content">') : html.index("</article>")]
        assert '<audio controls preload="metadata" src="/media/blocks/' in content
        assert '<video controls preload="metadata" src="/media/blocks/' in content
        assert 'class="cms-file-card"' in content
        assert '<iframe class="cms-pdf"' in content
        assert 'data-chem-kind="reaction"' in content
        assert 'data-chem-kind="structure"' in content
        assert 'class="cms-card cms-card--plain"' in content
        assert 'class="cms-card cms-card--bordered"' in content
        assert 'class="cms-group cms-group--row"' in content
        assert (
            'style="--cms-child-width: 2; --cms-child-span: 2; --cms-child-align: center"'
            in content
        )
        assert '<tr class="cms-row cms-row--emphasis">' in content
        assert "cms-align--end" in content
        # Modules are loaded only for the blocks that need them.
        head = html[: html.index("</head>")]
        assert "math-init.js" in head
        assert "smiles-init.js" in head

    async def test_a_page_with_only_a_structure_loads_no_katex(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=(Sample.structure(),))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = str(created["document"]["id"])
                page = await client.get(
                    f"{shell.base}/documents/{document_id}", cookies=shell.cookies()
                )
                bundles = [
                    "smiles-init.js",
                    "vendor/smiles-drawer/smiles-drawer.min.mjs",
                ]
                for bundle in bundles:
                    asset = await client.get(f"{shell.base}/web-assets/{bundle}")
                    assert asset.status_code == 200, bundle
                    assert asset.content, bundle

        head = page.text[: page.text.index("</head>")]
        assert "smiles-init.js" in head
        assert "math-init.js" not in head
        assert "katex" not in head


class TestRightToLeft:
    """Arabic pages mirror and translate the new vocabulary."""

    async def test_the_arabic_editor_and_reading_page_are_right_to_left(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Sample.everything()
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = str(created["document"]["id"])
                editor = await client.get(
                    f"{shell.base}/edit/{document_id}",
                    cookies={**shell.cookies(), "RHOSOCIAL_LOCALE": "ar"},
                )
                reading = await client.get(
                    f"{shell.base}/documents/{document_id}",
                    cookies={**shell.cookies(), "RHOSOCIAL_LOCALE": "ar"},
                )

        assert 'lang="ar" dir="rtl"' in editor.text
        assert "كيمياء" in editor.text
        assert "بطاقة" in editor.text
        assert "بنية" in editor.text
        assert 'lang="ar" dir="rtl"' in reading.text
        assert "cms-card" in reading.text
        for sheet in (CONTENT_CSS, CMS_CSS):
            text = sheet.read_text(encoding="utf-8")
            for physical in (
                "margin-left",
                "margin-right",
                "padding-left",
                "padding-right",
                "text-align: left",
                "text-align: right",
            ):
                assert physical not in text, (sheet.name, physical)


class TestFeedPresentation:
    """A feed links and shows source; it never embeds a player or a frame."""

    ABSOLUTE = {
        str(MEDIA): "https://media.example.test/assets/audio.mp3",
        str(POSTER): "https://media.example.test/assets/poster.png",
    }

    def test_feed_mode_links_media_and_keeps_chemistry_as_source(self) -> None:
        markup = str(
            BlockRenderer(self.ABSOLUTE, presentation=BlockRenderer.FEED).render_blocks(
                Sample.everything()
            )
        )

        for forbidden in (
            "<audio",
            "<video",
            "<track",
            "<iframe",
            "<script",
            "<svg",
            "data-smiles-source",
            "data-latex",
            "--cms-child-width",
            "cms-row--emphasis",
            "cms-card--bordered",
        ):
            assert forbidden not in markup, forbidden
        assert (
            '<a href="https://media.example.test/assets/audio.mp3" rel="noopener noreferrer">'
            "Theme song</a>" in markup
        )
        assert (
            '<img class="cms-media-poster" '
            'src="https://media.example.test/assets/poster.png"' in markup
        )
        assert (
            '<a href="https://media.example.test/assets/audio.mp3" '
            'rel="noopener noreferrer">Release bundle</a>' in markup
        )
        assert "Manual" in markup
        assert "<code>2H2 + O2 -&gt; 2H2O</code>" in markup
        assert "Acetic acid" in markup
        assert "<code>smiles: CC(=O)O</code>" in markup
        assert "Acetic acid, two carbon atoms" in markup
        assert '<p class="cms-card-title">Team plan</p>' in markup
        assert "Everything in Basic, plus reviews." in markup
        assert '<a href="https://example.test/pro"' in markup
        assert 'class="cms-align cms-align--end"' in markup
        assert "cms-align--start" in markup

    def test_page_and_feed_disagree_on_embedding(self) -> None:
        page = render(BlockList(root=(Sample.audio(), Sample.video(), Sample.document())))
        feed = str(
            BlockRenderer(self.ABSOLUTE, presentation=BlockRenderer.FEED).render_blocks(
                BlockList(root=(Sample.audio(), Sample.video(), Sample.document()))
            )
        )

        assert "<audio controls" in page
        assert "<video controls" in page
        assert '<iframe class="cms-pdf"' in page
        assert "<audio" not in feed
        assert "<video" not in feed
        assert "<iframe" not in feed
        assert "Theme song" in feed and "Manual" in feed

    def test_an_unknown_presentation_is_refused(self) -> None:
        with pytest.raises(ValueError, match="presentation"):
            BlockRenderer(presentation="reader")

    def test_the_feed_adapter_uses_the_feed_presentation(self) -> None:
        entry = FeedEntry(
            document_id=UUID("018f4a1e-0000-7000-8000-000000000401"),
            version_id=UUID("018f4a1e-0000-7000-8000-000000000402"),
            title="New blocks",
            link="https://cms.example.test/documents/new-blocks",
            author="Ada Lovelace",
            published=datetime(2026, 12, 20, 8, 0, tzinfo=UTC),
            updated=datetime(2026, 12, 21, 9, 30, tzinfo=UTC),
            blocks=Sample.everything(),
            media_urls={key: HttpUrl(url) for key, url in self.ABSOLUTE.items()},
        )
        channel = FeedChannel(
            title="Feed",
            link="https://cms.example.test/",
            feed_url="https://cms.example.test/feed",
            entries=(entry,),
        )
        xml = FeedRenderer(mode=FeedMode.FULL, media=FeedMediaMode.INLINE).render(channel)
        content = ET.fromstring(xml).findtext(
            "channel/item/{http://purl.org/rss/1.0/modules/content/}encoded"
        )

        assert content is not None
        for forbidden in ("<audio", "<video", "<track", "<iframe", "<script", "<svg"):
            assert forbidden not in content, forbidden
        assert "https://media.example.test/assets/audio.mp3" in content
        assert "2H2 + O2 -&gt; 2H2O" in content
        assert "<code>smiles: CC(=O)O</code>" in content
        assert "Acetic acid, two carbon atoms" in content
        assert '<a href="https://example.test/pro"' in content


class TestSizing:
    """The drawing and the PDF viewer are bounded, not allowed to balloon."""

    def test_the_smiles_drawer_uses_modest_dimensions(self) -> None:
        script = (STATIC / "smiles-init.js").read_text(encoding="utf-8")

        assert "width: 320" in script
        assert "height: 220" in script
        assert "fontSizeLarge: 9" in script
        assert "fontSizeSmall: 6" in script

    def test_the_generated_svg_is_constrained_by_the_content_sheet(self) -> None:
        sheet = CONTENT_CSS.read_text(encoding="utf-8")

        assert ".cms-content .cms-chem-svg" in sheet
        assert "max-inline-size: 100%" in sheet
        assert "max-block-size: 22rem" in sheet
        assert "margin-inline: auto" in sheet
        assert "block-size: auto" in sheet
        assert "justify-content: center" in sheet

    def test_the_pdf_viewer_is_bounded_and_the_link_gets_its_own_line(self) -> None:
        sheet = CONTENT_CSS.read_text(encoding="utf-8")

        assert "block-size: clamp(20rem, 70vh, 48rem)" in sheet
        assert "min-block-size: 20rem" in sheet
        assert "max-block-size: 48rem" in sheet
        assert "flex-direction: column" in sheet

    def test_the_players_stay_inside_the_article_column(self) -> None:
        sheet = CONTENT_CSS.read_text(encoding="utf-8")

        assert "min-inline-size: 0" in sheet
        assert "max-inline-size: 100%" in sheet
        assert "max-block-size: 70vh" in sheet
        assert "object-fit: contain" in sheet

    def test_every_new_label_is_in_all_ten_catalogues(self) -> None:
        keys = (
            "web.blocks.type_audio",
            "web.blocks.type_video",
            "web.blocks.type_file",
            "web.blocks.type_document",
            "web.blocks.type_chemistry",
            "web.blocks.type_card",
            "web.blocks.transcript",
            "web.blocks.structure_notation",
            "web.blocks.compound_name",
            "web.blocks.card_link_label",
            "web.blocks.align_center",
        )
        for locale in ("en", "zh_CN", "ar", "fr", "ru", "es", "de", "ja", "pt", "ko"):
            source = (LOCALES / locale / "LC_MESSAGES/messages.po").read_text(encoding="utf-8")
            for key in keys:
                assert f'msgid "{key}"' in source, (locale, key)
