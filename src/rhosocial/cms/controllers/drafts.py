# src/rhosocial/cms/controllers/drafts.py
"""Draft actions: the mutable working copy and its promotion to a version.

Autosave is the high-frequency write that never creates a version. Save is the
explicit commit: it turns the current working copy into one immutable version
and advances the head. The two are separate actions on purpose, so a client
cannot confuse "keep my edits" with "make them history".
"""

from __future__ import annotations

from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.actions import ActionSpec, McpBinding, RestBinding
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.views import V

from ..inputs import DocumentSaveInput, DraftAutosaveInput
from ..services import DraftService
from ..views import DocumentDetailView, DraftView
from .base import CmsController
from .documents import DOCUMENTS_WRITE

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


class SaveDraft(AsyncAction):
    """Commit the caller's working copy as a new immutable version."""

    def __init__(self, service: DraftService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = DocumentSaveInput.coerce(ctx.input)
        return await self._service.commit(request, actor=actor)


class DraftsController(CmsController):
    """The draft domain's actions, declared once for every surface."""

    #: The REST-only save, named so an MCP client gets ``unsupported`` rather
    #: than the SDK's unknown-tool failure.
    unsupported_mcp_tools = {"cms_documents_save": "document.save"}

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
            ActionSpec(
                id="document.save",
                action=SaveDraft(service),
                track="async",
                summary="Commit the working copy as a new immutable version",
                input=DocumentSaveInput,
                output=DocumentDetailView,
                scopes=frozenset({DOCUMENTS_WRITE}),
                effect="write",
                idempotent=False,
                # A head change is a management operation: the MCP face writes
                # drafts and suggestions only, so this is REST-only like publish.
                surfaces=frozenset({"rest"}),
                rest=RestBinding(
                    path="/documents/{document_id}/versions",
                    method="POST",
                    status=201,
                ),
            ),
        )
