# src/rhosocial/cms/repositories/copilot_turns.py
"""The resumable turn port's CMS persistence.

:class:`ActiveRecordTurnStore` is the ``assist.TurnStore`` implementation over
``copilot_turns`` and ``copilot_turn_events``. It keeps the port's rules, not a
second interpretation of them:

- ``open`` assigns the turn id, the ``running`` state, the lease and seq 0;
- ``append`` is the only way events enter: the batch lands at the caller's
  ``expected_seq``, a verbatim replay returns the record unchanged, and any
  other position is a conflict;
- a terminal turn refuses appends, finishes and renewals while reads still
  answer -- replaying a finished turn is the point of storing the stream;
- writes require a live lease, and a renewal never resurrects an expired one;
- ``expire`` is the reaper that marks lease-lapsed running turns interrupted.

``(turn_id, seq)`` is the primary key, so the stream is contiguous by
construction. One executor owns a turn through its lease, which is why an
append does not need to lock the turn row: the lease already serialises writers.
"""

from __future__ import annotations

import math
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from rhosocial.agentplane.assist import (
    TurnAppend,
    TurnConflict,
    TurnEvent,
    TurnFinished,
    TurnLeaseExpired,
    TurnNotFound,
    TurnOpen,
    TurnRecord,
    TurnState,
)
from rhosocial.agentplane.assist.turns import IsoInstant

from ..clock import Clock
from ..models.copilot_turn import CopilotTurnEventModel, CopilotTurnModel
from ..storage import ConnectionSource


class TurnRowMapper:
    """Converts between the turn contracts and their row models."""

    @staticmethod
    def utc(value: datetime) -> datetime:
        """The instant in UTC; a naive database value is UTC by convention."""
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @classmethod
    def to_record(cls, row: CopilotTurnModel) -> TurnRecord:
        return TurnRecord(
            turn_id=row.turn_id,
            session_id=row.session_id,
            owner=row.owner,
            state=TurnState(row.state),
            started_at=cls.utc(row.started_at),
            updated_at=cls.utc(row.updated_at),
            lease_expires_at=cls.utc(row.lease_expires_at),
            last_seq=row.last_seq,
        )

    @staticmethod
    def from_record(record: TurnRecord) -> CopilotTurnModel:
        return CopilotTurnModel.model_validate(
            {
                "turn_id": record.turn_id,
                "session_id": record.session_id,
                "owner": record.owner,
                "state": record.state.value,
                "started_at": record.started_at,
                "updated_at": record.updated_at,
                "lease_expires_at": record.lease_expires_at,
                "last_seq": record.last_seq,
            }
        )

    @classmethod
    def to_event(cls, row: CopilotTurnEventModel) -> TurnEvent:
        return TurnEvent(
            turn_id=row.turn_id,
            seq=row.seq,
            event=dict(row.event),
            at=cls.utc(row.created_at),
        )

    @staticmethod
    def from_event(event: TurnEvent, session_id: UUID) -> CopilotTurnEventModel:
        return CopilotTurnEventModel.model_validate(
            {
                "turn_id": event.turn_id,
                "session_id": session_id,
                "seq": event.seq,
                "event": dict(event.event),
                "created_at": event.at,
            }
        )


class ActiveRecordTurnStore:
    """The ``TurnStore`` port over the CMS's turn tables.

    ``connections`` is the container's pool; without it (unit tests, DDL
    scripts) the class-level backend is used directly, as in the other
    repositories. ``lease_seconds`` is what ``open`` grants and what the
    executor renews for; the injected clock is the only source of "now", so
    expiry is testable without sleeping.
    """

    def __init__(
        self,
        connections: ConnectionSource | None = None,
        *,
        clock: Clock | None = None,
        lease_seconds: float = 120.0,
    ) -> None:
        self._connections = connections
        self._clock = clock if clock is not None else Clock()
        self._lease_seconds = self._checked_lease(lease_seconds)

    @property
    def lease_seconds(self) -> float:
        """The lease one ``open`` grants, in seconds."""
        return self._lease_seconds

    @asynccontextmanager
    async def _scope(self, *, write: bool = False) -> AsyncIterator[None]:
        if self._connections is None:
            if write:
                async with CopilotTurnModel.backend().transaction():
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

    def _now(self) -> datetime:
        return TurnRowMapper.utc(self._clock.now())

    @staticmethod
    def _checked_lease(lease_seconds: float) -> float:
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, (int, float))
            or not math.isfinite(lease_seconds)
            or lease_seconds <= 0
        ):
            raise ValueError("lease_seconds must be a positive finite number")
        return float(lease_seconds)

    @staticmethod
    async def _held(turn_id: UUID) -> CopilotTurnModel:
        row = cast(CopilotTurnModel | None, await CopilotTurnModel.find_one(turn_id))
        if row is None:
            raise TurnNotFound(turn_id)
        return row

    @staticmethod
    def _ensure_running(record: TurnRecord) -> None:
        if record.state.terminal:
            raise TurnFinished(record.turn_id, record.state)

    @staticmethod
    def _ensure_lease(record: TurnRecord, now: datetime) -> None:
        if record.lease_expires_at <= now:
            raise TurnLeaseExpired(record.turn_id, lease_expires_at=record.lease_expires_at)

    @staticmethod
    def _ensure_finish_state(state: TurnState) -> None:
        if state in (TurnState.RUNNING, TurnState.INTERRUPTED):
            raise ValueError("turn finish takes completed, failed or cancelled")

    async def open(self, request: TurnOpen) -> TurnRecord:
        if not isinstance(request, TurnOpen):
            raise TypeError(f"turn store opens TurnOpen, got {request!r}")
        now = self._now()
        record = TurnRecord(
            turn_id=uuid4(),
            session_id=request.session_id,
            owner=request.owner,
            state=TurnState.RUNNING,
            started_at=now,
            updated_at=now,
            lease_expires_at=now + timedelta(seconds=self._lease_seconds),
            last_seq=0,
        )
        async with self._scope(write=True):
            await TurnRowMapper.from_record(record).save()
        return record

    async def append(self, change: TurnAppend) -> TurnRecord:
        if not isinstance(change, TurnAppend):
            raise TypeError(f"turn store appends TurnAppend, got {change!r}")
        async with self._scope(write=True):
            row = await self._held(change.turn_id)
            record = TurnRowMapper.to_record(row)
            self._ensure_running(record)
            now = self._now()
            self._ensure_lease(record, now)
            if change.expected_seq == record.last_seq:
                for offset, event in enumerate(change.events, start=1):
                    stored = TurnEvent(
                        turn_id=change.turn_id,
                        seq=record.last_seq + offset,
                        event=event,
                        at=now,
                    )
                    await TurnRowMapper.from_event(stored, row.session_id).save()
                updated = replace(
                    record,
                    last_seq=record.last_seq + len(change.events),
                    updated_at=now,
                )
                row.last_seq = updated.last_seq
                row.updated_at = now
                await row.save()
                return updated
            if change.expected_seq < record.last_seq and await self._is_replay(record, change):
                return record
            raise TurnConflict(
                change.turn_id,
                expected_seq=change.expected_seq,
                actual_seq=record.last_seq,
            )

    async def record(self, turn_id: UUID) -> TurnRecord | None:
        async with self._scope():
            row = cast(CopilotTurnModel | None, await CopilotTurnModel.find_one(turn_id))
        return None if row is None else TurnRowMapper.to_record(row)

    async def events_after(self, turn_id: UUID, seq: int, *, limit: int) -> tuple[TurnEvent, ...]:
        if seq < 0:
            raise ValueError("events_after seq must not be negative")
        if limit <= 0:
            raise ValueError("events_after limit must be positive")
        async with self._scope():
            rows = cast(
                list[CopilotTurnEventModel],
                await CopilotTurnEventModel.find_all(CopilotTurnEventModel.c.turn_id == turn_id),
            )
        events = [
            TurnRowMapper.to_event(row)
            for row in sorted(rows, key=lambda item: item.seq)
            if row.seq > seq
        ]
        return tuple(events[:limit])

    async def finish(self, turn_id: UUID, state: TurnState, *, expected_seq: int) -> TurnRecord:
        self._ensure_finish_state(state)
        async with self._scope(write=True):
            row = await self._held(turn_id)
            record = TurnRowMapper.to_record(row)
            if record.state.terminal:
                if record.state is state:
                    return record
                raise TurnFinished(turn_id, record.state)
            now = self._now()
            self._ensure_lease(record, now)
            if expected_seq != record.last_seq:
                raise TurnConflict(turn_id, expected_seq=expected_seq, actual_seq=record.last_seq)
            row.state = state.value
            row.updated_at = now
            await row.save()
            return replace(record, state=state, updated_at=now)

    async def renew(self, turn_id: UUID, *, lease_seconds: float) -> TurnRecord:
        lease = self._checked_lease(lease_seconds)
        async with self._scope(write=True):
            row = await self._held(turn_id)
            record = TurnRowMapper.to_record(row)
            self._ensure_running(record)
            now = self._now()
            self._ensure_lease(record, now)
            expires = now + timedelta(seconds=lease)
            row.lease_expires_at = expires
            await row.save()
            return replace(record, lease_expires_at=expires)

    async def expire(self, now: datetime) -> tuple[TurnRecord, ...]:
        instant = IsoInstant.normalize(now, where="turn expiry")
        async with self._scope(write=True):
            rows = cast(
                list[CopilotTurnModel],
                await CopilotTurnModel.find_all({"state": TurnState.RUNNING.value}),
            )
            changed: list[TurnRecord] = []
            for row in rows:
                record = TurnRowMapper.to_record(row)
                if record.lease_expires_at > instant:
                    continue
                row.state = TurnState.INTERRUPTED.value
                row.updated_at = instant
                await row.save()
                changed.append(replace(record, state=TurnState.INTERRUPTED, updated_at=instant))
        changed.sort(key=lambda item: str(item.turn_id))
        return tuple(changed)

    async def _is_replay(self, record: TurnRecord, change: TurnAppend) -> bool:
        """Whether the batch is already stored verbatim at the same seqs.

        Called inside ``append``'s transaction, so the query runs on the same
        connection and never opens a second one.
        """
        if change.expected_seq + len(change.events) > record.last_seq:
            return False
        rows = cast(
            list[CopilotTurnEventModel],
            await CopilotTurnEventModel.find_all(CopilotTurnEventModel.c.turn_id == change.turn_id),
        )
        stored: Mapping[int, TurnEvent] = {
            row.seq: TurnRowMapper.to_event(row)
            for row in rows
            if change.expected_seq < row.seq <= change.expected_seq + len(change.events)
        }
        for offset, event in enumerate(change.events, start=1):
            position = change.expected_seq + offset
            existing = stored.get(position)
            if existing is None or dict(existing.event) != dict(event):
                return False
        return True


__all__ = ["ActiveRecordTurnStore", "TurnRowMapper"]
