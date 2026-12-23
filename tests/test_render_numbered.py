# tests/test_render_numbered.py
"""Numbered HTML projection: anchors, captions, references and the allowlist.

No database and no HTTP: block sequences and their two-pass plan go in, one
allowlisted HTML fragment comes out. The unnumbered projection is asserted
byte for byte, because numbering must be purely additive.
"""

from uuid import UUID

import pytest

from rhosocial.cms.adapters.web.render import BlockRenderer, HtmlAllowlist
from rhosocial.cms.domain.blocks import (
    Block,
    BlockList,
    CodeBlock,
    DividerBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    ParagraphBlock,
    QuoteBlock,
    TableBlock,
)
from rhosocial.cms.domain.inline import (
    EmphasisNode,
    FootnoteRefNode,
    InlineNode,
    ReferenceNode,
    TextNode,
)
from rhosocial.cms.domain.numbering import (
    NumberingPlan,
    ReferenceResolution,
)
from rhosocial.cms.domain.sections import SectionTree


class Sample:
    """Deterministic blocks and the two-pass plan over them."""

    MEDIA = UUID("018f4a1e-0000-7000-8000-000000000301")
    MEDIA_URLS = {str(MEDIA): "/media/blocks/figure.png"}

    @staticmethod
    def heading(
        block_id: str,
        level: int = 1,
        text: str = "Heading",
        name: str | None = None,
    ) -> HeadingBlock:
        return HeadingBlock(id=block_id, level=level, name=name, content=(TextNode(text=text),))

    @staticmethod
    def paragraph(
        block_id: str,
        nodes: tuple[InlineNode, ...] = (),
        name: str | None = None,
    ) -> ParagraphBlock:
        content: tuple[InlineNode, ...] = nodes or (TextNode(text="Prose."),)
        return ParagraphBlock(id=block_id, name=name, content=content)

    @staticmethod
    def image(
        block_id: str,
        caption: str | None = None,
        name: str | None = None,
    ) -> ImageBlock:
        return ImageBlock(
            id=block_id,
            name=name,
            media_id=Sample.MEDIA,
            alt="Diagram",
            caption=caption,
        )

    @staticmethod
    def table(block_id: str, name: str | None = None) -> TableBlock:
        return TableBlock(id=block_id, name=name, header=("Name",), rows=(("Ada",),))

    @staticmethod
    def latex(block_id: str, name: str | None = None) -> LatexBlock:
        return LatexBlock(id=block_id, name=name, content=(TextNode(text="x = 1"),))

    @classmethod
    def document(cls) -> tuple[Block, ...]:
        """Every numbered kind, a named and an unnamed block, one footnote."""
        return (
            cls.heading("h1", 1, "One", "one"),
            cls.paragraph("p1"),
            cls.heading("h2", 2, "One Two", "one-two"),
            cls.image("fig1", "Authored caption", "figure-one"),
            cls.image("fig2"),
            cls.table("tab1", "table-one"),
            cls.latex("eq1", "equation-one"),
            cls.latex("eq2"),
            cls.paragraph(
                "p2",
                (ReferenceNode(target="fig1"), ReferenceNode(target="missing")),
            ),
            cls.paragraph("p3", (FootnoteRefNode(target="note-1"),)),
            cls.paragraph("note1", name="note-1"),
        )

    @classmethod
    def numbered(cls) -> tuple[BlockList, NumberingPlan, ReferenceResolution]:
        """The document with pass one and pass two already computed."""
        blocks = cls.document()
        plan = NumberingPlan.build(blocks)
        return BlockList(root=blocks), plan, ReferenceResolution.resolve(blocks, plan)


class TestUnnumberedOutput:
    """Without a plan the projection is exactly what it was before."""

    def test_the_unnumbered_projection_is_byte_identical(self) -> None:
        blocks = BlockList(
            root=(
                Sample.heading("h1", 1, "One"),
                Sample.image("fig1", "Authored caption"),
                Sample.table("tab1"),
                Sample.latex("eq1"),
                Sample.paragraph("p1", (ReferenceNode(target="fig1"),)),
            )
        )

        rendered = BlockRenderer(Sample.MEDIA_URLS).render_blocks(blocks)

        assert rendered == (
            "<h1>One</h1>"
            '<figure class="cms-figure"><img src="/media/blocks/figure.png" alt="Diagram" '
            'loading="lazy"><figcaption>Authored caption</figcaption></figure>'
            '<table class="cms-table"><thead><tr><th scope="col">Name</th></tr></thead>'
            "<tbody><tr><td>Ada</td></tr></tbody></table>"
            '<div class="cms-latex"><span class="cms-math" data-latex="x = 1">'
            '<math display="inline"><mrow><mi>x</mi><mo>=</mo><mn>1</mn></mrow></math>'
            "</span></div>"
            '<p><span class="cms-reference">@fig1</span></p>'
        )

    def test_no_anchor_or_number_is_emitted_without_a_plan(self) -> None:
        blocks, _, _ = Sample.numbered()

        rendered = BlockRenderer(Sample.MEDIA_URLS).render_blocks(blocks)

        assert "id=" not in rendered
        assert "cms-section-number" not in rendered
        assert "cms-formula-number" not in rendered
        assert "<caption>" not in rendered

    def test_references_without_a_plan_are_refused(self) -> None:
        with pytest.raises(ValueError):
            BlockRenderer(Sample.MEDIA_URLS, references=ReferenceResolution())


class TestNumberedProjection:
    """With a plan every numbered kind shows its number and anchor."""

    def render(self) -> str:
        blocks, plan, references = Sample.numbered()
        renderer = BlockRenderer(Sample.MEDIA_URLS, plan, references)
        return str(renderer.render_blocks(blocks))

    def test_headings_gain_an_anchor_and_a_visible_number(self) -> None:
        rendered = self.render()

        assert '<h1 id="block-h1"><span class="cms-section-number">1</span> One</h1>' in rendered
        assert (
            '<h2 id="block-h2"><span class="cms-section-number">1.1</span> One Two</h2>' in rendered
        )

    def test_figures_keep_the_authored_caption_after_the_number(self) -> None:
        rendered = self.render()

        assert '<figure id="block-fig1" class="cms-figure">' in rendered
        assert "<figcaption>Figure 1: Authored caption</figcaption>" in rendered
        assert "<figcaption>Figure 2</figcaption>" in rendered

    def test_a_table_gets_a_caption(self) -> None:
        rendered = self.render()

        assert '<table id="block-tab1" class="cms-table"><caption>Table 1</caption>' in rendered

    def test_only_named_formulas_are_numbered(self) -> None:
        rendered = self.render()

        assert (
            '<div id="block-eq1" class="cms-latex"><span class="cms-math" data-latex="x = 1">'
            '<math display="inline"><mrow><mi>x</mi><mo>=</mo><mn>1</mn></mrow></math>'
            '</span><span class="cms-formula-number">(1)</span></div>'
        ) in rendered
        assert (
            '<div class="cms-latex"><span class="cms-math" data-latex="x = 1">'
            '<math display="inline"><mrow><mi>x</mi><mo>=</mo><mn>1</mn></mrow></math>'
            "</span></div>"
        ) in rendered

    def test_a_reference_links_to_the_target_anchor_with_its_number(self) -> None:
        rendered = self.render()

        assert '<a class="cms-reference" href="#block-fig1">Figure 1</a>' in rendered

    def test_an_unresolved_reference_is_a_marked_span_not_a_failure(self) -> None:
        rendered = self.render()

        assert '<span class="cms-reference cms-reference--unresolved">@missing</span>' in rendered

    def test_a_footnote_reference_links_to_its_block(self) -> None:
        rendered = self.render()

        assert '<a class="cms-footnote-ref" href="#block-note1">[^1]</a>' in rendered
        assert '<p id="block-note1">Prose.</p>' in rendered

    def test_a_reference_inside_emphasis_is_still_resolved(self) -> None:
        blocks = (
            Sample.image("fig1"),
            Sample.paragraph(
                "p1",
                (EmphasisNode(children=(ReferenceNode(target="fig1"),)),),
            ),
        )
        plan = NumberingPlan.build(blocks)
        references = ReferenceResolution.resolve(blocks, plan)

        rendered = BlockRenderer(Sample.MEDIA_URLS, plan, references).render_blocks(
            BlockList(root=blocks)
        )

        assert '<em><a class="cms-reference" href="#block-fig1">Figure 1</a></em>' in rendered

    def test_a_reference_by_name_resolves_like_its_id(self) -> None:
        blocks = (
            Sample.image("fig1", name="figure-one"),
            Sample.paragraph("p1", (ReferenceNode(target="figure-one"),)),
        )
        plan = NumberingPlan.build(blocks)
        references = ReferenceResolution.resolve(blocks, plan)

        rendered = BlockRenderer(Sample.MEDIA_URLS, plan, references).render_blocks(
            BlockList(root=blocks)
        )

        assert '<a class="cms-reference" href="#block-fig1">Figure 1</a>' in rendered


class TestSectionScopedRendering:
    """One section's range renders alone, keeping document-level numbers."""

    def blocks(self) -> BlockList:
        return BlockList(
            root=(
                Sample.heading("h1", 1, "One", "one"),
                Sample.paragraph("p1", (TextNode(text="In one."),)),
                Sample.heading("h2", 2, "One Two", "one-two"),
                Sample.paragraph("p2", (TextNode(text="In one two."),)),
                Sample.heading("h3", 1, "Two", "two"),
                Sample.paragraph("p3", (TextNode(text="In two."),)),
            )
        )

    def test_only_the_section_range_is_rendered(self) -> None:
        blocks = self.blocks()
        tree = SectionTree.build(blocks)

        rendered = BlockRenderer().render_section(blocks, tree, "one-two")

        assert "<h2>One Two</h2>" in rendered
        assert "In one two." in rendered
        assert "In one." not in rendered
        assert "In two." not in rendered

    def test_the_section_keeps_its_document_number(self) -> None:
        blocks = self.blocks()
        tree = SectionTree.build(blocks)
        plan = NumberingPlan.build(blocks)
        references = ReferenceResolution.resolve(blocks, plan)

        rendered = BlockRenderer(numbering=plan, references=references).render_section(
            blocks, tree, "one-two"
        )

        assert (
            '<h2 id="block-h2"><span class="cms-section-number">1.1</span> One Two</h2>' in rendered
        )

    def test_a_tree_from_another_sequence_is_refused(self) -> None:
        blocks = self.blocks()
        other = SectionTree.build((Sample.heading("h9", 1),))

        with pytest.raises(ValueError):
            BlockRenderer().render_section(blocks, other, "h9")


class TestAllowlist:
    """Anchors and captions are allowed narrowly, never globally."""

    def test_only_well_formed_block_ids_survive_on_anchor_tags(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<h2 id="block-h1" class="title">ok</h2>'
            '<div id="block-fig1">fine</div>'
            '<h2 id="block-">empty</h2>'
            '<h2 id="other-h1">wrong prefix</h2>'
            '<h2 id="block-h1&quot; onmouseover=&quot;steal()">hostile</h2>'
        )

        assert 'id="block-h1"' in sanitized
        assert 'id="block-fig1"' in sanitized
        assert 'id="block-"' not in sanitized
        assert 'id="other-h1"' not in sanitized
        assert "onmouseover" not in sanitized

    def test_an_id_is_stripped_from_a_tag_numbering_never_anchors(self) -> None:
        sanitized = HtmlAllowlist.sanitize('<span id="block-h1">x</span>')

        assert sanitized == "<span>x</span>"

    def test_a_caption_survives_only_inside_a_table(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            "<table><caption>Table 1</caption><tbody><tr><td>x</td></tr></tbody></table>"
            "<caption>loose</caption>"
        )

        assert "<caption>Table 1</caption>" in sanitized
        assert sanitized.count("<caption>") == 1
        assert "loose" in sanitized


class TestEveryAnchor:
    """The narration anchor mode, and the default it must not disturb."""

    @staticmethod
    def blocks() -> BlockList:
        return BlockList(
            root=(
                ParagraphBlock(id="p1", content=(TextNode(text="Prose."),)),
                ListBlock(id="l1", items=("one", "two")),
                QuoteBlock(id="q1", content=(TextNode(text="Quoted."),)),
                CodeBlock(id="c1", content=(TextNode(text="print(1)"),)),
                DividerBlock(id="d1"),
            )
        )

    def test_every_wrapper_gets_an_anchor_when_asked(self) -> None:
        rendered = str(BlockRenderer(anchors="every").render_blocks(self.blocks()))

        for block_id in ("p1", "l1", "q1", "c1", "d1"):
            assert f'id="block-{block_id}"' in rendered, block_id

    def test_the_default_anchors_nothing_unnumbered(self) -> None:
        rendered = str(BlockRenderer().render_blocks(self.blocks()))

        assert 'id="block-' not in rendered

    def test_an_unknown_anchor_mode_is_refused(self) -> None:
        with pytest.raises(ValueError, match="anchor mode"):
            BlockRenderer(anchors="all")
