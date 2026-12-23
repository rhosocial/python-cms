# tests/test_diff_nontext.py
"""Non-text changes on the version diff page, and the typed summaries behind it.

Static checks over rendered HTML plus direct domain checks: no browser, no
login flow. The contract pinned here is the one section 16.3 states:

* every non-text change renders its real content on both sides -- a divider,
  a formula, a diagram, a table, an image, a player, a file, a PDF, a card, a
  group or a chemistry block is never reduced to a ``[type]`` placeholder;
* every non-text row carries a folded source difference, closed without the
  script, using the same inline algorithm prose uses;
* a table is summarised by rows, columns and cells before its two rendered
  copies; a table above the threshold is rendered from a typed slice with
  "unchanged rows" gap markers, never as the whole table twice;
* structured text (JSON, XML, YAML, HTML, CSV) is compared by nodes, and a
  malformed payload falls back to the text difference with a warning;
* hostile payloads stay inert: parsed values only ever leave as escaped text.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from test_web_review import ReviewCalls
from test_web_surface import WebShell, sqlite_shell

from rhosocial.cms.domain.blocks import BlockList, ParagraphBlock, TextNode
from rhosocial.cms.domain.diff import BlockDiff, DiffKind
from rhosocial.cms.domain.structured_diff import (
    BlockComparison,
    ChangeCategory,
    ComparisonView,
    CsvTable,
    JsonLeaves,
    StructuredComparison,
    StructuredKind,
    TableShape,
    TableSlice,
    TableSlicePartKind,
    TableSummary,
)
from rhosocial.cms.i18n import LOCALE_COOKIE
from rhosocial.cms.inputs import DocumentSaveInput, DraftAutosaveInput

PROJECT = Path(__file__).resolve().parent.parent
STATIC = PROJECT / "src/rhosocial/cms/adapters/web/static"

MEDIA_ONE = "11111111-1111-5111-8111-111111111111"
MEDIA_TWO = "22222222-2222-5222-8222-222222222222"


def blocks(items: list[dict[str, Any]]) -> BlockList:
    """A validated block list from JSON payloads."""
    return BlockList.model_validate(items)


def block(block_id: str, block_type: str, **payload: Any) -> dict[str, Any]:
    """One block payload with its stable id."""
    return {"id": block_id, "type": block_type, **payload}


def text(value: str) -> list[dict[str, str]]:
    """The inline AST of one plain run."""
    return [{"kind": "text", "text": value}]


async def commit(
    shell: WebShell,
    document_id: str,
    content: BlockList,
    *,
    expected_revision: int,
) -> None:
    """Autosave one block list and promote it to an immutable version."""
    await shell.container.services.drafts.autosave(
        DraftAutosaveInput(
            document_id=UUID(document_id),
            title="Notes",
            blocks=content,
        ),
        actor="alice",
    )
    await shell.container.services.drafts.commit(
        DocumentSaveInput(
            document_id=UUID(document_id),
            expected_revision=expected_revision,
        ),
        actor="alice",
    )


async def versions(
    shell: WebShell,
    client: Any,
    before: BlockList,
    after: BlockList,
) -> str:
    """One document with the two snapshots, version 1 and version 2."""
    created = await ReviewCalls.create(
        shell,
        client,
        blocks=[item.model_dump(mode="json") for item in before.root],
    )
    document_id = str(created["document"]["id"])
    await commit(shell, document_id, after, expected_revision=1)
    return document_id


async def diff_page(
    shell: WebShell,
    client: Any,
    document_id: str,
    *,
    locale: str = "en",
    query: str = "",
) -> str:
    """The diff page of versions 1 and 2, optionally in a locale."""
    cookies = {**shell.cookies(), LOCALE_COOKIE: locale}
    suffix = f"&{query}" if query else ""
    response = await client.get(
        f"{shell.base}/edit/{document_id}/versions/diff" f"?from_version=1&to_version=2{suffix}",
        cookies=cookies,
    )
    assert response.status_code == 200, response.text
    return str(response.text)


def row_html(text_value: str, block_id: str) -> str:
    """One change row, up to the next change marker (or the closing list).

    A row can contain nested ``li`` elements (table rows, node changes), so
    the next ``id="change-..."`` is the only reliable boundary. The small gap
    markup between two changes is harmless inside the slice.
    """
    marker = f'id="change-{block_id}"'
    marker_at = text_value.index(marker)
    start = text_value.rindex("<li", 0, marker_at)
    following = text_value.find('id="change-', marker_at + len(marker))
    if following < 0:
        following = text_value.rfind("</ol>", start)
    assert following > start, block_id
    return text_value[start:following]


def source_html(row: str) -> str:
    """The folded source difference of one row."""
    match = re.search(r'<details class="cms-diff-source".*?</details>', row, re.S)
    assert match is not None, row
    return match.group(0)


def table_rows(count: int, columns: int = 3) -> list[list[str]]:
    """A table body whose cells name their row and column."""
    return [[f"r{row}c{column}" for column in range(columns)] for row in range(count)]


def nontext_pair() -> tuple[BlockList, BlockList]:
    """One changed block of every non-text kind, before and after."""
    before = blocks(
        [
            block("d", "divider", width=2),
            block("l", "latex", text="x^2"),
            block("m", "mermaid", text="graph TD; A-->B"),
            block("md", "markdown", text="**bold**"),
            block("c", "code", language="python", text="print('old')"),
            block(
                "t",
                "table",
                header=["Name", "Value"],
                rows=[["one", "1"], ["two", "2"]],
            ),
            block(
                "i",
                "image",
                media_id=MEDIA_ONE,
                alt="Old alt",
                caption="Old caption",
            ),
            block(
                "a",
                "audio",
                media_id=MEDIA_ONE,
                title="Interview",
                transcript="Old transcript",
            ),
            block(
                "f",
                "file",
                media_id=MEDIA_ONE,
                display_name="Report",
                mime_type="application/pdf",
                byte_size=12,
                description="Old description",
            ),
            block(
                "pdf",
                "document",
                media_id=MEDIA_ONE,
                display_name="Brochure",
                page_count=2,
                description="Old brochure",
            ),
            block(
                "card",
                "card",
                eyebrow="Old eyebrow",
                title=text("Old card"),
                body=text("Old body"),
                link_url="https://example.com/old",
                link_label="Old link",
            ),
            block(
                "g",
                "group",
                layout="row",
                blocks=[block("g1", "paragraph", text="First child")],
            ),
            block("chem", "chemistry", kind="reaction", source="2H2 + O2 -> 2H2O"),
            block(
                "e",
                "embed",
                url="https://example.com/old",
                title="Old embed",
            ),
        ]
    )
    after_items = [
        block("d", "divider", width=3),
        block("l", "latex", text="x^3"),
        block("m", "mermaid", text="graph TD; A-->C"),
        block("md", "markdown", text="**bold** and *new*"),
        block("c", "code", language="python", text="print('new')"),
        block(
            "t",
            "table",
            header=["Name", "Amount"],
            rows=[["one", "1"], ["two", "9"], ["three", "3"]],
        ),
        block(
            "i",
            "image",
            media_id=MEDIA_ONE,
            alt="New alt",
            caption="New caption",
        ),
        block(
            "a",
            "audio",
            media_id=MEDIA_ONE,
            title="Interview",
            transcript="New transcript",
        ),
        block(
            "f",
            "file",
            media_id=MEDIA_TWO,
            display_name="Report",
            mime_type="application/pdf",
            byte_size=12,
            description="New description",
        ),
        block(
            "pdf",
            "document",
            media_id=MEDIA_ONE,
            display_name="Brochure",
            page_count=3,
            description="New brochure",
        ),
        block(
            "card",
            "card",
            eyebrow="New eyebrow",
            title=text("New card"),
            body=text("Old body"),
            link_url="https://example.com/new",
            link_label="New link",
        ),
        block(
            "g",
            "group",
            layout="row",
            blocks=[block("g2", "paragraph", text="Second child")],
        ),
        block("chem", "chemistry", kind="reaction", source="CH4 + 2O2 -> CO2 + 2H2O"),
        block(
            "e",
            "embed",
            url="https://example.com/new",
            title="New embed",
        ),
    ]
    return before, blocks(after_items)


class TestRenderedSides:
    """Every non-text kind shows real content on both sides."""

    async def test_no_nontext_row_falls_back_to_a_placeholder(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before, after = nontext_pair()
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        assert '<p class="cms-meta">[' not in page
        for name in ("divider", "audio", "chemistry", "file", "document", "card"):
            assert f"[{name}]" not in page, name
        # Every row carries a rendered side and a folded source difference.
        for block_id in ("l", "m", "md", "c", "t", "i", "a", "f", "pdf", "card", "g", "chem", "e"):
            row = row_html(page, block_id)
            assert "data-diff-source" in row, block_id
            assert "cms-diff-source-text" in row, block_id
        # A divider has no rendered-before text, so it has no source difference.
        assert "data-diff-source" not in row_html(page, "d")

    async def test_each_type_renders_its_own_markup(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before, after = nontext_pair()
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        expected = {
            "d": '<hr class="cms-divider">',
            "l": "cms-latex",
            "m": "cms-mermaid",
            "md": "<strong>",
            "c": "<pre><code",
            "t": "<table",
            "i": "<img",
            "a": "<audio",
            "f": "cms-file",
            "pdf": "cms-document",
            "card": "cms-card",
            "g": "cms-group",
            "chem": "cms-chemistry",
            "e": "cms-embed",
        }
        for block_id, marker in expected.items():
            row = row_html(page, block_id)
            assert marker in row, (block_id, marker, row[:400])
            # A changed row renders both sides; a one-sided row still renders.
            if block_id not in ("d",):
                assert "data-diff-source" in row
        # The divider renders once per side.
        assert row_html(page, "d").count('<hr class="cms-divider">') == 2
        # The image resolves its media URL on both sides.
        assert row_html(page, "i").count("<img") == 2

    async def test_added_and_removed_nontext_rows_render_the_block(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = blocks(
            [
                block("p", "paragraph", text="Prose"),
                block("i", "image", media_id=MEDIA_ONE, alt="Removed image"),
            ]
        )
        after = blocks(
            [
                block("p", "paragraph", text="Prose"),
                block("a", "audio", media_id=MEDIA_TWO, title="Added audio"),
            ]
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        removed = row_html(page, "i")
        assert "cms-diff-marker-removed" in removed
        assert "<img" in removed
        assert "Removed image" in removed
        assert "data-diff-source" in removed
        added = row_html(page, "a")
        assert "cms-diff-marker-added" in added
        assert "<audio" in added
        assert "Added audio" in added
        assert "data-diff-source" in added
        assert '<p class="cms-meta">[' not in page

    async def test_unchanged_blocks_in_context_gaps_use_the_real_renderer(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = blocks(
            [
                block("b1", "paragraph", text="One"),
                block("img", "image", media_id=MEDIA_ONE, alt="Gap image"),
                block("t", "table", header=["A", "B"], rows=[["1", "2"]]),
                block("b2", "paragraph", text="Two"),
                block("chem", "chemistry", kind="reaction", source="H2 + O2 -> H2O"),
                block("a", "audio", media_id=MEDIA_ONE, title="Gap audio"),
            ]
        )
        after = blocks(
            [
                block("b1", "paragraph", text="One"),
                block("img", "image", media_id=MEDIA_ONE, alt="Gap image"),
                block("t", "table", header=["A", "B"], rows=[["1", "2"]]),
                block("b2", "paragraph", text="Two edited"),
                block("chem", "chemistry", kind="reaction", source="H2 + O2 -> H2O"),
                block("a", "audio", media_id=MEDIA_ONE, title="Gap audio"),
            ]
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        gaps = re.findall(r'<ol class="cms-diff-gap-blocks"[^>]*>(.*?)</ol>', page, re.S)
        assert len(gaps) == 2
        before_gap, after_gap = gaps
        assert "<p>One</p>" in before_gap
        assert "<img" in before_gap and "Gap image" in before_gap
        assert "<table" in before_gap and "cms-table" in before_gap
        assert "cms-chemistry" in after_gap
        assert "<audio" in after_gap
        assert "Gap audio" in after_gap
        # The gap stays a closed no-JS details, and no reduced placeholder
        # survives anywhere on the page.
        for details in re.findall(r'<details class="cms-diff-gap-details"[^>]*>', page):
            assert "open" not in details.split(" ", 1)[-1]
        assert not re.search(r'<p class="cms-meta">\[[a-z]+\]</p>', page)

    async def test_the_source_difference_is_folded_and_uses_monospace(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before, after = nontext_pair()
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        row = row_html(page, "c")
        source = source_html(row)
        assert "data-diff-source" in row
        assert "<details" in source and " open" not in source.split(">", 1)[0]
        assert "cms-diff-source-text" in source
        # The old code is deleted and the new code inserted, text intact.
        assert "print('old')" not in source or "cms-diff-del" in source
        assert "cms-diff-del" in source
        assert "cms-diff-ins" in source
        # LaTeX, Mermaid and Markdown compare the authored source in monospace.
        latex = source_html(row_html(page, "l"))
        assert "x^2" in latex or "cms-diff-del" in latex
        assert "cms-diff-del" in latex and "cms-diff-ins" in latex
        mermaid = source_html(row_html(page, "m"))
        assert "graph TD; A--" in mermaid and "cms-diff-del" in mermaid
        markdown = source_html(row_html(page, "md"))
        assert "bold" in markdown and "new" in markdown
        assert "cms-diff-ins" in markdown
        table = source_html(row_html(page, "t"))
        assert "Name |" in table
        assert "Value" in table and "Amount" in table
        assert "cms-diff-del" in table and "cms-diff-ins" in table
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")
        assert "font-family: var(--font-mono)" in sheet

    async def test_a_media_field_summary_names_alt_and_caption(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before, after = nontext_pair()
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        row = row_html(page, "i")
        assert "data-diff-media-summary" in row
        assert "New alt" in row and "Old alt" in row
        assert "New caption" in row and "Old caption" in row
        # The file block replaced its media and says so.
        file_row = row_html(page, "f")
        assert "web.diff.media_replaced" not in file_row
        assert "Media replaced" in file_row

    async def test_a_group_reports_added_and_removed_children(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before, after = nontext_pair()
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        row = row_html(page, "g")
        assert "data-diff-group-summary" in row
        assert "g2" in row and "g1" in row
        assert "cms-diff-child-added" in row
        assert "cms-diff-child-removed" in row
        # Both group shells render their child content.
        assert "Second child" in row and "First child" in row


class TestTableSummary:
    """A table change is summarised by rows, columns and cells first."""

    async def test_a_header_and_row_change_is_counted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = blocks(
            [
                block(
                    "t",
                    "table",
                    header=["Name", "Value"],
                    rows=[["one", "1"], ["two", "2"]],
                )
            ]
        )
        after = blocks(
            [
                block(
                    "t",
                    "table",
                    header=["Name", "Amount"],
                    rows=[["one", "1"], ["two", "9"], ["three", "3"]],
                )
            ]
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        row = row_html(page, "t")
        assert "data-diff-table-summary" in row
        assert "cms-diff-table-header-note" in row
        assert "header changed" in row
        assert "2 → 2 columns" in row
        assert "1 rows added" in row
        assert "1 rows removed" not in row
        assert "2 changed" in row
        assert "cms-diff-ins" in row and "cms-diff-del" in row
        assert "<table" in row and row.count("<table") == 2

    def test_the_domain_summary_counts_header_rows_and_cells(self) -> None:
        before = TableShape(header=("Name", "Value"), rows=(("one", "1"), ("two", "2")))
        after = TableShape(
            header=("Name", "Amount"),
            rows=(("one", "1"), ("two", "9"), ("three", "3")),
        )
        summary = TableSummary.between(before, after)

        assert summary.header_changes[0].column == 1
        assert summary.header_changes[0].before == "Value"
        assert summary.header_changes[0].after == "Amount"
        assert summary.rows_added == 1
        assert summary.rows_changed == 1
        assert summary.rows_removed == 0
        assert summary.rows_unchanged == 1
        assert summary.cells_added == 2
        assert summary.cells_removed == 0
        assert summary.cells_changed == 2
        assert summary.after_changed_rows == (1,)
        assert summary.before_changed_rows == (1,)


class TestBigTables:
    """A table above the threshold is sliced server-side, never sent whole."""

    async def test_a_big_table_renders_only_the_changed_rows(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = blocks([block("t", "table", header=["A", "B", "C"], rows=table_rows(60))])
        after_rows = table_rows(60)
        after_rows[30][1] = "changed"
        after = blocks([block("t", "table", header=["A", "B", "C"], rows=after_rows)])
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        row = row_html(page, "t")
        tables = re.findall(r"<table[^>]*>.*?</table>", row, re.S)
        assert len(tables) == 2
        for table in tables:
            assert "cms-table--slice" in table
            assert "cms-table-gap" in table
            assert "r30c0" in table and "r30c2" in table
            assert "r0c0" not in table
            assert "r59c0" not in table
        assert "unchanged rows" in row
        assert "table_context=6" in row
        assert "changed" in row
        # Rows far from the change are never inside a rendered table.
        assert "r27c0" in row and "r33c0" in row

    async def test_the_slice_model_marks_the_unchanged_runs(self) -> None:
        shape = TableShape(header=("A",), rows=tuple((f"r{index}",) for index in range(60)))
        slice_page = TableSlice.around(shape, (30,))

        assert slice_page.sliced
        kinds = [part.kind for part in slice_page.parts]
        assert kinds == [
            TableSlicePartKind.GAP,
            TableSlicePartKind.ROWS,
            TableSlicePartKind.GAP,
        ]
        assert [part.gap for part in slice_page.parts if part.kind is TableSlicePartKind.GAP] == [
            27,
            26,
        ]
        rows = next(part for part in slice_page.parts if part.kind is TableSlicePartKind.ROWS)
        assert rows.start == 27
        assert len(rows.rows) == 7
        # A small table stays whole: slicing is a threshold, not a habit.
        small = TableShape(header=("A",), rows=(("1",), ("2",)))
        assert not TableSlice.around(small, (0,)).sliced


class TestStructuredNodes:
    """Structured text compares by node path, not by character."""

    async def test_json_xml_yaml_and_html_change_by_node(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = blocks(
            [
                block("j", "code", language="json", text='{"a": 1, "list": [1, 2]}'),
                block("x", "code", language="xml", text='<root><item id="1">old</item></root>'),
                block("y", "code", language="yaml", text="count: 1\nname: old\n"),
                block("h", "code", language="html", text='<div class="old">old text</div>'),
            ]
        )
        after = blocks(
            [
                block("j", "code", language="json", text='{"a": 2, "list": [1, 2, 3]}'),
                block("x", "code", language="xml", text='<root><item id="2">new</item></root>'),
                block("y", "code", language="yaml", text="count: 2\nname: new\n"),
                block("h", "code", language="html", text='<div class="new">new text</div>'),
            ]
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        json_row = row_html(page, "j")
        assert "data-diff-node-summary" in json_row
        assert "$.a" in json_row
        assert "$.list[2]" in json_row
        assert "cms-diff-node-changed" in json_row
        assert "cms-diff-node-added" in json_row

        xml_row = row_html(page, "x")
        assert "/root/item[1]" in xml_row
        assert "/root/item[1]/@id" in xml_row
        assert "/root/item[1]/#text" in xml_row
        assert "cms-diff-node-target" in xml_row
        assert "attribute" in xml_row

        yaml_row = row_html(page, "y")
        assert "$.count" in yaml_row
        assert "$.name" in yaml_row

        html_row = row_html(page, "h")
        assert "/div[1]/@class" in html_row
        assert "/div[1]/#text" in html_row
        # The HTML is parsed for comparison only: no markup from it is rendered.
        assert '<div class="old"' not in html_row
        assert "cms-diff-node-value" in html_row

    async def test_csv_is_treated_as_a_table(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = blocks(
            [block("csv", "code", language="csv", text="name,value\nalpha,1\nbeta,2\n")]
        )
        after = blocks([block("csv", "code", language="csv", text="name,value\nalpha,1\nbeta,9\n")])
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        row = row_html(page, "csv")
        assert "data-diff-table-summary" in row
        assert "<table" in row and row.count("<table") == 2
        assert "name" in row and "beta" in row
        assert "1 changed" in row
        # The raw CSV text is the secondary, folded source difference.
        source = source_html(row)
        assert "alpha,1" in source
        assert "cms-diff-ins" in source

    def test_the_csv_parser_builds_a_header_and_rows(self) -> None:
        parsed = CsvTable.parse("name,value\nalpha,1\nbeta,2\n")

        assert parsed.failed is False
        assert parsed.shape is not None
        assert parsed.shape.header == ("name", "value")
        assert parsed.shape.rows == (("alpha", "1"), ("beta", "2"))
        assert CsvTable.parse('name,"bad\n').failed is True

    def test_the_domain_json_yaml_xml_and_html_comparisons_work(self) -> None:
        json_diff = StructuredComparison.parse(StructuredKind.JSON, '{"a": 1}', '{"a": 2, "b": 3}')
        assert not json_diff.fallback
        assert [(change.path, change.kind) for change in json_diff.changes] == [
            ("$.a", DiffKind.CHANGED),
            ("$.b", DiffKind.ADDED),
        ]
        yaml_diff = StructuredComparison.parse(StructuredKind.YAML, "a: 1\n", "a: 2\nb: 3\n")
        assert [(change.path, change.kind) for change in yaml_diff.changes] == [
            ("$.a", DiffKind.CHANGED),
            ("$.b", DiffKind.ADDED),
        ]
        xml_diff = StructuredComparison.parse(StructuredKind.XML, "<root a='1'/>", "<root a='2'/>")
        assert xml_diff.changes[0].path == "/root/@a"
        html_diff = StructuredComparison.parse(
            StructuredKind.HTML, "<p class='x'>a</p>", "<p class='y'>b</p>"
        )
        assert [change.path for change in html_diff.changes] == [
            "/p[1]/@class",
            "/p[1]/#text",
        ]


class TestFallbackAndHostileInput:
    """Malformed payloads fall back; hostile payloads stay inert."""

    async def test_a_half_written_json_falls_back_with_a_warning(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = blocks([block("j", "code", language="json", text='{"a": 1}')])
        after = blocks([block("j", "code", language="json", text='{"a": 1,')])
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        row = row_html(page, "j")
        assert "cms-diff-warning" in row
        assert "could not be parsed" in row
        assert "cms-diff-node-path" not in row
        assert "data-diff-source" in row

    async def test_a_hostile_json_value_is_escaped_everywhere(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        payload = '{"script": "<script>alert(1)</script>"}'
        before = blocks([block("j", "code", language="json", text='{"script": "ok"}')])
        after = blocks([block("j", "code", language="json", text=payload)])
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        assert "<script>alert(1)</script>" not in page
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in row_html(page, "j")

    async def test_hostile_html_is_only_ever_text(self) -> None:
        payload = '<img src=x onerror="alert(1)"><script>alert(2)</script>'
        diff = StructuredComparison.parse(StructuredKind.HTML, "<p>ok</p>", payload)

        assert not diff.fallback
        assert all("<" not in (change.before or "") for change in diff.changes)
        assert all("<" not in (change.after or "") for change in diff.changes)

    def test_overlong_and_deep_input_is_bounded_without_raising(self) -> None:
        deep = "[" * 200 + "]" * 200
        assert JsonLeaves.parse(deep) is not None
        overlong = '{"a":"' + "x" * 200_000 + '"}'
        assert JsonLeaves.parse(overlong) is None
        comparison = StructuredComparison.parse(StructuredKind.JSON, '{"a":1}', overlong)
        assert comparison.fallback

    def test_table_comparison_is_bounded(self) -> None:
        before = TableShape(rows=tuple((str(index),) for index in range(400)))
        after = TableShape(rows=tuple((str(399 - index),) for index in range(400)))
        summary = TableSummary.between(before, after)

        assert summary.total_row_changes > 0
        assert len(summary.rows) <= 300
        assert summary.truncated


class TestIntegrationContracts:
    """The page keeps its RTL and no-JS contracts for the new rows."""

    async def test_the_arabic_page_is_rtl_and_still_renders_content(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = blocks(
            [
                block("t", "table", header=["A", "B"], rows=[["1", "2"]]),
                block("i", "image", media_id=MEDIA_ONE, alt="Alt", caption="Caption"),
            ]
        )
        after = blocks(
            [
                block("t", "table", header=["A", "B"], rows=[["1", "3"]]),
                block("i", "image", media_id=MEDIA_ONE, alt="Alt two", caption="Caption"),
            ]
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id, locale="ar")

        assert 'lang="ar" dir="rtl"' in page
        assert "<table" in row_html(page, "t")
        assert "<img" in row_html(page, "i")
        assert "cms-diff-source" in row_html(page, "t")

    async def test_without_the_script_the_rendered_rows_and_folded_source_remain(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = blocks([block("t", "table", header=["A"], rows=[["1"], ["2"]])])
        after = blocks([block("t", "table", header=["A"], rows=[["1"], ["3"]])])
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await versions(shell, client, before, after)
                page = await diff_page(shell, client, document_id)

        row = row_html(page, "t")
        assert "<table" in row
        assert row.count("<table") == 2
        # The source difference is a closed native details: it opens with JS
        # or by hand, and its content is already in the document.
        opening = re.search(r'<details class="cms-diff-source"[^>]*>', row)
        assert opening is not None
        assert "open" not in opening.group(0).split(" ", 1)[-1]

    def test_a_table_pair_renders_both_shapes(self) -> None:
        comparison = BlockComparison.between(
            blocks([block("t", "table", header=["A"], rows=[["1"]])]).root[0],
            blocks([block("t", "table", header=["A"], rows=[["2"]])]).root[0],
        )
        assert comparison is not None
        assert comparison.view is ComparisonView.TABLE
        assert comparison.table_pair is not None
        assert comparison.table_pair.before is not None
        assert comparison.table_pair.after is not None

    def test_the_domain_diff_of_a_nontext_pair_is_not_empty(self) -> None:
        before, after = nontext_pair()
        diff = BlockDiff.between(before, after)

        assert diff.changed == len(before.root)
        assert diff.added == 0 and diff.removed == 0
        assert json.dumps({"changed": diff.changed}) == '{"changed": 14}'

    def test_a_layout_only_prose_change_is_visible(self) -> None:
        """A prose block whose words stand still but whose layout moved is shown."""
        plain = ParagraphBlock(id="p-1", content=(TextNode(text="unchanged words"),))
        wide = ParagraphBlock(
            id="p-1",
            content=(TextNode(text="unchanged words"),),
            width=2.0,
            align="center",
        )

        assert BlockComparison.between(plain, plain) is None
        comparison = BlockComparison.between(plain, wide)
        assert comparison is not None
        assert comparison.category is ChangeCategory.STRUCTURE
        assert {change.field for change in comparison.fields} == {"width", "align"}
