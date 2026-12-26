# tests/test_web_editor_ast.py
"""The inline AST round trip and the conflict recovery path of the editor.

Two layers, like the rest of the Web tests:

* the form models alone -- ``block_content`` is bounded, parsed by the
  domain's own inline models and preferred over the plain ``block_text``;
* the Web surface on SQLite -- an autosave carries the AST, a bad payload is a
  typed 422, the rendered canvas exposes the serialisation markers, and the
  conflict page offers a recovery path instead of overwriting the canvas.

No browser runs: editor.js is checked statically, like the other canvas tests.
"""

from __future__ import annotations

import html as html_module
import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_web_editor import Editor, Samples
from test_web_editor_wysiwyg import Canvas, Pages
from test_web_surface import sqlite_shell

from rhosocial.cms.adapters.web.forms import BlockEditorForm, BlockRow
from rhosocial.cms.adapters.web.pages import EditorRow
from rhosocial.cms.controllers.web import BlockEditor
from rhosocial.cms.domain import (
    BlockList,
    EmphasisNode,
    HeadingBlock,
    InlineNode,
    InlineRules,
    LinkNode,
    ParagraphBlock,
    ReferenceNode,
    StrongNode,
    TableBlock,
    TextNode,
)

SCRIPT = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web/static/editor.js"


class Content:
    """Inline AST payloads, in the shape the browser posts them."""

    @staticmethod
    def json(nodes: tuple[InlineNode, ...]) -> str:
        return json.dumps([node.model_dump(mode="json") for node in nodes])

    @staticmethod
    def plain(nodes: tuple[InlineNode, ...]) -> str:
        return "".join(node.plain_text() for node in nodes)

    @staticmethod
    def rich() -> tuple[InlineNode, ...]:
        return (
            TextNode(text="Hello "),
            StrongNode(children=(TextNode(text="bold"),)),
            TextNode(text=" and "),
            EmphasisNode(children=(TextNode(text="soft"),)),
            TextNode(text=" "),
            LinkNode(href="https://example.com/page", children=(TextNode(text="site"),)),
            TextNode(text=" "),
            ReferenceNode(target="intro"),
        )

    @classmethod
    def values(
        cls,
        content: str,
        *,
        text: str = "Hello bold and soft site @intro",
        block_id: str = "p1",
        kind: str = "paragraph",
    ) -> dict[str, list[str]]:
        return {
            "block_id": [block_id],
            "block_type": [kind],
            "block_text": [text],
            "block_content": [content],
        }


class Markup:
    """Read one rendered attribute back as the browser would see it."""

    @staticmethod
    def attribute(html: str, name: str) -> str:
        match = re.search(rf'{name}=(["\'])(.*?)\1', html, re.S)
        assert match is not None, name
        return html_module.unescape(match.group(2))

    @staticmethod
    def row(html: str, block_id: str) -> str:
        """One block row's markup, up to the next row."""
        start = html.index(f'data-block-id="{block_id}"')
        following = html.find('data-block-id="', start + 1)
        return html[start : following if following != -1 else len(html)]


class TestBlockContentForm:
    """block_content is bounded, validated by the domain and preferred."""

    def test_block_content_is_parsed_into_the_inline_ast(self) -> None:
        content = Content.rich()

        blocks = BlockEditor.apply(
            BlockEditorForm.from_values(Content.values(Content.json(content)))
        )

        block = blocks.root[0]
        assert isinstance(block, ParagraphBlock)
        assert block.content == content

    def test_block_content_is_preferred_over_block_text(self) -> None:
        content = (StrongNode(children=(TextNode(text="rich"),)),)

        form = BlockEditorForm.from_values(Content.values(Content.json(content), text="flattened"))
        blocks = BlockEditor.apply(form)

        block = blocks.root[0]
        assert form.rows[0].content == content
        assert isinstance(block, ParagraphBlock)
        assert block.plain_text == "rich"
        assert block.content == content

    def test_an_empty_block_content_falls_back_to_block_text(self) -> None:
        blocks = BlockEditor.apply(
            BlockEditorForm.from_values(Content.values("", text="Plain <text>"))
        )

        block = blocks.root[0]
        assert isinstance(block, ParagraphBlock)
        assert block.content == (TextNode(text="Plain <text>"),)

    def test_invalid_json_is_refused(self) -> None:
        with pytest.raises(ValueError, match="block_content"):
            BlockEditorForm.from_values(Content.values("{not json"))

    def test_a_non_array_payload_is_refused(self) -> None:
        with pytest.raises(ValueError, match="JSON array"):
            BlockEditorForm.from_values(Content.values('{"kind": "text", "text": "x"}'))

    def test_an_unknown_node_kind_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            BlockEditorForm.from_values(Content.values('[{"kind": "blink", "text": "x"}]'))

    def test_an_unsafe_link_scheme_is_refused(self) -> None:
        payload = json.dumps(
            [
                {
                    "kind": "link",
                    "href": "javascript:alert(1)",
                    "children": [{"kind": "text", "text": "x"}],
                }
            ]
        )

        with pytest.raises(ValidationError):
            BlockEditorForm.from_values(Content.values(payload))

    def test_oversized_json_is_refused_before_parsing(self) -> None:
        with pytest.raises(ValueError, match="at most"):
            BlockEditorForm.from_values(Content.values("x" * (BlockRow.MAX_CONTENT_JSON + 1)))

    def test_the_domain_node_bounds_still_apply(self) -> None:
        nodes = [{"kind": "text", "text": "x"} for _ in range(InlineRules.MAX_NODES + 1)]

        with pytest.raises(ValidationError):
            BlockEditorForm.from_values(Content.values(json.dumps(nodes)))

    def test_blank_content_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            BlockEditorForm.from_values(Content.values('[{"kind": "text", "text": "   "}]'))


class TestEditorRowMarkers:
    """The row hands the browser the AST it rendered plus its node markers."""

    def test_the_row_carries_the_ast_and_its_markers(self) -> None:
        content = Content.rich()

        row = EditorRow.from_block(0, ParagraphBlock(id="p1", content=content), {})

        assert row.content == content
        assert row.text == Content.plain(content)
        assert row.inline_types == ("text", "strong", "emphasis", "link", "reference")
        assert json.loads(row.content_json) == [node.model_dump(mode="json") for node in content]

    def test_a_non_text_block_has_no_inline_payload(self) -> None:
        row = EditorRow.from_block(0, TableBlock(id="t1", rows=(("a",),)), {})

        assert row.content == ()
        assert row.content_json == ""
        assert row.inline_types == ()


class TestWebRoundTrip:
    """The Web surface stores what the browser serialised, or refuses it."""

    async def test_autosave_stores_the_submitted_ast(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("Plain")
        content = Content.rich()
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                response = await Editor.submit(
                    shell,
                    client,
                    document_id,
                    blocks,
                    block_content=Content.json(content),
                )
                draft = await Editor.draft(shell, document_id)

        assert response.status_code == 303
        assert draft is not None
        assert draft.blocks.root[0].content == content

    async def test_a_rich_ast_survives_a_full_editor_cycle(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        content = Content.rich()
        blocks = BlockList(root=(ParagraphBlock(id="p1", content=content),))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, document_id, html = await Pages.editor(shell, client, blocks)
                source = Markup.attribute(Markup.row(html, "p1"), "data-inline-source")
                response = await Editor.submit(
                    shell,
                    client,
                    document_id,
                    blocks,
                    block_content=source,
                )
                draft = await Editor.draft(shell, document_id)

        assert json.loads(source) == [node.model_dump(mode="json") for node in content]
        assert response.status_code == 303
        assert draft is not None
        assert draft.blocks.root[0].content == content

    async def test_the_canvas_renders_markers_and_aligned_fields(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        content = Content.rich()
        blocks = BlockList(
            root=(
                HeadingBlock(
                    id="h1",
                    name="intro",
                    level=2,
                    content=(TextNode(text="Intro"),),
                ),
                ParagraphBlock(
                    id="p1",
                    content=content,
                    meta={"x-legal": {"clause": "3.2"}},
                ),
                TableBlock(id="t1", rows=(("a",),)),
            )
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, _, html = await Pages.editor(shell, client, blocks)

        canvas = Canvas.blocks(html)
        paragraph = Markup.row(canvas, "p1")
        assert Markup.attribute(paragraph, "data-inline-types") == (
            "text strong emphasis link reference"
        )
        assert json.loads(Markup.attribute(paragraph, "data-inline-source")) == [
            node.model_dump(mode="json") for node in content
        ]
        assert html_module.unescape(
            re.search(r'name="block_content" value="([^"]*)"', paragraph).group(1)  # type: ignore[union-attr]
        ) == Markup.attribute(paragraph, "data-inline-source")
        # A row the canvas does not edit inline still sends the field, empty,
        # so the repeated fields stay aligned index by index.
        assert re.search(r'name="block_content" value=""', Markup.row(canvas, "t1"))
        # The resolved reference's anchor is mapped back to its authored target.
        targets = json.loads(html_module.unescape(Markup.attribute(canvas, "data-inline-targets")))
        assert targets == {"h1": "intro"}
        # Domain metadata stays out of the canvas and out of the AST payload.
        assert "x-legal" not in Canvas.without_hidden_inputs(Canvas.main(html))
        assert "x-legal" not in Markup.attribute(paragraph, "data-inline-source")

    async def test_invalid_json_is_a_typed_422(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("Plain")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                response = await Editor.submit(
                    shell,
                    client,
                    document_id,
                    blocks,
                    block_content="{not json",
                )
                draft = await Editor.draft(shell, document_id)

        assert response.status_code == 422
        assert "invalid_form" in response.text
        assert draft is None

    async def test_unknown_nodes_are_a_typed_422(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("Plain")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                response = await Editor.submit(
                    shell,
                    client,
                    document_id,
                    blocks,
                    block_content='[{"kind": "blink", "text": "x"}]',
                )
                draft = await Editor.draft(shell, document_id)

        assert response.status_code == 422
        assert draft is None

    async def test_oversized_content_is_a_typed_422(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("Plain")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                response = await Editor.submit(
                    shell,
                    client,
                    document_id,
                    blocks,
                    block_content="x" * (BlockRow.MAX_CONTENT_JSON + 1),
                )
                draft = await Editor.draft(shell, document_id)

        assert response.status_code == 422
        assert draft is None

    async def test_the_no_js_textarea_still_saves(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("Plain")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                response = await Editor.submit(shell, client, document_id, blocks)
                draft = await Editor.draft(shell, document_id)

        assert response.status_code == 303
        assert draft is not None
        assert draft.blocks.root[0].content == (TextNode(text="Plain"),)


class TestConflictRecovery:
    """A 409 keeps the local work and offers a way out before reloading."""

    async def test_the_conflict_page_shows_the_revision_and_recovery_hooks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("First")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                await Editor.submit(shell, client, document_id, Samples.texts("Saved once"))
                response = await Editor.submit(
                    shell,
                    client,
                    document_id,
                    Samples.texts("Stale edit"),
                    revision=99,
                )
                draft = await Editor.draft(shell, document_id)

        assert response.status_code == 409
        page = response.text
        assert draft is not None
        assert "data-conflict-actions hidden" not in page
        for hook in (
            "data-conflict-revision",
            "data-conflict-copy",
            "data-conflict-download",
            "data-conflict-reload",
        ):
            assert hook in page, hook
        assert f"The server working copy is at revision {draft.revision}." in page
        # The local payload is never echoed and the stored copy is untouched.
        assert "Stale edit" not in page
        assert draft.blocks.root[0].text == "Saved once"

    async def test_the_recovery_panel_is_hidden_until_a_conflict(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, _, html = await Pages.editor(shell, client, blocks)

        assert "data-conflict-actions hidden" in html


class TestConflictScript:
    """What editor.js promises to do with local edits on a 409."""

    @staticmethod
    def script() -> str:
        return SCRIPT.read_text(encoding="utf-8")

    def test_local_edits_are_kept_and_the_revision_is_not_absorbed(self) -> None:
        script = self.script()
        start = script.index("response.status === 409")
        branch = script[start : script.index("} else {", start)]

        assert "absorbRevision" not in branch
        assert "conflict.hidden = false" in branch
        assert "reportConflict(text)" in branch
        # The server's page is never pasted over the canvas.
        assert "innerHTML = text" not in script

    def test_copy_download_and_reload_are_wired(self) -> None:
        script = self.script()

        for hook in (
            "data-conflict-copy",
            "data-conflict-download",
            "data-conflict-reload",
            "navigator.clipboard.writeText",
            "URL.createObjectURL",
            "window.confirm",
        ):
            assert hook in script, hook

    def test_the_serializer_parses_the_source_into_the_ast(self) -> None:
        """The source is authoritative: the AST is derived, never read back."""
        script = self.script()

        for marker in (
            'static STRONG = "**"',
            'static EMPHASIS = "*"',
            'static CODE = "`"',
            'static MATH = "$"',
            '"strong"',
            '"emphasis"',
            'kind: "code"',
            'kind: "link"',
            'kind: "math"',
            '[name="block_content"]',
            "[data-block-source]",
            "InlineMarkup.toAst",
        ):
            assert marker in script, marker
        assert "contenteditable" not in script
