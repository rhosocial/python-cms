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
from .meter import ContextBudgetSource, ContextMeter, ContextRow, ContextSource
from .parts import CopilotUILabels, CopilotUIParts, ToolTablePayload
from .service import (
    AsyncCompletionClient,
    AsyncCopilotService,
    ContextWindowCompletion,
    CopilotAnswer,
    UsageReportingCompletion,
)
from .tools import (
    ToolArguments,
    ToolAuthorizationError,
    ToolCaller,
    ToolError,
    ToolResult,
    ToolUnavailableError,
)
from .turns import (
    CopilotTurnHub,
    CopilotTurnRunner,
    CopilotTurnService,
    TurnFeed,
    TurnFeedItem,
    TurnFeedKind,
    TurnResult,
    TurnSubscriber,
)

__all__ = [
    "AsyncCompletionClient",
    "AsyncCopilotContextService",
    "AsyncCopilotService",
    "ContactSummary",
    "ContextBudgetSource",
    "ContextMeter",
    "ContextRow",
    "ContextSource",
    "ContextWindowCompletion",
    "CopilotAnswer",
    "CopilotContext",
    "CopilotPrompt",
    "CopilotTurnHub",
    "CopilotTurnRunner",
    "CopilotTurnService",
    "CopilotUILabels",
    "CopilotUIParts",
    "ScheduleSummary",
    "ToolArguments",
    "ToolAuthorizationError",
    "ToolCaller",
    "ToolError",
    "ToolResult",
    "ToolTablePayload",
    "ToolUnavailableError",
    "TurnFeed",
    "TurnFeedItem",
    "TurnFeedKind",
    "TurnResult",
    "TurnSubscriber",
    "UsageReportingCompletion",
]
