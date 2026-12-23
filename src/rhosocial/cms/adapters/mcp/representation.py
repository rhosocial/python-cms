# src/rhosocial/cms/adapters/mcp/representation.py
"""An explicit representation choice on the MCP document read tool.

The shell's generated tool takes only ``document_id``. This adapter replaces
that one tool -- keeping its name, annotations and action -- with a wrapper
that requires ``format`` (so a model states its intent instead of inheriting a
default) and accepts ``scope``. The underlying action still runs through the
original tool function, which resolves the credential and returns the typed V
envelope; the wrapper only projects that envelope.

The replacement uses the SDK's own ``Tool`` and argument-model contracts, so
validation failures (missing or unknown ``format``, a malformed ``scope``, an
unknown ``user_id``) are the protocol's ordinary tool errors.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools.base import Tool
from mcp.server.mcpserver.utilities.func_metadata import ArgModelBase, FuncMetadata
from pydantic import ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError
from rhosocial.agentplane.actions import ActionSpec

from ...views import DocumentDetailView
from ..text.render import (
    DocumentFormat,
    DocumentProjection,
    ReadScope,
    ScopeNotFoundError,
)

__all__ = ["CmsMcpRepresentations", "DocumentReadArguments", "McpDocumentRead"]

#: The action whose MCP tool gains representation arguments.
DOCUMENT_READ = "document.get"

FORMAT_DESCRIPTION = (
    "Required representation: 'blocks' (the structured JSON envelope -- full "
    "fidelity, best for machine processing), 'markdown' (readable prose and "
    "structure, good for quoting or summarising), 'text' (linearised plain "
    "text -- cheapest for a model's context), or 'html' (the allowlisted HTML "
    "fragment, for display)."
)
SCOPE_DESCRIPTION = (
    "Optional content selection: 'document' (default, the whole head version), "
    "'section:<name>' (one named heading section), or 'block:<name-or-id>"
    "[,<name-or-id>...]' (selected blocks, at most 100)."
)


class DocumentReadArguments(ArgModelBase):
    """The argument model of the represented document read.

    ``format`` has no default on purpose: the MCP caller must say which
    representation it wants. ``scope`` is optional and stays a string at this
    boundary; it is parsed into :class:`ReadScope` by the tool body so a
    malformed scope is a tool error with the scope vocabulary in the message.
    """

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        hide_input_in_errors=True,
        extra="forbid",
    )

    document_id: str = Field(description="The document to read.")
    format: DocumentFormat = Field(description=FORMAT_DESCRIPTION)
    scope: str | None = Field(default=None, description=SCOPE_DESCRIPTION)


class McpDocumentRead:
    """One document read: the shell's tool function plus a projection.

    It never reaches the service directly: the original tool function builds
    the context, resolves the credential and dispatches the action, exactly as
    before. This object only validates the representation, calls it, and
    projects the envelope it returns.
    """

    def __init__(self, original: Tool) -> None:
        self._original = original

    async def call(
        self,
        document_id: str,
        format: DocumentFormat,  # noqa: A002 - the wire argument is named format
        scope: str | None = None,
        *,
        mcp_context: Any = None,
    ) -> Any:
        """Run the read and answer in the requested representation."""
        representation = DocumentFormat(format)
        try:
            selection = ReadScope.parse(scope) if scope is not None else ReadScope()
        except (PydanticValidationError, ValueError) as exc:
            raise ToolError(f"validation_error: invalid scope: {exc}") from exc
        payload = await self._original.fn(
            mcp_context=mcp_context,
            document_id=document_id,
        )
        detail = DocumentDetailView.model_validate(payload)
        try:
            projection = DocumentProjection.of(detail, representation, selection)
        except ScopeNotFoundError as exc:
            raise ToolError(f"{exc.code}: {exc}") from exc
        if representation is DocumentFormat.BLOCKS:
            return projection.detail(detail).as_dict()
        return {
            "document_id": str(detail.document.id),
            "version_id": str(detail.head.id) if detail.head is not None else None,
            "version_no": detail.head.version_no if detail.head is not None else None,
            "format": representation.value,
            "scope": selection.label,
            "body": projection.body or "",
        }


class CmsMcpRepresentations:
    """Install the CMS's MCP representation layer over a mounted server.

    The tool table is the SDK's registration surface (the shell registers into
    it too), so replacing one entry by name is the whole integration: no other
    tool, resource or transport setting changes.
    """

    def __init__(self, specs: Mapping[str, ActionSpec]) -> None:
        self._specs = dict(specs)

    def install(self, server: Any) -> None:
        """Replace the document read tool when this server carries it."""
        spec = self._specs.get(DOCUMENT_READ)
        if spec is None or spec.mcp is None:
            return
        tools = server._tool_manager._tools
        original = tools.get(spec.mcp.tool)
        if original is None:
            return
        tools[spec.mcp.tool] = self._represented(original)

    @classmethod
    def _represented(cls, original: Tool) -> Tool:
        """The same tool name and action, with the representation arguments."""
        return Tool(
            fn=McpDocumentRead(original).call,
            name=original.name,
            title=original.title,
            description=cls._description(original.description),
            parameters=cls._parameters(original.parameters),
            fn_metadata=FuncMetadata(arg_model=DocumentReadArguments),
            is_async=True,
            context_kwarg="mcp_context",
            annotations=original.annotations,
            meta=original.meta,
        )

    @classmethod
    def _description(cls, original: str) -> str:
        """The shell's description plus what the caller must now decide."""
        return (
            f"{original} Choose the representation with 'format' "
            "(blocks | markdown | text | html) and optionally narrow the content "
            "with 'scope' (document | section:<name> | block:<name-or-id>[,<...>])."
        )

    @classmethod
    def _parameters(cls, original: Mapping[str, Any]) -> dict[str, Any]:
        """The original argument schema plus the two representation fields."""
        properties = dict(original.get("properties", {}))
        properties["format"] = {
            "type": "string",
            "enum": [item.value for item in DocumentFormat],
            "description": FORMAT_DESCRIPTION,
        }
        properties["scope"] = {
            "type": "string",
            "description": SCOPE_DESCRIPTION,
        }
        required = [name for name in original.get("required", []) if name == "document_id"]
        return {
            "type": "object",
            "properties": properties,
            "required": [*required, "format"],
        }
