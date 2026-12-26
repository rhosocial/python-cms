# tests/test_web_block_style.py
"""The block style editor controls: round-trip, clearing, refusal and render.

A style is presentation stored on the block, so the editor's job is narrow:
the repeated fields carry role names, an all-empty set removes the style, and
the domain model -- not the controller -- refuses an illegal combination.
The canvas is checked statically (the fields exist and prefill) and through
autosave (the stored working copy carries the typed style); the reading page
is a rendered check of the same payload.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from test_web_editor import Editor
from test_web_surface import sqlite_shell

from rhosocial.cms.domain import BlockList, BlockStyle, ParagraphBlock, TextNode

WEB = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web"
STATIC = WEB / "static"


class Styled:
    """One deterministic styled block and the form fields that express it."""

    STYLE = BlockStyle.model_validate({"foreground": "danger", "radius": "md"})

    #: The repeated style inputs of one row, in the template's order.
    FIELDS: tuple[str, ...] = (
        "block_style_foreground",
        "block_style_background",
        "block_style_gradient_direction",
        "block_style_gradient_start",
        "block_style_gradient_end",
        "block_style_border_color",
        "block_style_border_weight",
        "block_style_radius",
        "block_style_align",
    )

    @classmethod
    def block(cls, style: BlockStyle | None = STYLE) -> ParagraphBlock:
        return ParagraphBlock(
            id="p1",
            content=(TextNode(text="Styled."),),
            style=style,
        )

    @classmethod
    def blocks(cls, style: BlockStyle | None = STYLE) -> BlockList:
        return BlockList(root=(cls.block(style),))

    @classmethod
    def empty(cls) -> dict[str, str]:
        """Every style field present and empty: the row carries no style."""
        return dict.fromkeys(cls.FIELDS, "")

    @classmethod
    def fields(cls, style: BlockStyle | None) -> dict[str, str]:
        """The fields one typed style fills; unset properties stay empty."""
        values = cls.empty()
        if style is None:
            return values
        if style.foreground is not None:
            values["block_style_foreground"] = style.foreground.value
        if style.background is not None:
            values["block_style_background"] = style.background.value
        if style.gradient is not None:
            values["block_style_gradient_direction"] = style.gradient.direction.value
            values["block_style_gradient_start"] = style.gradient.start.value
            values["block_style_gradient_end"] = style.gradient.end.value
        if style.border_color is not None:
            values["block_style_border_color"] = style.border_color.value
        if style.border_weight is not None:
            values["block_style_border_weight"] = style.border_weight.value
        if style.radius is not None:
            values["block_style_radius"] = style.radius.value
        if style.text_align is not None:
            values["block_style_align"] = style.text_align.value
        return values


class TestAutosaveRoundTrip:
    """The style fields are the authority over what the working copy stores."""

    async def test_a_style_set_in_the_form_reaches_the_draft(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, Styled.blocks(None))
                document_id = created["document"]["id"]
                await Editor.open_page(shell, client, document_id)
                response = await Editor.submit(
                    shell,
                    client,
                    document_id,
                    Styled.blocks(None),
                    **Styled.fields(Styled.STYLE),
                )
                draft = await Editor.draft(shell, document_id)
                page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())

        assert response.status_code == 303
        assert draft is not None
        assert draft.blocks.root[0].style == Styled.STYLE
        assert 'class="cms-style-fields" open' in page.text
        assert '<option value="danger" selected>' in page.text
        assert '<option value="md" selected>' in page.text

    async def test_clearing_every_field_removes_the_style(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, Styled.blocks())
                document_id = created["document"]["id"]
                # The stored payload still carries the style in block_extra;
                # the all-empty visible fields are the authority that clears it.
                cleared = await Editor.submit(
                    shell,
                    client,
                    document_id,
                    Styled.blocks(),
                    **Styled.empty(),
                )
                draft = await Editor.draft(shell, document_id)

        assert cleared.status_code == 303
        assert draft is not None
        assert draft.blocks.root[0].style is None

    async def test_an_illegal_combination_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, Styled.blocks(None))
                document_id = created["document"]["id"]
                # A fill-only ink without its fill: the role pair matrix refuses.
                response = await Editor.submit(
                    shell,
                    client,
                    document_id,
                    Styled.blocks(None),
                    block_style_foreground="on-accent",
                )
                draft = await Editor.draft(shell, document_id)

        assert response.status_code == 422
        assert draft is None


class TestStyleOnThePage:
    """The same payload renders as a wrapper with enumerated attributes."""

    async def test_the_reading_page_carries_the_style_attributes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, Styled.blocks())
                document_id = created["document"]["id"]
                page = await client.get(
                    f"{shell.base}/documents/{document_id}", cookies=shell.cookies()
                )

        assert page.status_code == 200
        assert (
            '<div class="cms-block--styled" data-style-fg="danger"'
            ' data-style-radius="md"><p>Styled.</p></div>' in page.text
        )

    async def test_the_editor_canvas_prefills_an_existing_style(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, Styled.blocks())
                document_id = created["document"]["id"]
                page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())

        assert page.status_code == 200
        assert 'name="block_style_foreground"' in page.text
        assert 'name="new_style_foreground"' in page.text
        assert '<option value="danger" selected>' in page.text


class TestCanvasStylesheet:
    """The editor canvas loads cms.css, so the role rules are mirrored there."""

    MARKER = "--- block style roles"

    def test_the_canvas_sheet_maps_every_role_the_reader_sheet_maps(self) -> None:
        reader = (STATIC / "content.css").read_text(encoding="utf-8")
        canvas = (STATIC / "cms.css").read_text(encoding="utf-8")

        roles = re.findall(r'\[data-style-[a-z-]+="[^"]+"\]', reader[reader.index(self.MARKER) :])
        mirrored = canvas[canvas.index(self.MARKER) :]

        assert roles
        for selector in roles:
            assert selector in mirrored, selector
