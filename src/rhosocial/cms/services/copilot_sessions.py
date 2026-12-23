# src/rhosocial/cms/services/copilot_sessions.py
"""Use cases of a copilot conversation.

The service owns the transitions a value object cannot: it reads the stored
thread, checks the revision the caller last saw, and asks the repository to
commit the successor session and the new message together. Appends are the only
way a thread grows -- user, assistant, tool and summary -- and an archived
session accepts none of them.

Messages are built from the shared assist parts; the session fields (revision,
summary boundary, archive state) remain CMS's own. :meth:`context_for` is the
compression entry point: it hands the thread and the session's summary to a
:class:`~rhosocial.cms.domain.copilot.ContextBudget`, whose plan comes from the
shared assist planner, and returns the CMS projection of that plan. It
deliberately does not read any article content for referenced blocks: those are
re-read from the current version by the caller that owns the document, every
request, never reused from history.
"""

from __future__ import annotations

from typing import Self
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from rhosocial.agentplane.assist import (
    ChangeCard,
    ChangePart,
    MessagePart,
    Role,
    SummaryPart,
    TextPart,
    ToolCallPart,
    ToolResultPart,
)

from ..domain.copilot import (
    ContextBudget,
    ContextPlan,
    CopilotAppend,
    CopilotMessage,
    CopilotMessageContent,
    CopilotRevisionConflictError,
    CopilotSession,
    CopilotSessionNotFoundError,
    CopilotSummaryBoundaryError,
)
from ..repositories.copilot_sessions import CopilotSessionRepository
from .content import Clock

__all__ = [
    "AssistantTurn",
    "CopilotSessionService",
    "ToolTurn",
    "UserTurn",
]


class UserTurn(BaseModel):
    """One reader message: the text the reader sent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = Field(min_length=1)


class AssistantTurn(BaseModel):
    """One completed assistant reply, as the reader saw it.

    A streamed answer is stored once, when it completes; ``interrupted`` marks
    the one that did not. Nothing hidden is carried: no reasoning, no deltas.
    Tool calls are the shared assist parts; a suggestion id becomes a change
    part whose diff reference is the suggestion.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str | None = Field(default=None, min_length=1)
    tool_calls: tuple[ToolCallPart, ...] = ()
    suggestion_ids: tuple[UUID, ...] = ()
    model: str | None = Field(
        default=None,
        max_length=CopilotMessageContent.MAX_MODEL_LENGTH,
    )
    provider_request_id: str | None = Field(
        default=None,
        max_length=CopilotMessageContent.MAX_PROVIDER_REQUEST_ID_LENGTH,
    )
    token_count: int | None = Field(default=None, ge=0)
    interrupted: bool = False

    @model_validator(mode="after")
    def enforce_content(self) -> Self:
        if self.text is None and not self.tool_calls and not self.suggestion_ids:
            raise ValueError("an assistant turn carries text, a tool call or a suggestion")
        return self

    def parts(self) -> tuple[MessagePart, ...]:
        """The stored parts: text, tool calls and one change part per suggestion."""
        assembled: list[MessagePart] = []
        if self.text is not None:
            assembled.append(TextPart(id="text", text=self.text, finished=True))
        assembled.extend(self.tool_calls)
        assembled.extend(
            ChangePart(
                id=f"suggestion-{index}",
                change=ChangeCard(label="suggestion", diff_ref=str(suggestion_id)),
                applied=False,
                finished=True,
            )
            for index, suggestion_id in enumerate(self.suggestion_ids)
        )
        return tuple(assembled)


class ToolTurn(BaseModel):
    """The server-side tool results of one assistant turn."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    results: tuple[ToolResultPart, ...] = Field(min_length=1)


class CopilotSessionService:
    """Create, read, extend, compress and archive copilot conversations."""

    def __init__(self, sessions: CopilotSessionRepository, clock: Clock) -> None:
        self._sessions = sessions
        self._clock = clock

    async def create(
        self,
        *,
        owner: str,
        document_id: UUID | None = None,
        title: str | None = None,
    ) -> CopilotSession:
        """Start an empty conversation owned by ``owner``."""
        now = self._clock.now()
        session = CopilotSession(
            id=uuid4(),
            document_id=document_id,
            created_by=owner,
            title=title,
            created_at=now,
            updated_at=now,
        )
        return await self._sessions.create(session)

    async def get(self, session_id: UUID) -> CopilotSession:
        """Return one session or raise ``CopilotSessionNotFoundError``."""
        session = await self._sessions.get(session_id)
        if session is None:
            raise CopilotSessionNotFoundError(session_id)
        return session

    async def list(
        self,
        owner: str,
        *,
        include_archived: bool = False,
        limit: int = 50,
    ) -> tuple[CopilotSession, ...]:
        """The owner's conversations, most recently updated first."""
        return await self._sessions.list_for_owner(
            owner,
            include_archived=include_archived,
            limit=limit,
        )

    async def messages(self, session_id: UUID) -> tuple[CopilotMessage, ...]:
        """The whole thread in sequence order."""
        await self.get(session_id)
        return await self._sessions.messages(session_id)

    async def append_user(
        self,
        session_id: UUID,
        turn: UserTurn,
        *,
        expected_revision: int,
    ) -> CopilotAppend:
        """Append one reader message under the revision the caller last saw."""
        content = CopilotMessageContent(
            role=Role.USER,
            parts=(TextPart(id="text", text=turn.text, finished=True),),
            created_at=self._clock.now(),
        )
        return await self._append(session_id, content, expected_revision=expected_revision)

    async def append_assistant(
        self,
        session_id: UUID,
        turn: AssistantTurn,
        *,
        expected_revision: int,
    ) -> CopilotAppend:
        """Append one completed (or interrupted) assistant reply."""
        content = CopilotMessageContent(
            role=Role.ASSISTANT,
            parts=turn.parts(),
            model=turn.model,
            provider_request_id=turn.provider_request_id,
            token_count=turn.token_count,
            interrupted=turn.interrupted,
            created_at=self._clock.now(),
        )
        return await self._append(session_id, content, expected_revision=expected_revision)

    async def append_tool(
        self,
        session_id: UUID,
        turn: ToolTurn,
        *,
        expected_revision: int,
    ) -> CopilotAppend:
        """Append the typed outcomes of the tools one turn ran."""
        content = CopilotMessageContent(
            role=Role.TOOL,
            parts=turn.results,
            created_at=self._clock.now(),
        )
        return await self._append(session_id, content, expected_revision=expected_revision)

    async def apply_summary(
        self,
        session_id: UUID,
        *,
        summary: str,
        through: UUID,
        expected_revision: int,
    ) -> CopilotAppend:
        """Store the compression of older turns and advance the boundary.

        ``through`` must be a stored message later than the current boundary;
        the summary message and the session fields are committed together, so a
        reader can never observe the text without its boundary. The summary
        part lists the messages it covers, so the legacy ``covered`` count is
        derivable instead of duplicated.
        """
        session = await self.get(session_id)
        self._locked(session, expected_revision)
        thread = await self._sessions.messages(session_id)
        index = self._position(thread, through)
        if index is None:
            raise CopilotSummaryBoundaryError(session_id, through)
        boundary = -1
        if session.summarized_through is not None:
            position = self._position(thread, session.summarized_through)
            boundary = -1 if position is None else position
            if index <= boundary:
                raise CopilotSummaryBoundaryError(session_id, through)
        at = self._clock.now()
        successor = session.summarized(summary=summary, through=through, at=at)
        content = CopilotMessageContent(
            role=Role.SUMMARY,
            parts=(
                SummaryPart(
                    id="summary",
                    text=summary,
                    covers=tuple(str(message.id) for message in thread[boundary + 1 : index + 1]),
                    finished=True,
                ),
            ),
            created_at=at,
        )
        return await self._sessions.commit(successor, content, expected_revision=expected_revision)

    async def archive(self, session_id: UUID, *, expected_revision: int) -> CopilotSession:
        """Close the session to new messages, under the expected revision."""
        session = await self.get(session_id)
        self._locked(session, expected_revision)
        successor = session.archived_copy(at=self._clock.now())
        return await self._sessions.save(successor, expected_revision=expected_revision)

    async def context_for(self, session: CopilotSession, budget: ContextBudget) -> ContextPlan:
        """Assemble one request's conversation context within ``budget``.

        Only stored messages and the stored summary are used; referenced block
        content is not read here and is never taken from history.
        """
        thread = await self._sessions.messages(session.id)
        return budget.plan(
            thread,
            summary=session.context_summary,
            summarized_through=session.summarized_through,
        )

    async def _append(
        self,
        session_id: UUID,
        content: CopilotMessageContent,
        *,
        expected_revision: int,
    ) -> CopilotAppend:
        session = await self.get(session_id)
        self._locked(session, expected_revision)
        successor = session.appended(at=content.created_at)
        return await self._sessions.commit(successor, content, expected_revision=expected_revision)

    @staticmethod
    def _locked(session: CopilotSession, expected_revision: int) -> None:
        """Refuse a closed session or a revision the caller no longer holds."""
        session.assert_open()
        if session.revision != expected_revision:
            raise CopilotRevisionConflictError(
                session.id,
                expected_revision,
                session.revision,
            )

    @staticmethod
    def _position(thread: tuple[CopilotMessage, ...], message_id: UUID) -> int | None:
        for index, message in enumerate(thread):
            if message.id == message_id:
                return index
        return None
