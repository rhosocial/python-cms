# tests/test_rest_format.py
"""``format`` and ``scope`` on the REST document read.

The route is the shell-generated ``GET /api/v1/documents/{document_id}``; the
representation layer is the CMS REST adapter. Authentication stays the
action's: these tests cover anonymous, allowed and under-scoped callers, and
the fact that no request field can name the caller.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from test_app_shell import Environments, FakeIdentity, Shell, memory_shell

from rhosocial.cms.adapters.identity.base import Principal
from rhosocial.cms.domain import (
    BlockList,
    CodeBlock,
    DividerBlock,
    HeadingBlock,
    ParagraphBlock,
    TableBlock,
    TextNode,
)


class Content:
    """One document with two heading levels, named blocks and every scope shape."""

    @staticmethod
    def blocks() -> BlockList:
        return BlockList(
            root=(
                ParagraphBlock(id="b1", name="intro", content=(TextNode(text="Intro."),)),
                HeadingBlock(
                    id="b2",
                    name="arch",
                    level=2,
                    content=(TextNode(text="Architecture"),),
                ),
                ParagraphBlock(
                    id="b3",
                    name="overview",
                    content=(TextNode(text="Overview text."),),
                ),
                CodeBlock(
                    id="b4",
                    name="example",
                    language="python",
                    content=(TextNode(text="print('hi')"),),
                ),
                HeadingBlock(
                    id="b5",
                    name="detail",
                    level=3,
                    content=(TextNode(text="Detail"),),
                ),
                TableBlock(
                    id="b6",
                    name="roles",
                    header=("Name", "Role"),
                    rows=(("Ada", "Author"), ("Grace", "Reviewer")),
                ),
                HeadingBlock(
                    id="b7",
                    name="ops",
                    level=2,
                    content=(TextNode(text="Operations"),),
                ),
                DividerBlock(id="b8", name="break"),
                ParagraphBlock(
                    id="b9",
                    name="ops-text",
                    content=(TextNode(text="Operations text."),),
                ),
            )
        )

    @staticmethod
    def payload() -> list[dict[str, object]]:
        return json.loads(Content.blocks().model_dump_json())


class Reads:
    """Create one document and read it back."""

    @staticmethod
    async def document(tmp_path: Path) -> tuple[Shell, str]:
        shell = memory_shell(Environments.settings(tmp_path))
        async with shell.client() as client:
            created = await client.post(
                "/api/v1/documents",
                json={"slug": "notes", "title": "Notes", "blocks": Content.payload()},
                headers=shell.headers,
            )
        assert created.status_code == 201, created.text
        return shell, created.json()["document"]["id"]

    @staticmethod
    async def get(
        shell: Shell,
        document_id: str,
        *,
        token: str | None = "alice-token",
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        merged = dict(headers or {})
        if token is not None:
            merged["Authorization"] = f"Bearer {token}"
        async with shell.client() as client:
            return await client.get(
                f"/api/v1/documents/{document_id}",
                params=params,
                headers=merged,
            )


class TestRestFormat:
    """The format axis: blocks is native, the other three are projections."""

    async def test_the_default_read_is_the_unchanged_envelope(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(shell, document_id)

        assert response.status_code == 200
        payload = response.json()
        assert payload["document"]["id"] == document_id
        assert [block["id"] for block in payload["head"]["blocks"]] == [
            "b1",
            "b2",
            "b3",
            "b4",
            "b5",
            "b6",
            "b7",
            "b8",
            "b9",
        ]

    async def test_explicit_defaults_are_the_same_envelope(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(
            shell,
            document_id,
            params={"format": "blocks", "scope": "document"},
        )

        assert response.status_code == 200
        assert len(response.json()["head"]["blocks"]) == 9

    async def test_markdown_is_a_markdown_projection(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(shell, document_id, params={"format": "markdown"})

        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/markdown")
        body = response.text
        assert "## Architecture" in body
        assert "```python\nprint('hi')\n```" in body
        assert "| Name | Role |" in body
        assert "> " not in body
        assert "---" in body

    async def test_text_is_a_linearised_projection(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(shell, document_id, params={"format": "text"})

        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/plain")
        assert "Architecture" in response.text
        assert "Name | Role" in response.text
        assert "## " not in response.text

    async def test_html_reuses_the_allowlisted_renderer(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(shell, document_id, params={"format": "html"})

        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert "<h2>Architecture</h2>" in response.text
        assert "<table" in response.text
        assert "<script" not in response.text

    async def test_accept_negotiates_only_when_format_is_absent(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        negotiated = await Reads.get(
            shell,
            document_id,
            headers={"Accept": "text/markdown"},
        )
        explicit = await Reads.get(
            shell,
            document_id,
            params={"format": "blocks"},
            headers={"Accept": "text/markdown"},
        )
        json_first = await Reads.get(
            shell,
            document_id,
            headers={"Accept": "application/json, text/plain, */*"},
        )

        assert negotiated.headers["content-type"].startswith("text/markdown")
        assert explicit.headers["content-type"].startswith("application/json")
        assert json_first.headers["content-type"].startswith("application/json")

    async def test_the_route_documents_its_parameters(self, tmp_path: Path) -> None:
        shell, _ = await Reads.document(tmp_path)

        operation = shell.app.openapi()["paths"]["/api/v1/documents/{document_id}"]["get"]

        names = {parameter["name"] for parameter in operation["parameters"]}
        assert {"format", "scope"} <= names


class TestRestScope:
    """The scope axis: document, one section, or selected blocks."""

    async def test_section_scope_narrows_the_blocks_of_the_envelope(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(
            shell,
            document_id,
            params={"format": "blocks", "scope": "section:arch"},
        )

        assert response.status_code == 200
        assert [block["id"] for block in response.json()["head"]["blocks"]] == [
            "b2",
            "b3",
            "b4",
            "b5",
            "b6",
        ]

    async def test_a_nested_section_scope_is_its_own_range(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(
            shell,
            document_id,
            params={"format": "blocks", "scope": "section:detail"},
        )

        assert response.status_code == 200
        assert [block["id"] for block in response.json()["head"]["blocks"]] == ["b5", "b6"]

    async def test_block_scope_accepts_names_and_ids(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(
            shell,
            document_id,
            params={"format": "blocks", "scope": "block:overview,b4,roles"},
        )

        assert response.status_code == 200
        assert [block["id"] for block in response.json()["head"]["blocks"]] == [
            "b3",
            "b4",
            "b6",
        ]

    async def test_section_scope_projects_markdown(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(
            shell,
            document_id,
            params={"format": "markdown", "scope": "section:detail"},
        )

        assert response.status_code == 200
        assert "### Detail" in response.text
        assert "Architecture" not in response.text

    async def test_unknown_section_is_a_typed_not_found(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(
            shell,
            document_id,
            params={"format": "blocks", "scope": "section:missing"},
        )

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "section_not_found"
        assert response.json()["error"]["details"]["target"] == "missing"

    async def test_unknown_block_is_a_typed_not_found(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(
            shell,
            document_id,
            params={"format": "text", "scope": "block:missing"},
        )

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "block_not_found"
        assert response.json()["error"]["details"]["target"] == "missing"

    async def test_unknown_format_is_422(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(shell, document_id, params={"format": "pdf"})

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"

    async def test_malformed_scope_is_422(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(shell, document_id, params={"scope": "chapter:one"})

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"

    async def test_a_block_scope_without_blocks_is_422(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(shell, document_id, params={"scope": "block:"})

        assert response.status_code == 422


class TestRestIdentity:
    """Identity comes from the token; no parameter can name it."""

    async def test_anonymous_is_401_even_with_a_format(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(
            shell,
            document_id,
            token=None,
            params={"format": "markdown"},
        )

        assert response.status_code == 401

    async def test_an_allowed_reader_gets_the_representation(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(
            shell,
            document_id,
            params={"format": "text", "scope": "block:intro"},
        )

        assert response.status_code == 200
        assert response.text.strip() == "Intro."

    async def test_a_principal_without_the_scope_is_403(self, tmp_path: Path) -> None:
        shell = Shell(
            Environments.settings(tmp_path),
            identity=FakeIdentity(
                {
                    "bob-token": Principal(subject="bob", scopes=frozenset()),
                }
            ),
        )

        response = await Reads.get(
            shell,
            "018f4a1e-0000-7000-8000-000000000001",
            token="bob-token",
            params={"format": "markdown"},
        )

        assert response.status_code == 403

    async def test_user_id_is_not_accepted(self, tmp_path: Path) -> None:
        shell, document_id = await Reads.document(tmp_path)

        response = await Reads.get(
            shell,
            document_id,
            params={"format": "blocks", "user_id": "someone-else"},
        )

        assert response.status_code == 422
        assert "user_id" in response.text
