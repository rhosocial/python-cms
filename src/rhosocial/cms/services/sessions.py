# src/rhosocial/cms/services/sessions.py
"""Editing-session use cases: begin, list, resume/takeover, discard.

A session is opened from an immutable version and owns the document's mutable
working copy. Beginning creates both the session row and a draft copied from
that version, so "a version is being edited" is true from the first moment.
One live session per document is a database guarantee (partial unique index),
so the checks here are for a useful error, not for safety.

Taking a session over rotates the holder secret; the previous holder's next
write is refused by the draft service. Marking a session stale is a read-time
reconciliation: once the head moves, its copy can no longer be saved.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

from pydantic import AwareDatetime

from ..clock import Clock
from ..domain import (
    Draft,
    EditingSession,
    IssuedSession,
    SessionClient,
    SessionEvent,
    SessionEventKind,
    SessionHolder,
    SessionSecret,
    SessionStatus,
)
from ..errors import (
    DocumentNotFoundError,
    EditingSessionClosedError,
    EditingSessionConflictError,
    EditingSessionNotFoundError,
    EditingSessionSupersededError,
    VersionNotFoundError,
)
from ..repositories import (
    DocumentRepository,
    DraftRepository,
    EditingSessionRepository,
    SessionEventRepository,
)


class EditingSessionService:
    """Open, list, take over and discard the document's editing session."""

    def __init__(
        self,
        documents: DocumentRepository,
        drafts: DraftRepository,
        sessions: EditingSessionRepository,
        events: SessionEventRepository,
        clock: Clock,
        *,
        idle_after: timedelta | None = None,
        expire_after: timedelta | None = None,
    ) -> None:
        self._documents = documents
        self._drafts = drafts
        self._sessions = sessions
        self._events = events
        self._clock = clock
        #: Deployment-tuned display threshold; read by the session pages.
        self.idle_after = idle_after if idle_after is not None else EditingSession.IDLE_AFTER
        self.expire_after = (
            expire_after if expire_after is not None else EditingSession.EXPIRE_AFTER
        )

    async def begin(
        self,
        document_id: UUID,
        actor: str,
        *,
        base_version_id: UUID | None = None,
        client: SessionClient | None = None,
    ) -> IssuedSession:
        """Open the document's editing session and copy its base into a draft."""
        editor = await self._documents.editor(document_id)
        if editor is None:
            raise DocumentNotFoundError(document_id)
        if await self._sessions.latest_open(document_id) is not None:
            raise EditingSessionConflictError(document_id)
        base = base_version_id if base_version_id is not None else editor.document.head_version_id
        if base is None:
            raise VersionNotFoundError(document_id, 0)
        version = editor.history.get(base)
        now = self._clock.now()
        raw, secret_hash = SessionSecret.issue()
        holder = SessionHolder(
            secret_hash=secret_hash,
            client=client or SessionClient(),
            seen_at=now,
        )
        session = EditingSession(
            id=uuid4(),
            document_id=document_id,
            base_version_id=base,
            status=SessionStatus.OPEN,
            created_by=actor,
            created_at=now,
            updated_at=now,
            holder=holder,
        )
        await self._sessions.add(session)
        await self._drafts.upsert(
            Draft.from_version(version, session_id=session.id, actor=actor, at=now)
        )
        await self._record(session, SessionEventKind.BEGIN, actor, client or SessionClient(), now)
        return IssuedSession(session=session, secret=raw)

    async def resume(
        self,
        session_id: UUID,
        actor: str,
        *,
        client: SessionClient | None = None,
    ) -> IssuedSession:
        """Take the session over: rotate the holder secret and record it.

        The previous holder keeps its local copy but loses the write right; the
        next write it attempts is refused with :class:`EditingSessionSupersededError`.
        """
        session = await self._require_open(session_id)
        now = self._clock.now()
        raw, secret_hash = SessionSecret.issue()
        holder = SessionHolder(
            secret_hash=secret_hash,
            client=client or SessionClient(),
            seen_at=now,
        )
        successor = session.takeover(holder, now)
        await self._sessions.update(successor)
        await self._record(
            successor, SessionEventKind.TAKEOVER, actor, client or SessionClient(), now
        )
        return IssuedSession(session=successor, secret=raw)

    async def discard(
        self,
        session_id: UUID,
        actor: str,
        *,
        client: SessionClient | None = None,
    ) -> EditingSession:
        """Abandon the working copy; the session stays as history.

        A stale copy is discardable: its head has moved, so it can neither be
        saved nor taken over, and keeping it forever would only bloat history.
        """
        session = await self._require_discardable(session_id)
        now = self._clock.now()
        successor = session.discarded(now)
        await self._sessions.update(successor)
        await self._drafts.delete(successor.document_id)
        await self._record(
            successor, SessionEventKind.DISCARD, actor, client or SessionClient(), now
        )
        return successor

    async def for_document(self, document_id: UUID) -> tuple[EditingSession, ...]:
        """The document's sessions, newest first, stale ones reconciled."""
        editor = await self._documents.editor(document_id)
        if editor is None:
            raise DocumentNotFoundError(document_id)
        head = editor.document.head_version_id
        now = self._clock.now()
        sessions = list(await self._sessions.for_document(document_id))
        for index, session in enumerate(sessions):
            if session.is_open and head is not None and session.base_version_id != head:
                successor = session.stale(now)
                await self._sessions.update(successor)
                await self._record(
                    successor,
                    SessionEventKind.STALE,
                    "system",
                    successor.holder.client,
                    now,
                )
                sessions[index] = successor
            elif session.status in (SessionStatus.OPEN, SessionStatus.STALE) and (
                now - session.updated_at >= self.expire_after
            ):
                successor = session.discarded(now)
                await self._sessions.update(successor)
                await self._drafts.delete(successor.document_id)
                await self._record(
                    successor,
                    SessionEventKind.DISCARD,
                    "system",
                    successor.holder.client,
                    now,
                )
                sessions[index] = successor
        return tuple(sessions)

    def clock_now(self) -> AwareDatetime:
        """The service clock, for a view that has no session to read a time from."""
        return self._clock.now()

    async def get(self, session_id: UUID) -> EditingSession | None:
        """One session by id, whatever its status; ``None`` when absent."""
        return await self._sessions.get(session_id)

    async def open(self, document_id: UUID) -> EditingSession | None:
        """The document's one live editing session, or ``None``."""
        return await self._sessions.latest_open(document_id)

    async def require(self, session_id: UUID) -> EditingSession:
        """The open session by id, raising the lifecycle errors otherwise."""
        return await self._require_open(session_id)

    async def mark_committed(
        self,
        session: EditingSession,
        version_id: UUID,
        actor: str,
        *,
        at: AwareDatetime | None = None,
    ) -> EditingSession:
        """Close the session after its working copy became a version."""
        now = at or self._clock.now()
        successor = session.committed(version_id, now)
        await self._sessions.update(successor)
        await self._record(successor, SessionEventKind.COMMIT, actor, successor.holder.client, now)
        return successor

    async def verify(self, session_id: UUID, secret: str) -> EditingSession:
        """The open session this holder secret still controls."""
        session = await self._require_open(session_id)
        if not SessionSecret.matches(secret, session.holder.secret_hash):
            raise EditingSessionSupersededError(session_id)
        return session

    async def touch(
        self,
        session: EditingSession,
        *,
        client: SessionClient | None,
        at: AwareDatetime | None = None,
    ) -> EditingSession:
        """Record activity from the current holder."""
        now = at or self._clock.now()
        holder = SessionHolder(
            secret_hash=session.holder.secret_hash,
            client=client or session.holder.client,
            seen_at=now,
        )
        successor = session.touch(holder, now)
        await self._sessions.update(successor)
        return successor

    async def _require_open(self, session_id: UUID) -> EditingSession:
        session = await self._sessions.get(session_id)
        if session is None:
            raise EditingSessionNotFoundError(session_id)
        if not session.is_open:
            raise EditingSessionClosedError(session_id, session.status.value)
        return session

    async def _require_discardable(self, session_id: UUID) -> EditingSession:
        """A session that may be abandoned: open, or stale because the head moved."""
        session = await self._sessions.get(session_id)
        if session is None:
            raise EditingSessionNotFoundError(session_id)
        if session.status not in (SessionStatus.OPEN, SessionStatus.STALE):
            raise EditingSessionClosedError(session_id, session.status.value)
        return session

    async def _record(
        self,
        session: EditingSession,
        kind: SessionEventKind,
        actor: str,
        client: SessionClient,
        at: AwareDatetime,
    ) -> None:
        await self._events.append(
            SessionEvent(
                id=uuid4(),
                session_id=session.id,
                kind=kind,
                actor=actor,
                at=at,
                client=client,
            )
        )
