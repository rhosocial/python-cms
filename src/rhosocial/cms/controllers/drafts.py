# src/rhosocial/cms/controllers/drafts.py
"""Autosave actions: the mutable working copy, never a version."""

from __future__ import annotations

from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.actions import ActionSpec, McpBinding, RestBinding
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.views import V

from ..inputs import DraftAutosaveInput
from ..services import DraftService
from ..views import DraftView
from .base import CmsController

#: Scope that authorises writing autosave drafts.
DRAFTS_WRITE = "cms.drafts:write"


class AutosaveDraft(AsyncAction):
    """Upsert the caller's working copy of one document."""

    def __init__(self, service: DraftService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = DraftAutosaveInput.coerce(ctx.input)
        return await self._service.autosave(request, actor=actor)


class DraftsController(CmsController):
    """The draft domain's actions, declared once for every surface."""

    def __init__(self, service: DraftService) -> None:
        self._actions = (
            ActionSpec(
                id="document.autosave",
                action=AutosaveDraft(service),
                track="async",
                summary="Autosave a document's working copy",
                input=DraftAutosaveInput,
                output=DraftView,
                scopes=frozenset({DRAFTS_WRITE}),
                effect="write",
                idempotent=True,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/documents/{document_id}/draft", method="PUT"),
                mcp=McpBinding(
                    tool="cms_documents_autosave",
                    title="Autosave document",
                    description="Store the mutable working copy; it never creates a version.",
                    destructive_hint=False,
                ),
            ),
        )
