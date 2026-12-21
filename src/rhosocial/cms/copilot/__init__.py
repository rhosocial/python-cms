# src/rhosocial/cms/copilot/__init__.py
"""Copilot context aggregation: typed contracts, the tool seam and services.

The package prepares the backend of copilot mode: it pulls the current user's
schedules and contacts through MCP tool callers into a prompt-sized context.
It never accepts a user id and never stores a token: the caller wires each
``ToolCaller`` with the already-verified principal's credential.
"""

from .context import AsyncCopilotContextService
from .contracts import (
    ContactSummary,
    CopilotContext,
    CopilotPrompt,
    ScheduleSummary,
)
from .service import AsyncCompletionClient, AsyncCopilotService, CopilotAnswer
from .tools import (
    ToolArguments,
    ToolAuthorizationError,
    ToolCaller,
    ToolError,
    ToolResult,
    ToolUnavailableError,
)

__all__ = [
    "AsyncCompletionClient",
    "AsyncCopilotContextService",
    "AsyncCopilotService",
    "ContactSummary",
    "CopilotAnswer",
    "CopilotContext",
    "CopilotPrompt",
    "ScheduleSummary",
    "ToolArguments",
    "ToolAuthorizationError",
    "ToolCaller",
    "ToolError",
    "ToolResult",
    "ToolUnavailableError",
]
