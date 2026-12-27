# tests/test_web_editor.py
"""The richer block editor over the Web form handlers.

Everything runs on the SQLite storage and a fake browser identity, like the
rest of the Web tests: no PostgreSQL, no Keycloak, no browser. The form
payloads are the same repeated fields the template renders, so a test that
posts them exercises exactly what a no-JavaScript browser sends.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from test_web_surface import CSRF_ALICE, WebShell, sqlite_shell

from rhosocial.cms.adapters.web.render import BlockRenderer, HtmlAllowlist, MarkdownProjection
from rhosocial.cms.domain import (
    Block,
    BlockList,
    CodeBlock,
    DividerBlock,
    EmbedBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    MarkdownBlock,
    MermaidBlock,
    ParagraphBlock,
    QuoteBlock,
    TableBlock,
    TextNode,
)
from rhosocial.cms.media import BlockMedia

MEDIA = UUID("018f4a1e-0000-7000-8000-000000000301")
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class Samples:
    """One valid block of every supported type, with fixed ids."""

    @staticmethod
    def every_type() -> tuple[Block, ...]:
        return (
            ParagraphBlock(
                id="p1",
                content=(TextNode(text="Prose with <b>raw HTML</b>."),),
                meta={"x-legal": {"clause": "3.2", "kind": "clause"}},
            ),
            HeadingBlock(id="h1", level=3, content=(TextNode(text="A section"),)),
            ListBlock(id="l1", ordered=True, items=("first", "second")),
            TableBlock(
                id="t1",
                header=("Name", "Role"),
                rows=(("Ada", "Author"), ("Grace", "Reviewer")),
            ),
            QuoteBlock(id="q1", content=(TextNode(text="Quoted."),), attribution="Ada"),
            CodeBlock(id="c1", language="python", content=(TextNode(text="print('hi')"),)),
            MarkdownBlock(id="m1", content=(TextNode(text="**bold** and `code`"),)),
            LatexBlock(id="x1", content=(TextNode(text="E = mc^2"),), display=True),
            MermaidBlock(id="g1", content=(TextNode(text="graph TD; A-->B;"),)),
            ImageBlock(id="i1", media_id=MEDIA, alt="A diagram", caption="Caption"),
            DividerBlock(id="d1"),
            EmbedBlock(id="e1", url="https://example.com/lecture", title="Lecture"),
        )

    @staticmethod
    def texts(*values: str) -> BlockList:
        return BlockList(
            root=tuple(
                ParagraphBlock(id=f"b{index}", content=(TextNode(text=value),))
                for index, value in enumerate(values)
            )
        )


class Rows:
    """The repeated editor fields of a block list, as the template renders them."""

    FIELDS: tuple[str, ...] = (
        "block_id",
        "block_type",
        "block_text",
        "block_extra",
        "block_level",
        "block_language",
        "block_display",
        "block_ordered",
        "block_items",
        "block_table_header",
        "block_table_rows",
        "block_media_id",
        "block_alt",
        "block_caption",
        "block_decorative",
        "block_attribution",
        "block_url",
        "block_embed_title",
    )

    @classmethod
    def of(cls, blocks: BlockList) -> dict[str, list[str]]:
        fields: dict[str, list[str]] = {name: [] for name in cls.FIELDS}
        for block in blocks.blocks():
            payload = block.model_dump(mode="json")
            extra = {
                key: value
                for key, value in payload.items()
                if key not in ("id", "type", "text", "content")
            }
            fields["block_id"].append(block.id)
            fields["block_type"].append(block.type)
            fields["block_text"].append(getattr(block, "plain_text", ""))
            fields["block_extra"].append(json.dumps(extra))
            fields["block_level"].append(
                str(payload["level"]) if isinstance(block, HeadingBlock) else ""
            )
            fields["block_language"].append(
                str(payload.get("language") or "") if isinstance(block, CodeBlock) else ""
            )
            fields["block_display"].append(
                "1" if isinstance(block, LatexBlock) and block.display else ""
            )
            fields["block_ordered"].append(
                "1" if isinstance(block, ListBlock) and block.ordered else ""
            )
            fields["block_items"].append(
                "\n".join(block.items) if isinstance(block, ListBlock) else ""
            )
            fields["block_table_header"].append(
                " | ".join(block.header) if isinstance(block, TableBlock) else ""
            )
            fields["block_table_rows"].append(
                "\n".join(" | ".join(row) for row in block.rows)
                if isinstance(block, TableBlock)
                else ""
            )
            fields["block_media_id"].append(
                str(block.media_id) if isinstance(block, ImageBlock) else ""
            )
            fields["block_alt"].append(block.alt if isinstance(block, ImageBlock) else "")
            fields["block_caption"].append(
                (block.caption or "") if isinstance(block, ImageBlock) else ""
            )
            fields["block_decorative"].append(
                "1" if isinstance(block, ImageBlock) and block.decorative else ""
            )
            fields["block_attribution"].append(
                (block.attribution or "") if isinstance(block, QuoteBlock) else ""
            )
            fields["block_url"].append(str(block.url) if isinstance(block, EmbedBlock) else "")
            fields["block_embed_title"].append(block.title if isinstance(block, EmbedBlock) else "")
        return fields


class Editor:
    """Requests shared by the editor tests."""

    @staticmethod
    async def create(
        shell: WebShell,
        client: httpx.AsyncClient,
        blocks: BlockList,
        *,
        title: str = "Blocks",
        visibility: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/documents",
            json={
                "slug": f"blocks-{uuid4().hex[:8]}",
                "title": title,
                "visibility": visibility or {},
                "blocks": [block.model_dump(mode="json") for block in blocks.blocks()],
            },
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return response.json()

    @staticmethod
    async def open_page(shell: WebShell, client: httpx.AsyncClient, document_id: str):
        """Begin this client's session and load the editor it now holds."""
        await client.post(
            f"{shell.base}/edit/{document_id}/session/begin",
            data={"csrf_token": CSRF_ALICE},
            cookies=shell.cookies(),
            follow_redirects=False,
        )
        return await client.get(
            f"{shell.base}/edit/{document_id}",
            cookies=shell.cookies(),
        )

    @staticmethod
    async def draft(shell: WebShell, document_id: str) -> Any:
        """The stored working copy, read through the repository port."""
        return await shell.container.repositories.drafts.get(UUID(document_id))

    @staticmethod
    async def submit(
        shell: WebShell,
        client: httpx.AsyncClient,
        document_id: str,
        blocks: BlockList,
        *,
        title: str = "Blocks",
        revision: int | None = None,
        base_version_id: str | None = None,
        operation: str = "",
        headers: dict[str, str] | None = None,
        **extra: str,
    ) -> httpx.Response:
        data: dict[str, Any] = {
            "csrf_token": CSRF_ALICE,
            "title": title,
            "draft_revision": "" if revision is None else str(revision),
            "base_version_id": base_version_id or "",
            **Rows.of(blocks),
            **extra,
        }
        if operation:
            data["operation"] = operation
        return await client.post(
            f"{shell.base}/edit/{document_id}/autosave",
            data=data,
            cookies=shell.cookies(),
            headers=headers,
        )


class TestBlockRoundTrip:
    """Every block type survives the Web form unchanged."""

    async def test_every_type_round_trips_through_the_editor_form(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=Samples.every_type())
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())
                response = await Editor.submit(shell, client, document_id, blocks)
                draft = await Editor.draft(shell, document_id)

        assert page.status_code == 200
        for kind in (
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
            "divider",
            "embed",
        ):
            assert kind in page.text
        assert response.status_code == 303
        assert draft is not None
        assert draft.blocks == blocks

    async def test_domain_metadata_is_displayed_and_preserved(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=Samples.every_type())
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())
                await Editor.submit(shell, client, document_id, blocks)
                draft = await Editor.draft(shell, document_id)

        assert "x-legal" in page.text
        assert "clause" in page.text
        assert draft is not None
        assert draft.blocks.by_id("p1").meta == {"x-legal": {"clause": "3.2", "kind": "clause"}}


class TestBlockOperations:
    """Insert, move, duplicate and remove through the ordinary form handlers."""

    async def test_insert_at_a_position(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A", "B", "C")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                response = await Editor.submit(
                    shell,
                    client,
                    document_id,
                    blocks,
                    operation="insert",
                    insert_position="1",
                    new_type="heading",
                    new_text="Inserted",
                    new_level="4",
                )
                draft = await Editor.draft(shell, document_id)

        assert response.status_code == 303
        assert draft is not None
        texts = [getattr(block, "text", "") for block in draft.blocks.blocks()]
        assert texts == ["A", "Inserted", "B", "C"]
        assert draft.blocks.root[1].type == "heading"
        assert draft.blocks.root[1].level == 4

    async def test_move_duplicate_and_remove_by_block_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A", "B", "C")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]

                await Editor.submit(shell, client, document_id, blocks, operation="move-down:b0")
                moved = await Editor.draft(shell, document_id)
                assert moved is not None
                assert [block.text for block in moved.blocks.root] == ["B", "A", "C"]

                await Editor.submit(
                    shell,
                    client,
                    document_id,
                    moved.blocks,
                    revision=moved.revision,
                    operation="duplicate:b0",
                )
                duplicated = await Editor.draft(shell, document_id)
                assert duplicated is not None
                assert [block.text for block in duplicated.blocks.root] == ["B", "A", "A", "C"]
                assert duplicated.blocks.root[1].id != duplicated.blocks.root[2].id

                await Editor.submit(
                    shell,
                    client,
                    document_id,
                    duplicated.blocks,
                    revision=duplicated.revision,
                    operation="remove:b1",
                )
                removed = await Editor.draft(shell, document_id)

        assert removed is not None
        assert [block.text for block in removed.blocks.root] == ["A", "A", "C"]

    async def test_insert_a_listing_block_from_the_palette(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, BlockList.empty())
                document_id = created["document"]["id"]
                response = await Editor.submit(
                    shell,
                    client,
                    document_id,
                    BlockList.empty(),
                    operation="insert",
                    insert_position="0",
                    new_type="listing",
                    new_listing_source="articles",
                    new_listing_sort="title",
                    new_listing_limit="3",
                    new_listing_layout="cards",
                )
                draft = await Editor.draft(shell, document_id)
        assert response.status_code == 303
        assert draft is not None
        block = tuple(draft.blocks.blocks())[0]
        assert block.type == "listing"
        assert block.spec.source.value == "articles"
        assert block.spec.sort.value == "title"
        assert block.spec.limit == 3
        assert block.spec.layout.value == "cards"

    async def test_insert_every_palette_type_without_duplicates(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, BlockList.empty())
                document_id = created["document"]["id"]
                blocks = BlockList.empty()
                revision: int | None = None
                palettes = (
                    ("paragraph", {"new_text": "Text."}),
                    ("heading", {"new_text": "Title", "new_level": "2"}),
                    ("list", {"new_items": "one\ntwo", "new_ordered": "1"}),
                    ("quote", {"new_text": "Quoted.", "new_attribution": "Ada"}),
                    ("code", {"new_text": "pass", "new_language": "python"}),
                    ("markdown", {"new_text": "**bold**"}),
                    ("latex", {"new_text": "a^2", "new_display": "1"}),
                    ("mermaid", {"new_text": "graph TD; A-->B;"}),
                    (
                        "table",
                        {"new_header": "A | B", "new_table_rows": "1 | 2\n3 | 4"},
                    ),
                    ("divider", {}),
                    ("embed", {"new_url": "https://example.com", "new_embed_title": "Source"}),
                )
                for kind, fields in palettes:
                    response = await Editor.submit(
                        shell,
                        client,
                        document_id,
                        blocks,
                        revision=revision,
                        operation="insert",
                        insert_position=str(len(blocks)),
                        new_type=kind,
                        **fields,
                    )
                    assert response.status_code == 303, (kind, response.text)
                    draft = await Editor.draft(shell, document_id)
                    assert draft is not None
                    blocks = draft.blocks
                    revision = draft.revision

        kinds = [block.type for block in blocks.blocks()]
        assert kinds == [
            "paragraph",
            "heading",
            "list",
            "quote",
            "code",
            "markdown",
            "latex",
            "mermaid",
            "table",
            "divider",
            "embed",
        ]
        ids = blocks.ids()
        assert len(ids) == len(set(ids))


class TestSessionWiring:
    """The editor page carries the session it writes through."""

    async def test_the_page_names_its_session_and_state_endpoint(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                page = await Editor.open_page(shell, client, created["document"]["id"])

        assert page.status_code == 200
        assert 'name="session_id"' in page.text
        assert "data-session-state-url" in page.text
        assert "expected_draft_revision" in page.text
        assert "cms-session-banner" in page.text


class TestTableRibbonIcon:
    """The table's own choices are ribbon commands, not a second form."""

    async def test_the_header_row_is_a_ribbon_toggle(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=(TableBlock(id="t1", header=("A", "B"), rows=(("1", "2"),)),))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}",
                    cookies=shell.cookies(),
                )

        assert 'data-cms-quick-value="block_table_has_header"' in page.text
        assert 'data-cms-toggle="1"' in page.text
        # The settings band no longer repeats the choice as a select.
        assert 'data-cms-quick="block_table_has_header"' not in page.text
        # The delimiter stays a dropdown: CSV, TSV and semicolon are values,
        # not commands with an obvious icon.
        assert 'data-cms-quick="block_table_format"' in page.text


class TestProjectionEnhancers:
    """The editor imports KaTeX (with mhchem), Mermaid and SmilesDrawer on demand."""

    async def test_the_editor_names_the_enhancer_modules(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}",
                    cookies=shell.cookies(),
                )

        assert 'data-math-module="' in page.text
        assert 'data-mermaid-module="' in page.text
        assert 'data-smiles-module="' in page.text
        # Loading is on demand: no eager module script for the drawing bundles.
        assert '<script type="module" src="/web-assets/smiles-init.js"' not in page.text


class TestProjectionReply:
    """A save can answer with the projection the article itself renders."""

    async def test_a_save_returns_every_rendered_view(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=Samples.every_type())
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                reply = await Editor.submit(
                    shell,
                    client,
                    document_id,
                    blocks,
                    headers={"X-CMS-Views": "1"},
                )
                assert reply.status_code == 200
                assert reply.headers["content-type"].startswith("application/json")
                payload = reply.json()

        ids = {block.id for block in blocks.walk()}
        assert ids <= set(payload["views"])
        assert payload["draft_revision"] == 1
        assert payload["base_version_id"]
        # The reader's projection carries the numbering the editor must show.
        assert "cms-section-number" in payload["views"]["h1"]
        assert payload["outline"][0]["id"] == "h1"
        assert payload["outline"][0]["level"] == 3


class TestAutosaveVersusVersion:
    """Autosave stays a working copy; only the explicit save makes a version."""

    async def test_autosave_does_not_version_and_save_does(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("Original")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                edited = Samples.texts("Edited")
                await Editor.submit(shell, client, document_id, edited)
                draft = await Editor.draft(shell, document_id)
                after_autosave = await client.get(
                    f"{shell.base}/api/v1/documents/{document_id}", headers=shell.bearer
                )
                saved = await client.post(
                    f"{shell.base}/edit/{document_id}/save",
                    data={"csrf_token": CSRF_ALICE, "expected_revision": "1"},
                    cookies=shell.cookies(),
                )
                after_save = await client.get(
                    f"{shell.base}/api/v1/documents/{document_id}", headers=shell.bearer
                )
                remaining = await Editor.draft(shell, document_id)

        assert draft is not None and draft.revision == 1
        assert after_autosave.json()["head"]["version_no"] == 1
        assert after_autosave.json()["document"]["revision"] == 1
        assert saved.status_code == 303
        assert after_save.json()["head"]["version_no"] == 2
        assert after_save.json()["head"]["blocks"][0]["content"][0]["text"] == "Edited"
        assert remaining is None

    async def test_a_stale_draft_revision_is_refused_not_overwritten(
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
        assert draft is not None
        assert draft.revision == 1
        assert draft.blocks.root[0].text == "Saved once"


class TestNoJavascript:
    """The same operations exist as ordinary forms on the page."""

    async def test_the_editor_offers_plain_forms_for_every_operation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A", "B")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())

        html = page.text
        assert '<form id="cms-editor-form"' in html
        assert 'method="post"' in html
        assert "data-palette-fallback" in html
        assert 'name="insert_position"' in html
        assert 'name="operation" value="insert"' in html
        for operation in ("move-up:", "move-down:", "duplicate:", "remove:"):
            assert f'name="operation" value="{operation}' in html
        for kind in (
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
            "divider",
            "embed",
        ):
            assert f'data-block-template="{kind}"' in html
            assert f'<option value="{kind}">' in html
        assert "onclick=" not in html
        assert "onsubmit=" not in html


class TestSafeRendering:
    """Block content is hostile input: only the allowlist may survive."""

    async def test_every_type_renders_on_the_reading_page(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=Samples.every_type())
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                page = await client.get(
                    f"{shell.base}/documents/{document_id}", cookies=shell.cookies()
                )

        html = page.text
        assert '<h3 id="block-h1"><span class="cms-section-number">1</span> A section</h3>' in html
        assert "<ol><li>first</li><li>second</li></ol>" in html
        assert (
            '<table id="block-t1" class="cms-table"><caption>Table 1</caption>'
            '<thead><tr><th scope="col">Name</th>' in html
        )
        assert "<blockquote><p>Quoted.</p><footer>— Ada</footer></blockquote>" in html
        assert '<code class="language-python"><span class="tok-builtin">print</span>' in html
        assert "<strong>bold</strong>" in html
        assert '<div class="cms-latex" data-display="true">' in html
        assert '<div class="cms-mermaid" data-mermaid-source=' in html
        assert '<figure id="block-i1" class="cms-figure">' in html
        assert '<hr class="cms-divider">' in html
        assert '<p class="cms-embed"><a href="https://example.com/lecture"' in html
        assert "<script>" not in html

    async def test_unsafe_html_is_escaped_on_the_reading_page(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(
            root=(
                ParagraphBlock(id="p1", content=(TextNode(text="<script>alert(1)</script>"),)),
                MarkdownBlock(
                    id="m1",
                    content=(
                        TextNode(
                            text="<img src=x onerror=alert(2)> "
                            "[bad](javascript:alert(3)) **bold**"
                        ),
                    ),
                ),
                CodeBlock(
                    id="c1", content=(TextNode(text="</code></pre><script>alert(4)</script>"),)
                ),
                LatexBlock(id="x1", content=(TextNode(text="\\href{javascript:alert(5)}{x}"),)),
                MermaidBlock(id="g1", content=(TextNode(text="<script>alert(6)</script>"),)),
            )
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                page = await client.get(
                    f"{shell.base}/documents/{document_id}", cookies=shell.cookies()
                )

        html = page.text
        for payload in ("alert(1)", "alert(2)", "alert(4)", "alert(6)"):
            assert f"<script>{payload}</script>" not in html
        assert "<img src=x onerror" not in html
        assert "&lt;img src=x onerror=alert(2)&gt;" in html
        assert 'href="javascript:' not in html
        assert "&lt;script&gt;" in html
        assert "<strong>bold</strong>" in html

    def test_the_allowlist_unwraps_and_drops_dangerous_markup(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<p class="ok" onclick="steal()">text<script>alert(1)</script>'
            '<img src="javascript:alert(2)" alt="x"><a href="https://example.com">link</a></p>'
        )

        assert "onclick" not in sanitized
        assert "script" not in sanitized
        assert "javascript" not in sanitized
        assert "text" in sanitized
        assert '<a href="https://example.com"' in sanitized

    def test_markdown_never_passes_raw_html_through(self) -> None:
        rendered = MarkdownProjection().render("<b>raw</b> and `code`")

        assert "&lt;b&gt;raw&lt;/b&gt;" in rendered
        assert "<b>" not in rendered
        assert "<code>code</code>" in rendered

    def test_block_media_renders_through_the_local_provider(self) -> None:
        block = ImageBlock(id="i1", media_id=MEDIA, alt="A diagram")
        rendered = BlockRenderer(
            {str(MEDIA): "/media/blocks/018f4a1e-0000-7000-8000-000000000301"}
        ).render_blocks(BlockList(root=(block,)))

        assert '<img src="/media/blocks/' in rendered
        assert 'alt="A diagram"' in rendered


class TestMediaUpload:
    """Uploads go through the media registry's local provider, then autosave."""

    async def test_an_uploaded_image_is_stored_by_id_and_inserted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, BlockList.empty())
                document_id = created["document"]["id"]
                await Editor.open_page(shell, client, document_id)
                response = await client.post(
                    f"{shell.base}/edit/{document_id}/media",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "position": "0",
                        "media_alt": "A pixel",
                        "media_caption": "",
                        "draft_revision": "",
                        "base_version_id": "",
                    },
                    files={"file": ("pixel.png", PNG, "image/png")},
                    cookies=shell.cookies(),
                )
                draft = await Editor.draft(shell, document_id)
                page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())

        assert response.status_code == 303
        assert "media=1" in response.headers["location"]
        media_id = BlockMedia.media_id(PNG)
        assert draft is not None
        assert isinstance(draft.blocks.root[0], ImageBlock)
        assert draft.blocks.root[0].media_id == media_id
        root = shell.container.media.provider("local").storage.storage.root
        assert (root / "blocks" / str(media_id)).is_file()
        assert f"/media/blocks/{media_id}" in page.text

    async def test_an_upload_without_alt_text_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, BlockList.empty())
                document_id = created["document"]["id"]
                response = await client.post(
                    f"{shell.base}/edit/{document_id}/media",
                    data={"csrf_token": CSRF_ALICE, "position": "0", "media_alt": ""},
                    files={"file": ("pixel.png", PNG, "image/png")},
                    cookies=shell.cookies(),
                )
                draft = await Editor.draft(shell, document_id)

        assert response.status_code == 422
        assert draft is None

    async def test_a_pdf_upload_becomes_an_embed_placeholder(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, BlockList.empty())
                document_id = created["document"]["id"]
                response = await client.post(
                    f"{shell.base}/edit/{document_id}/media",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "position": "0",
                        "media_alt": "Manual",
                        "media_caption": "",
                    },
                    files={"file": ("manual.pdf", pdf, "application/pdf")},
                    cookies=shell.cookies(),
                )
                draft = await Editor.draft(shell, document_id)

        media_id = BlockMedia.media_id(pdf)
        assert response.status_code == 303
        assert draft is not None
        block = draft.blocks.root[0]
        assert isinstance(block, EmbedBlock)
        assert block.title == "Manual"
        assert str(block.url) == f"https://cms.example.com/media/blocks/{media_id}"


class TestRightToLeft:
    """The Arabic editor is RTL and its strings are translated."""

    async def test_the_editor_renders_right_to_left_for_arabic(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                page = await client.get(
                    f"{shell.base}/edit/{document_id}",
                    cookies={**shell.cookies(), "RHOSOCIAL_LOCALE": "ar"},
                )

        assert page.status_code == 200
        assert 'lang="ar" dir="rtl"' in page.text
        assert "لوحة الكتل" in page.text
        assert "تراجع" in page.text
        assert "إدراج كتلة" in page.text
