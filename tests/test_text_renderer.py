# tests/test_text_renderer.py
"""The Markdown and plain-text block projections.

Every one of the twelve block types is projected in both formats, hostile
content is shown to stay inside the syntax it was given, and the output bound
is exercised without materialising a ten-megabyte document.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from support import Identifiers

from rhosocial.cms.adapters.text.render import (
    BlockTextRenderer,
    ReadScope,
    ScopeNotFoundError,
)
from rhosocial.cms.domain import (
    BlockList,
    CodeBlock,
    DividerBlock,
    EmbedBlock,
    EmphasisNode,
    FootnoteRefNode,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    LinkNode,
    ListBlock,
    MarkdownBlock,
    MathNode,
    MermaidBlock,
    ParagraphBlock,
    QuoteBlock,
    ReferenceNode,
    StrongNode,
    TableBlock,
    TextNode,
)

MEDIA = UUID("018f4a1e-0000-7000-8000-000000000301")


class Content:
    """Block lists for the projection tests."""

    @staticmethod
    def all_types() -> BlockList:
        """One block of every type, with a rich inline run in the first one."""
        return BlockList(
            root=(
                ParagraphBlock(
                    id="p1",
                    content=(
                        TextNode(text="Plain "),
                        StrongNode(children=(TextNode(text="strong"),)),
                        EmphasisNode(children=(TextNode(text="em"),)),
                        TextNode(text=" "),
                        # CodeNode is not in this import list on purpose: the
                        # inline projections are the AST's own, so a plain
                        # run plus the container nodes is enough here.
                        LinkNode(
                            href="https://example.com",
                            children=(TextNode(text="link"),),
                        ),
                        TextNode(text=" "),
                        MathNode(source="a^2"),
                        TextNode(text=" "),
                        ReferenceNode(target="fig-arch"),
                        TextNode(text=" "),
                        FootnoteRefNode(target="note-1"),
                    ),
                ),
                HeadingBlock(
                    id="h1",
                    name="heading",
                    level=2,
                    content=(TextNode(text="Heading"),),
                ),
                ListBlock(id="l1", items=("one", "two")),
                ListBlock(id="l2", ordered=True, items=("first", "second")),
                TableBlock(
                    id="t1",
                    header=("Name", "Role"),
                    rows=(("Ada", "Author"), ("Grace", "Reviewer")),
                ),
                QuoteBlock(
                    id="q1",
                    content=(TextNode(text="Quoted."),),
                    attribution="RhoSocial",
                ),
                CodeBlock(id="c1", language="python", content=(TextNode(text="print('hi')"),)),
                MarkdownBlock(id="m1", content=(TextNode(text="**bold** and `code`"),)),
                LatexBlock(id="x1", content=(TextNode(text="E = mc^2"),), display=True),
                MermaidBlock(id="g1", content=(TextNode(text="graph TD; A-->B;"),)),
                ImageBlock(
                    id="i1",
                    name="figure",
                    media_id=MEDIA,
                    alt="A diagram",
                    caption="Figure one",
                ),
                DividerBlock(id="d1"),
                EmbedBlock(
                    id="e1",
                    url="https://example.com/embed",
                    title="Example embed",
                ),
            )
        )


class TestMarkdownProjection:
    """The Markdown arm of every block type."""

    def test_every_block_type_has_its_markdown_syntax(self) -> None:
        body = BlockTextRenderer.markdown(Content.all_types())

        # Inline AST projections are reused verbatim.
        assert "**strong**" in body
        assert "*em*" in body
        assert "[link](https://example.com)" in body
        assert "$a^2$" in body
        # A reference without a numbering plan keeps its authored target.
        assert "@fig-arch" in body
        assert "[^note-1]" in body
        # Block-level structure.
        assert "## Heading" in body
        assert "- one\n- two" in body
        assert "1. first\n2. second" in body
        assert "| Name | Role |\n| --- | --- |\n| Ada | Author |\n| Grace | Reviewer |" in body
        assert "> Quoted.\n> -- RhoSocial" in body
        assert "```python\nprint('hi')\n```" in body
        assert "**bold** and `code`" in body
        assert "$$\nE = mc^2\n$$" in body
        assert "```mermaid\ngraph TD; A-->B;\n```" in body
        assert f"![A diagram](media:{MEDIA})" in body
        assert "*Figure one*" in body
        assert "\n---\n" in body
        assert "[Example embed](<https://example.com/embed>)" in body

    def test_blocks_are_separated_by_a_blank_line(self) -> None:
        body = BlockTextRenderer.markdown(Content.all_types())

        assert "\n\n" in body
        assert not body.startswith("\n")
        assert not body.endswith("\n")


class TestTextProjection:
    """The plain-text arm: markers removed, reading order kept."""

    def test_every_block_type_is_linearised(self) -> None:
        body = BlockTextRenderer.text(Content.all_types())

        assert "Plain strongem link a^2 @fig-arch [^note-1]" in body
        assert "Heading" in body
        assert "- one\n- two" in body
        assert "1. first\n2. second" in body
        assert "Name | Role\nAda | Author\nGrace | Reviewer" in body
        assert "Quoted.\n-- RhoSocial" in body
        assert "    print('hi')" in body
        assert "**bold** and `code`" in body
        assert "E = mc^2" in body
        assert "[Diagram]\ngraph TD; A-->B;" in body
        assert "[Image: A diagram]\nFigure one" in body
        assert "\n---\n" in body
        assert "Example embed: https://example.com/embed" in body

    def test_text_has_no_markdown_markers(self) -> None:
        body = BlockTextRenderer.text(Content.all_types())

        assert "## " not in body
        assert "```" not in body
        assert "| ---" not in body


class TestHostileContent:
    """Hostile payloads stay inside the syntax their block owns."""

    def test_a_code_block_cannot_close_its_fence(self) -> None:
        blocks = BlockList(
            root=(
                CodeBlock(
                    id="c1",
                    language="python",
                    content=(TextNode(text="```\n```python\nprint('escaped?')\n```"),),
                ),
            )
        )

        body = BlockTextRenderer.markdown(blocks)

        opening = body.split("\n", 1)[0]
        fence = opening[: len(opening) - len("python")]
        assert opening == "````python"
        assert body.endswith(fence)

    def test_a_mermaid_block_cannot_close_its_fence(self) -> None:
        blocks = BlockList(
            root=(MermaidBlock(id="g1", content=(TextNode(text="graph TD;\n```"),)),)
        )

        body = BlockTextRenderer.markdown(blocks)

        assert body.startswith("````mermaid")
        assert body.endswith("````")

    def test_table_cells_cannot_split_the_row(self) -> None:
        blocks = BlockList(
            root=(
                TableBlock(
                    id="t1",
                    header=("a | b", "c"),
                    rows=(("line\nbreak", "back\\slash"),),
                ),
            )
        )

        body = BlockTextRenderer.markdown(blocks)

        assert "| a \\| b | c |" in body
        assert "| line break | back\\\\slash |" in body
        assert len(body.split("\n")) == 3

    def test_a_paragraph_cannot_open_a_new_block(self) -> None:
        blocks = BlockList(
            root=(ParagraphBlock(id="p1", content=(TextNode(text="safe\n# Heading\n> quote"),)),)
        )

        body = BlockTextRenderer.markdown(blocks)

        assert "\\# Heading" in body
        assert "\\> quote" in body
        assert not any(line.startswith("#") for line in body.split("\n"))

    def test_a_quote_stays_quoted_across_lines(self) -> None:
        blocks = BlockList(
            root=(
                QuoteBlock(
                    id="q1",
                    content=(TextNode(text="first\n# second\n\nthird"),),
                ),
            )
        )

        body = BlockTextRenderer.markdown(blocks)

        assert all(line.startswith(">") for line in body.split("\n"))

    def test_a_list_item_continuation_stays_in_the_item(self) -> None:
        blocks = BlockList(root=(ListBlock(id="l1", items=("first\n# escape",)),))

        body = BlockTextRenderer.markdown(blocks)

        assert body == "- first\n  \\# escape"

    def test_an_unclosed_markdown_fence_is_closed(self) -> None:
        blocks = BlockList(
            root=(MarkdownBlock(id="m1", content=(TextNode(text="before\n```\nopen"),)),)
        )

        body = BlockTextRenderer.markdown(blocks)

        assert body.endswith("```")
        assert body.count("```") == 2

    def test_brackets_in_labels_are_escaped(self) -> None:
        blocks = BlockList(
            root=(
                ImageBlock(id="i1", media_id=MEDIA, alt="a ] b"),
                EmbedBlock(id="e1", url="https://example.com/x", title="a ] title"),
            )
        )

        body = BlockTextRenderer.markdown(blocks)

        assert "![a \\] b](media:" in body
        assert "[a \\] title](<https://example.com/x>)" in body

    def test_math_delimiters_survive_their_own_source(self) -> None:
        blocks = BlockList(
            root=(
                LatexBlock(id="x1", content=(TextNode(text="a $$ b"),), display=True),
                LatexBlock(id="x2", content=(TextNode(text="c $ d"),), display=False),
            )
        )

        body = BlockTextRenderer.markdown(blocks)

        assert "\\[\na $$ b\n\\]" in body
        assert "\\(c $ d\\)" in body


class TestBounds:
    """The output is bounded and says when the bound applied."""

    def test_the_default_bound_is_ten_megabytes(self) -> None:
        assert BlockTextRenderer.MAX_OUTPUT == 10 * 1024 * 1024

    def test_output_is_cut_at_the_bound(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(BlockTextRenderer, "MAX_OUTPUT", 120)
        blocks = BlockList(
            root=tuple(
                ParagraphBlock(id=f"p{index}", content=(TextNode(text="x" * 40),))
                for index in range(10)
            )
        )

        body = BlockTextRenderer.markdown(blocks)

        assert len(body) <= 120
        assert body.endswith("[output truncated]")

    def test_output_under_the_bound_is_complete(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(BlockTextRenderer, "MAX_OUTPUT", 1_000)
        blocks = BlockList(root=(ParagraphBlock(id="p1", content=(TextNode(text="short"),)),))

        body = BlockTextRenderer.markdown(blocks)

        assert body == "short"
        assert "[output truncated]" not in body


class TestReadScope:
    """The scope vocabulary shared by REST and MCP."""

    def test_document_is_the_default(self) -> None:
        scope = ReadScope.parse("document")

        assert scope.label == "document"
        assert scope.select(Content.all_types()).ids() == Content.all_types().ids()

    def test_section_selects_the_heading_range(self) -> None:
        blocks = BlockList(
            root=(
                HeadingBlock(id="h1", name="one", level=2, content=(TextNode(text="One"),)),
                ParagraphBlock(id="p1", content=(TextNode(text="in one"),)),
                HeadingBlock(id="h2", name="two", level=2, content=(TextNode(text="Two"),)),
                ParagraphBlock(id="p2", content=(TextNode(text="in two"),)),
            )
        )

        assert ReadScope.parse("section:one").select(blocks).ids() == ("h1", "p1")
        assert ReadScope.parse("section:two").select(blocks).ids() == ("h2", "p2")

    def test_block_selects_by_name_or_id(self) -> None:
        blocks = Content.all_types()

        selected = ReadScope.parse("block:h1,i1").select(blocks)

        assert selected.ids() == ("h1", "i1")

    def test_the_same_block_named_twice_is_selected_once(self) -> None:
        blocks = Content.all_types()

        selected = ReadScope.parse("block:h1,heading").select(blocks)

        assert selected.ids() == ("h1",)

    def test_an_unknown_section_is_typed(self) -> None:
        with pytest.raises(ScopeNotFoundError) as caught:
            ReadScope.parse("section:missing").select(Content.all_types())

        assert caught.value.code == "section_not_found"

    def test_an_unknown_block_is_typed(self) -> None:
        with pytest.raises(ScopeNotFoundError) as caught:
            ReadScope.parse("block:missing").select(Content.all_types())

        assert caught.value.code == "block_not_found"

    def test_a_block_selection_is_unique(self) -> None:
        with pytest.raises(ValueError):
            ReadScope.parse("block:a,A")

    def test_a_selection_is_bounded(self) -> None:
        with pytest.raises(ValueError):
            ReadScope.parse("block:" + ",".join(f"b{index}" for index in range(101)))


class TestReferencesWithoutAPlan:
    """A reference keeps its authored target when nothing resolves it."""

    def test_markdown_and_text_both_keep_the_target(self) -> None:
        blocks = BlockList(
            root=(ParagraphBlock(id="p1", content=(ReferenceNode(target="fig-arch"),)),)
        )

        assert BlockTextRenderer.markdown(blocks) == "@fig-arch"
        assert BlockTextRenderer.text(blocks) == "@fig-arch"

    def test_the_media_id_is_a_stable_reference(self) -> None:
        blocks = BlockList(root=(ImageBlock(id="i1", media_id=Identifiers.MEDIA, alt="A"),))

        assert f"media:{Identifiers.MEDIA}" in BlockTextRenderer.markdown(blocks)
