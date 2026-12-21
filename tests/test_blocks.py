# tests/test_blocks.py
"""Invariants of the typed block model: vocabulary, limits and structure."""

import pytest
from pydantic import ValidationError
from support import Blocks, Identifiers

from rhosocial.cms.domain import (
    BlockList,
    CodeBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    MarkdownBlock,
    MermaidBlock,
    ParagraphBlock,
    QuoteBlock,
    TableBlock,
)
from rhosocial.cms.errors import BlockNotFoundError


def test_all_supported_types_validate() -> None:
    blocks = BlockList(Blocks.all_types())
    assert len(blocks) == 10
    assert {block.type for block in blocks.blocks()} == {
        "paragraph",
        "heading",
        "list",
        "table",
        "quote",
        "code",
        "markdown",
        "latex",
        "mermaid",
        "image",
    }


def test_unknown_block_type_is_rejected() -> None:
    with pytest.raises(ValidationError):
        BlockList.model_validate([{"id": "b1", "type": "video", "src": "clip.mp4"}])


def test_extra_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        ParagraphBlock.model_validate(
            {"id": "b1", "type": "paragraph", "text": "Hi", "html": "<b>Hi</b>"}
        )


def test_image_cannot_carry_a_url() -> None:
    with pytest.raises(ValidationError):
        ImageBlock.model_validate(
            {
                "id": "b1",
                "type": "image",
                "media_id": str(Identifiers.MEDIA),
                "alt": "A diagram",
                "src": "https://example.test/diagram.png",
            }
        )


def test_duplicate_block_ids_are_rejected() -> None:
    with pytest.raises(ValidationError):
        BlockList(
            (
                ParagraphBlock(id="b1", text="One"),
                HeadingBlock(id="b1", level=2, text="Two"),
            )
        )


def test_block_count_is_bounded() -> None:
    accepted = tuple(
        ParagraphBlock(id=f"b{index}", text="x") for index in range(BlockList.MAX_BLOCKS)
    )
    assert len(BlockList(accepted)) == 500
    too_many = (*accepted, ParagraphBlock(id="overflow", text="x"))
    with pytest.raises(ValidationError):
        BlockList(too_many)


def test_heading_level_is_bounded() -> None:
    assert HeadingBlock(id="b1", level=1, text="Top").level == 1
    assert HeadingBlock(id="b2", level=6, text="Deep").level == 6
    for level in (0, 7):
        with pytest.raises(ValidationError):
            HeadingBlock(id="b1", level=level, text="Bad")


def test_text_length_is_bounded() -> None:
    limit = 20_000
    assert len(ParagraphBlock(id="b1", text="x" * limit).text) == limit
    with pytest.raises(ValidationError):
        ParagraphBlock(id="b1", text="x" * (limit + 1))


def test_text_normalises_line_endings_to_lf() -> None:
    block = ParagraphBlock(id="b1", text="a\r\nb\rc")
    assert block.text == "a\nb\nc"


def test_text_rejects_control_characters() -> None:
    for bad in ("nul\x00here", "bell\x07here"):
        with pytest.raises(ValidationError):
            ParagraphBlock(id="b1", text=bad)
    assert ParagraphBlock(id="b1", text="line\nnext\tcell").text == "line\nnext\tcell"


def test_required_text_is_not_blank() -> None:
    with pytest.raises(ValidationError):
        ParagraphBlock(id="b1", text="   ")


def test_block_ids_follow_the_wire_pattern() -> None:
    with pytest.raises(ValidationError):
        ParagraphBlock(id="bad id!", text="Hi")
    with pytest.raises(ValidationError):
        ParagraphBlock(id="", text="Hi")


def test_table_rows_must_match_the_width() -> None:
    with pytest.raises(ValidationError):
        TableBlock.model_validate(
            {
                "id": "t1",
                "type": "table",
                "header": ["Name", "Role"],
                "rows": [["Ada"]],
            }
        )


def test_table_needs_at_least_one_column() -> None:
    with pytest.raises(ValidationError):
        TableBlock.model_validate({"id": "t1", "type": "table", "rows": [[]]})


def test_table_without_header_uses_the_first_row_width() -> None:
    table = TableBlock(id="t1", rows=(("a", "b"), ("c", "d")))
    assert len(table.rows) == 2


def test_table_row_and_column_limits() -> None:
    rows = tuple((str(index),) for index in range(TableBlock.MAX_ROWS))
    assert len(TableBlock(id="t1", rows=rows).rows) == 200
    with pytest.raises(ValidationError):
        TableBlock(id="t1", rows=(*rows, ("overflow",)))
    wide_header = tuple(f"c{index}" for index in range(TableBlock.MAX_COLUMNS + 1))
    with pytest.raises(ValidationError):
        TableBlock(id="t2", header=wide_header, rows=(wide_header,))


def test_list_requires_items() -> None:
    with pytest.raises(ValidationError):
        ListBlock(id="l1", items=())
    with pytest.raises(ValidationError):
        ListBlock(id="l1", items=("ok", "   "))


def test_list_item_limit() -> None:
    items = tuple(f"item {index}" for index in range(ListBlock.MAX_ITEMS))
    assert len(ListBlock(id="l1", items=items).items) == 1_000
    with pytest.raises(ValidationError):
        ListBlock(id="l1", items=(*items, "overflow"))


def test_image_requires_alt_text_unless_decorative() -> None:
    with pytest.raises(ValidationError):
        ImageBlock(id="i1", media_id=Identifiers.MEDIA)
    assert ImageBlock(id="i1", media_id=Identifiers.MEDIA, decorative=True).alt == ""
    with pytest.raises(ValidationError):
        ImageBlock(
            id="i1",
            media_id=Identifiers.MEDIA,
            alt="Described",
            decorative=True,
        )


def test_image_references_media_by_id_only() -> None:
    image = ImageBlock(
        id="i1",
        media_id=Identifiers.MEDIA,
        alt="A diagram",
        caption="Blocks compose.",
    )
    assert image.media_id == Identifiers.MEDIA
    assert set(image.model_dump()) == {
        "id",
        "meta",
        "type",
        "media_id",
        "alt",
        "caption",
        "decorative",
    }


def test_code_language_is_a_token() -> None:
    assert CodeBlock(id="c1", language="python", text="pass").language == "python"
    with pytest.raises(ValidationError):
        CodeBlock(id="c1", language="not a language", text="pass")


def test_quote_attribution_is_optional() -> None:
    assert QuoteBlock(id="q1", text="Hi").attribution is None
    assert QuoteBlock(id="q1", text="Hi", attribution="Ada").attribution == "Ada"


def test_latex_display_defaults_to_inline() -> None:
    assert LatexBlock(id="x1", text="a^2").display is False
    assert LatexBlock(id="x1", text="a^2", display=True).display is True


def test_markdown_and_mermaid_carry_text() -> None:
    assert MarkdownBlock(id="m1", text="**hi**").text == "**hi**"
    assert MermaidBlock(id="m2", text="graph TD; A-->B;").text == "graph TD; A-->B;"


def test_block_list_lookup_and_order() -> None:
    blocks = BlockList(Blocks.all_types())
    assert blocks.ids()[0] == "b1"
    assert blocks.by_id("b2").type == "heading"
    with pytest.raises(BlockNotFoundError):
        blocks.by_id("missing")


def test_blocks_are_frozen() -> None:
    block = ParagraphBlock(id="b1", text="Hi")
    with pytest.raises(ValidationError):
        block.text = "Changed"
