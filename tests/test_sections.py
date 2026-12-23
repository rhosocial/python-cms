# tests/test_sections.py
"""The section tree: hierarchy, ranges, lookups, preamble and bounds.

No database and no HTTP: heading blocks go in, a frozen tree comes out.
"""

import pytest
from pydantic import ValidationError

from rhosocial.cms.domain.blocks import Block, BlockList, HeadingBlock, ParagraphBlock
from rhosocial.cms.domain.inline import TextNode
from rhosocial.cms.domain.sections import (
    SectionNode,
    SectionNotFoundError,
    SectionTree,
)


class Sample:
    """Deterministic block builders for the section tests."""

    @staticmethod
    def heading(
        block_id: str,
        level: int,
        text: str = "Heading",
        name: str | None = None,
    ) -> HeadingBlock:
        return HeadingBlock(
            id=block_id,
            level=level,
            name=name,
            content=(TextNode(text=text),),
        )

    @staticmethod
    def paragraph(block_id: str, text: str = "Prose.") -> ParagraphBlock:
        return ParagraphBlock(id=block_id, content=(TextNode(text=text),))

    @classmethod
    def nested(cls) -> tuple[Block, ...]:
        """Preamble, two h1 sections, nested h2/h3 and a second h2."""
        return (
            cls.paragraph("p0", "Preamble."),
            cls.heading("h1", 1, "One", "one"),
            cls.paragraph("p1"),
            cls.heading("h2", 2, "One Two", "one-two"),
            cls.paragraph("p2"),
            cls.heading("h3", 3, "One Two Three"),
            cls.paragraph("p3"),
            cls.heading("h4", 2, "One Four", "one-four"),
            cls.paragraph("p4"),
            cls.heading("h5", 1, "Two", "two"),
            cls.paragraph("p5"),
        )


class TestHierarchy:
    """Headings nest by level and get positional display numbers."""

    def test_nesting_and_numbers(self) -> None:
        tree = SectionTree.build(Sample.nested())

        outline = tree.outline()

        assert [node.block_id for node in outline] == ["h1", "h2", "h3", "h4", "h5"]
        assert [node.number for node in outline] == ["1", "1.1", "1.1.1", "1.2", "2"]
        assert [node.level for node in outline] == [1, 2, 3, 2, 1]
        assert tree.root.level == 0
        assert [node.block_id for node in tree.root.children] == ["h1", "h5"]
        assert [child.block_id for child in tree.by_block_id("h1").children] == ["h2", "h4"]
        assert [child.block_id for child in tree.by_block_id("h2").children] == ["h3"]

    def test_ranges_are_half_open_and_nested(self) -> None:
        tree = SectionTree.build(Sample.nested())

        h1 = tree.by_block_id("h1")
        h2 = tree.by_block_id("h2")
        h3 = tree.by_block_id("h3")
        h4 = tree.by_block_id("h4")
        h5 = tree.by_block_id("h5")

        assert (tree.root.start, tree.root.end) == (0, 11)
        assert (h1.start, h1.end) == (1, 9)
        assert (h2.start, h2.end) == (3, 7)
        assert (h3.start, h3.end) == (5, 7)
        assert (h4.start, h4.end) == (7, 9)
        assert (h5.start, h5.end) == (9, 11)
        for child in tree.root.children:
            assert tree.root.start <= child.start < child.end <= tree.root.end

    def test_multiple_h1_sections_are_siblings(self) -> None:
        tree = SectionTree.build(
            (
                Sample.heading("a", 1),
                Sample.paragraph("p1"),
                Sample.heading("b", 1),
            )
        )

        assert [node.number for node in tree.outline()] == ["1", "2"]
        assert all(node.parent_id is None for node in tree.root.children)

    def test_six_levels_nest(self) -> None:
        tree = SectionTree.build(tuple(Sample.heading(f"h{level}", level) for level in range(1, 7)))

        assert [node.number for node in tree.outline()] == [
            "1",
            "1.1",
            "1.1.1",
            "1.1.1.1",
            "1.1.1.1.1",
            "1.1.1.1.1.1",
        ]
        assert tree.outline()[-1].level == 6

    def test_skipped_level_numbers_by_position(self) -> None:
        tree = SectionTree.build((Sample.heading("h1", 1), Sample.heading("h3", 3)))

        assert [node.number for node in tree.outline()] == ["1", "1.1"]
        assert tree.by_block_id("h3").level == 3


class TestLookups:
    """Lookups go by heading id, authored name or any block index/id."""

    def test_by_block_id_and_by_name(self) -> None:
        tree = SectionTree.build(Sample.nested())

        assert tree.by_block_id("h2") == tree.by_name("one-two")
        assert tree.by_name("ONE-TWO") == tree.by_name("one-two")
        assert tree.by_name("one").block_id == "h1"

    def test_unknown_lookups_raise(self) -> None:
        tree = SectionTree.build(Sample.nested())

        with pytest.raises(SectionNotFoundError):
            tree.by_block_id("missing")
        with pytest.raises(SectionNotFoundError):
            tree.by_name("missing")
        with pytest.raises(SectionNotFoundError):
            tree.by_name("not a name")
        with pytest.raises(SectionNotFoundError):
            tree.index_of("missing")

    def test_section_of_block_index(self) -> None:
        tree = SectionTree.build(Sample.nested())

        assert tree.section_of(0).is_root()
        assert tree.section_of(2).block_id == "h1"
        assert tree.section_of(4).block_id == "h2"
        assert tree.section_of(6).block_id == "h3"
        assert tree.section_of(8).block_id == "h4"
        assert tree.section_of(10).block_id == "h5"

    def test_section_of_block_id(self) -> None:
        tree = SectionTree.build(Sample.nested())

        assert tree.section_of("h2").block_id == "h2"
        assert tree.section_of("p3").block_id == "h3"

    def test_section_of_out_of_range_raises(self) -> None:
        tree = SectionTree.build(Sample.nested())

        with pytest.raises(SectionNotFoundError):
            tree.section_of(11)
        with pytest.raises(SectionNotFoundError):
            tree.section_of(-1)
        with pytest.raises(SectionNotFoundError):
            tree.section_of("missing")

    def test_preamble_belongs_to_the_root(self) -> None:
        tree = SectionTree.build((Sample.paragraph("p0"), Sample.paragraph("p1")))

        assert tree.outline() == ()
        assert tree.section_of(0).is_root()
        assert tree.section_of("p1").is_root()
        assert (tree.root.start, tree.root.end) == (0, 2)

    def test_empty_sequence_has_only_the_root(self) -> None:
        tree = SectionTree.build(())

        assert tree.outline() == ()
        assert tree.root.is_root()
        with pytest.raises(SectionNotFoundError):
            tree.section_of(0)

    def test_block_list_input_is_accepted(self) -> None:
        blocks = BlockList(Sample.nested())

        assert SectionTree.build(blocks).outline() == SectionTree.build(blocks.root).outline()

    def test_walk_includes_the_root_first(self) -> None:
        tree = SectionTree.build(Sample.nested())

        walked = list(tree.walk())

        assert walked[0].is_root()
        assert [node.block_id for node in walked[1:]] == ["h1", "h2", "h3", "h4", "h5"]


class TestInvariants:
    """Frozen values, unique keys and explicit bounds."""

    def test_numbers_are_display_only(self) -> None:
        first = SectionTree.build((Sample.heading("h1", 1), Sample.heading("h2", 2)))
        second = SectionTree.build((Sample.heading("h2", 2),))

        assert first.by_block_id("h2").number == "1.1"
        assert second.by_block_id("h2").number == "1"
        assert first.by_block_id("h2").block_id == second.by_block_id("h2").block_id

    def test_tree_is_frozen(self) -> None:
        tree = SectionTree.build(Sample.nested())

        with pytest.raises(ValidationError):
            tree.block_ids = ()
        with pytest.raises(ValidationError):
            tree.root.end = 0

    def test_duplicate_block_ids_are_rejected(self) -> None:
        with pytest.raises(ValueError):
            SectionTree.build((Sample.paragraph("b1"), Sample.paragraph("b1")))

    def test_duplicate_section_names_are_rejected(self) -> None:
        with pytest.raises(ValueError):
            SectionTree.build(
                (
                    Sample.heading("h1", 1, name="Intro"),
                    Sample.heading("h2", 1, name="intro"),
                )
            )

    def test_section_count_is_bounded(self) -> None:
        accepted = tuple(
            Sample.heading(f"h{index}", 1) for index in range(SectionTree.MAX_SECTIONS)
        )
        tree = SectionTree.build(accepted)

        assert len(tree.outline()) == SectionTree.MAX_SECTIONS
        with pytest.raises(ValueError):
            SectionTree.build((*accepted, Sample.heading("overflow", 1)))


class TestNodeValidation:
    """A node validates its own shape, so an invalid tree cannot be built."""

    def test_child_number_must_follow_position(self) -> None:
        child = SectionNode(
            block_id="h2",
            level=2,
            start=1,
            end=2,
            parent_id="h1",
            number_path=(2,),
        )

        with pytest.raises(ValidationError):
            SectionNode(
                block_id="h1",
                level=1,
                start=0,
                end=2,
                number_path=(1,),
                children=(child,),
            )

    def test_heading_node_needs_level_and_number(self) -> None:
        with pytest.raises(ValidationError):
            SectionNode(block_id="h1", level=0, start=0, end=1, number_path=(1,))
        with pytest.raises(ValidationError):
            SectionNode(block_id="h1", level=1, start=0, end=1, number_path=())

    def test_root_has_no_identity(self) -> None:
        with pytest.raises(ValidationError):
            SectionNode(block_id="h1", level=0, start=0, end=1)

    def test_child_must_stay_inside_parent(self) -> None:
        child = SectionNode(
            block_id="h2",
            level=2,
            start=5,
            end=6,
            parent_id="h1",
            number_path=(1, 1),
        )

        with pytest.raises(ValidationError):
            SectionNode(
                block_id="h1",
                level=1,
                start=0,
                end=4,
                number_path=(1,),
                children=(child,),
            )
