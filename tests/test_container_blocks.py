# tests/test_container_blocks.py
"""The recursive group block: model bounds, projection and the editor tree.

The group is the one container block. These tests cover the three places it
must stay coherent: the domain (bounds, uniqueness across nesting), the
renderer (HTML nesting, linearisation, numbering), and the Web editor (the
depth-first row flattening and the tree rebuild behind every operation).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_web_editor import Editor
from test_web_surface import CSRF_ALICE, sqlite_shell

from rhosocial.cms.adapters.text.render import BlockTextRenderer, ReadScope
from rhosocial.cms.adapters.web.forms import BlockEditorForm
from rhosocial.cms.adapters.web.pages import EditorRow
from rhosocial.cms.adapters.web.render import BlockRenderer
from rhosocial.cms.controllers.web import BlockEditor
from rhosocial.cms.domain import Block, BlockList, HeadingBlock, ParagraphBlock, TextNode
from rhosocial.cms.domain.blocks import ContainerRules, GroupBlock, GroupLayout
from rhosocial.cms.domain.numbering import NumberingPlan
from rhosocial.cms.errors import BlockNotFoundError


class Trees:
    """Nested block builders with fixed ids."""

    @staticmethod
    def text(block_id: str, value: str = "Text.") -> ParagraphBlock:
        return ParagraphBlock(id=block_id, content=(TextNode(text=value),))

    @staticmethod
    def group(
        block_id: str,
        blocks: tuple[Block, ...] = (),
        layout: GroupLayout = GroupLayout.STACK,
    ) -> GroupBlock:
        return GroupBlock(id=block_id, layout=layout, blocks=blocks)

    @staticmethod
    def chain(depth: int, leaf: Block | None = None) -> Block:
        """``depth`` nested groups around one leaf paragraph."""
        block: Block = leaf if leaf is not None else Trees.text("leaf")
        for level in range(depth, 0, -1):
            block = Trees.group(f"g{level}", (block,))
        return block

    @staticmethod
    def document() -> BlockList:
        """outer[row](inner[grid](deep), sibling), after."""
        return BlockList(
            root=(
                Trees.group(
                    "outer",
                    (
                        Trees.group(
                            "inner",
                            (Trees.text("deep", "Deep."),),
                            GroupLayout.GRID,
                        ),
                        Trees.text("sibling", "Sibling."),
                    ),
                    GroupLayout.ROW,
                ),
                Trees.text("after", "After."),
            )
        )


class Rows:
    """The repeated editor fields, flattened exactly as the template renders them."""

    FIELDS: tuple[str, ...] = (
        "block_id",
        "block_type",
        "block_text",
        "block_extra",
        "block_parent",
        "block_layout",
    )

    @classmethod
    def of(cls, blocks: BlockList) -> dict[str, list[str]]:
        fields: dict[str, list[str]] = {name: [] for name in cls.FIELDS}
        for row in EditorRow.rows(blocks):
            fields["block_id"].append(row.id)
            fields["block_type"].append(row.type)
            fields["block_text"].append(row.text)
            fields["block_extra"].append(json.dumps(row.extra))
            fields["block_parent"].append(row.parent)
            fields["block_layout"].append(row.layout)
        return fields


class TestGroupModel:
    """The container is a bounded, recursive member of the block vocabulary."""

    def test_a_group_round_trips_through_json(self) -> None:
        document = Trees.document()

        assert BlockList.model_validate(document.model_dump()) == document

    def test_layout_is_closed_and_defaults_to_stack(self) -> None:
        assert Trees.group("g").layout is GroupLayout.STACK
        with pytest.raises(ValidationError):
            GroupBlock.model_validate({"id": "g", "type": "group", "layout": "columns"})

    def test_extra_fields_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            GroupBlock.model_validate({"id": "g", "type": "group", "html": "<p>x</p>"})

    def test_four_levels_are_accepted(self) -> None:
        blocks = BlockList(root=(Trees.chain(4),))

        assert blocks.ids() == ("g1", "g2", "g3", "g4", "leaf")

    def test_a_fifth_level_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            BlockList(root=(Trees.chain(5),))

    def test_the_total_block_count_is_bounded(self) -> None:
        children = tuple(Trees.text(f"p{index}") for index in range(ContainerRules.MAX_BLOCKS - 1))
        accepted = BlockList(root=(Trees.group("g", children),))

        assert len(accepted.ids()) == ContainerRules.MAX_BLOCKS
        with pytest.raises(ValidationError):
            BlockList(root=(Trees.group("g", (*children, Trees.text("overflow"))),))

    def test_duplicate_ids_across_nesting_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            BlockList(
                root=(
                    Trees.group(
                        "g",
                        (Trees.text("dup"), Trees.group("inner", (Trees.text("dup"),))),
                    ),
                )
            )

    def test_duplicate_names_across_nesting_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            BlockList(
                root=(
                    ParagraphBlock(id="a", name="Intro", content=(TextNode(text="A"),)),
                    Trees.group(
                        "g",
                        (ParagraphBlock(id="b", name="intro", content=(TextNode(text="B"),)),),
                    ),
                )
            )

    def test_walk_is_depth_first_and_lookup_crosses_nesting(self) -> None:
        document = Trees.document()

        assert document.ids() == ("outer", "inner", "deep", "sibling", "after")
        assert document.by_id("deep").plain_text == "Deep."
        with pytest.raises(BlockNotFoundError):
            document.by_id("missing")

    def test_a_range_keeps_a_container_pruned_to_the_slice(self) -> None:
        document = Trees.document()

        inside = document.range(1, 3)
        promoted = document.range(2, 4)

        assert inside.ids() == ("inner", "deep")
        assert promoted.ids() == ("deep", "sibling")

    def test_a_section_starts_inside_a_container(self) -> None:
        blocks = BlockList(
            root=(
                HeadingBlock(id="h1", level=2, content=(TextNode(text="One"),)),
                Trees.group(
                    "g",
                    (
                        HeadingBlock(id="h2", level=3, content=(TextNode(text="Two"),)),
                        Trees.text("p2"),
                    ),
                ),
                HeadingBlock(id="h3", level=2, content=(TextNode(text="Three"),)),
            )
        )

        section = blocks.section("h2")

        assert section.ids() == ("h2", "p2")


class TestGroupRendering:
    """HTML nests a wrapper per group; text and numbering linearise children."""

    def test_html_nests_a_wrapper_per_group(self) -> None:
        rendered = str(BlockRenderer().render_blocks(Trees.document()))

        assert '<div class="cms-group cms-group--row">' in rendered
        assert '<div class="cms-group cms-group--grid">' in rendered
        assert rendered.index("cms-group--row") < rendered.index("Deep.")
        assert rendered.index("Deep.") < rendered.index("Sibling.")

    def test_children_are_sanitised_inside_the_wrapper(self) -> None:
        hostile = Trees.group(
            "g",
            (ParagraphBlock(id="p", content=(TextNode(text="<script>alert(1)</script>"),)),),
        )

        rendered = str(BlockRenderer().render_blocks(BlockList(root=(hostile,))))

        assert "<script>" not in rendered
        assert "&lt;script&gt;" in rendered

    def test_markdown_and_text_linearise_children(self) -> None:
        outer = Trees.document().root[0]

        assert outer.plain_text == "Deep.\n\nSibling."
        assert outer.markdown() == "Deep.\n\nSibling."

    def test_a_nested_heading_is_numbered_in_document_order(self) -> None:
        blocks = BlockList(
            root=(
                HeadingBlock(id="h1", level=2, content=(TextNode(text="Outer"),)),
                Trees.group(
                    "g",
                    (HeadingBlock(id="h2", level=3, content=(TextNode(text="Inner"),)),),
                ),
            )
        )

        plan = NumberingPlan.build(tuple(blocks.walk()))

        assert [(entry.block_id, entry.number) for entry in plan.entries] == [
            ("h1", "1"),
            ("h2", "1.1"),
        ]

    def test_the_text_projections_include_children(self) -> None:
        document = Trees.document()

        markdown = BlockTextRenderer.markdown(document)
        text = BlockTextRenderer.text(document)

        for projection in (markdown, text):
            assert "Deep." in projection
            assert "Sibling." in projection
            assert "After." in projection
        assert markdown.index("Deep.") < markdown.index("Sibling.")

    def test_a_scope_reaches_inside_a_container(self) -> None:
        blocks = BlockList(
            root=(
                Trees.group(
                    "g",
                    (
                        HeadingBlock(
                            id="h2", name="inner", level=3, content=(TextNode(text="Two"),)
                        ),
                        Trees.text("p2"),
                    ),
                ),
            )
        )

        by_name = ReadScope.parse("section:inner").select(blocks)
        by_id = ReadScope.parse("block:p2").select(blocks)

        assert by_name.ids() == ("h2", "p2")
        assert by_id.ids() == ("p2",)


class TestEditorTree:
    """The repeated rows flatten the tree and rebuild it for every operation."""

    def test_rows_flatten_depth_first_with_parent_and_depth(self) -> None:
        rows = EditorRow.rows(Trees.document())

        assert [(row.id, row.parent, row.depth) for row in rows] == [
            ("outer", "", 0),
            ("inner", "outer", 1),
            ("deep", "inner", 2),
            ("sibling", "outer", 1),
            ("after", "", 0),
        ]

    def test_the_form_rebuilds_the_tree(self) -> None:
        document = Trees.document()

        rebuilt = BlockEditor.apply(BlockEditorForm.from_values(Rows.of(document)))

        assert rebuilt == document

    def test_duplicating_a_container_copies_its_subtree(self) -> None:
        document = Trees.document()
        values = Rows.of(document) | {"operation": "duplicate:outer"}

        rebuilt = BlockEditor.apply(BlockEditorForm.from_values(values))

        assert [block.id for block in rebuilt.root] == ["outer", rebuilt.root[1].id, "after"]
        copy = rebuilt.root[1]
        assert copy.layout is GroupLayout.ROW
        assert copy.blocks[0].layout is GroupLayout.GRID
        assert copy.blocks[1].type == "paragraph"
        assert copy.blocks[0].id not in {"inner", "deep"}
        assert copy.blocks[0].blocks[0].id not in {"inner", "deep"}

    def test_removing_a_container_drops_its_subtree(self) -> None:
        values = Rows.of(Trees.document()) | {"operation": "remove:outer"}

        rebuilt = BlockEditor.apply(BlockEditorForm.from_values(values))

        assert [block.id for block in rebuilt.walk()] == ["after"]

    def test_move_stays_inside_the_container(self) -> None:
        document = Trees.document()

        moved = BlockEditor.apply(
            BlockEditorForm.from_values(Rows.of(document) | {"operation": "move-up:sibling"})
        )
        blocked = BlockEditor.apply(
            BlockEditorForm.from_values(Rows.of(document) | {"operation": "move-down:sibling"})
        )

        assert [block.id for block in moved.walk()] == [
            "outer",
            "sibling",
            "inner",
            "deep",
            "after",
        ]
        assert [block.id for block in blocked.walk()] == list(document.ids())

    def test_insert_after_a_child_stays_in_the_container(self) -> None:
        document = Trees.document()
        values = Rows.of(document) | {
            "operation": "insert",
            "insert_position": "3",
            "new_type": "paragraph",
            "new_text": "New.",
        }

        rebuilt = BlockEditor.apply(BlockEditorForm.from_values(values))

        assert [block.id for block in rebuilt.root[0].blocks] == [
            "inner",
            rebuilt.root[0].blocks[1].id,
            "sibling",
        ]
        assert rebuilt.root[0].blocks[1].plain_text == "New."

    def test_a_row_with_an_unknown_parent_is_refused(self) -> None:
        values = Rows.of(Trees.document())
        values["block_parent"][1] = "missing"

        with pytest.raises(ValidationError):
            BlockEditorForm.from_values(values)

    def test_a_row_chain_beyond_the_depth_limit_is_refused(self) -> None:
        values: dict[str, list[str]] = {
            "block_id": [f"g{level}" for level in range(1, 6)],
            "block_type": ["group"] * 5,
            "block_parent": ["", "g1", "g2", "g3", "g4"],
        }

        with pytest.raises(ValidationError):
            BlockEditorForm.from_values(values)


class TestNoJavascriptForm:
    """The rendered form carries the tree as parallel fields and round-trips."""

    async def test_nested_rows_render_and_round_trip(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        document = Trees.document()
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, document)
                document_id = created["document"]["id"]
                page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())
                response = await client.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "title": "Nested",
                        **Rows.of(document),
                    },
                    cookies=shell.cookies(),
                )
                draft = await Editor.draft(shell, document_id)

        html = page.text
        assert 'name="block_parent" value="outer"' in html
        assert 'data-block-parent="inner"' in html
        assert 'data-block-depth="2"' in html
        assert "cms-group cms-group--row" in html
        assert 'data-block-template="group"' in html
        assert 'name="new_layout"' in html
        assert response.status_code == 303
        assert draft is not None
        assert draft.blocks == document

    async def test_the_arabic_editor_stays_right_to_left(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, Trees.document())
                document_id = created["document"]["id"]
                page = await client.get(
                    f"{shell.base}/edit/{document_id}",
                    cookies={**shell.cookies(), "RHOSOCIAL_LOCALE": "ar"},
                )

        assert 'lang="ar" dir="rtl"' in page.text
        assert "مجموعة" in page.text
        assert "تخطيط المجموعة" in page.text
        assert 'data-block-depth="1"' in page.text
