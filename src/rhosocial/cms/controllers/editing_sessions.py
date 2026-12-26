# src/rhosocial/cms/controllers/editing_sessions.py
"""Editing-session actions: begin, list, take over and discard.

A session is an addressable resource, not protocol state: a client creates one,
then carries its id (and the holder secret returned once) on later calls. The
actions are declared once and mounted on the surfaces each declares, like every
other action in this application.
"""

from __future__ import annotations

from uuid import UUID

from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.actions import ActionSpec, McpBinding, RestBinding
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.views import V

from ..domain import SessionClient
from ..errors import EditingSessionNotFoundError
from ..inputs import (
    EditingSessionBeginInput,
    EditingSessionDiscardInput,
    EditingSessionListInput,
    EditingSessionTakeoverInput,
)
from ..services import EditingSessionService
from ..views import EditingSessionListView, EditingSessionView, IssuedSessionView
from .base import CmsController
from .documents import DOCUMENTS_READ
from .drafts import DRAFTS_WRITE


class BeginEdit(AsyncAction):
    """Open an editing session from the head (or a named version)."""

    def __init__(self, service: EditingSessionService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = EditingSessionBeginInput.coerce(ctx.input)
        issued = await self._service.begin(
            request.document_id,
            actor,
            base_version_id=request.base_version_id,
            client=SessionClient(label=request.client_label),
        )
        return IssuedSessionView(
            session=EditingSessionView.from_session(issued.session),
            holder_secret=issued.secret,
        )


class ListEditingSessions(AsyncAction):
    """List the document's editing sessions, newest activity first."""

    def __init__(self, service: EditingSessionService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        request = EditingSessionListInput.coerce(ctx.input)
        sessions = await self._service.for_document(request.document_id)
        return EditingSessionListView(
            document_id=request.document_id,
            sessions=tuple(EditingSessionView.from_session(s) for s in sessions),
        )


class SessionAction(AsyncAction):
    """A session-scoped action: the session must belong to the named document."""

    def __init__(self, service: EditingSessionService) -> None:
        self._service = service

    async def _require_document(self, document_id: UUID, session_id: UUID) -> None:
        session = await self._service.get(session_id)
        if session is None or session.document_id != document_id:
            raise EditingSessionNotFoundError(session_id)


class TakeOverEdit(SessionAction):
    """Take an open session over, invalidating the previous holder."""

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = EditingSessionTakeoverInput.coerce(ctx.input)
        await self._require_document(request.document_id, request.session_id)
        issued = await self._service.resume(
            request.session_id,
            actor,
            client=SessionClient(label=request.client_label),
        )
        return IssuedSessionView(
            session=EditingSessionView.from_session(issued.session),
            holder_secret=issued.secret,
        )


class DiscardEdit(SessionAction):
    """Abandon the working copy; the session stays as history."""

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = EditingSessionDiscardInput.coerce(ctx.input)
        await self._require_document(request.document_id, request.session_id)
        session = await self._service.discard(
            request.session_id,
            actor,
            client=SessionClient(label=request.client_label),
        )
        return EditingSessionView.from_session(session)


class EditingSessionsController(CmsController):
    """The editing-session actions, declared once for every surface."""

    def __init__(self, service: EditingSessionService) -> None:
        self._actions = (
            ActionSpec(
                id="document.begin_edit",
                action=BeginEdit(service),
                track="async",
                summary="Open an editing session on a document",
                input=EditingSessionBeginInput,
                output=IssuedSessionView,
                scopes=frozenset({DRAFTS_WRITE}),
                effect="write",
                idempotent=False,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(
                    path="/documents/{document_id}/editing-sessions",
                    method="POST",
                    status=201,
                ),
                mcp=McpBinding(
                    tool="cms_editing_sessions_begin",
                    title="Begin editing",
                    description=(
                        "Open an editing session and return its id plus the "
                        "holder secret. Carry both on later draft calls."
                    ),
                    destructive_hint=False,
                ),
            ),
            ActionSpec(
                id="document.editing_sessions",
                action=ListEditingSessions(service),
                track="async",
                summary="List a document's editing sessions",
                input=EditingSessionListInput,
                output=EditingSessionListView,
                scopes=frozenset({DOCUMENTS_READ}),
                effect="read",
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/documents/{document_id}/editing-sessions", method="GET"),
                mcp=McpBinding(
                    tool="cms_editing_sessions_list",
                    title="List editing sessions",
                    description=(
                        "List open and historical editing sessions of one document, "
                        "with the last-seen client (label, device, masked address)."
                    ),
                    read_only_hint=True,
                ),
            ),
            ActionSpec(
                id="document.takeover_edit",
                action=TakeOverEdit(service),
                track="async",
                summary="Take an editing session over from its holder",
                input=EditingSessionTakeoverInput,
                output=IssuedSessionView,
                scopes=frozenset({DRAFTS_WRITE}),
                effect="write",
                idempotent=False,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(
                    path="/documents/{document_id}/editing-sessions/{session_id}/takeover",
                    method="POST",
                ),
                mcp=McpBinding(
                    tool="cms_editing_sessions_takeover",
                    title="Take over editing",
                    description=(
                        "Take an open editing session over: the previous holder's "
                        "secret stops working and this client gets a new one."
                    ),
                    destructive_hint=True,
                ),
            ),
            ActionSpec(
                id="document.discard_edit",
                action=DiscardEdit(service),
                track="async",
                summary="Discard an editing session's working copy",
                input=EditingSessionDiscardInput,
                output=EditingSessionView,
                scopes=frozenset({DRAFTS_WRITE}),
                effect="write",
                idempotent=False,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(
                    path="/documents/{document_id}/editing-sessions/{session_id}/discard",
                    method="POST",
                ),
                mcp=McpBinding(
                    tool="cms_editing_sessions_discard",
                    title="Discard editing",
                    description="Abandon a working copy; the session row stays as history.",
                    destructive_hint=True,
                ),
            ),
        )
