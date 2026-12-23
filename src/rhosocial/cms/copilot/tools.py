# src/rhosocial/cms/copilot/tools.py
"""The refusal error a copilot turn has to stop on.

A copilot turn is grounded on the document the editor already loaded, so no
tool transport is wired into this package. The one error that survives is the
authorization refusal: an adapter that does talk to a downstream server raises
it, and the editor turns it into a 403 instead of a degraded answer.
"""

from __future__ import annotations

__all__ = ["ToolAuthorizationError", "ToolError"]


class ToolError(Exception):
    """A tool call did not produce a usable payload."""

    def __init__(self, tool: str, message: str = "") -> None:
        self.tool = tool
        super().__init__(message or f"{tool} failed")


class ToolAuthorizationError(ToolError):
    """The downstream refused the caller's credential (HTTP 401/403 shaped).

    The turn stops on this instead of continuing with partial data: a refusal
    is an answer about the caller, not a transient failure to degrade past.
    """

    def __init__(self, tool: str, message: str = "", *, status: int = 403) -> None:
        if status not in (401, 403):
            raise ValueError(f"an authorization refusal is 401 or 403, not {status}")
        self.status = status
        super().__init__(tool, message)
