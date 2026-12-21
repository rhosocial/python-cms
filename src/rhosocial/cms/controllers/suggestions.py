# src/rhosocial/cms/controllers/suggestions.py
"""Suggestion actions: proposals that never publish.

A suggestion is a stored proposal anchored to one immutable version. Creating
one touches neither the document head nor the version chain, so the MCP face can
carry it even though it must never carry a publishing action.
"""

from __future__ import annotations

from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.actions import ActionSpec, McpBinding, RestBinding
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.views import V

from ..inputs import SuggestionCreateInput
from ..services import SuggestionService
from ..views import SuggestionView
from .base import CmsController

#: Scope that authorises proposing changes.
SUGGESTIONS_WRITE = "cms.suggestions:write"


class CreateSuggestion(AsyncAction):
    """Record a proposal anchored to one immutable version."""

    def __init__(self, service: SuggestionService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = SuggestionCreateInput.coerce(ctx.input)
        return await self._service.create(request, actor=actor)


class SuggestionsController(CmsController):
    """The suggestion domain's actions, declared once for every surface."""

    def __init__(self, service: SuggestionService) -> None:
        self._actions = (
            ActionSpec(
                id="suggestion.create",
                action=CreateSuggestion(service),
                track="async",
                summary="Propose a change to a version",
                input=SuggestionCreateInput,
                output=SuggestionView,
                scopes=frozenset({SUGGESTIONS_WRITE}),
                effect="write",
                idempotent=False,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(
                    path="/documents/{document_id}/suggestions",
                    method="POST",
                    status=201,
                ),
                mcp=McpBinding(
                    tool="cms_suggestions_create",
                    title="Create suggestion",
                    description=(
                        "Store a proposed change with its base version; it never "
                        "publishes and creates no version."
                    ),
                    destructive_hint=False,
                ),
            ),
        )
