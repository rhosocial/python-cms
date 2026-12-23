# tests/test_inline_ast.py
"""The inline AST: bounds, projections, block names and the editor round trip.

No database and no HTTP: the value objects, the whitelist renderer and the
form-to-block rebuild are exercised directly.
"""

import json

import pytest
from pydantic import ValidationError

from rhosocial.cms.adapters.web.forms import BlockEditorForm
from rhosocial.cms.adapters.web.pages import EditorRow
from rhosocial.cms.adapters.web.render import BlockRenderer, HtmlAllowlist, MarkdownProjection
from rhosocial.cms.controllers.web import BlockEditor
from rhosocial.cms.domain import (
    BlockList,
    CodeBlock,
    CodeNode,
    EmphasisNode,
    FootnoteRefNode,
    HeadingBlock,
    InlineNode,
    InlineRules,
    LatexBlock,
    LinkNode,
    MarkdownBlock,
    MathNode,
    MermaidBlock,
    ParagraphBlock,
    ReferenceNode,
    StrongNode,
    TextNode,
)


class Sample:
    """Small builders shared by the tests."""

    @staticmethod
    def text(value: str = "Hello") -> TextNode:
        return TextNode(text=value)

    @staticmethod
    def rich() -> ParagraphBlock:
        return ParagraphBlock(
            id="p1",
            name="intro",
            content=(
                TextNode(text="Hello "),
                StrongNode(children=(TextNode(text="bold"),)),
                TextNode(text=" and "),
                EmphasisNode(children=(TextNode(text="soft"),)),
            ),
        )


class TestNodeProjections:
    """Each node projects to plain text, Markdown and escaped HTML."""

    def test_text_escapes_html(self) -> None:
        node = TextNode(text="<script>alert(1)</script> & more")

        assert node.plain_text() == "<script>alert(1)</script> & more"
        assert node.markdown() == "<script>alert(1)</script> & more"
        assert node.html() == "&lt;script&gt;alert(1)&lt;/script&gt; &amp; more"

    def test_emphasis_nodes_wrap_their_children(self) -> None:
        strong = StrongNode(children=(TextNode(text="bold"),))
        emphasis = EmphasisNode(children=(TextNode(text="soft"),))

        assert strong.plain_text() == "bold"
        assert strong.markdown() == "**bold**"
        assert strong.html() == "<strong>bold</strong>"
        assert emphasis.plain_text() == "soft"
        assert emphasis.markdown() == "*soft*"
        assert emphasis.html() == "<em>soft</em>"

    def test_code_uses_a_fence_longer_than_its_backticks(self) -> None:
        node = CodeNode(text="a `b`")

        assert node.plain_text() == "a `b`"
        assert node.markdown() == "`` a `b` ``"
        assert node.html() == "<code>a `b`</code>"

    def test_reference_math_and_footnote_project(self) -> None:
        content = (
            ReferenceNode(target="arch-overview"),
            MathNode(source="E = mc^2"),
            FootnoteRefNode(target="note-1"),
        )

        assert "".join(node.plain_text() for node in content) == ("@arch-overviewE = mc^2[^note-1]")
        assert "".join(node.markdown() for node in content) == ("@arch-overview$E = mc^2$[^note-1]")
        assert "".join(node.html() for node in content) == (
            '<span class="cms-reference">@arch-overview</span>'
            '<span class="cms-math">E = mc^2</span>'
            '<span class="cms-footnote-ref">[^note-1]</span>'
        )

    def test_display_math_is_marked(self) -> None:
        node = MathNode(source="\\int_0^1 x dx", display=True)

        assert node.markdown() == "$$\\int_0^1 x dx$$"
        assert 'class="cms-math cms-math-display"' in node.html()

    def test_reference_targets_are_block_ids_or_names(self) -> None:
        assert ReferenceNode(target="b6d5b410d0db").target == "b6d5b410d0db"
        assert ReferenceNode(target="arch-overview").target == "arch-overview"
        assert ReferenceNode(target="章节-1").target == "章节-1"
        for bad in ("bad target", "123", "a/b", ""):
            with pytest.raises(ValidationError):
                ReferenceNode(target=bad)


class TestLinkAddresses:
    """Only http(s), mailto and relative addresses survive validation."""

    @pytest.mark.parametrize(
        "href",
        [
            "https://example.com/page",
            "http://example.com",
            "mailto:author@example.com",
            "/docs/page",
            "#section",
            "page.html?x=1",
        ],
    )
    def test_allowed_addresses(self, href: str) -> None:
        node = LinkNode(href=href, children=(TextNode(text="x"),))

        assert node.href == href

    @pytest.mark.parametrize(
        "href",
        [
            "javascript:alert(1)",
            "data:text/html,<script>",
            "vbscript:msgbox(1)",
            "//evil.example/page",
            "\\\\evil.example\\page",
        ],
    )
    def test_rejected_addresses(self, href: str) -> None:
        with pytest.raises(ValidationError):
            LinkNode(href=href, children=(TextNode(text="x"),))

    def test_link_html_escapes_the_address(self) -> None:
        node = LinkNode(
            href="https://example.com/?a=1&b=2",
            children=(TextNode(text="site"),),
        )

        assert node.html() == (
            '<a href="https://example.com/?a=1&amp;b=2" ' 'rel="noopener noreferrer">site</a>'
        )


class TestModelBounds:
    """The models themselves refuse an oversized or invisible payload."""

    def test_text_length_is_bounded(self) -> None:
        assert TextNode(text="x" * InlineRules.MAX_TEXT).text_length() == InlineRules.MAX_TEXT
        with pytest.raises(ValidationError):
            TextNode(text="x" * (InlineRules.MAX_TEXT + 1))

    def test_total_text_is_bounded(self) -> None:
        half = TextNode(text="x" * (InlineRules.MAX_TOTAL_TEXT // 2))
        with pytest.raises(ValidationError):
            ParagraphBlock(id="b1", content=(half, half, half))

    def test_node_count_is_bounded(self) -> None:
        nodes = tuple(TextNode(text="x") for _ in range(InlineRules.MAX_NODES))
        assert len(ParagraphBlock(id="b1", content=nodes).content) == InlineRules.MAX_NODES
        with pytest.raises(ValidationError):
            ParagraphBlock(id="b2", content=(*nodes, TextNode(text="y")))

    def test_depth_is_bounded(self) -> None:
        node: InlineNode = TextNode(text="deep")
        for _ in range(InlineRules.MAX_DEPTH - 1):
            node = StrongNode(children=(node,))
        assert node.depth() == InlineRules.MAX_DEPTH
        with pytest.raises(ValidationError):
            StrongNode(children=(node,))

    def test_blank_content_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            ParagraphBlock(id="b1", content=(TextNode(text="   "),))
        with pytest.raises(ValidationError):
            ParagraphBlock(id="b1", content=())

    def test_an_unknown_node_kind_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            ParagraphBlock.model_validate(
                {
                    "id": "b1",
                    "type": "paragraph",
                    "content": [{"kind": "blink", "text": "x"}],
                }
            )

    def test_control_characters_are_refused(self) -> None:
        with pytest.raises(ValidationError):
            TextNode(text="nul\x00here")
        assert TextNode(text="line\nnext\tcell").plain_text() == "line\nnext\tcell"

    def test_nodes_are_frozen(self) -> None:
        node = TextNode(text="Hi")

        with pytest.raises(ValidationError):
            node.text = "Changed"


class TestLegacyText:
    """Old plain-text payloads load unchanged as one text node."""

    def test_the_text_key_is_upgraded(self) -> None:
        blocks = BlockList.model_validate(
            [
                {"id": "b1", "type": "paragraph", "text": "Old."},
                {
                    "id": "b2",
                    "type": "heading",
                    "level": 2,
                    "text": "Title",
                    "meta": {},
                },
            ]
        )

        assert isinstance(blocks.root[0], ParagraphBlock)
        assert isinstance(blocks.root[1], HeadingBlock)
        assert blocks.root[0].plain_text == "Old."
        assert blocks.root[0].content == (TextNode(text="Old."),)
        assert blocks.root[1].text == "Title"

    def test_a_bare_string_content_is_upgraded(self) -> None:
        block = ParagraphBlock.model_validate(
            {"id": "b1", "type": "paragraph", "content": "Plain."}
        )

        assert block.content == (TextNode(text="Plain."),)

    def test_a_list_of_strings_is_upgraded(self) -> None:
        block = ParagraphBlock.model_validate(
            {"id": "b1", "type": "paragraph", "content": ["One ", "Two"]}
        )

        assert block.content == (TextNode(text="One "), TextNode(text="Two"))

    def test_content_and_legacy_text_together_are_refused(self) -> None:
        with pytest.raises(ValidationError):
            ParagraphBlock.model_validate(
                {"id": "b1", "type": "paragraph", "content": "New", "text": "Old"}
            )

    def test_serialization_has_content_and_no_text(self) -> None:
        payload = ParagraphBlock.model_validate(
            {"id": "b1", "type": "paragraph", "text": "Hi"}
        ).model_dump(mode="json")

        assert "text" not in payload
        assert payload["content"] == [{"kind": "text", "text": "Hi"}]

    def test_the_persisted_payload_round_trips(self) -> None:
        blocks = BlockList(
            root=(Sample.rich(), CodeBlock(id="c1", content=(TextNode(text="pass"),)))
        )

        assert BlockList.model_validate(blocks.model_dump(mode="json")) == blocks


class TestBlockNames:
    """A block name is an optional, unique, slug-shaped alias."""

    def test_names_follow_the_slug_alphabet(self) -> None:
        assert ParagraphBlock(id="b1", name="intro", content=(Sample.text("x"),)).name == "intro"
        assert ParagraphBlock(id="b1", name="章节-1", content=(Sample.text("x"),)).name == "章节-1"
        assert ParagraphBlock(id="b1", name="fig_2", content=(Sample.text("x"),)).name == "fig_2"

    @pytest.mark.parametrize("name", ["bad name", "a/b", "has.dot", "-", "١٢٣", "123"])
    def test_invalid_names_are_refused(self, name: str) -> None:
        with pytest.raises(ValidationError):
            ParagraphBlock(id="b1", name=name, content=(Sample.text("x"),))

    @pytest.mark.parametrize("name", ["head", "Published", "DRAFT", "latest"])
    def test_reserved_names_are_refused_case_insensitively(self, name: str) -> None:
        with pytest.raises(ValidationError):
            ParagraphBlock(id="b1", name=name, content=(Sample.text("x"),))

    def test_names_are_unique_within_a_document(self) -> None:
        first = ParagraphBlock(id="b1", name="intro", content=(Sample.text("One"),))
        second = ParagraphBlock(id="b2", name="intro", content=(Sample.text("Two"),))
        with pytest.raises(ValidationError):
            BlockList(root=(first, second))

    def test_uniqueness_ignores_case(self) -> None:
        first = ParagraphBlock(id="b1", name="Intro", content=(Sample.text("One"),))
        second = ParagraphBlock(id="b2", name="intro", content=(Sample.text("Two"),))
        with pytest.raises(ValidationError):
            BlockList(root=(first, second))

    def test_unnamed_blocks_do_not_collide(self) -> None:
        blocks = BlockList(
            root=(
                ParagraphBlock(id="b1", content=(Sample.text("One"),)),
                ParagraphBlock(id="b2", content=(Sample.text("Two"),)),
            )
        )

        assert [block.name for block in blocks.blocks()] == [None, None]

    def test_a_name_longer_than_the_limit_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            ParagraphBlock(id="b1", name="x" * 81, content=(Sample.text("x"),))


class TestWhitelistRenderer:
    """Block content is hostile input: the renderer escapes before it tags."""

    def test_paragraph_renders_the_inline_ast(self) -> None:
        rendered = BlockRenderer().render_blocks(BlockList(root=(Sample.rich(),)))

        assert "<p>Hello <strong>bold</strong> and <em>soft</em></p>" in rendered

    def test_inline_html_is_escaped(self) -> None:
        block = ParagraphBlock(
            id="p1",
            content=(TextNode(text="<script>alert(1)</script>"),),
        )
        rendered = BlockRenderer().render_blocks(BlockList(root=(block,)))

        assert "&lt;script&gt;" in rendered
        assert "<script>" not in rendered

    def test_a_link_keeps_its_allowed_address(self) -> None:
        block = ParagraphBlock(
            id="p1",
            content=(
                LinkNode(
                    href="https://example.com/page",
                    children=(TextNode(text="site"),),
                ),
            ),
        )
        rendered = BlockRenderer().render_blocks(BlockList(root=(block,)))

        assert '<a href="https://example.com/page"' in rendered
        assert ">site</a>" in rendered

    def test_code_markdown_latex_and_mermaid_stay_literal(self) -> None:
        blocks = BlockList(
            root=(
                CodeBlock(id="c1", content=(TextNode(text="<b>not bold</b>"),)),
                MarkdownBlock(id="m1", content=(TextNode(text="**bold**"),)),
                LatexBlock(id="x1", content=(TextNode(text="\\href{javascript:alert(1)}{x}"),)),
                MermaidBlock(id="g1", content=(TextNode(text="<script>alert(2)</script>"),)),
            )
        )
        rendered = BlockRenderer().render_blocks(blocks)

        assert "<pre><code>&lt;b&gt;not bold&lt;/b&gt;</code></pre>" in rendered
        assert "<strong>bold</strong>" in rendered
        assert 'href="javascript:' not in rendered
        assert "<script>" not in rendered

    def test_the_allowlist_takes_relative_and_mailto_links_but_not_scripts(self) -> None:
        assert HtmlAllowlist.safe_url("mailto:a@b.c") == "mailto:a@b.c"
        assert HtmlAllowlist.safe_url("#fragment") == "#fragment"
        assert HtmlAllowlist.safe_url("/docs/page") == "/docs/page"
        assert HtmlAllowlist.safe_url("javascript:alert(1)") is None
        assert HtmlAllowlist.safe_url("//evil.example") is None
        assert HtmlAllowlist.safe_url("relative", image=True) is None
        assert HtmlAllowlist.safe_url("/media/x", image=True) == "/media/x"

    def test_markdown_projection_still_refuses_a_script_link(self) -> None:
        rendered = MarkdownProjection().render("[bad](javascript:alert(1))")

        assert 'href="javascript:' not in rendered
        assert "<a" not in rendered


class TestEditorFormRoundTrip:
    """The no-JavaScript form posts plain text, which becomes one text node."""

    def test_a_submitted_textarea_becomes_a_text_node(self) -> None:
        values = {
            "block_id": ["b1"],
            "block_type": ["paragraph"],
            "block_text": ["Hello <world>"],
        }
        blocks = BlockEditor.apply(BlockEditorForm.from_values(values))

        assert isinstance(blocks.root[0], ParagraphBlock)
        assert blocks.root[0].content == (TextNode(text="Hello <world>"),)
        assert blocks.root[0].plain_text == "Hello <world>"

    def test_a_rich_block_projects_to_plain_text_in_the_form(self) -> None:
        row = EditorRow.from_block(0, Sample.rich(), {})

        assert row.text == "Hello bold and soft"
        assert "content" not in row.extra
        assert row.extra["name"] == "intro"

        values = {
            "block_id": [row.id],
            "block_type": [row.type],
            "block_text": [row.text],
            "block_extra": [json.dumps(row.extra)],
        }
        blocks = BlockEditor.apply(BlockEditorForm.from_values(values))

        # Editing through the plain form flattens the AST to one text node.
        assert isinstance(blocks.root[0], ParagraphBlock)
        assert blocks.root[0].content == (TextNode(text="Hello bold and soft"),)
        assert blocks.root[0].name == "intro"

    def test_an_inserted_block_gets_a_text_node(self) -> None:
        values = {
            "operation": "insert",
            "insert_position": ["0"],
            "new_type": ["heading"],
            "new_text": ["Inserted"],
            "new_level": ["3"],
        }
        blocks = BlockEditor.apply(BlockEditorForm.from_values(values))

        assert blocks.root[0].type == "heading"
        assert blocks.root[0].plain_text == "Inserted"
        assert blocks.root[0].level == 3
