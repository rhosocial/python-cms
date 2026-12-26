# src/rhosocial/cms/repositories/sessions.py
"""The editing-session port and its ActiveRecord/in-memory implementations.

Each session row is the document's one live editing attempt; the partial unique
index on ``(document_id) WHERE status = 'open'`` is enforced by the database and
mirrored by the in-memory implementation so a service contract is testable
without PostgreSQL. The change log and the event timeline are append-only.

``SessionRowMapper`` is the only place the session value object and the
``cms.editing_sessions`` row meet.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from typing import cast
from uuid import UUID

from ..domain import (
    DraftChange,
    EditingSession,
    SessionClient,
    SessionEvent,
    SessionEventKind,
    SessionHolder,
    SessionStatus,
)
from ..errors import EditingSessionConflictError
from ..models import DraftChangeModel, EditingSessionModel, SessionEventModel
from ..storage import ConnectionSource


class SessionRowMapper:
    """Map editing-session, change and event values to their rows and back."""

    @staticmethod
    def to_session(row: EditingSessionModel) -> EditingSession:
        """Project a row into the session value."""
        return EditingSession(
            id=row.id,
            document_id=row.document_id,
            base_version_id=row.base_version_id,
            status=SessionStatus(row.status),
            created_by=row.created_by,
            created_at=row.created_at,
            updated_at=row.updated_at,
            committed_version_id=row.committed_version_id,
            holder=SessionHolder(
                secret_hash=row.holder_secret_hash,
                client=SessionClient(
                    label=row.holder_label,
                    user_agent=row.holder_user_agent,
                    ip=row.holder_ip,
                ),
                seen_at=row.holder_seen_at,
            ),
        )

    @staticmethod
    def from_session(session: EditingSession) -> EditingSessionModel:
        """Build the row a begin/update persists."""
        return EditingSessionModel.model_validate(
            {
                "id": session.id,
                "document_id": session.document_id,
                "base_version_id": session.base_version_id,
                "status": session.status.value,
                "created_by": session.created_by,
                "created_at": session.created_at,
                "updated_at": session.updated_at,
                "committed_version_id": session.committed_version_id,
                "holder_secret_hash": session.holder.secret_hash,
                "holder_label": session.holder.client.label,
                "holder_user_agent": session.holder.client.user_agent,
                "holder_ip": session.holder.client.ip,
                "holder_seen_at": session.holder.seen_at,
            }
        )

    @staticmethod
    def to_change(row: DraftChangeModel) -> DraftChange:
        """Project a change row into the domain change."""
        return DraftChange.model_validate(
            {
                "session_id": row.session_id,
                "revision": row.revision,
                "idempotency_key": row.idempotency_key,
                "actor": row.actor,
                "at": row.at,
                "commands": row.commands,
            }
        )

    @staticmethod
    def from_change(change: DraftChange) -> DraftChangeModel:
        """Build the row an appended change persists."""
        return DraftChangeModel.model_validate(
            {
                "session_id": change.session_id,
                "revision": change.revision,
                "idempotency_key": change.idempotency_key,
                "actor": change.actor,
                "at": change.at,
                "commands": [command.model_dump(mode="json") for command in change.commands],
            }
        )

    @staticmethod
    def to_event(row: SessionEventModel) -> SessionEvent:
        """Project an event row into the domain event."""
        return SessionEvent(
            id=row.id,
            session_id=row.session_id,
            kind=SessionEventKind(row.kind),
            actor=row.actor,
            at=row.at,
            client=SessionClient(
                label=row.holder_label,
                user_agent=row.holder_user_agent,
                ip=row.holder_ip,
            ),
        )

    @staticmethod
    def from_event(event: SessionEvent) -> SessionEventModel:
        """Build the row an appended event persists."""
        client = event.client
        return SessionEventModel.model_validate(
            {
                "id": event.id,
                "session_id": event.session_id,
                "kind": event.kind.value,
                "actor": event.actor,
                "at": event.at,
                "holder_label": client.label if client else None,
                "holder_user_agent": client.user_agent if client else None,
                "holder_ip": client.ip if client else None,
            }
        )


class EditingSessionRepository(ABC):
    """Persistence port of the editing sessions."""

    @abstractmethod
    async def add(self, session: EditingSession) -> EditingSession:
        """Insert a new session row."""

    @abstractmethod
    async def get(self, session_id: UUID) -> EditingSession | None:
        """Return one session by id, or ``None``."""

    @abstractmethod
    async def latest_open(self, document_id: UUID) -> EditingSession | None:
        """Return the document's one open session, or ``None``."""

    @abstractmethod
    async def update(self, session: EditingSession) -> EditingSession:
        """Persist a changed session row."""

    @abstractmethod
    async def for_document(self, document_id: UUID) -> tuple[EditingSession, ...]:
        """Return the document's sessions, newest activity first."""


class DraftChangeRepository(ABC):
    """Persistence port of the append-only working-copy history."""

    @abstractmethod
    async def append(self, change: DraftChange) -> DraftChange:
        """Append one change row."""

    @abstractmethod
    async def find_key(self, session_id: UUID, idempotency_key: str) -> DraftChange | None:
        """Return the change a retried batch already produced, or ``None``."""

    @abstractmethod
    async def for_session(self, session_id: UUID) -> tuple[DraftChange, ...]:
        """Every retained change of a session, oldest first."""

    @abstractmethod
    async def count(self, session_id: UUID) -> int:
        """How many change rows the session currently retains."""

    @abstractmethod
    async def trim(self, session_id: UUID, keep: int) -> int:
        """Drop the oldest rows beyond ``keep``; return how many were dropped."""


class SessionEventRepository(ABC):
    """Persistence port of the session timeline."""

    @abstractmethod
    async def append(self, event: SessionEvent) -> SessionEvent:
        """Append one lifecycle event."""

    @abstractmethod
    async def for_session(self, session_id: UUID) -> tuple[SessionEvent, ...]:
        """Every event of a session, oldest first."""


class ActiveRecordSessionRepository(EditingSessionRepository):
    """Edits sessions through ``cms.editing_sessions``."""

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self, *, write: bool = False) -> AsyncIterator[None]:
        if self._connections is None:
            yield
            return
        async with self._connections.connection() as backend:
            if write:
                async with backend.transaction():
                    yield
            else:
                yield

    async def add(self, session: EditingSession) -> EditingSession:
        async with self._scope(write=True):
            await SessionRowMapper.from_session(session).save()
        return session

    async def get(self, session_id: UUID) -> EditingSession | None:
        async with self._scope():
            row = cast(EditingSessionModel | None, await EditingSessionModel.find_one(session_id))
        return None if row is None else SessionRowMapper.to_session(row)

    async def latest_open(self, document_id: UUID) -> EditingSession | None:
        async with self._scope():
            row = cast(
                EditingSessionModel | None,
                await EditingSessionModel.find_one(
                    {"document_id": document_id, "status": SessionStatus.OPEN.value}
                ),
            )
        return None if row is None else SessionRowMapper.to_session(row)

    async def update(self, session: EditingSession) -> EditingSession:
        async with self._scope(write=True):
            row = cast(EditingSessionModel | None, await EditingSessionModel.find_one(session.id))
            if row is None:
                await SessionRowMapper.from_session(session).save()
                return session
            values = SessionRowMapper.from_session(session)
            for field in (
                "base_version_id",
                "status",
                "committed_version_id",
                "holder_secret_hash",
                "holder_label",
                "holder_user_agent",
                "holder_ip",
                "holder_seen_at",
                "updated_at",
            ):
                setattr(row, field, getattr(values, field))
            await row.save()
        return session

    async def for_document(self, document_id: UUID) -> tuple[EditingSession, ...]:
        async with self._scope():
            rows = cast(
                list[EditingSessionModel],
                await EditingSessionModel.find_all({"document_id": document_id}),
            )
        sessions = tuple(SessionRowMapper.to_session(row) for row in rows)
        return tuple(sorted(sessions, key=lambda item: item.updated_at, reverse=True))


class ActiveRecordDraftChangeRepository(DraftChangeRepository):
    """Appends working-copy changes to ``cms.draft_changes``."""

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self, *, write: bool = False) -> AsyncIterator[None]:
        if self._connections is None:
            yield
            return
        async with self._connections.connection() as backend:
            if write:
                async with backend.transaction():
                    yield
            else:
                yield

    async def append(self, change: DraftChange) -> DraftChange:
        async with self._scope(write=True):
            await SessionRowMapper.from_change(change).save()
        return change

    async def find_key(self, session_id: UUID, idempotency_key: str) -> DraftChange | None:
        async with self._scope():
            rows = cast(
                list[DraftChangeModel],
                await DraftChangeModel.find_all(
                    (DraftChangeModel.c.session_id == session_id)
                    & (DraftChangeModel.c.idempotency_key == idempotency_key)
                ),
            )
            row = rows[0] if rows else None
        return None if row is None else SessionRowMapper.to_change(row)

    async def for_session(self, session_id: UUID) -> tuple[DraftChange, ...]:
        async with self._scope():
            rows = cast(
                list[DraftChangeModel],
                await DraftChangeModel.find_all(DraftChangeModel.c.session_id == session_id),
            )
        changes = tuple(SessionRowMapper.to_change(row) for row in rows)
        return tuple(sorted(changes, key=lambda item: item.revision))

    async def count(self, session_id: UUID) -> int:
        return len(await self.for_session(session_id))

    async def trim(self, session_id: UUID, keep: int) -> int:
        changes = await self.for_session(session_id)
        dropped = 0
        for change in changes[: max(0, len(changes) - keep)]:
            async with self._scope(write=True):
                row = cast(
                    DraftChangeModel | None,
                    await DraftChangeModel.find_one((session_id, change.revision)),
                )
                if row is not None:
                    await row.delete()
                    dropped += 1
        return dropped


class ActiveRecordSessionEventRepository(SessionEventRepository):
    """Appends lifecycle events to ``cms.session_events``."""

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self, *, write: bool = False) -> AsyncIterator[None]:
        if self._connections is None:
            yield
            return
        async with self._connections.connection() as backend:
            if write:
                async with backend.transaction():
                    yield
            else:
                yield

    async def append(self, event: SessionEvent) -> SessionEvent:
        async with self._scope(write=True):
            await SessionRowMapper.from_event(event).save()
        return event

    async def for_session(self, session_id: UUID) -> tuple[SessionEvent, ...]:
        async with self._scope():
            rows = cast(
                list[SessionEventModel],
                await SessionEventModel.find_all({"session_id": session_id}),
            )
        events = tuple(SessionRowMapper.to_event(row) for row in rows)
        return tuple(sorted(events, key=lambda item: item.at))


class InMemorySessionRepository(EditingSessionRepository):
    """A dictionary-backed session port with the same one-open rule."""

    def __init__(self, sessions: Iterable[EditingSession] = ()) -> None:
        self._sessions: dict[UUID, EditingSession] = {session.id: session for session in sessions}

    async def add(self, session: EditingSession) -> EditingSession:
        self._check_open(session)
        self._sessions[session.id] = session
        return session

    async def get(self, session_id: UUID) -> EditingSession | None:
        return self._sessions.get(session_id)

    async def latest_open(self, document_id: UUID) -> EditingSession | None:
        for session in self._sessions.values():
            if session.document_id == document_id and session.is_open:
                return session
        return None

    async def update(self, session: EditingSession) -> EditingSession:
        self._check_open(session)
        self._sessions[session.id] = session
        return session

    async def for_document(self, document_id: UUID) -> tuple[EditingSession, ...]:
        sessions = [s for s in self._sessions.values() if s.document_id == document_id]
        return tuple(sorted(sessions, key=lambda item: item.updated_at, reverse=True))

    def _check_open(self, session: EditingSession) -> None:
        if not session.is_open:
            return
        for other in self._sessions.values():
            if (
                other.id != session.id
                and other.document_id == session.document_id
                and other.is_open
            ):
                raise EditingSessionConflictError(session.document_id)


class InMemoryDraftChangeRepository(DraftChangeRepository):
    """A list-backed change log with the same idempotency contract."""

    def __init__(self, changes: Iterable[DraftChange] = ()) -> None:
        self._changes: dict[UUID, list[DraftChange]] = {}
        for change in changes:
            self._changes.setdefault(change.session_id, []).append(change)

    async def append(self, change: DraftChange) -> DraftChange:
        thread = self._changes.setdefault(change.session_id, [])
        for existing in thread:
            if existing.idempotency_key == change.idempotency_key:
                return existing
        thread.append(change)
        thread.sort(key=lambda item: item.revision)
        return change

    async def find_key(self, session_id: UUID, idempotency_key: str) -> DraftChange | None:
        for existing in self._changes.get(session_id, []):
            if existing.idempotency_key == idempotency_key:
                return existing
        return None

    async def for_session(self, session_id: UUID) -> tuple[DraftChange, ...]:
        return tuple(sorted(self._changes.get(session_id, []), key=lambda item: item.revision))

    async def count(self, session_id: UUID) -> int:
        return len(self._changes.get(session_id, []))

    async def trim(self, session_id: UUID, keep: int) -> int:
        thread = self._changes.get(session_id, [])
        excess = max(0, len(thread) - keep)
        if excess:
            self._changes[session_id] = thread[excess:]
        return excess


class InMemorySessionEventRepository(SessionEventRepository):
    """A list-backed event timeline."""

    def __init__(self, events: Iterable[SessionEvent] = ()) -> None:
        self._events: dict[UUID, list[SessionEvent]] = {}
        for event in events:
            self._events.setdefault(event.session_id, []).append(event)

    async def append(self, event: SessionEvent) -> SessionEvent:
        self._events.setdefault(event.session_id, []).append(event)
        return event

    async def for_session(self, session_id: UUID) -> tuple[SessionEvent, ...]:
        return tuple(sorted(self._events.get(session_id, []), key=lambda item: item.at))
