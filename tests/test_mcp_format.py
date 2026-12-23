# tests/test_mcp_format.py
"""``format`` and ``scope`` on the MCP document read tool.

``format`` is required (the model states its intent), ``scope`` is optional,
and both are validated by the tool's own argument model before the action
runs. The tool keeps its name, its scope and its access path.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from test_app_shell import Environments, McpCalls, memory_shell
from test_rest_format import Reads

TOOL = "cms_documents_get"


class Calls:
    """The mounted tool and one call through the in-memory MCP client."""

    @staticmethod
    def tool(shell: Any) -> Any:
        server = McpCalls.server(shell)
        return server._tool_manager._tools[TOOL]

    @staticmethod
    async def call(
        shell: Any,
        arguments: dict[str, Any],
        monkeypatch: pytest.MonkeyPatch,
    ) -> Any:
        import rhosocial.agentplane.shell.mcp.async_ as mcp_shell
        from mcp import Client

        monkeypatch.setattr(mcp_shell, "get_access_token", McpCalls.token)
        async with Client(McpCalls.server(shell)) as client:
            return await client.call_tool(TOOL, arguments)


class TestMcpArguments:
    """The schema and the argument model, without a call."""

    async def test_format_is_required_and_scope_is_optional(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        tool = Calls.tool(shell)

        properties = tool.parameters["properties"]
        assert set(properties) == {"document_id", "format", "scope"}
        assert properties["format"]["enum"] == ["blocks", "markdown", "text", "html"]
        assert tool.parameters["required"] == ["document_id", "format"]

    async def test_no_identity_field_is_accepted(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        tool = Calls.tool(shell)

        assert "user_id" not in tool.parameters["properties"]
        assert "tenant_id" not in tool.parameters["properties"]
        with pytest.raises(ValidationError):
            tool.fn_metadata.validate_arguments(
                {"document_id": "x", "format": "blocks", "user_id": "someone"}
            )

    async def test_missing_format_is_refused(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        with pytest.raises(ValidationError):
            Calls.tool(shell).fn_metadata.validate_arguments({"document_id": "x"})

    async def test_unknown_format_is_refused(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        with pytest.raises(ValidationError):
            Calls.tool(shell).fn_metadata.validate_arguments({"document_id": "x", "format": "pdf"})

    async def test_the_description_explains_every_format(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        description = Calls.tool(shell).description

        for word in ("blocks", "markdown", "text", "html"):
            assert word in description


class TestMcpRepresentations:
    """A full call: the envelope, the projections and the typed errors."""

    async def test_blocks_is_the_envelope(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shell, document_id = await Reads.document(tmp_path)

        result = await Calls.call(
            shell,
            {"document_id": document_id, "format": "blocks"},
            monkeypatch,
        )

        payload = McpCalls.json_of(result)
        assert payload["document"]["id"] == document_id
        assert len(payload["head"]["blocks"]) == 9

    async def test_markdown_is_a_projection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shell, document_id = await Reads.document(tmp_path)

        result = await Calls.call(
            shell,
            {"document_id": document_id, "format": "markdown"},
            monkeypatch,
        )

        payload = McpCalls.json_of(result)
        assert payload["format"] == "markdown"
        assert payload["scope"] == "document"
        assert "## Architecture" in payload["body"]

    async def test_text_with_a_block_scope(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shell, document_id = await Reads.document(tmp_path)

        result = await Calls.call(
            shell,
            {"document_id": document_id, "format": "text", "scope": "block:overview"},
            monkeypatch,
        )

        payload = McpCalls.json_of(result)
        assert payload["format"] == "text"
        assert payload["scope"] == "block:overview"
        assert payload["body"].strip() == "Overview text."

    async def test_html_uses_the_allowlisted_renderer(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shell, document_id = await Reads.document(tmp_path)

        result = await Calls.call(
            shell,
            {"document_id": document_id, "format": "html"},
            monkeypatch,
        )

        body = McpCalls.json_of(result)["body"]
        assert "<h2>Architecture</h2>" in body
        assert "<script" not in body

    async def test_a_section_scope_narrows_the_blocks_envelope(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shell, document_id = await Reads.document(tmp_path)

        result = await Calls.call(
            shell,
            {"document_id": document_id, "format": "blocks", "scope": "section:detail"},
            monkeypatch,
        )

        payload = McpCalls.json_of(result)
        assert [block["id"] for block in payload["head"]["blocks"]] == ["b5", "b6"]

    async def test_an_unknown_section_is_a_tool_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shell, document_id = await Reads.document(tmp_path)

        result = await Calls.call(
            shell,
            {"document_id": document_id, "format": "blocks", "scope": "section:missing"},
            monkeypatch,
        )

        assert result.is_error
        assert "section_not_found" in McpCalls.text_of(result)

    async def test_an_unknown_block_is_a_tool_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shell, document_id = await Reads.document(tmp_path)

        result = await Calls.call(
            shell,
            {"document_id": document_id, "format": "text", "scope": "block:missing"},
            monkeypatch,
        )

        assert result.is_error
        assert "block_not_found" in McpCalls.text_of(result)

    async def test_a_malformed_scope_is_a_tool_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shell, document_id = await Reads.document(tmp_path)

        result = await Calls.call(
            shell,
            {"document_id": document_id, "format": "text", "scope": "chapter:one"},
            monkeypatch,
        )

        assert result.is_error
        assert "validation_error" in McpCalls.text_of(result)

    async def test_missing_format_is_a_tool_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shell, document_id = await Reads.document(tmp_path)

        result = await Calls.call(
            shell,
            {"document_id": document_id},
            monkeypatch,
        )

        assert result.is_error

    async def test_unknown_format_is_a_tool_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shell, document_id = await Reads.document(tmp_path)

        result = await Calls.call(
            shell,
            {"document_id": document_id, "format": "pdf"},
            monkeypatch,
        )

        assert result.is_error

    async def test_user_id_is_not_accepted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shell, document_id = await Reads.document(tmp_path)

        result = await Calls.call(
            shell,
            {"document_id": document_id, "format": "blocks", "user_id": "someone"},
            monkeypatch,
        )

        assert result.is_error
