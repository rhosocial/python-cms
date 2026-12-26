# tests/test_narration.py
"""The spoken projection of a version: per-family defaults, spans and budget.

No database and no HTTP: real blocks go in through the domain model, and a
frozen :class:`NarrationPlan` comes out. The span invariants are asserted on
every plan the helpers build, so a wrong offset cannot pass unnoticed in a
family-specific test.
"""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

import pytest
from pydantic import ValidationError

from rhosocial.cms.domain.blocks import (
    AudioBlock,
    Block,
    BlockList,
    CardBlock,
    ChemistryBlock,
    CodeBlock,
    DividerBlock,
    DocumentBlock,
    EmbedBlock,
    FileBlock,
    GroupBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    MarkdownBlock,
    MermaidBlock,
    ParagraphBlock,
    QuoteBlock,
    TableBlock,
    VideoBlock,
)
from rhosocial.cms.domain.documents import Locale
from rhosocial.cms.domain.inline import (
    FootnoteRefNode,
    InlineNode,
    MathNode,
    ReferenceNode,
    TextNode,
)
from rhosocial.cms.domain.narration import (
    NarrationPlan,
    SegmentSource,
    SpeechKind,
    SpeechPause,
    SpeechSegment,
    SpeechText,
)
from rhosocial.cms.domain.numbering import NumberingPlan, NumberLabels

MEDIA = UUID("018f4a1e-0000-7000-8000-000000000301")


def node(text: str) -> TextNode:
    return TextNode(text=text)


def paragraph(
    block_id: str = "p-1",
    text: str = "Prose.",
    nodes: tuple[InlineNode, ...] | None = None,
) -> ParagraphBlock:
    return ParagraphBlock(id=block_id, content=nodes if nodes is not None else (node(text),))


def heading(block_id: str, level: int = 2, text: str = "Details") -> HeadingBlock:
    return HeadingBlock(id=block_id, level=level, content=(node(text),))


def narration(
    *blocks: Block,
    language: str = "en",
    overrides: Mapping[str, str] | None = None,
    limit: int = NarrationPlan.MAX_CHARS,
    numbering: NumberingPlan | None = None,
) -> NarrationPlan:
    sequence = tuple(BlockList(root=tuple(blocks)).walk())
    plan = numbering if numbering is not None else NumberingPlan.build(sequence)
    result = NarrationPlan.build(
        sequence,
        plan,
        NumberLabels(language),
        language=language,
        overrides=overrides,
        limit=limit,
    )
    assert result.text() == NarrationPlan.SEPARATOR.join(
        segment.text for segment in result.segments
    )
    assert result.total_chars == sum(len(segment.text) for segment in result.segments)
    cursor = 0
    for segment in result.segments:
        assert segment.start == cursor
        assert result.text()[segment.start : segment.end] == segment.text
        cursor = segment.end + len(NarrationPlan.SEPARATOR)
    return result


def kinds(plan: NarrationPlan) -> list[SpeechKind]:
    return [segment.kind for segment in plan.segments]


class TestProse:
    def test_a_paragraph_speaks_its_text(self) -> None:
        plan = narration(paragraph(text="A short story."))
        (segment,) = plan.segments
        assert segment.text == "A short story."
        assert segment.kind is SpeechKind.PROSE
        assert segment.pause_after is SpeechPause.SHORT
        assert segment.source is SegmentSource.AUTHORED
        assert segment.block_id == "p-1"

    def test_emphasis_and_links_flatten_to_their_children(self) -> None:
        from rhosocial.cms.domain.inline import LinkNode, StrongNode

        content = (
            StrongNode(children=(node("Bold"),)),
            node(" and "),
            LinkNode(href="https://example.com", children=(node("a link"),)),
        )
        assert narration(paragraph(nodes=content)).text() == "Bold and a link"

    def test_inline_math_is_not_read_as_source(self) -> None:
        content = (node("Before "), MathNode(source="x^2"), node(" after."))
        plan = narration(paragraph(nodes=content))
        assert "x^2" not in plan.text()
        assert "Before" in plan.text()

    def test_a_footnote_marker_speaks_its_number(self) -> None:
        blocks = (
            paragraph("p-1", nodes=(FootnoteRefNode(target="note-1"),)),
            paragraph("note-1", "The note body."),
        )
        plan = narration(*blocks)
        assert [segment.text for segment in plan.segments] == [
            "Footnote 1",
            "Footnote 1: The note body.",
        ]
        assert plan.segments[1].ordinal == "Footnote 1"

    def test_a_reference_resolves_to_its_display_number(self) -> None:
        blocks = (
            heading("h-1", 2, "Intro"),
            paragraph("p-1", nodes=(ReferenceNode(target="h-1"),)),
        )
        plan = narration(*blocks)
        assert plan.segments[1].text == "Section 1"

    def test_an_unresolved_reference_stays_named(self) -> None:
        plan = narration(paragraph(nodes=(ReferenceNode(target="missing"),)))
        assert plan.text() == "reference missing"


class TestHeadings:
    def test_a_second_level_heading_carries_its_section_number(self) -> None:
        plan = narration(heading("h-1", 1, "Intro"), heading("h-2", 2, "Details"))
        intro, details = plan.segments
        assert intro.text == "Intro"
        assert intro.ordinal is None
        assert details.text == "Section 1.1: Details"
        assert details.ordinal == "Section 1.1"
        assert details.level == 2
        assert details.pause_after is SpeechPause.LONG
        assert details.source is SegmentSource.NUMBERED

    def test_the_top_level_heading_does_not_say_section(self) -> None:
        (segment,) = narration(heading("h-1", 1, "Title")).segments
        assert segment.text == "Title"
        assert "Section" not in segment.text

    def test_chinese_section_wording(self) -> None:
        plan = narration(heading("h-1", 1, "引言"), heading("h-2", 2, "详情"), language="zh-CN")
        assert plan.segments[1].text == "第1.1节: 详情"

    def test_arabic_section_wording(self) -> None:
        plan = narration(heading("h-1", 1, "مقدمة"), heading("h-2", 2, "تفاصيل"), language="ar")
        assert plan.segments[1].text == "القسم 1.1: تفاصيل"


class TestQuotesAndLists:
    def test_a_quote_appends_its_attribution(self) -> None:
        block = QuoteBlock(id="q-1", content=(node("To be."),), attribution="Hamlet")
        (segment,) = narration(block).segments
        assert segment.text == "To be. — Hamlet"
        assert segment.kind is SpeechKind.QUOTE
        assert segment.pause_after is SpeechPause.LONG

    def test_a_list_yields_one_segment_per_item(self) -> None:
        block = ListBlock(id="l-1", items=("First", "Second"))
        plan = narration(block)
        assert [segment.text for segment in plan.segments] == ["First", "Second"]
        assert kinds(plan) == [SpeechKind.LIST_ITEM, SpeechKind.LIST_ITEM]
        assert all(segment.pause_after is SpeechPause.SHORT for segment in plan.segments)

    def test_an_ordered_list_numbers_its_items(self) -> None:
        plan = narration(ListBlock(id="l-1", ordered=True, items=("First", "Second")))
        assert [segment.text for segment in plan.segments] == [
            "Item 1: First",
            "Item 2: Second",
        ]


class TestTables:
    def test_the_default_names_the_table_and_its_shape(self) -> None:
        block = TableBlock(id="t-1", header=("Name", "Age"), rows=(("Ada", "36"),))
        (segment,) = narration(block).segments
        assert segment.text == "Table 1, 1 row, 2 columns. Columns: Name, Age"
        assert segment.kind is SpeechKind.TABLE
        assert segment.ordinal == "Table 1"
        assert segment.pause_after is SpeechPause.LONG

    def test_many_columns_are_not_all_read(self) -> None:
        header = tuple(f"h{index}" for index in range(5))
        rows = (tuple(f"c{index}" for index in range(5)),)
        (segment,) = narration(TableBlock(id="t-1", header=header, rows=rows)).segments
        assert segment.text == "Table 1, 1 row, 5 columns."
        assert "h0" not in segment.text

    def test_an_authored_speech_replaces_the_column_names(self) -> None:
        block = TableBlock(
            id="t-1",
            header=("Name", "Age"),
            rows=(("Ada", "36"),),
            speech="One person with a name and an age.",
        )
        (segment,) = narration(block).segments
        assert segment.text == ("Table 1, 1 row, 2 columns. One person with a name and an age.")
        assert segment.source is SegmentSource.AUTHORED


class TestFormulas:
    def test_a_named_formula_speaks_its_number_only(self) -> None:
        block = LatexBlock(id="m-1", name="eq", content=(node("x = 1"),))
        (segment,) = narration(block).segments
        assert segment.text == "Formula 1."
        assert segment.kind is SpeechKind.FORMULA
        assert segment.pause_after is SpeechPause.LONG

    def test_speech_follows_the_number(self) -> None:
        block = LatexBlock(id="m-1", name="eq", speech="x equals one", content=(node("x = 1"),))
        (segment,) = narration(block).segments
        assert segment.text == "Formula 1. x equals one"
        assert segment.source is SegmentSource.AUTHORED

    def test_an_unnamed_formula_without_speech_is_silent(self) -> None:
        block = LatexBlock(id="m-1", content=(node("x = 1"),))
        assert narration(block).segments == ()

    def test_an_unnamed_formula_still_speaks_authored_speech(self) -> None:
        block = LatexBlock(id="m-1", speech="x equals one", content=(node("x = 1"),))
        assert narration(block).text() == "x equals one"


class TestChemistry:
    def test_a_structure_speaks_its_alt(self) -> None:
        block = ChemistryBlock(
            id="c-1", kind="structure", source="CCO", notation="smiles", alt="Ethanol"
        )
        assert narration(block).text() == "Ethanol"

    def test_a_structure_prefers_speech_over_alt(self) -> None:
        block = ChemistryBlock(
            id="c-1",
            kind="structure",
            source="CCO",
            notation="smiles",
            alt="Ethanol",
            speech="Ethyl alcohol",
        )
        assert narration(block).text() == "Ethyl alcohol"

    def test_a_reaction_announces_itself_and_its_conditions(self) -> None:
        block = ChemistryBlock(
            id="c-1",
            kind="reaction",
            source="2H2 + O2 -> 2H2O",
            conditions="Heat",
        )
        (segment,) = narration(block).segments
        assert segment.text == "Chemical reaction. Heat"
        assert segment.kind is SpeechKind.CHEMISTRY

    def test_a_formula_announces_itself(self) -> None:
        block = ChemistryBlock(id="c-1", kind="formula", source="H2O")
        assert narration(block).text() == "Chemical formula"

    def test_authored_speech_replaces_the_default(self) -> None:
        block = ChemistryBlock(
            id="c-1", kind="reaction", source="2H2 + O2 -> 2H2O", speech="Water forms"
        )
        assert narration(block).text() == "Water forms"


class TestImages:
    def test_a_figure_speaks_its_number_alt_and_caption(self) -> None:
        block = ImageBlock(id="i-1", media_id=MEDIA, alt="A red square", caption="Shown twice")
        (segment,) = narration(block).segments
        assert segment.text == "Figure 1: A red square. Shown twice"
        assert segment.kind is SpeechKind.FIGURE
        assert segment.ordinal == "Figure 1"
        assert segment.pause_after is SpeechPause.SHORT

    def test_a_decorative_image_is_silent(self) -> None:
        block = ImageBlock(id="i-1", media_id=MEDIA, decorative=True)
        assert narration(block).segments == ()


class TestMedia:
    def test_audio_announces_then_speaks_its_transcript(self) -> None:
        block = AudioBlock(id="a-1", media_id=MEDIA, title="Interview", transcript="The full text.")
        plan = narration(block)
        assert [segment.text for segment in plan.segments] == [
            "Audio: Interview",
            "The full text.",
        ]
        assert kinds(plan) == [SpeechKind.MEDIA, SpeechKind.PROSE]

    def test_video_announces_then_speaks_its_transcript(self) -> None:
        block = VideoBlock(id="v-1", media_id=MEDIA, title="Demo", transcript="What happens.")
        assert [segment.text for segment in narration(block).segments] == [
            "Video: Demo",
            "What happens.",
        ]

    def test_a_file_speaks_its_size_then_its_description(self) -> None:
        block = FileBlock(
            id="f-1",
            media_id=MEDIA,
            display_name="notes.txt",
            byte_size=2_100_000,
            description="The notes.",
        )
        (segment,) = narration(block).segments
        assert segment.text == "File: notes.txt, 2.1 MB. The notes."

    def test_a_pdf_speaks_its_page_count_then_its_description(self) -> None:
        block = DocumentBlock(
            id="d-1",
            media_id=MEDIA,
            display_name="Report.pdf",
            page_count=12,
            description="Annual report.",
        )
        (segment,) = narration(block).segments
        assert segment.text == "PDF: Report.pdf, 12 pages. Annual report."
        assert segment.pause_after is SpeechPause.SHORT


class TestCodeAndDiagrams:
    def test_code_announces_language_and_line_count(self) -> None:
        block = CodeBlock(id="c-1", language="python", content=(node("a = 1\nb = 2"),))
        (segment,) = narration(block).segments
        assert segment.text == "Code block, python, 2 lines"
        assert segment.kind is SpeechKind.CODE
        assert "a = 1" not in segment.text

    def test_code_speech_follows_the_announcement(self) -> None:
        block = CodeBlock(
            id="c-1", language="python", speech="Assigns two values.", content=(node("a = 1"),)
        )
        assert narration(block).text() == "Code block, python, 1 line. Assigns two values."

    def test_a_diagram_never_reads_its_source(self) -> None:
        block = MermaidBlock(id="mm-1", content=(node("graph TD; A-->B"),))
        plan = narration(block)
        assert plan.text() == "Diagram"
        assert "graph" not in plan.text()
        assert plan.segments[0].kind is SpeechKind.DIAGRAM

    def test_a_diagram_speaks_its_description(self) -> None:
        block = MermaidBlock(
            id="mm-1", description="A flows to B", content=(node("graph TD; A-->B"),)
        )
        assert narration(block).text() == "Diagram. A flows to B"

    def test_a_diagram_prefers_speech_over_description(self) -> None:
        block = MermaidBlock(
            id="mm-1",
            speech="Short version",
            description="Long version",
            content=(node("graph TD; A-->B"),),
        )
        assert narration(block).text() == "Diagram. Short version"


class TestCardsEmbedsAndBreaks:
    def test_a_card_speaks_its_parts_in_order(self) -> None:
        block = CardBlock(
            id="k-1",
            eyebrow="Guide",
            title=(node("Start"),),
            body=(node("Read this."),),
            link_url="https://example.com",
            link_label="Open",
        )
        (segment,) = narration(block).segments
        assert segment.text == "Guide. Start. Read this. Open"
        assert segment.kind is SpeechKind.CARD

    def test_an_embed_speaks_its_title_never_its_url(self) -> None:
        block = EmbedBlock(id="e-1", url="https://example.com/page", title="Example page")
        (segment,) = narration(block).segments
        assert segment.text == "Example page"
        assert "https" not in segment.text

    def test_an_untitled_embed_still_announces_itself(self) -> None:
        block = EmbedBlock(id="e-1", url="https://example.com/page")
        assert narration(block).text() == "Embed"

    def test_a_divider_is_a_long_pause_marker(self) -> None:
        plan = narration(paragraph("p-1"), DividerBlock(id="d-1"), paragraph("p-2"))
        assert kinds(plan) == [SpeechKind.PROSE, SpeechKind.BREAK, SpeechKind.PROSE]
        (break_segment,) = plan.segments[1:2]
        assert break_segment.text == "…"
        assert break_segment.pause_after is SpeechPause.LONG


class TestGroups:
    def test_children_are_narrated_depth_first_and_the_group_is_silent(self) -> None:
        group = GroupBlock(
            id="g-1",
            blocks=(
                paragraph("p-1", "One."),
                GroupBlock(id="g-2", blocks=(paragraph("p-2", "Two."),)),
            ),
        )
        plan = narration(group, paragraph("p-3", "Three."))
        assert [segment.block_id for segment in plan.segments] == ["p-1", "p-2", "p-3"]
        assert "g-1" not in [segment.block_id for segment in plan.segments]

    def test_a_flat_walk_does_not_duplicate_group_children(self) -> None:
        group = GroupBlock(id="g-1", blocks=(paragraph("p-1"),))
        flat = tuple(BlockList(root=(group,)).walk())
        assert [block.id for block in NarrationPlan.block_sequence(flat)] == ["g-1", "p-1"]

    def test_a_block_list_is_walked_through_its_groups(self) -> None:
        group = GroupBlock(id="g-1", blocks=(paragraph("p-1"), paragraph("p-2")))
        blocks = BlockList(root=(group,))
        plan = NarrationPlan.build(
            blocks,
            NumberingPlan.build(tuple(blocks.walk())),
            NumberLabels("en"),
            language="en",
        )
        assert [segment.block_id for segment in plan.segments] == ["p-1", "p-2"]


class TestMarkdownOverrides:
    def test_the_authored_source_is_the_fallback(self) -> None:
        block = MarkdownBlock(id="md-1", content=(node("# Title"),))
        assert narration(block).text() == "# Title"

    def test_an_override_is_the_rendered_plain_text(self) -> None:
        block = MarkdownBlock(id="md-1", content=(node("# Title"),))
        plan = narration(block, overrides={"md-1": "Title"})
        assert plan.text() == "Title"
        assert plan.segments[0].source is SegmentSource.AUTHORED

    def test_an_override_for_an_unknown_block_is_refused(self) -> None:
        with pytest.raises(ValueError, match="not a Markdown block"):
            narration(paragraph(), overrides={"p-1": "Prose"})

    def test_an_override_for_a_missing_block_is_refused(self) -> None:
        with pytest.raises(ValueError, match="not a Markdown block"):
            narration(
                MarkdownBlock(id="md-1", content=(node("source"),)),
                overrides={"md-2": "elsewhere"},
            )

    def test_an_empty_override_is_refused(self) -> None:
        with pytest.raises(ValueError, match="is empty"):
            narration(
                MarkdownBlock(id="md-1", content=(node("source"),)),
                overrides={"md-1": "   "},
            )


class TestBudget:
    def test_a_plan_that_fits_is_not_truncated(self) -> None:
        plan = narration(paragraph("p-1", "aaaa"), paragraph("p-2", "bbbb"), limit=8)
        assert plan.total_chars == 8
        assert plan.truncated is False
        assert len(plan.segments) == 2

    def test_a_segment_over_the_budget_is_dropped_whole(self) -> None:
        plan = narration(paragraph("p-1", "aaaa"), paragraph("p-2", "bbbb"), limit=7)
        assert [segment.block_id for segment in plan.segments] == ["p-1"]
        assert plan.total_chars == 4
        assert plan.truncated is True

    def test_a_budget_smaller_than_the_first_segment_yields_an_empty_plan(self) -> None:
        plan = narration(paragraph("p-1", "aaaa"), limit=3)
        assert plan.segments == ()
        assert plan.text() == ""
        assert plan.total_chars == 0
        assert plan.truncated is True

    def test_an_over_long_segment_is_clipped_to_the_utterance_bound(self) -> None:
        plan = narration(paragraph("p-1", "word " * 600))
        (segment,) = plan.segments
        assert len(segment.text) <= SpeechSegment.MAX_TEXT
        assert len(segment.text) > SpeechSegment.MAX_TEXT - 20
        assert segment.text.endswith("…")

    @pytest.mark.parametrize("limit", [0, -1, NarrationPlan.MAX_LIMIT + 1])
    def test_a_budget_outside_the_bounds_is_refused(self, limit: int) -> None:
        with pytest.raises(ValueError, match="character budget"):
            narration(paragraph(), limit=limit)


class TestLanguageAndShape:
    def test_the_language_is_normalised(self) -> None:
        plan = narration(paragraph(), language="zh-cn")
        assert isinstance(plan.language, Locale)
        assert str(plan.language) == "zh-CN"

    def test_an_invalid_language_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            narration(paragraph(), language="not a tag")

    def test_an_empty_document_is_an_empty_plan(self) -> None:
        plan = NarrationPlan.build(
            (),
            NumberingPlan.build(()),
            NumberLabels("en"),
            language="en",
        )
        assert plan.segments == ()
        assert plan.text() == ""
        assert plan.total_chars == 0
        assert plan.truncated is False

    def test_every_segment_names_a_block_of_the_input(self) -> None:
        blocks = (
            paragraph("p-1"),
            ListBlock(id="l-1", items=("One", "Two")),
            ImageBlock(id="i-1", media_id=MEDIA, alt="Square"),
            DividerBlock(id="d-1"),
        )
        plan = narration(*blocks)
        input_ids = {block.id for block in BlockList(root=blocks).walk()}
        assert {segment.block_id for segment in plan.segments} <= input_ids
        assert len(plan.segments) == 5

    def test_a_plan_is_frozen(self) -> None:
        plan = narration(paragraph())
        with pytest.raises(ValidationError):
            plan.total_chars = 0  # type: ignore[misc]
        with pytest.raises(ValidationError):
            plan.segments[0].text = "changed"  # type: ignore[misc]

    def test_a_segment_must_span_exactly_its_text(self) -> None:
        with pytest.raises(ValidationError, match="spans exactly"):
            SpeechSegment(
                block_id="p-1",
                kind=SpeechKind.PROSE,
                text="abc",
                start=0,
                end=2,
            )

    def test_a_segment_text_is_never_empty(self) -> None:
        with pytest.raises(ValidationError):
            SpeechSegment(
                block_id="p-1",
                kind=SpeechKind.PROSE,
                text="",
                start=0,
                end=1,
            )

    def test_a_plan_rejects_a_broken_offset_chain(self) -> None:
        first = SpeechSegment(block_id="p-1", kind=SpeechKind.PROSE, text="ab", start=0, end=2)
        second = SpeechSegment(block_id="p-2", kind=SpeechKind.PROSE, text="cd", start=3, end=5)
        with pytest.raises(ValidationError, match="starts at"):
            NarrationPlan(
                language=Locale("en"),
                segments=(first, second),
                total_chars=4,
                truncated=False,
            )

    def test_a_plan_rejects_a_wrong_total(self) -> None:
        segment = SpeechSegment(block_id="p-1", kind=SpeechKind.PROSE, text="ab", start=0, end=2)
        with pytest.raises(ValidationError, match="total_chars"):
            NarrationPlan(
                language=Locale("en"),
                segments=(segment,),
                total_chars=3,
                truncated=False,
            )


class TestSpeechText:
    def test_sizes_use_decimal_units(self) -> None:
        assert SpeechText.size(999) == "999 B"
        assert SpeechText.size(1_000) == "1 kB"
        assert SpeechText.size(2_100_000) == "2.1 MB"
        assert SpeechText.size(2_000_000) == "2 MB"

    def test_counts_pluralise(self) -> None:
        assert SpeechText.count(1, "row") == "1 row"
        assert SpeechText.count(2, "row") == "2 rows"

    def test_join_adds_a_missing_stop_between_fragments(self) -> None:
        assert SpeechText.join(("Diagram", "A flow", None, "  ")) == "Diagram. A flow"
        assert SpeechText.join(("Already.", "next")) == "Already. next"
        assert SpeechText.join(()) == ""


def test_stored_layout_whitespace_is_not_spoken() -> None:
    """A block's line breaks are layout; the voice reads one clean sentence."""
    assert SpeechText.clean("?1?: \n              ????") == "?1?: ????"
    assert SpeechText.clean("a\t b\r\n\nc") == "a b c"
