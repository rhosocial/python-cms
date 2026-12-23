# tests/test_copilot_sessions.py
"""Copilot conversations: append-only threads, optimistic appends, compression.

The message parts and the context planner are the shared assist contracts; the
session row, its revision lock and its summary boundary are CMS's own. Every
value is fixed (UUIDs, timestamps) so the trimming order is pinned exactly:
old tool results first, then old turns into the summary, then the summary
itself.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from pydantic import ValidationError
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect
from rhosocial.agentplane.assist import (
    SCHEMA_VERSION,
    ChangeCard,
    ChangePart,
    PartKind,
    Role,
    SummaryPart,
    TextPart,
    ToolCall,
    ToolCallPart,
    ToolOutcome,
    ToolResultPart,
    ToolState,
)
from support import Times

from rhosocial.cms.domain.copilot import (
    ContextBudget,
    CopilotAppend,
    CopilotMessage,
    CopilotRevisionConflictError,
    CopilotSession,
    CopilotSessionArchivedError,
    CopilotSessionNotFoundError,
    CopilotSummaryBoundaryError,
)
from rhosocial.cms.models.copilot_session import CopilotMessageModel, CopilotSessionModel
from rhosocial.cms.repositories.copilot_sessions import (
    CopilotSessionRepository,
    CopilotSessionRowMapper,
    InMemoryCopilotSessionRepository,
)
from rhosocial.cms.schema._ddl import CmsDdl
from rhosocial.cms.schema.copilot_sessions import CopilotMessagesTable, CopilotSessionsTable
from rhosocial.cms.services.content import Clock, FixedClock
from rhosocial.cms.services.copilot_sessions import (
    AssistantTurn,
    CopilotSessionService,
    ToolTurn,
    UserTurn,
)


class Ids:
    """Stable UUIDs used across the tests."""

    SESSION = UUID("018f4a1e-2000-7000-8000-000000000001")
    DOCUMENT = UUID("018f4a1e-2000-7000-8000-000000000003")
    SUGGESTION = UUID("018f4a1e-2000-7000-8000-000000000004")
    MISSING = UUID("018f4a1e-2000-7000-8000-00000000ffff")
    MESSAGES = tuple(UUID(f"018f4a1e-2000-7000-8000-{index:012d}") for index in range(1, 9))


class TickingClock(Clock):
    """A clock that advances one minute per read, so orderings are total."""

    def __init__(self, start: datetime = Times.START) -> None:
        self._current = start

    def now(self) -> datetime:
        self._current += timedelta(minutes=1)
        return self._current


class Sessions:
    """Copilot session builders."""

    @staticmethod
    def make(
        *,
        session_id: UUID = Ids.SESSION,
        owner: str = "author",
        document_id: UUID | None = None,
        revision: int = 0,
        summary: str | None = None,
        through: UUID | None = None,
        at: datetime = Times.START,
        archived_at: datetime | None = None,
    ) -> CopilotSession:
        return CopilotSession(
            id=session_id,
            document_id=document_id,
            created_by=owner,
            context_summary=summary,
            summarized_through=through,
            revision=revision,
            created_at=at,
            updated_at=archived_at or at,
            archived_at=archived_at,
        )


class Messages:
    """Stored copilot message builders with fixed ids and sequence numbers."""

    @staticmethod
    def text(
        seq: int,
        role: Role = Role.USER,
        text: str = "Hello.",
        *,
        tokens: int | None = None,
        session_id: UUID = Ids.SESSION,
    ) -> CopilotMessage:
        return CopilotMessage(
            id=Ids.MESSAGES[seq - 1],
            session_id=session_id,
            seq=seq,
            role=role,
            parts=(TextPart(id="text", text=text, finished=True),),
            token_count=tokens,
            created_at=Times.START,
        )

    @staticmethod
    def tool(
        seq: int,
        *,
        content: str = "tool payload",
        tokens: int | None = None,
        session_id: UUID = Ids.SESSION,
    ) -> CopilotMessage:
        return CopilotMessage(
            id=Ids.MESSAGES[seq - 1],
            session_id=session_id,
            seq=seq,
            role=Role.TOOL,
            parts=(
                ToolResultPart(id="result", call_id=f"call-{seq}", outcome=ToolOutcome.ok(content)),
            ),
            token_count=tokens,
            created_at=Times.START,
        )


class Threads:
    """Whole threads with fixed content."""

    @staticmethod
    def trimming() -> tuple[CopilotMessage, ...]:
        """Eight messages with three tool results interleaved."""
        return (
            Messages.text(1, Role.USER, "Question one.", tokens=10),
            Messages.tool(2, tokens=100),
            Messages.text(3, Role.ASSISTANT, "Answer one.", tokens=10),
            Messages.tool(4, tokens=100),
            Messages.text(5, Role.ASSISTANT, "Answer two.", tokens=10),
            Messages.tool(6, tokens=100),
            Messages.text(7, Role.USER, "Question two.", tokens=10),
            Messages.text(8, Role.ASSISTANT, "Answer three.", tokens=10),
        )


class Services:
    """Service/store pairs for one test."""

    @staticmethod
    def memory(
        clock: Clock | None = None,
    ) -> tuple[CopilotSessionService, InMemoryCopilotSessionRepository]:
        repository = InMemoryCopilotSessionRepository()
        return (
            CopilotSessionService(repository, clock or FixedClock(Times.START)),
            repository,
        )


# ── Typed parts and row mapping ───────────────────────────────────────────────


def test_parts_roundtrip_through_json() -> None:
    parts = (
        TextPart(id="text", text="Look at this.", finished=True),
        ToolCallPart(
            id="call",
            call=ToolCall(call_id="call-1", name="get_document", arguments={"id": "d1"}),
            state=ToolState.RUNNING,
        ),
        ToolResultPart(
            id="result",
            call_id="call-1",
            outcome=ToolOutcome(state=ToolState.ERROR, content="missing", error="not_found"),
            finished=True,
        ),
        ChangePart(
            id="change",
            change=ChangeCard(label="b1", diff_ref=str(Ids.SUGGESTION)),
        ),
    )
    message = CopilotMessage(
        id=Ids.MESSAGES[0],
        session_id=Ids.SESSION,
        seq=1,
        role=Role.ASSISTANT,
        parts=parts,
        created_at=Times.START,
    )
    dumped = message.model_dump(mode="json")
    assert all(part["schema_version"] == SCHEMA_VERSION for part in dumped["parts"])
    restored = CopilotMessage.model_validate(dumped)
    assert restored == message
    assert [part.kind for part in restored.parts] == [
        PartKind.TEXT,
        PartKind.TOOL_CALL,
        PartKind.TOOL_RESULT,
        PartKind.CHANGE,
    ]
    assert isinstance(restored.parts[0], TextPart)
    assert restored.parts[0].id == f"{message.id}:0"


def test_summary_part_roundtrips_through_the_row_mapper() -> None:
    message = CopilotMessage(
        id=Ids.MESSAGES[0],
        session_id=Ids.SESSION,
        seq=1,
        role=Role.SUMMARY,
        parts=(
            SummaryPart(
                id="summary",
                text="Earlier turns.",
                covers=(str(Ids.MESSAGES[1]),),
                finished=True,
            ),
        ),
        created_at=Times.START,
    )
    row = CopilotSessionRowMapper.from_message(message)
    assert isinstance(row, CopilotMessageModel)
    assert CopilotSessionRowMapper.to_message(row) == message


def test_session_roundtrips_through_the_row_mapper() -> None:
    session = Sessions.make(
        document_id=Ids.DOCUMENT,
        revision=3,
        summary="Earlier turns.",
        through=Ids.MESSAGES[1],
        at=Times.START,
    )
    row = CopilotSessionRowMapper.from_session(session)
    assert isinstance(row, CopilotSessionModel)
    assert CopilotSessionRowMapper.to_session(row) == session


def test_a_stored_message_is_frozen() -> None:
    message = Messages.text(1)
    with pytest.raises(ValidationError):
        message.seq = 2  # type: ignore[misc]


def test_a_refused_tool_result_names_its_reason() -> None:
    with pytest.raises(ValidationError):
        CopilotMessage(
            id=Ids.MESSAGES[0],
            session_id=Ids.SESSION,
            seq=1,
            role=Role.TOOL,
            parts=(
                ToolResultPart(
                    id="result",
                    call_id="call-1",
                    outcome=ToolOutcome(state=ToolState.REFUSED),
                ),
            ),
            created_at=Times.START,
        )


def test_a_summary_needs_its_boundary_on_the_session() -> None:
    with pytest.raises(ValidationError):
        CopilotSession(
            id=Ids.SESSION,
            created_by="author",
            context_summary="A summary without a boundary.",
            created_at=Times.START,
            updated_at=Times.START,
        )


# ── The append-only thread and its optimistic lock ───────────────────────────


async def test_appends_only_grow_the_thread() -> None:
    service, _ = Services.memory()
    session = await service.create(owner="author")
    first = await service.append_user(session.id, UserTurn(text="First?"), expected_revision=0)
    second = await service.append_assistant(
        session.id,
        AssistantTurn(text="Answer."),
        expected_revision=first.session.revision,
    )
    thread = await service.messages(session.id)
    assert [message.seq for message in thread] == [1, 2]
    assert thread[0] == first.message
    assert thread[1] == second.message
    assert not any("update" in name or "delete" in name for name in dir(CopilotSessionRepository))


async def test_tool_results_are_appended_as_typed_parts() -> None:
    service, _ = Services.memory()
    session = await service.create(owner="author")
    first = await service.append_user(session.id, UserTurn(text="Find it."), expected_revision=0)
    second = await service.append_tool(
        session.id,
        ToolTurn(
            results=(
                ToolResultPart(id="result", call_id="call-1", outcome=ToolOutcome.ok("found")),
            )
        ),
        expected_revision=first.session.revision,
    )
    assert second.message.role is Role.TOOL
    part = second.message.parts[0]
    assert isinstance(part, ToolResultPart)
    assert part.outcome.state is ToolState.COMPLETED


async def test_concurrent_appends_only_one_succeeds() -> None:
    service, _ = Services.memory()
    session = await service.create(owner="author")
    results = await asyncio.gather(
        service.append_user(session.id, UserTurn(text="One"), expected_revision=0),
        service.append_user(session.id, UserTurn(text="Two"), expected_revision=0),
        return_exceptions=True,
    )
    winners = [result for result in results if isinstance(result, CopilotAppend)]
    losers = [result for result in results if isinstance(result, CopilotRevisionConflictError)]
    assert len(winners) == 1
    assert len(losers) == 1
    assert len(await service.messages(session.id)) == 1


async def test_a_stale_revision_is_a_conflict_not_a_merge() -> None:
    service, _ = Services.memory()
    session = await service.create(owner="author")
    await service.append_user(session.id, UserTurn(text="One"), expected_revision=0)
    with pytest.raises(CopilotRevisionConflictError):
        await service.append_user(session.id, UserTurn(text="Two"), expected_revision=0)


async def test_missing_session_is_reported() -> None:
    service, _ = Services.memory()
    with pytest.raises(CopilotSessionNotFoundError):
        await service.get(Ids.MISSING)


# ── Archiving and listing ────────────────────────────────────────────────────


async def test_archived_session_refuses_appends() -> None:
    service, _ = Services.memory()
    session = await service.create(owner="author")
    first = await service.append_user(session.id, UserTurn(text="One"), expected_revision=0)
    archived = await service.archive(session.id, expected_revision=first.session.revision)
    assert archived.archived
    assert archived.revision == first.session.revision + 1
    with pytest.raises(CopilotSessionArchivedError):
        await service.append_user(
            session.id,
            UserTurn(text="Two"),
            expected_revision=archived.revision,
        )


async def test_sessions_list_newest_first_and_only_for_their_owner() -> None:
    repository = InMemoryCopilotSessionRepository()
    service = CopilotSessionService(repository, TickingClock())
    first = await service.create(owner="author")
    second = await service.create(owner="author")
    other = await service.create(owner="reader")
    assert [item.id for item in await service.list("author")] == [second.id, first.id]
    assert other.id not in {item.id for item in await service.list("author")}
    await service.archive(first.id, expected_revision=first.revision)
    assert [item.id for item in await service.list("author")] == [second.id]
    assert [item.id for item in await service.list("author", include_archived=True)] == [
        first.id,
        second.id,
    ]


# ── Compression: summary and budget ─────────────────────────────────────────


async def test_summary_advances_the_boundary_and_context_continues() -> None:
    service, _ = Services.memory()
    session = await service.create(owner="author")
    first = await service.append_user(session.id, UserTurn(text="One"), expected_revision=0)
    second = await service.append_assistant(
        session.id,
        AssistantTurn(text="Two"),
        expected_revision=first.session.revision,
    )
    applied = await service.apply_summary(
        session.id,
        summary="One and two.",
        through=second.message.id,
        expected_revision=second.session.revision,
    )
    assert applied.session.summarized_through == second.message.id
    assert applied.message.role is Role.SUMMARY
    part = applied.message.parts[0]
    assert isinstance(part, SummaryPart)
    assert part.covers == (str(first.message.id), str(second.message.id))
    third = await service.append_user(
        session.id,
        UserTurn(text="Three"),
        expected_revision=applied.session.revision,
    )
    plan = await service.context_for(third.session, ContextBudget(token_budget=1000))
    assert plan.summary == "One and two."
    assert [message.id for message in plan.messages] == [third.message.id]
    assert plan.summarized == ()
    assert not plan.needs_summary


async def test_a_summary_cannot_move_the_boundary_backwards() -> None:
    service, _ = Services.memory()
    session = await service.create(owner="author")
    first = await service.append_user(session.id, UserTurn(text="One"), expected_revision=0)
    second = await service.append_assistant(
        session.id,
        AssistantTurn(text="Two"),
        expected_revision=first.session.revision,
    )
    applied = await service.apply_summary(
        session.id,
        summary="One and two.",
        through=second.message.id,
        expected_revision=second.session.revision,
    )
    with pytest.raises(CopilotSummaryBoundaryError):
        await service.apply_summary(
            session.id,
            summary="Again.",
            through=first.message.id,
            expected_revision=applied.session.revision,
        )


def test_budget_keeps_everything_when_it_fits() -> None:
    budget = ContextBudget(token_budget=350, recent_messages=2, keep_tool_results=1)
    plan = budget.plan(Threads.trimming())
    assert plan.elided == ()
    assert plan.summarized == ()
    assert not plan.needs_summary
    assert not plan.over_budget
    assert [message.seq for message in plan.messages] == [1, 2, 3, 4, 5, 6, 7, 8]


def test_budget_drops_old_tool_results_first_under_pressure() -> None:
    budget = ContextBudget(token_budget=120, recent_messages=2, keep_tool_results=1)
    plan = budget.plan(Threads.trimming())
    assert plan.elided == ()
    assert plan.summarized
    # The newest tool result survives; the older ones went before any turn.
    assert [message.seq for message in plan.messages][-3:] == [6, 7, 8]


def test_budget_elides_tool_results_of_a_carried_message() -> None:
    message = CopilotMessage(
        id=Ids.MESSAGES[0],
        session_id=Ids.SESSION,
        seq=1,
        role=Role.TOOL,
        parts=(
            ToolResultPart(id="a", call_id="call-1", outcome=ToolOutcome.ok("first")),
            ToolResultPart(id="b", call_id="call-2", outcome=ToolOutcome.ok("second")),
        ),
        created_at=Times.START,
    )
    budget = ContextBudget(token_budget=10, recent_messages=1, keep_tool_results=1)
    plan = budget.plan((message,))
    assert plan.elided == (message.id,)
    carried = plan.messages[0]
    first, second = carried.parts
    assert isinstance(first, ToolResultPart) and isinstance(second, ToolResultPart)
    assert first.outcome.content == ""
    assert first.outcome.data["elided"] is True
    assert second.outcome.content == "second"


def test_budget_summarises_old_turns_next() -> None:
    budget = ContextBudget(token_budget=200, recent_messages=2, keep_tool_results=1)
    plan = budget.plan(Threads.trimming())
    assert plan.summarized == Ids.MESSAGES[:2]
    assert plan.needs_summary
    assert plan.summarized_through == Ids.MESSAGES[1]
    assert [message.seq for message in plan.messages] == [3, 5, 6, 7, 8]


def test_budget_truncates_the_summary_last() -> None:
    budget = ContextBudget(token_budget=50, recent_messages=2, keep_tool_results=1)
    summary = "word " * 100
    plan = budget.plan((Messages.text(8, Role.ASSISTANT, tokens=10),), summary=summary)
    assert plan.summary is not None
    assert plan.summary != summary
    assert plan.summary_truncated
    assert plan.tokens == 50
    assert not plan.over_budget
    assert plan.stable_prefix == ""


def test_budget_reports_an_unavoidable_overrun() -> None:
    budget = ContextBudget(token_budget=5, recent_messages=1)
    plan = budget.plan((Messages.text(1, tokens=40),))
    assert plan.over_budget
    assert [message.seq for message in plan.messages] == [1]


def test_budget_stable_prefix_is_reproducible() -> None:
    budget = ContextBudget(token_budget=350, recent_messages=2, keep_tool_results=1)
    first = budget.plan(Threads.trimming())
    second = budget.plan(Threads.trimming())
    assert first.stable_prefix == second.stable_prefix
    assert first.stable_prefix


# ── DDL ─────────────────────────────────────────────────────────────────────


def test_ddl_declares_cascade_and_the_unique_sequence() -> None:
    dialect = PostgresDialect(version=(18, 0, 0))
    ddl = CmsDdl(dialect)
    sessions_sql = CopilotSessionsTable.create_table(ddl).to_sql()[0]
    assert 'REFERENCES "documents"("id") ON DELETE CASCADE' in sessions_sql
    assert '"created_by" VARCHAR(255) NOT NULL' in sessions_sql
    assert '"revision" BIGINT NOT NULL DEFAULT 0 CHECK ("revision" >= 0)' in sessions_sql
    messages_sql = CopilotMessagesTable.create_table(ddl).to_sql()[0]
    assert 'REFERENCES "copilot_sessions"("id") ON DELETE CASCADE' in messages_sql
    assert '"seq" INTEGER NOT NULL CHECK ("seq" >= 1)' in messages_sql
    assert '"parts" JSONB NOT NULL' in messages_sql
    unique_sql = next(
        statement.to_sql()[0]
        for statement in CopilotMessagesTable.create_indexes(ddl)
        if "ux_copilot_messages_session_seq" in statement.to_sql()[0]
    )
    assert unique_sql.startswith(
        'CREATE UNIQUE INDEX IF NOT EXISTS "ux_copilot_messages_session_seq"'
    )
    assert '("session_id", "seq")' in unique_sql
