# src/rhosocial/cms/copilot/__init__.py
"""Copilot mode: typed contracts, the prompt and the one-call service.

The package prepares the backend of copilot mode: it projects the document the
editor already loaded into a bounded prompt context. It never accepts a user
id, never stores a token, never reads the database and never calls a downstream
server -- the caller hands the context in.
"""

from .contracts import CopilotContext, CopilotDocument, CopilotPrompt
from .meter import ContextBudgetSource, ContextMeter, ContextRow, ContextSource
from .parts import CopilotUILabels, CopilotUIParts, ToolTablePayload
from .service import (
    AsyncCompletionClient,
    AsyncCopilotService,
    ContextWindowCompletion,
    CopilotAnswer,
    UsageReportingCompletion,
)
from .tools import ToolAuthorizationError, ToolError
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
    "AsyncCopilotService",
    "ContextBudgetSource",
    "ContextMeter",
    "ContextRow",
    "ContextSource",
    "ContextWindowCompletion",
    "CopilotAnswer",
    "CopilotContext",
    "CopilotDocument",
    "CopilotPrompt",
    "CopilotTurnHub",
    "CopilotTurnRunner",
    "CopilotTurnService",
    "CopilotUILabels",
    "CopilotUIParts",
    "ToolAuthorizationError",
    "ToolError",
    "ToolTablePayload",
    "TurnFeed",
    "TurnFeedItem",
    "TurnFeedKind",
    "TurnResult",
    "TurnSubscriber",
    "UsageReportingCompletion",
]
