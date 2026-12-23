# tests/test_numbering.py
"""Numbering plans and reference resolution: kinds, scopes, continuation.

No database and no HTTP: block sequences go in, frozen plans and resolved
reference maps come out.
"""

from uuid import UUID

import pytest
from pydantic import ValidationError

from rhosocial.cms.domain.blocks import (
    Block,
    BlockList,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ParagraphBlock,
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
    NumberedEntry,
    NumberingPlan,
    NumberKind,
    ReferenceResolution,
)
from rhosocial.cms.domain.rendering import NumberingScope


class Sample:
    """Deterministic block builders for the numbering tests."""

    MEDIA = UUID("018f4a1e-0000-7000-8000-000000000301")

    @staticmethod
    def heading(
        block_id: str,
        level: int = 1,
        name: str | None = None,
    ) -> HeadingBlock:
        return HeadingBlock(
            id=block_id,
            level=level,
            name=name,
            content=(TextNode(text="Heading"),),
        )

    @staticmethod
    def paragraph(
        block_id: str,
        nodes: tuple[InlineNode, ...] = (),
        name: str | None = None,
    ) -> ParagraphBlock:
        content: tuple[InlineNode, ...] = nodes or (TextNode(text="Prose."),)
        return ParagraphBlock(id=block_id, name=name, content=content)

    @staticmethod
    def image(block_id: str, name: str | None = None) -> ImageBlock:
        return ImageBlock(id=block_id, name=name, media_id=Sample.MEDIA, alt="Diagram")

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
            cls.heading("h1", 1, "intro"),
            cls.paragraph("p1"),
            cls.heading("h2", 2, "details"),
            cls.image("fig1", "figure-one"),
            cls.image("fig2"),
            cls.table("tab1", "table-one"),
            cls.latex("eq1", "equation-one"),
            cls.latex("eq2"),
            cls.paragraph("p2", (FootnoteRefNode(target="note-1"),)),
            cls.paragraph("note1", name="note-1"),
        )


class TestNumberingPlan:
    """Pass one assigns one display number per numbered thing."""

    def test_every_kind_is_numbered(self) -> None:
        plan = NumberingPlan.build(Sample.document())

        assert [(entry.kind, entry.block_id, entry.number) for entry in plan.entries] == [
            (NumberKind.SECTION, "h1", "1"),
            (NumberKind.SECTION, "h2", "1.1"),
            (NumberKind.FIGURE, "fig1", "1"),
            (NumberKind.FIGURE, "fig2", "2"),
            (NumberKind.TABLE, "tab1", "1"),
            (NumberKind.FORMULA, "eq1", "1"),
            (NumberKind.FOOTNOTE, "note1", "1"),
        ]

    def test_counters_are_per_kind_and_independent(self) -> None:
        plan = NumberingPlan.build(Sample.document())

        assert plan.counter(NumberKind.SECTION) == 1
        assert plan.counter(NumberKind.FIGURE) == 2
        assert plan.counter(NumberKind.TABLE) == 1
        assert plan.counter(NumberKind.FORMULA) == 1
        assert plan.counter(NumberKind.FOOTNOTE) == 1
        assert [entry.number for entry in plan.entries_of(NumberKind.FIGURE)] == ["1", "2"]
        assert [entry.number for entry in plan.entries_of(NumberKind.TABLE)] == ["1"]

    def test_sections_follow_the_section_tree(self) -> None:
        plan = NumberingPlan.build(
            (
                Sample.heading("h1", 1),
                Sample.heading("h2", 2),
                Sample.heading("h3", 3),
                Sample.heading("h4", 1),
            )
        )

        sections = [(entry.block_id, entry.number) for entry in plan.entries_of(NumberKind.SECTION)]

        assert sections == [
            ("h1", "1"),
            ("h2", "1.1"),
            ("h3", "1.1.1"),
            ("h4", "2"),
        ]
        assert plan.counter(NumberKind.SECTION) == 2

    def test_number_of_by_id_and_name(self) -> None:
        plan = NumberingPlan.build(Sample.document())

        assert plan.number_of("fig1") == plan.number_of("figure-one")
        assert plan.number_of("figure-one").number == "1"  # type: ignore[union-attr]
        assert plan.number_of("FIGURE-ONE") == plan.number_of("figure-one")
        assert plan.number_of("fig2").kind is NumberKind.FIGURE  # type: ignore[union-attr]
        assert plan.number_of("note-1").kind is NumberKind.FOOTNOTE  # type: ignore[union-attr]
        assert plan.number_of("h2").number == "1.1"  # type: ignore[union-attr]

    def test_unnamed_blocks_are_numbered_but_not_addressable_by_name(self) -> None:
        plan = NumberingPlan.build(Sample.document())

        assert plan.number_of("fig2").number == "2"  # type: ignore[union-attr]
        assert plan.number_of("eq2") is None
        assert plan.number_of("missing") is None
        assert plan.number_of("not a name") is None

    def test_number_of_prefers_the_id_over_a_name(self) -> None:
        plan = NumberingPlan.build(
            (Sample.image("shared"), Sample.table("t1", "shared")),
        )

        assert plan.number_of("shared").kind is NumberKind.FIGURE  # type: ignore[union-attr]

    def test_entry_display_uses_the_kind_word(self) -> None:
        figure = NumberedEntry(kind=NumberKind.FIGURE, block_id="f1", number="3")
        section = NumberedEntry(kind=NumberKind.SECTION, block_id="h1", number="1.2")

        assert figure.display == "Figure 3"
        assert section.display == "Section 1.2"

    def test_entry_numbers_are_positive_dotted_integers(self) -> None:
        for bad in ("0", "01", "1.", ".1", "1.a", "a"):
            with pytest.raises(ValidationError):
                NumberedEntry(kind=NumberKind.FIGURE, block_id="f1", number=bad)

    def test_plan_is_frozen(self) -> None:
        plan = NumberingPlan.build(Sample.document())

        with pytest.raises(ValidationError):
            plan.entries = ()
        with pytest.raises(ValidationError):
            plan.scope = NumberingScope.LOCAL

    def test_block_list_input_is_accepted(self) -> None:
        blocks = BlockList(Sample.document())

        assert NumberingPlan.build(blocks) == NumberingPlan.build(blocks.root)

    def test_duplicate_block_ids_are_rejected(self) -> None:
        with pytest.raises(ValueError):
            NumberingPlan.build((Sample.paragraph("p1"), Sample.image("p1")))

    def test_duplicate_block_names_are_rejected(self) -> None:
        with pytest.raises(ValueError):
            NumberingPlan.build(
                (
                    Sample.paragraph("p1", name="same"),
                    Sample.paragraph("p2", name="SAME"),
                )
            )

    def test_plan_rejects_two_numbers_for_one_block(self) -> None:
        with pytest.raises(ValidationError):
            NumberingPlan(
                counters=NumberKind.zero_counters(),
                entries=(
                    NumberedEntry(kind=NumberKind.FIGURE, block_id="b1", number="1"),
                    NumberedEntry(kind=NumberKind.TABLE, block_id="b1", number="1"),
                ),
            )

    def test_plan_rejects_duplicate_labels(self) -> None:
        with pytest.raises(ValidationError):
            NumberingPlan(
                counters=NumberKind.zero_counters(),
                entries=(
                    NumberedEntry(kind=NumberKind.FIGURE, block_id="b1", label="same", number="1"),
                    NumberedEntry(kind=NumberKind.TABLE, block_id="b2", label="SAME", number="1"),
                ),
            )

    def test_counters_must_be_complete_and_ahead(self) -> None:
        with pytest.raises(ValidationError):
            NumberingPlan(counters={NumberKind.FIGURE: 0})
        with pytest.raises(ValidationError):
            NumberingPlan(
                counters=NumberKind.zero_counters(),
                entries=(NumberedEntry(kind=NumberKind.FIGURE, block_id="b1", number="3"),),
            )

    def test_entries_are_bounded(self) -> None:
        entries = tuple(
            NumberedEntry(
                kind=NumberKind.FIGURE,
                block_id=f"b{index}",
                number=str(index + 1),
            )
            for index in range(NumberingPlan.MAX_ENTRIES + 1)
        )

        with pytest.raises(ValidationError):
            NumberingPlan(counters=NumberKind.zero_counters(), entries=entries)


class TestFootnotes:
    """Footnote markers number their target once, in first-reference order."""

    def test_two_references_share_one_number(self) -> None:
        plan = NumberingPlan.build(
            (
                Sample.paragraph("p1", (FootnoteRefNode(target="note-1"),)),
                Sample.paragraph("p2", (FootnoteRefNode(target="note-1"),)),
                Sample.paragraph("note1", name="note-1"),
            )
        )

        entries = plan.entries_of(NumberKind.FOOTNOTE)

        assert len(entries) == 1
        assert entries[0].block_id == "note1"
        assert entries[0].number == "1"
        assert plan.counter(NumberKind.FOOTNOTE) == 1

    def test_order_is_first_reference_not_definition_order(self) -> None:
        plan = NumberingPlan.build(
            (
                Sample.paragraph("p1", (FootnoteRefNode(target="note-b"),)),
                Sample.paragraph("p2", (FootnoteRefNode(target="note-a"),)),
                Sample.paragraph("nb", name="note-b"),
                Sample.paragraph("na", name="note-a"),
            )
        )

        footnotes = [
            (entry.block_id, entry.number) for entry in plan.entries_of(NumberKind.FOOTNOTE)
        ]

        assert footnotes == [("nb", "1"), ("na", "2")]

    def test_unknown_footnote_target_is_skipped(self) -> None:
        plan = NumberingPlan.build((Sample.paragraph("p1", (FootnoteRefNode(target="missing"),)),))

        assert plan.entries_of(NumberKind.FOOTNOTE) == ()


class TestScopes:
    """Local and document restart; collection continues across documents."""

    def test_document_is_the_default(self) -> None:
        assert NumberingPlan.build(()).scope is NumberingScope.DOCUMENT

    def test_local_and_document_restart_from_one(self) -> None:
        blocks = (Sample.heading("h1", 1), Sample.image("fig1"))

        local = NumberingPlan.build(blocks, scope=NumberingScope.LOCAL)
        document = NumberingPlan.build(blocks, scope=NumberingScope.DOCUMENT)

        assert local.number_of("fig1").number == "1"  # type: ignore[union-attr]
        assert document.number_of("fig1").number == "1"  # type: ignore[union-attr]
        assert local.counter(NumberKind.FIGURE) == document.counter(NumberKind.FIGURE)

    def test_collection_continues_from_a_previous_plan(self) -> None:
        first = NumberingPlan.build(
            (Sample.heading("h1", 1), Sample.image("fig1"), Sample.image("fig2")),
            scope=NumberingScope.COLLECTION,
        )
        second = first.continue_with((Sample.heading("h2", 1), Sample.image("fig3")))

        assert second.scope is NumberingScope.COLLECTION
        assert second.number_of("fig3").number == "3"  # type: ignore[union-attr]
        assert second.number_of("h2").number == "2"  # type: ignore[union-attr]
        assert second.counter(NumberKind.FIGURE) == 3
        assert second.counter(NumberKind.SECTION) == 2

    def test_collection_continues_nested_section_numbers(self) -> None:
        first = NumberingPlan.build((Sample.heading("h1", 1), Sample.heading("h2", 2)))
        second = first.continue_with((Sample.heading("h3", 1), Sample.heading("h4", 2)))

        assert second.number_of("h3").number == "2"  # type: ignore[union-attr]
        assert second.number_of("h4").number == "2.1"  # type: ignore[union-attr]

    def test_explicit_offset_is_the_last_number_issued(self) -> None:
        plan = NumberingPlan.build(
            (Sample.image("fig1"),),
            scope=NumberingScope.COLLECTION,
            start_offsets={NumberKind.FIGURE: 5},
        )

        assert plan.number_of("fig1").number == "6"  # type: ignore[union-attr]
        assert plan.counter(NumberKind.FIGURE) == 6

    def test_continuation_requires_collection_scope(self) -> None:
        first = NumberingPlan.build((Sample.image("fig1"),))

        with pytest.raises(ValueError):
            NumberingPlan.build((Sample.image("fig2"),), continue_from=first)
        with pytest.raises(ValueError):
            NumberingPlan.build(
                (Sample.image("fig2"),),
                scope=NumberingScope.LOCAL,
                start_offsets={NumberKind.FIGURE: 1},
            )

    def test_continuation_and_offsets_are_exclusive(self) -> None:
        first = NumberingPlan.build((Sample.image("fig1"),))

        with pytest.raises(ValueError):
            NumberingPlan.build(
                (Sample.image("fig2"),),
                scope=NumberingScope.COLLECTION,
                continue_from=first,
                start_offsets={NumberKind.FIGURE: 1},
            )

    def test_offsets_are_non_negative_and_known(self) -> None:
        with pytest.raises(ValueError):
            NumberingPlan.build(
                (),
                scope=NumberingScope.COLLECTION,
                start_offsets={NumberKind.FIGURE: -1},
            )


class TestReferenceResolution:
    """Pass two maps targets to entries and warns instead of failing."""

    def test_resolves_by_id_and_by_name(self) -> None:
        blocks = (
            Sample.heading("h1", 1),
            Sample.image("fig1", "figure-one"),
            Sample.paragraph(
                "p1",
                (
                    ReferenceNode(target="fig1"),
                    ReferenceNode(target="figure-one"),
                ),
            ),
        )

        resolution = ReferenceResolution.resolve(blocks, NumberingPlan.build(blocks))

        assert set(resolution.resolved) == {"fig1", "figure-one"}
        assert resolution.resolved["fig1"] == resolution.resolved["figure-one"]
        assert resolution.resolved["fig1"].number == "1"
        assert resolution.warnings == ()

    def test_reference_inside_a_container_is_found(self) -> None:
        blocks = (
            Sample.image("fig1"),
            Sample.paragraph(
                "p1",
                (EmphasisNode(children=(ReferenceNode(target="fig1"),)),),
            ),
        )

        resolution = ReferenceResolution.resolve(blocks, NumberingPlan.build(blocks))

        assert resolution.resolved["fig1"].number == "1"

    def test_footnote_reference_resolves(self) -> None:
        blocks = (
            Sample.paragraph("p1", (FootnoteRefNode(target="note-1"),)),
            Sample.paragraph("note1", name="note-1"),
        )

        resolution = ReferenceResolution.resolve(blocks, NumberingPlan.build(blocks))

        assert resolution.resolved["note-1"].kind is NumberKind.FOOTNOTE
        assert resolution.warnings == ()

    def test_unresolved_targets_warn(self) -> None:
        blocks = (
            Sample.paragraph("plain", name="plain"),
            Sample.paragraph(
                "p1",
                (
                    ReferenceNode(target="plain"),
                    ReferenceNode(target="missing"),
                ),
            ),
        )

        resolution = ReferenceResolution.resolve(blocks, NumberingPlan.build(blocks))

        assert resolution.resolved == {}
        assert len(resolution.warnings) == 2
        assert "'plain'" in resolution.warnings[0]
        assert "no display number" in resolution.warnings[0]
        assert "'missing'" in resolution.warnings[1]
        assert "unknown target" in resolution.warnings[1]

    def test_warnings_are_deduplicated_per_source(self) -> None:
        blocks = (
            Sample.paragraph(
                "p1",
                (
                    ReferenceNode(target="missing"),
                    ReferenceNode(target="missing"),
                ),
            ),
        )

        resolution = ReferenceResolution.resolve(blocks, NumberingPlan.build(blocks))

        assert len(resolution.warnings) == 1

    def test_warnings_are_bounded(self) -> None:
        nodes: tuple[InlineNode, ...] = tuple(
            ReferenceNode(target=f"target{index}") for index in range(1000)
        )
        blocks = (Sample.paragraph("p1", nodes),)

        resolution = ReferenceResolution.resolve(blocks, NumberingPlan.build(blocks))

        assert len(resolution.warnings) == ReferenceResolution.MAX_WARNINGS
        assert resolution.warnings[-1] == "further references were omitted"

    def test_resolution_is_frozen(self) -> None:
        resolution = ReferenceResolution()

        with pytest.raises(ValidationError):
            resolution.warnings = ("changed",)

    def test_blank_and_oversized_warnings_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ReferenceResolution(warnings=("   ",))
        with pytest.raises(ValidationError):
            ReferenceResolution(warnings=("x" * (ReferenceResolution.MAX_WARNING_LENGTH + 1),))
