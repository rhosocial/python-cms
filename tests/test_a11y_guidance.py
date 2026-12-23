# tests/test_a11y_guidance.py
"""The authored accessibility fields in the HTML projection.

No database and no HTTP: blocks and their two-pass plan go in, one allowlisted
fragment comes out. Each test asserts the attribute or node the design names,
and that an unset field changes nothing.
"""

from __future__ import annotations

from uuid import UUID

from rhosocial.cms.adapters.web.render import BlockRenderer
from rhosocial.cms.domain.blocks import (
    AudioBlock,
    BlockList,
    CaptionTrack,
    ChemistryBlock,
    DocumentBlock,
    ImageBlock,
    LatexBlock,
    MermaidBlock,
    TableBlock,
    TextNode,
    VideoBlock,
)
from rhosocial.cms.domain.numbering import NumberingPlan, ReferenceResolution

MEDIA = UUID("018f4a1e-0000-7000-8000-000000000301")
CAPTIONS = UUID("018f4a1e-0000-7000-8000-000000000302")
URLS = {
    str(MEDIA): "/media/blocks/asset",
    str(CAPTIONS): "/media/blocks/captions.vtt",
}


def render(blocks: BlockList, urls: dict[str, str] | None = None) -> str:
    plan = NumberingPlan.build(blocks)
    references = ReferenceResolution()
    renderer = BlockRenderer(
        urls if urls is not None else URLS,
        plan,
        references,
        caption_urls={},
    )
    return str(renderer.render_blocks(blocks))


def text(value: str) -> tuple[TextNode, ...]:
    return (TextNode(text=value),)


class TestFormula:
    def test_speech_reaches_the_math_and_its_wrapper(self) -> None:
        block = LatexBlock(
            id="m-1",
            name="radical-tower",
            display=True,
            speech="K zero is contained in K one",
            content=text("K_0 \\subset K_1"),
        )
        rendered = render(BlockList(root=(block,)))
        assert 'alttext="K zero is contained in K one"' in rendered
        assert 'role="math" aria-label="K zero is contained in K one"' in rendered

    def test_without_speech_the_formula_is_unchanged(self) -> None:
        block = LatexBlock(id="m-1", name="radical-tower", content=text("x^2"))
        rendered = render(BlockList(root=(block,)))
        assert "alttext" not in rendered
        assert 'role="math"' not in rendered


class TestChemistry:
    def test_a_reaction_prefers_its_speech(self) -> None:
        block = ChemistryBlock(
            id="c-1",
            kind="reaction",
            source="2H2 + O2 -> 2H2O",
            speech="Hydrogen and oxygen give water",
        )
        rendered = render(BlockList(root=(block,)))
        assert 'aria-label="Hydrogen and oxygen give water"' in rendered

    def test_a_reaction_without_speech_keeps_its_generated_label(self) -> None:
        block = ChemistryBlock(id="c-1", kind="reaction", source="2H2 + O2 -> 2H2O")
        rendered = render(BlockList(root=(block,)))
        assert 'aria-label="Chemical reaction: 2H2 + O2 -&gt; 2H2O"' in rendered

    def test_a_structure_prefers_speech_over_alt(self) -> None:
        block = ChemistryBlock(
            id="c-1",
            kind="structure",
            source="CCO",
            notation="smiles",
            alt="Ethanol",
            speech="Ethanol: two carbons and one hydroxyl group",
        )
        rendered = render(BlockList(root=(block,)))
        assert 'aria-label="Ethanol: two carbons and one hydroxyl group"' in rendered
        assert 'aria-label="Ethanol"' not in rendered


class TestTable:
    def test_speech_is_a_hidden_summary_the_table_describes_itself_with(self) -> None:
        block = TableBlock(
            id="t-1",
            header=("A", "B"),
            rows=(("1", "2"),),
            speech="Two columns, one row of values",
        )
        rendered = render(BlockList(root=(block,)))
        assert 'aria-describedby="narration-t-1"' in rendered
        assert (
            '<p id="narration-t-1" class="sr-only">Two columns, one row of values</p>' in rendered
        )

    def test_description_is_a_visible_paragraph(self) -> None:
        block = TableBlock(
            id="t-1",
            header=("A",),
            rows=(("1",),),
            description="Every value is a lower bound.",
        )
        rendered = render(BlockList(root=(block,)))
        assert (
            '<p id="description-t-1" class="cms-block-description">'
            "Every value is a lower bound.</p>" in rendered
        )

    def test_an_alternative_resolves_to_a_numbered_block(self) -> None:
        target = TableBlock(id="t-1", header=("A",), rows=(("1",),), caption="Values")
        source = ImageBlock(
            id="i-1",
            media_id=MEDIA,
            alt="A bar chart",
            alternative_id="t-1",
        )
        rendered = render(BlockList(root=(source, target)))
        assert '<a class="cms-reference" href="#block-t-1">Table 1</a>' in rendered

    def test_an_unresolved_alternative_is_marked_not_linked(self) -> None:
        source = ImageBlock(
            id="i-1",
            media_id=MEDIA,
            alt="A bar chart",
            alternative_id="elsewhere",
        )
        rendered = render(BlockList(root=(source,)))
        assert 'href="#block-elsewhere"' not in rendered
        assert '<span class="cms-reference cms-reference--unresolved">@elsewhere</span>' in rendered


class TestDiagram:
    def test_description_and_alternative_follow_the_diagram(self) -> None:
        target = TableBlock(id="t-1", header=("A",), rows=(("1",),), caption="Values")
        diagram = MermaidBlock(
            id="mm-1",
            description="A flows to B, then to C.",
            alternative_id="t-1",
            content=text("graph TD; A-->B; B-->C"),
        )
        rendered = render(BlockList(root=(diagram, target)))
        assert "A flows to B, then to C." in rendered
        assert 'href="#block-t-1"' in rendered


class TestMedia:
    def test_audio_transcript_is_linked_from_the_player(self) -> None:
        block = AudioBlock(
            id="a-1",
            media_id=MEDIA,
            title="Interview",
            transcript="The whole conversation.",
        )
        rendered = render(BlockList(root=(block,)))
        assert 'aria-describedby="transcript-a-1"' in rendered
        assert (
            '<p id="transcript-a-1" class="cms-media-transcript">The whole conversation.</p>'
            in rendered
        )

    def test_audio_without_transcript_has_no_describedby(self) -> None:
        block = AudioBlock(id="a-1", media_id=MEDIA, title="Interview")
        rendered = render(BlockList(root=(block,)))
        assert "aria-describedby" not in rendered

    def test_a_captions_media_id_renders_the_track(self) -> None:
        block = VideoBlock(
            id="v-1",
            media_id=MEDIA,
            title="Demo",
            captions=CaptionTrack(language="en", label="English", media_id=CAPTIONS),
        )
        rendered = render(BlockList(root=(block,)))
        assert '<track kind="captions" default' in rendered
        assert 'src="/media/blocks/captions.vtt"' in rendered

    def test_a_caption_without_a_file_renders_no_track(self) -> None:
        block = VideoBlock(
            id="v-1",
            media_id=MEDIA,
            title="Demo",
            captions=CaptionTrack(language="en", label="English"),
        )
        rendered = render(BlockList(root=(block,)))
        assert "<track" not in rendered

    def test_the_language_map_stays_a_seam(self) -> None:
        block = VideoBlock(
            id="v-1",
            media_id=MEDIA,
            title="Demo",
            captions=CaptionTrack(language="en", label="English"),
        )
        plan = NumberingPlan.build(BlockList(root=(block,)))
        renderer = BlockRenderer(
            URLS,
            plan,
            ReferenceResolution(),
            caption_urls={"en": "/media/blocks/legacy.vtt"},
        )
        assert 'src="/media/blocks/legacy.vtt"' in str(
            renderer.render_blocks(BlockList(root=(block,)))
        )

    def test_pdf_description_describes_the_frame(self) -> None:
        block = DocumentBlock(
            id="d-1",
            media_id=MEDIA,
            display_name="Report.pdf",
            page_count=12,
            description="The quarterly report.",
        )
        rendered = render(BlockList(root=(block,)))
        assert 'aria-describedby="description-d-1"' in rendered
        assert "Report.pdf" in rendered
        assert "12 pages" in rendered
        assert "The quarterly report." in rendered


class Nothing:
    """A block with no guidance fields renders exactly as before."""

    def test_a_plain_table_has_no_guidance_nodes(self) -> None:
        block = TableBlock(id="t-1", header=("A",), rows=(("1",),))
        rendered = render(BlockList(root=(block,)))
        assert "cms-block-description" not in rendered
        assert "cms-alternative" not in rendered
        assert "narration-" not in rendered
