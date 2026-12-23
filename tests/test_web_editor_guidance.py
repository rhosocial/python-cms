# tests/test_web_editor_guidance.py
"""The no-JavaScript editor round-trips the accessibility guidance fields.

A visible input is the only way an author can set a field without scripts, and
the preserved ``block_extra`` payload is what carries everything else. A field
that is read but never written back (or the reverse) would silently disappear on
the next edit, so each one is set through the form and read from the stored
draft.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
from test_web_editor import MEDIA, Editor, Rows
from test_web_surface import sqlite_shell

from rhosocial.cms.domain import BlockList, LatexBlock, TableBlock, TextNode, VideoBlock

CAPTIONS = UUID("018f4a1e-0000-7000-8000-000000000302")


class Fields:
    """The repeated fields of one row list, with the guidance columns added."""

    @staticmethod
    def rows(blocks: BlockList, **overrides: list[str]) -> dict[str, list[str]]:
        fields = Rows.of(blocks)
        width = len(blocks.root)
        for name, values in overrides.items():
            assert len(values) == width, name
            fields[name] = values
        return fields


def one(block: object) -> BlockList:
    return BlockList.model_validate((block,))


class TestRoundTrip:
    async def test_a_formula_keeps_its_speech(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = one(LatexBlock(id="x1", content=(TextNode(text="K_0"),), display=True))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                fields = Fields.rows(blocks, block_speech=["K zero is inside K one"])
                response = await Editor.submit(
                    shell, client, created["document"]["id"], blocks, **fields
                )
                draft = await Editor.draft(shell, created["document"]["id"])
        assert response.status_code in (200, 303), response.text
        assert draft.blocks.root[0].speech == "K zero is inside K one"

    async def test_a_table_keeps_its_description_and_alternative(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = one(TableBlock(id="t1", header=("A",), rows=(("1",),)))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                fields = Fields.rows(
                    blocks,
                    block_description=["Every value is a lower bound."],
                    block_alternative_id=["figure-one"],
                )
                response = await Editor.submit(
                    shell, client, created["document"]["id"], blocks, **fields
                )
                draft = await Editor.draft(shell, created["document"]["id"])
        assert response.status_code in (200, 303), response.text
        stored = draft.blocks.root[0]
        assert stored.description == "Every value is a lower bound."
        assert stored.alternative_id == "figure-one"

    async def test_a_video_keeps_its_captions_media_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = one(VideoBlock(id="v1", media_id=MEDIA, title="Demo"))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                fields = Fields.rows(
                    blocks,
                    block_media_id=[str(MEDIA)],
                    block_title=["Demo"],
                    block_captions_language=["en"],
                    block_captions_label=["English"],
                    block_captions_media_id=[str(CAPTIONS)],
                )
                response = await Editor.submit(
                    shell, client, created["document"]["id"], blocks, **fields
                )
                draft = await Editor.draft(shell, created["document"]["id"])
        assert response.status_code in (200, 303), response.text
        captions = draft.blocks.root[0].captions
        assert captions is not None
        assert captions.media_id == CAPTIONS

    async def test_clearing_a_visible_field_removes_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = one(LatexBlock(id="x1", content=(TextNode(text="x"),), speech="Spoken first"))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                fields = Fields.rows(blocks, block_speech=[""])
                await Editor.submit(shell, client, created["document"]["id"], blocks, **fields)
                draft = await Editor.draft(shell, created["document"]["id"])
        assert draft.blocks.root[0].speech is None
