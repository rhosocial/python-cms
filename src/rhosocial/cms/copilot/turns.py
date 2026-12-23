# src/rhosocial/cms/copilot/turns.py
"""Resumable copilot turns: the detached executor, live fan-out and the feed.

A turn is started by a request and finished by nobody in particular: the
executor task runs the completion call outside the request's lifetime, appends
the answer as assistant events and closes the turn's state. The request may
wait for it (the no-JavaScript render) or return as soon as it is started (the
editor's streaming path), but a disconnect only cancels the wait -- the task
keeps its own reference here and finishes on its own.

While the completion runs, a renewal loop keeps the turn's lease alive; a
worker that dies stops renewing, and :meth:`CopilotTurnService.startup` marks
such a turn interrupted instead of letting a second executor append to it.

:class:`CopilotTurnHub` is the in-process wake-up between the executor and any
number of SSE subscribers. It carries no data: every subscriber re-reads the
stored stream from the seq it last saw, so the database stays the single source
of truth and a missed notification costs one heartbeat at most.
"""

from __future__ import annotations

import asyncio
import math
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from uuid import UUID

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
    TurnStore,
)

from ..clock import Clock
from ..domain.copilot_events import CopilotError, MessageDelta
from ..errors import CopilotCompletionError
from .contracts import CopilotPrompt
from .service import AsyncCopilotService, CopilotAnswer
from .tools import ToolAuthorizationError

__all__ = [
    "CopilotTurnHub",
    "CopilotTurnRunner",
    "CopilotTurnService",
    "TurnFeed",
    "TurnFeedItem",
    "TurnFeedKind",
    "TurnResult",
    "TurnSubscriber",
]


class TurnFeedKind(StrEnum):
    """What one iteration of a turn feed carries."""

    EVENT = "event"
    HEARTBEAT = "heartbeat"
    DONE = "done"


@dataclass(frozen=True)
class TurnFeedItem:
    """One item of a turn feed: a stored event, a keep-alive, or the end."""

    kind: TurnFeedKind
    event: TurnEvent | None = None
    state: TurnState | None = None

    @classmethod
    def event_item(cls, event: TurnEvent) -> TurnFeedItem:
        return cls(kind=TurnFeedKind.EVENT, event=event)

    @classmethod
    def heartbeat_item(cls) -> TurnFeedItem:
        return cls(kind=TurnFeedKind.HEARTBEAT)

    @classmethod
    def done_item(cls, state: TurnState) -> TurnFeedItem:
        return cls(kind=TurnFeedKind.DONE, state=state)


class TurnSubscriber:
    """One SSE reader's wake-up flag.

    ``wait`` arms a fresh flag after each wake-up, so a notification that
    arrives while the reader is still processing the previous batch is not
    lost: the flag is already set when the reader next waits.
    """

    def __init__(self) -> None:
        self._event = asyncio.Event()

    def notify(self) -> None:
        """Wake the reader; the next event is looked up in the store."""
        self._event.set()

    async def wait(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds; ``False`` means the timeout lapsed."""
        if timeout <= 0:
            raise ValueError("a subscriber waits for a positive timeout")
        try:
            await asyncio.wait_for(self._event.wait(), timeout)
        except TimeoutError:
            return False
        self._event = asyncio.Event()
        return True


class CopilotTurnHub:
    """Per-turn subscriber sets; publishing only wakes, never carries data."""

    def __init__(self) -> None:
        self._subscribers: dict[UUID, set[TurnSubscriber]] = {}

    def subscribe(self, turn_id: UUID) -> TurnSubscriber:
        """Register one reader of ``turn_id`` and return its wake-up flag."""
        subscriber = TurnSubscriber()
        self._subscribers.setdefault(turn_id, set()).add(subscriber)
        return subscriber

    def unsubscribe(self, turn_id: UUID, subscriber: TurnSubscriber) -> None:
        """Drop one reader; the last one removes the turn's set entirely."""
        listeners = self._subscribers.get(turn_id)
        if listeners is None:
            return
        listeners.discard(subscriber)
        if not listeners:
            self._subscribers.pop(turn_id, None)

    def publish(self, turn_id: UUID) -> None:
        """Wake every current reader of ``turn_id``."""
        for subscriber in tuple(self._subscribers.get(turn_id, ())):
            subscriber.notify()

    def subscriber_count(self, turn_id: UUID) -> int:
        """How many readers are currently attached to ``turn_id``."""
        return len(self._subscribers.get(turn_id, ()))


@dataclass(frozen=True)
class TurnFeed:
    """The resumable read side of one turn, as an async item stream.

    The first pass replays every stored event after ``after_seq`` (the SSE
    ``Last-Event-ID``), then tails live ones. The loop reads the store before
    it waits, and the wait is registered before the read, so an event appended
    in between cannot be missed. A finished turn ends the stream with
    :meth:`TurnFeedItem.done_item`; a timeout ends one iteration with a
    heartbeat, which the transport may send as a comment or drop.
    """

    turn_id: UUID
    after_seq: int
    store: TurnStore
    hub: CopilotTurnHub
    heartbeat_seconds: float = 15.0
    batch: int = 100

    def __post_init__(self) -> None:
        if self.after_seq < 0:
            raise ValueError("a turn feed starts at a non-negative seq")
        if self.heartbeat_seconds <= 0:
            raise ValueError("a turn feed needs a positive heartbeat")
        if self.batch <= 0:
            raise ValueError("a turn feed needs a positive batch size")

    async def items(self) -> AsyncIterator[TurnFeedItem]:
        """Replay, then tail, until the turn reaches a terminal state."""
        subscriber = self.hub.subscribe(self.turn_id)
        try:
            seq = self.after_seq
            while True:
                events = await self.store.events_after(self.turn_id, seq, limit=self.batch)
                for event in events:
                    seq = event.seq
                    yield TurnFeedItem.event_item(event)
                record = await self.store.record(self.turn_id)
                if record is None:
                    yield TurnFeedItem.done_item(TurnState.INTERRUPTED)
                    return
                if record.state.terminal and seq >= record.last_seq:
                    yield TurnFeedItem.done_item(record.state)
                    return
                if events:
                    continue
                if not await subscriber.wait(self.heartbeat_seconds):
                    yield TurnFeedItem.heartbeat_item()
        finally:
            self.hub.unsubscribe(self.turn_id, subscriber)


@dataclass(frozen=True)
class TurnResult:
    """What one waited turn ended as, plus the answer kept for the caller.

    ``answer`` is the in-process completion value (usage, warnings); a resumed
    turn has none, and the stored events remain the durable record either way.
    """

    turn_id: UUID
    state: TurnState
    answer: CopilotAnswer | None = None


class CopilotTurnRunner:
    """Executes turns as detached asyncio tasks and cancels them on demand.

    ``_tasks`` is the strong reference that keeps a detached task alive; the
    done callback drops it. ``_answers`` is bounded: only the no-JavaScript
    path reads it back, immediately after waiting, so an unread answer of a
    streaming turn is evicted instead of accumulating.
    """

    MAX_REMEMBERED_ANSWERS = 32

    def __init__(
        self,
        copilot: AsyncCopilotService,
        store: TurnStore,
        hub: CopilotTurnHub,
        clock: Clock,
        *,
        lease_seconds: float = 120.0,
        renew_interval: float | None = None,
    ) -> None:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        interval = renew_interval if renew_interval is not None else lease_seconds / 3
        if interval <= 0 or interval >= lease_seconds:
            raise ValueError("renew_interval must be positive and shorter than the lease")
        self._copilot = copilot
        self._store = store
        self._hub = hub
        self._clock = clock
        self._lease_seconds = lease_seconds
        self._renew_interval = interval
        self._tasks: dict[UUID, asyncio.Task[None]] = {}
        self._answers: OrderedDict[UUID, CopilotAnswer] = OrderedDict()

    @property
    def active(self) -> tuple[UUID, ...]:
        """The turns whose task is still running, in start order."""
        return tuple(self._tasks)

    def start(self, turn_id: UUID, prompt: CopilotPrompt) -> asyncio.Task[None]:
        """Begin executing ``prompt`` for ``turn_id``; one task per turn."""
        existing = self._tasks.get(turn_id)
        if existing is not None and not existing.done():
            return existing
        task = asyncio.create_task(
            self._execute(turn_id, prompt),
            name=f"copilot-turn-{turn_id}",
        )
        self._tasks[turn_id] = task
        task.add_done_callback(partial(self._forget, turn_id))
        return task

    def _forget(self, turn_id: UUID, task: asyncio.Task[None]) -> None:
        if self._tasks.get(turn_id) is task:
            self._tasks.pop(turn_id, None)

    async def wait(self, turn_id: UUID) -> TurnResult:
        """Wait for the turn's task, surviving a stop of the turn itself.

        A cancellation of the *caller* (the request went away) is re-raised;
        a cancellation of the *turn* is an outcome, so the page can still say
        the answer was stopped.
        """
        task = self._tasks.get(turn_id)
        if task is not None:
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise
        record = await self._store.record(turn_id)
        state = record.state if record is not None else TurnState.INTERRUPTED
        return TurnResult(
            turn_id=turn_id,
            state=state,
            answer=self._answers.pop(turn_id, None),
        )

    async def cancel(self, turn_id: UUID) -> TurnRecord | None:
        """Stop the running task (if any) and make the turn terminal."""
        task = self._tasks.get(turn_id)
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        record = await self._store.record(turn_id)
        if record is None or record.state.terminal:
            return record
        try:
            return await self._store.finish(
                turn_id,
                TurnState.CANCELLED,
                expected_seq=record.last_seq,
            )
        except TurnLeaseExpired:
            await self._store.expire(self._clock.now())
            return await self._store.record(turn_id)

    async def shutdown(self) -> None:
        """Cancel every running task and wait for its terminal write."""
        tasks = tuple(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _execute(self, turn_id: UUID, prompt: CopilotPrompt) -> None:
        renewer = asyncio.create_task(self._renew(turn_id))
        try:
            answer = await self._copilot.answer(prompt)
            self._remember(turn_id, answer)
            await self._append(turn_id, MessageDelta(text=self._bounded(answer.answer)).to_json())
            # A lease that lapsed between the append and the finish is the
            # reaper's to decide: the answer is stored, and turning that race
            # into a "failed" event would misreport a completed turn.
            await self._finish_quietly(turn_id, TurnState.COMPLETED)
        except asyncio.CancelledError:
            await self._finish_quietly(turn_id, TurnState.CANCELLED)
            raise
        except ToolAuthorizationError:
            await self._fail(turn_id, "refused")
        except CopilotCompletionError as exc:
            # The category is closed and local, and it is the one thing an
            # operator can act on: a rate limit retries, a refusal does not.
            await self._fail(turn_id, exc.event_code)
        except Exception:  # noqa: BLE001 - a failed turn is a recorded state
            await self._fail(turn_id, "copilot_failed")
        finally:
            renewer.cancel()
            with suppress(asyncio.CancelledError):
                await renewer
            self._hub.publish(turn_id)

    @staticmethod
    def _bounded(text: str) -> str:
        """The answer clipped below the stored-event bound, never above it."""
        limit = TurnEvent.MAX_EVENT_CHARS - 1_024
        if len(text) <= limit:
            return text
        return text[:limit] + "\u2026"

    def _remember(self, turn_id: UUID, answer: CopilotAnswer) -> None:
        self._answers[turn_id] = answer
        self._answers.move_to_end(turn_id)
        while len(self._answers) > self.MAX_REMEMBERED_ANSWERS:
            self._answers.popitem(last=False)

    async def _fail(self, turn_id: UUID, code: str) -> None:
        with suppress(TurnConflict, TurnFinished, TurnLeaseExpired, TurnNotFound):
            await self._append(turn_id, CopilotError(code=code).to_json())
        await self._finish_quietly(turn_id, TurnState.FAILED)

    async def _append(self, turn_id: UUID, event: dict[str, object]) -> None:
        record = await self._store.record(turn_id)
        if record is None or record.state.terminal:
            return
        await self._store.append(
            TurnAppend(turn_id=turn_id, expected_seq=record.last_seq, events=(event,))
        )

    async def _finish(self, turn_id: UUID, state: TurnState) -> None:
        record = await self._store.record(turn_id)
        if record is None or record.state.terminal:
            return
        await self._store.finish(turn_id, state, expected_seq=record.last_seq)

    async def _finish_quietly(self, turn_id: UUID, state: TurnState) -> None:
        with suppress(
            TurnConflict,
            TurnFinished,
            TurnLeaseExpired,
            TurnNotFound,
        ):
            await self._finish(turn_id, state)

    async def _renew(self, turn_id: UUID) -> None:
        while True:
            await asyncio.sleep(self._renew_interval)
            try:
                await self._store.renew(turn_id, lease_seconds=self._lease_seconds)
            except Exception:  # noqa: BLE001 - a lost lease is decided by the writes
                return


class CopilotTurnService:
    """The application-facing turn lifecycle: open, execute, resume, stop.

    One instance per process is owned by the container: it holds the hub and
    the detached tasks, so neither a request nor a template can own them. The
    store is the assist ``TurnStore`` port; this class adds no persistence of
    its own.
    """

    def __init__(
        self,
        store: TurnStore,
        copilot: AsyncCopilotService | None,
        clock: Clock,
        *,
        lease_seconds: float = 120.0,
        renew_interval: float | None = None,
        heartbeat_seconds: float = 15.0,
    ) -> None:
        if not math.isfinite(heartbeat_seconds) or heartbeat_seconds <= 0:
            raise ValueError("heartbeat_seconds must be positive")
        self._store = store
        self._clock = clock
        self._hub = CopilotTurnHub()
        self._runner = (
            CopilotTurnRunner(
                copilot,
                store,
                self._hub,
                clock,
                lease_seconds=lease_seconds,
                renew_interval=renew_interval,
            )
            if copilot is not None
            else None
        )
        self._heartbeat_seconds = heartbeat_seconds

    @property
    def store(self) -> TurnStore:
        """The persistence port this service reads and writes."""
        return self._store

    @property
    def hub(self) -> CopilotTurnHub:
        """The live fan-out between the executor and the SSE readers."""
        return self._hub

    @property
    def runner(self) -> CopilotTurnRunner | None:
        """The detached executor, or ``None`` without a completion client."""
        return self._runner

    async def open(self, session_id: UUID, owner: str) -> TurnRecord:
        """Create a running turn in ``session_id``, owned by ``owner``."""
        return await self._store.open(TurnOpen(session_id=session_id, owner=owner))

    def start(self, turn_id: UUID, prompt: CopilotPrompt) -> None:
        """Execute ``prompt`` for ``turn_id`` outside the request's lifetime."""
        if self._runner is None:
            raise RuntimeError("this deployment has no completion client")
        self._runner.start(turn_id, prompt)

    async def wait(self, turn_id: UUID) -> TurnResult:
        """Wait for the turn, or report its stored state when nothing runs."""
        if self._runner is not None:
            return await self._runner.wait(turn_id)
        record = await self._store.record(turn_id)
        state = record.state if record is not None else TurnState.INTERRUPTED
        return TurnResult(turn_id=turn_id, state=state)

    async def cancel(self, turn_id: UUID) -> TurnRecord | None:
        """Stop the turn and return its terminal record."""
        if self._runner is not None:
            return await self._runner.cancel(turn_id)
        record = await self._store.record(turn_id)
        if record is None or record.state.terminal:
            return record
        try:
            return await self._store.finish(
                turn_id,
                TurnState.CANCELLED,
                expected_seq=record.last_seq,
            )
        except TurnLeaseExpired:
            await self._store.expire(self._clock.now())
            return await self._store.record(turn_id)

    def feed(self, turn_id: UUID, *, after_seq: int = 0) -> TurnFeed:
        """A resumable stream of the turn's events from ``after_seq``."""
        return TurnFeed(
            turn_id=turn_id,
            after_seq=after_seq,
            store=self._store,
            hub=self._hub,
            heartbeat_seconds=self._heartbeat_seconds,
        )

    async def record(self, turn_id: UUID) -> TurnRecord | None:
        """The stored turn, or ``None``."""
        return await self._store.record(turn_id)

    async def events(
        self,
        turn_id: UUID,
        *,
        after_seq: int = 0,
        limit: int = 100,
    ) -> tuple[TurnEvent, ...]:
        """The stored events after ``after_seq``, in order, at most ``limit``."""
        return await self._store.events_after(turn_id, after_seq, limit=limit)

    async def startup(self) -> tuple[TurnRecord, ...]:
        """Mark every lease-lapsed running turn interrupted."""
        return await self._store.expire(self._clock.now())

    async def shutdown(self) -> None:
        """Cancel and mark every running task before the process goes away."""
        if self._runner is not None:
            await self._runner.shutdown()
