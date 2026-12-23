# src/rhosocial/cms/repositories/copilot_sessions.py
"""The copilot session port and its two implementations.

The port speaks domain values only: a caller never sees a row model. Appends go
through :meth:`CopilotSessionRepository.commit`, which carries the successor
session and the new message together -- the message insert and the revision bump
are one durable change. ``expected_revision`` is the optimistic lock: a stale
caller gets :class:`~rhosocial.cms.domain.copilot.CopilotRevisionConflictError`
and never a silent merge.

There is no update or delete of a message anywhere: the thread is append-only,
like a version history.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from typing import cast
from uuid import UUID

from ..domain.copilot import (
    CopilotAppend,
    CopilotMessage,
    CopilotMessageContent,
    CopilotPartCodec,
    CopilotRevisionConflictError,
    CopilotSession,
    CopilotSessionNotFoundError,
)
from ..models.copilot_session import CopilotMessageModel, CopilotSessionModel
from ..storage import ConnectionSource


class CopilotSessionRowMapper:
    """Converts between copilot domain values and their row models."""

    @staticmethod
    def to_session(row: CopilotSessionModel) -> CopilotSession:
        """Project one ``copilot_sessions`` row into the domain session."""
        return CopilotSession(
            id=row.id,
            document_id=row.document_id,
            created_by=row.created_by,
            title=row.title,
            context_summary=row.context_summary,
            summarized_through=row.summarized_through,
            revision=row.revision,
            created_at=row.created_at,
            updated_at=row.updated_at,
            archived_at=row.archived_at,
        )

    @staticmethod
    def from_session(session: CopilotSession) -> CopilotSessionModel:
        """Build the row a create or save of ``session`` persists."""
        return CopilotSessionModel.model_validate(
            {
                "id": session.id,
                "document_id": session.document_id,
                "created_by": session.created_by,
                "title": session.title,
                "context_summary": session.context_summary,
                "summarized_through": session.summarized_through,
                "revision": session.revision,
                "created_at": session.created_at,
                "updated_at": session.updated_at,
                "archived_at": session.archived_at,
            }
        )

    @staticmethod
    def to_message(row: CopilotMessageModel) -> CopilotMessage:
        """Project one ``copilot_messages`` row into the domain message.

        Each stored part is assist JSON with its ``schema_version``; a row
        from before the adoption is migrated (or refused) by
        :class:`CopilotPartCodec`.
        """
        return CopilotMessage.model_validate(
            {
                "id": row.id,
                "session_id": row.session_id,
                "seq": row.seq,
                "role": row.role,
                "parts": [
                    CopilotPartCodec.decode(part, index=index)
                    for index, part in enumerate(row.parts)
                ],
                "model": row.model,
                "provider_request_id": row.provider_request_id,
                "token_count": row.token_count,
                "interrupted": row.interrupted,
                "created_at": row.created_at,
            }
        )

    @staticmethod
    def from_message(message: CopilotMessage) -> CopilotMessageModel:
        """Build the row an append inserts; parts are versioned assist JSON."""
        return CopilotMessageModel.model_validate(
            {
                "id": message.id,
                "session_id": message.session_id,
                "seq": message.seq,
                "role": message.role.value,
                "parts": [part.to_json() for part in message.parts],
                "model": message.model,
                "provider_request_id": message.provider_request_id,
                "token_count": message.token_count,
                "interrupted": message.interrupted,
                "created_at": message.created_at,
            }
        )


class CopilotSessionRepository(ABC):
    """Persistence port of copilot conversations and their append-only threads."""

    @abstractmethod
    async def create(self, session: CopilotSession) -> CopilotSession:
        """Store a new session (its thread is empty)."""

    @abstractmethod
    async def get(self, session_id: UUID) -> CopilotSession | None:
        """Return one session, archived or not, or ``None``."""

    @abstractmethod
    async def list_for_owner(
        self,
        owner: str,
        *,
        include_archived: bool = False,
        limit: int = 50,
    ) -> tuple[CopilotSession, ...]:
        """Return the owner's sessions, most recently updated first."""

    @abstractmethod
    async def messages(
        self,
        session_id: UUID,
        *,
        after_seq: int = 0,
        limit: int | None = None,
    ) -> tuple[CopilotMessage, ...]:
        """Return the thread in sequence order, optionally from ``after_seq``."""

    @abstractmethod
    async def commit(
        self,
        session: CopilotSession,
        message: CopilotMessageContent,
        *,
        expected_revision: int,
    ) -> CopilotAppend:
        """Append one message and store ``session`` (its revision already bumped).

        Raises :class:`CopilotRevisionConflictError` when the stored session is
        no longer at ``expected_revision``; the sequence number is assigned here
        so two callers can never pick the same one.
        """

    @abstractmethod
    async def save(
        self,
        session: CopilotSession,
        *,
        expected_revision: int,
    ) -> CopilotSession:
        """Store ``session`` (revision bumped) if the stored one is unchanged."""


class ActiveRecordCopilotSessionRepository(CopilotSessionRepository):
    """Persists conversations through the ``copilot_*`` row models.

    ``connections`` is the container's pool; without it (unit tests, DDL
    scripts) the class-level backend is used directly, as in the other
    repositories.
    """

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self, *, write: bool = False) -> AsyncIterator[None]:
        if self._connections is None:
            if write:
                async with CopilotSessionModel.backend().transaction():
                    yield
            else:
                yield
            return
        async with self._connections.connection() as backend:
            if write:
                async with backend.transaction():
                    yield
            else:
                yield

    @staticmethod
    def _check_successor(session: CopilotSession, expected_revision: int) -> None:
        """The caller must hand over the successor, not the revision it read."""
        if session.revision != expected_revision + 1:
            raise ValueError(
                f"session {session.id}: a committed change is revision "
                f"{expected_revision + 1}, not {session.revision}"
            )

    @staticmethod
    def _apply(row: CopilotSessionModel, session: CopilotSession) -> None:
        row.title = session.title
        row.context_summary = session.context_summary
        row.summarized_through = session.summarized_through
        row.revision = session.revision
        row.updated_at = session.updated_at
        row.archived_at = session.archived_at

    async def create(self, session: CopilotSession) -> CopilotSession:
        async with self._scope(write=True):
            await CopilotSessionRowMapper.from_session(session).save()
        return session

    async def get(self, session_id: UUID) -> CopilotSession | None:
        async with self._scope():
            row = cast(CopilotSessionModel | None, await CopilotSessionModel.find_one(session_id))
        if row is None:
            return None
        return CopilotSessionRowMapper.to_session(row)

    async def list_for_owner(
        self,
        owner: str,
        *,
        include_archived: bool = False,
        limit: int = 50,
    ) -> tuple[CopilotSession, ...]:
        async with self._scope():
            rows = cast(
                list[CopilotSessionModel],
                await CopilotSessionModel.find_all({"created_by": owner}),
            )
        sessions = [
            CopilotSessionRowMapper.to_session(row)
            for row in rows
            if include_archived or row.archived_at is None
        ]
        sessions.sort(key=lambda item: (item.updated_at, str(item.id)), reverse=True)
        return tuple(sessions[:limit])

    async def messages(
        self,
        session_id: UUID,
        *,
        after_seq: int = 0,
        limit: int | None = None,
    ) -> tuple[CopilotMessage, ...]:
        async with self._scope():
            rows = cast(
                list[CopilotMessageModel],
                await CopilotMessageModel.find_all({"session_id": session_id}),
            )
        messages = [CopilotSessionRowMapper.to_message(row) for row in rows if row.seq > after_seq]
        messages.sort(key=lambda item: item.seq)
        return tuple(messages if limit is None else messages[:limit])

    async def commit(
        self,
        session: CopilotSession,
        message: CopilotMessageContent,
        *,
        expected_revision: int,
    ) -> CopilotAppend:
        self._check_successor(session, expected_revision)
        async with self._scope(write=True):
            row = cast(CopilotSessionModel | None, await CopilotSessionModel.find_one(session.id))
            if row is None:
                raise CopilotSessionNotFoundError(session.id)
            if row.revision != expected_revision:
                raise CopilotRevisionConflictError(session.id, expected_revision, row.revision)
            rows = cast(
                list[CopilotMessageModel],
                await CopilotMessageModel.find_all({"session_id": session.id}),
            )
            seq = max((item.seq for item in rows), default=0) + 1
            stored = message.stamped(session_id=session.id, seq=seq)
            await CopilotSessionRowMapper.from_message(stored).save()
            self._apply(row, session)
            await row.save()
        return CopilotAppend(session=session, message=stored)

    async def save(
        self,
        session: CopilotSession,
        *,
        expected_revision: int,
    ) -> CopilotSession:
        self._check_successor(session, expected_revision)
        async with self._scope(write=True):
            row = cast(CopilotSessionModel | None, await CopilotSessionModel.find_one(session.id))
            if row is None:
                raise CopilotSessionNotFoundError(session.id)
            if row.revision != expected_revision:
                raise CopilotRevisionConflictError(session.id, expected_revision, row.revision)
            self._apply(row, session)
            await row.save()
        return session


class InMemoryCopilotSessionRepository(CopilotSessionRepository):
    """A dictionary-backed :class:`CopilotSessionRepository`.

    It enforces the same optimistic lock and the same unique
    ``(session_id, seq)`` the table does, so a service contract is testable
    without a database.
    """

    def __init__(
        self,
        sessions: Iterable[CopilotSession] = (),
        messages: Iterable[CopilotMessage] = (),
    ) -> None:
        self._sessions: dict[UUID, CopilotSession] = {session.id: session for session in sessions}
        self._messages: dict[UUID, list[CopilotMessage]] = {}
        for message in messages:
            self._messages.setdefault(message.session_id, []).append(message)
        for thread in self._messages.values():
            thread.sort(key=lambda item: item.seq)

    def _require(self, session_id: UUID) -> CopilotSession:
        session = self._sessions.get(session_id)
        if session is None:
            raise CopilotSessionNotFoundError(session_id)
        return session

    @staticmethod
    def _check_successor(session: CopilotSession, expected_revision: int) -> None:
        if session.revision != expected_revision + 1:
            raise ValueError(
                f"session {session.id}: a committed change is revision "
                f"{expected_revision + 1}, not {session.revision}"
            )

    async def create(self, session: CopilotSession) -> CopilotSession:
        if session.id in self._sessions:
            raise ValueError(f"copilot session {session.id} already exists")
        self._sessions[session.id] = session
        return session

    async def get(self, session_id: UUID) -> CopilotSession | None:
        return self._sessions.get(session_id)

    async def list_for_owner(
        self,
        owner: str,
        *,
        include_archived: bool = False,
        limit: int = 50,
    ) -> tuple[CopilotSession, ...]:
        sessions = [
            session
            for session in self._sessions.values()
            if session.created_by == owner and (include_archived or not session.archived)
        ]
        sessions.sort(key=lambda item: (item.updated_at, str(item.id)), reverse=True)
        return tuple(sessions[:limit])

    async def messages(
        self,
        session_id: UUID,
        *,
        after_seq: int = 0,
        limit: int | None = None,
    ) -> tuple[CopilotMessage, ...]:
        thread = [
            message for message in self._messages.get(session_id, ()) if message.seq > after_seq
        ]
        return tuple(thread if limit is None else thread[:limit])

    async def commit(
        self,
        session: CopilotSession,
        message: CopilotMessageContent,
        *,
        expected_revision: int,
    ) -> CopilotAppend:
        self._check_successor(session, expected_revision)
        stored = self._require(session.id)
        if stored.revision != expected_revision:
            raise CopilotRevisionConflictError(session.id, expected_revision, stored.revision)
        thread = self._messages.setdefault(session.id, [])
        seq = (thread[-1].seq + 1) if thread else 1
        admitted = message.stamped(session_id=session.id, seq=seq)
        thread.append(admitted)
        self._sessions[session.id] = session
        return CopilotAppend(session=session, message=admitted)

    async def save(
        self,
        session: CopilotSession,
        *,
        expected_revision: int,
    ) -> CopilotSession:
        self._check_successor(session, expected_revision)
        stored = self._require(session.id)
        if stored.revision != expected_revision:
            raise CopilotRevisionConflictError(session.id, expected_revision, stored.revision)
        self._sessions[session.id] = session
        return session


__all__ = [
    "ActiveRecordCopilotSessionRepository",
    "CopilotSessionRepository",
    "CopilotSessionRowMapper",
    "InMemoryCopilotSessionRepository",
]
