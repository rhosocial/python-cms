# src/rhosocial/cms/copilot/tools.py
"""The tool seam the copilot context is built on.

A :class:`ToolCaller` is one downstream MCP server as seen by the copilot:
``call`` takes a tool name and JSON arguments and returns the tool's JSON
object. The transport (MCP client, HTTP, in-process fake) is deliberately not
part of this contract, and no argument names a user or a tenant: the transport
is wired with the caller's already-verified credential, and the downstream
server scopes the data itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

__all__ = [
    "ToolArguments",
    "ToolAuthorizationError",
    "ToolCaller",
    "ToolError",
    "ToolResult",
    "ToolUnavailableError",
]

ToolArguments = Mapping[str, Any]
ToolResult = Mapping[str, Any]


class ToolCaller(Protocol):
    """One downstream's tools, without any transport baked in."""

    async def call(self, tool: str, arguments: ToolArguments) -> ToolResult:
        """Invoke *tool* with JSON arguments and return its JSON object."""
        ...


class ToolError(Exception):
    """A tool call did not produce a usable payload."""

    def __init__(self, tool: str, message: str = "") -> None:
        self.tool = tool
        super().__init__(message or f"{tool} failed")


class ToolUnavailableError(ToolError):
    """The downstream could not be reached or answered with a transport error."""


class ToolAuthorizationError(ToolError):
    """The downstream refused the caller's credential (HTTP 401/403 shaped).

    The context service propagates this instead of degrading: a refusal means
    the whole turn must stop, not continue with partial data.
    """

    def __init__(self, tool: str, message: str = "", *, status: int = 403) -> None:
        if status not in (401, 403):
            raise ValueError(f"an authorization refusal is 401 or 403, not {status}")
        self.status = status
        super().__init__(tool, message)

    @classmethod
    def matches(cls, error: BaseException) -> int | None:
        """The refusal status of *error*, or ``None`` when it is not a refusal.

        Transports need not import this package's errors: anything carrying an
        HTTP-shaped ``status_code`` / ``status`` of 401 or 403 (or a plain
        ``PermissionError``) counts as a refusal.
        """
        if isinstance(error, cls):
            return error.status
        for attribute in ("status_code", "status", "http_status"):
            raw = getattr(error, attribute, None)
            if raw is None:
                continue
            try:
                status = int(raw)
            except (TypeError, ValueError):
                continue
            if status in (401, 403):
                return status
        if isinstance(error, PermissionError):
            return 403
        return None
