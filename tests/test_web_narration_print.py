# tests/test_web_narration_print.py
"""Read-aloud and print: the two read projections of the working copy.

Both are server-shaped and protocol-thin: the plan is typed JSON built by the
domain, the print page is the article's own rendering with the editor chrome
removed. Neither needs a browser, so both are checked over the Web surface.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_web_editor import Editor
from test_web_surface import sqlite_shell

from rhosocial.cms.domain import BlockList, HeadingBlock, ParagraphBlock, TextNode


def document() -> BlockList:
    return BlockList(
        root=(
            HeadingBlock(id="h1", level=2, content=(TextNode(text="A section"),)),
            ParagraphBlock(id="p1", content=(TextNode(text="Spoken prose."),)),
        )
    )


async def test_the_narration_endpoint_returns_a_typed_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with sqlite_shell(tmp_path, monkeypatch) as shell:
        async with shell.client() as client:
            created = await Editor.create(shell, client, document())
            document_id = created["document"]["id"]
            response = await client.get(
                f"{shell.base}/api/documents/{document_id}/narration",
                cookies=shell.cookies(),
            )

    assert response.status_code == 200, response.text
    view = response.json()
    assert view["language"].startswith("en")
    segments = view["plan"]["segments"]
    assert [segment["block_id"] for segment in segments] == ["h1", "p1"]
    assert segments[-1]["text"] == "Spoken prose."
    # The budget counts what is actually spoken, numbering included, so it is
    # never smaller than the sum of the segment texts.
    assert view["plan"]["total_chars"] >= len("A section") + len("Spoken prose.")


async def test_the_print_page_is_the_article_without_the_editor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with sqlite_shell(tmp_path, monkeypatch) as shell:
        async with shell.client() as client:
            created = await Editor.create(shell, client, document(), title="Print me")
            document_id = created["document"]["id"]
            response = await client.get(
                f"{shell.base}/documents/{document_id}/print",
                cookies=shell.cookies(),
            )

    assert response.status_code == 200, response.text
    html = response.text
    assert "<h1" in html and "Print me" in html
    # The article's own projection is there, the editor's working surfaces are not.
    assert "Spoken prose." in html
    assert "A section" in html
    assert "data-block-list" not in html
    assert "data-block-edit" not in html
    assert "editor-toolbar" not in html


async def test_the_print_page_requires_a_signed_in_viewer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with sqlite_shell(tmp_path, monkeypatch) as shell:
        async with shell.client() as client:
            created = await Editor.create(shell, client, document())
            document_id = created["document"]["id"]
            response = await client.get(
                f"{shell.base}/documents/{document_id}/print", follow_redirects=False
            )

    assert response.status_code in (302, 303, 307), response.status_code
