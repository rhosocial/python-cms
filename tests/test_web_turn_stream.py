# tests/test_web_turn_stream.py
"""Resumable copilot turns: persistence, SSE replay, cancel and the executor.

The store is the real ``ActiveRecordTurnStore`` on SQLite, the events are the
shared assist contract, and the completion client is a fake: no PostgreSQL, no
network and no model. The browser contract (EventSource, Last-Event-ID,
aria-busy, the cancel endpoint) is asserted statically from the shipped script,
because the browser pass is not part of this suite.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect
from rhosocial.agentplane.assist import (
    ErrorRaised,
    PartCreated,
    TurnAppend,
    TurnOpen,
    TurnState,
)
from test_web_editor_shell import FailingCompletion, FakeCompletion, RateLimitedCompletion
from test_web_surface import CSRF_ALICE, WebShell, sqlite_shell

from rhosocial.cms.clock import Clock
from rhosocial.cms.copilot import (
    CopilotPrompt,
    CopilotTurnHub,
    CopilotTurnService,
    TurnFeedKind,
)
from rhosocial.cms.domain.copilot_events import CopilotEventCodec, MessageDelta
from rhosocial.cms.models import CopilotTurnModel
from rhosocial.cms.repositories.copilot_turns import ActiveRecordTurnStore
from rhosocial.cms.schema import CmsSchema
from rhosocial.cms.tables import ALL_TABLES, COPILOT_TURN_EVENTS, COPILOT_TURNS

PROJECT = Path(__file__).resolve().parent.parent
STATIC = PROJECT / "src/rhosocial/cms/adapters/web/static"

EVENT_ONE = MessageDelta(text="First part.").to_json()
EVENT_TWO = MessageDelta(text="Second part.").to_json()


class MutableClock(Clock):
    """A clock the test advances by hand, so leases expire without sleeping."""

    def __init__(self, instant: datetime) -> None:
        self._instant = instant

    def now(self) -> datetime:
        return self._instant

    def advance(self, seconds: float) -> None:
        self._instant += timedelta(seconds=seconds)


class GatedCompletion:
    """A completion that starts only when released, for cancel and renew tests."""

    def __init__(self, answer: str = "The streamed answer.") -> None:
        self.answer = answer
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def complete(self, prompt: str) -> str:
        self.started.set()
        await self.release.wait()
        return self.answer


class Documents:
    """REST creation of one document, public only when a test asks for it."""

    @staticmethod
    async def create(
        shell: WebShell,
        client: httpx.AsyncClient,
        *,
        public: bool = False,
    ) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/documents",
            json={
                "slug": f"turn-{uuid4().hex[:8]}",
                "title": "Turn notes",
                "visibility": {"audience": "public"} if public else {},
                "blocks": [{"id": "b1", "type": "paragraph", "text": "Body text."}],
            },
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return response.json()


class Turns:
    """Drives the assist route the way the streaming script does."""

    @staticmethod
    async def start(
        shell: WebShell,
        client: httpx.AsyncClient,
        document_id: str,
        *,
        message: str = "Summarise this.",
        cookies: dict[str, str] | None = None,
    ) -> httpx.Response:
        return await client.post(
            f"{shell.base}/edit/{document_id}/assist",
            data={"csrf_token": CSRF_ALICE, "message": message},
            headers={"Accept": "application/json"},
            cookies=cookies if cookies is not None else shell.cookies(),
        )

    @staticmethod
    def ids(body: str) -> tuple[int, ...]:
        return tuple(
            int(line.removeprefix("id: ")) for line in body.splitlines() if line.startswith("id: ")
        )

    @staticmethod
    def data(body: str) -> tuple[dict[str, Any], ...]:
        return tuple(
            json.loads(line.removeprefix("data: "))
            for line in body.splitlines()
            if line.startswith("data: ")
        )


class Store:
    """A store over the shell's SQLite backend with a clock the test controls."""

    @staticmethod
    def of(
        shell: WebShell,
        clock: MutableClock,
        *,
        lease_seconds: float = 60.0,
    ) -> ActiveRecordTurnStore:
        return ActiveRecordTurnStore(
            shell.container.storage,
            clock=clock,
            lease_seconds=lease_seconds,
        )


class Sessions:
    """Session ids for store-level tests (SQLite does not enforce the FK)."""

    @staticmethod
    def fresh() -> UUID:
        return uuid4()


# ── The migration ───────────────────────────────────────────────────────────


class TestMigration:
    """The two turn tables are part of the assembled schema."""

    @staticmethod
    def statements() -> tuple[str, ...]:
        dialect = PostgresDialect(version=(18, 0, 0))
        return tuple(sql for sql, _ in CmsSchema.create_statements(dialect, "cms"))

    def test_both_tables_are_registered(self) -> None:
        assert COPILOT_TURNS in ALL_TABLES
        assert COPILOT_TURN_EVENTS in ALL_TABLES
        statements = self.statements()
        assert any(f'CREATE TABLE IF NOT EXISTS "{COPILOT_TURNS}"' in sql for sql in statements)
        assert any(
            f'CREATE TABLE IF NOT EXISTS "{COPILOT_TURN_EVENTS}"' in sql for sql in statements
        )

    def test_the_turn_state_row_carries_the_lease_and_the_last_seq(self) -> None:
        ddl = next(
            sql
            for sql in self.statements()
            if sql.startswith(f'CREATE TABLE IF NOT EXISTS "{COPILOT_TURNS}"')
        )
        assert '"last_seq" INTEGER NOT NULL DEFAULT 0 CHECK ("last_seq" >= 0)' in ddl
        assert '"lease_expires_at" TIMESTAMP WITH TIME ZONE NOT NULL' in ddl
        assert '"state" VARCHAR(20) NOT NULL' in ddl
        assert 'REFERENCES "copilot_sessions"("id") ON DELETE CASCADE' in ddl

    def test_the_event_stream_is_keyed_by_turn_and_seq(self) -> None:
        ddl = next(
            sql
            for sql in self.statements()
            if sql.startswith(f'CREATE TABLE IF NOT EXISTS "{COPILOT_TURN_EVENTS}"')
        )
        assert 'PRIMARY KEY ("turn_id", "seq")' in ddl
        assert '"event" JSONB NOT NULL' in ddl
        assert '"seq" INTEGER NOT NULL CHECK ("seq" >= 1)' in ddl
        assert 'REFERENCES "copilot_turns"("turn_id") ON DELETE CASCADE' in ddl

    def test_the_running_turns_are_indexed_for_the_reaper(self) -> None:
        statements = self.statements()
        assert any(
            'CREATE INDEX IF NOT EXISTS "ix_copilot_turns_session"' in sql for sql in statements
        )
        lease = next(sql for sql in statements if '"ix_copilot_turns_lease"' in sql)
        assert "WHERE \"state\" = 'running'" in lease


# ── The store: append, replay, conflict, lease ──────────────────────────────


class TestTurnStore:
    """The CMS implementation of the assist TurnStore port."""

    async def test_events_are_stored_with_contiguous_seqs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = MutableClock(datetime(2026, 12, 23, 9, 0, tzinfo=UTC))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            store = Store.of(shell, clock)
            turn = await store.open(TurnOpen(session_id=Sessions.fresh(), owner="alice"))
            stored = await store.append(
                TurnAppend(turn_id=turn.turn_id, expected_seq=0, events=(EVENT_ONE, EVENT_TWO))
            )
            events = await store.events_after(turn.turn_id, 0, limit=10)

        assert stored.last_seq == 2
        assert [event.seq for event in events] == [1, 2]
        assert CopilotEventCodec.decode(events[0].event).kind.value == "part.created"

    async def test_a_verbatim_replay_stores_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = MutableClock(datetime(2026, 12, 23, 9, 0, tzinfo=UTC))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            store = Store.of(shell, clock)
            turn = await store.open(TurnOpen(session_id=Sessions.fresh(), owner="alice"))
            change = TurnAppend(turn_id=turn.turn_id, expected_seq=0, events=(EVENT_ONE,))
            await store.append(change)
            replayed = await store.append(change)
            events = await store.events_after(turn.turn_id, 0, limit=10)

        assert replayed.last_seq == 1
        assert len(events) == 1

    async def test_another_batch_at_a_seen_seq_is_a_conflict(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = MutableClock(datetime(2026, 12, 23, 9, 0, tzinfo=UTC))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            store = Store.of(shell, clock)
            turn = await store.open(TurnOpen(session_id=Sessions.fresh(), owner="alice"))
            await store.append(
                TurnAppend(turn_id=turn.turn_id, expected_seq=0, events=(EVENT_ONE,))
            )
            with pytest.raises(Exception) as raised:
                await store.append(
                    TurnAppend(turn_id=turn.turn_id, expected_seq=0, events=(EVENT_TWO,))
                )
            events = await store.events_after(turn.turn_id, 0, limit=10)

        assert getattr(raised.value, "code", "") == "turn_conflict"
        assert [event.seq for event in events] == [1]

    async def test_a_lapsed_lease_refuses_writes_and_the_reaper_interrupts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = MutableClock(datetime(2026, 12, 23, 9, 0, tzinfo=UTC))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            store = Store.of(shell, clock, lease_seconds=60)
            turn = await store.open(TurnOpen(session_id=Sessions.fresh(), owner="alice"))
            await store.append(
                TurnAppend(turn_id=turn.turn_id, expected_seq=0, events=(EVENT_ONE,))
            )
            clock.advance(61)
            with pytest.raises(Exception) as raised:
                await store.renew(turn.turn_id, lease_seconds=60)
            expired = await store.expire(clock.now())
            record = await store.record(turn.turn_id)
            events = await store.events_after(turn.turn_id, 0, limit=10)

        assert getattr(raised.value, "code", "") == "turn_lease_expired"
        assert [item.turn_id for item in expired] == [turn.turn_id]
        assert record is not None and record.state is TurnState.INTERRUPTED
        # Reads still answer: replaying a dead turn is the point.
        assert [event.seq for event in events] == [1]

    async def test_finish_is_terminal_and_idempotent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = MutableClock(datetime(2026, 12, 23, 9, 0, tzinfo=UTC))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            store = Store.of(shell, clock)
            turn = await store.open(TurnOpen(session_id=Sessions.fresh(), owner="alice"))
            await store.append(
                TurnAppend(turn_id=turn.turn_id, expected_seq=0, events=(EVENT_ONE,))
            )
            first = await store.finish(turn.turn_id, TurnState.COMPLETED, expected_seq=1)
            again = await store.finish(turn.turn_id, TurnState.COMPLETED, expected_seq=1)
            with pytest.raises(Exception) as raised:
                await store.append(
                    TurnAppend(turn_id=turn.turn_id, expected_seq=1, events=(EVENT_TWO,))
                )

        assert first == again
        assert getattr(raised.value, "code", "") == "turn_finished"


# ── The executor: detached completion, failure and cancel ───────────────────


class TestExecutor:
    """The runner outside any request: success, failure, stop and renewal."""

    async def test_a_completed_turn_stores_the_message_part_event(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = FakeCompletion("Nothing is due today.")
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            turns = shell.container.turns
            assert turns is not None
            session = await shell.container.services.copilot_sessions.create(owner="alice")
            turn = await turns.open(session.id, "alice")
            turns.start(turn.turn_id, CopilotPrompt(question="Anything due?"))
            result = await turns.wait(turn.turn_id)
            events = await turns.events(turn.turn_id)
            record = await turns.record(turn.turn_id)

        assert result.state is TurnState.COMPLETED
        assert record is not None and record.state is TurnState.COMPLETED
        assert [event.seq for event in events] == [1]
        reply = CopilotEventCodec.decode(events[0].event)
        assert isinstance(reply, PartCreated)
        assert reply.kind.value == "part.created"
        assert reply.part.text == "Nothing is due today."

    async def test_a_failing_completion_records_an_error_event_and_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=FailingCompletion()) as shell:
            turns = shell.container.turns
            assert turns is not None
            session = await shell.container.services.copilot_sessions.create(owner="alice")
            turn = await turns.open(session.id, "alice")
            turns.start(turn.turn_id, CopilotPrompt(question="Anything due?"))
            result = await turns.wait(turn.turn_id)
            events = await turns.events(turn.turn_id)
            record = await turns.record(turn.turn_id)

        assert result.state is TurnState.FAILED
        assert record is not None and record.state is TurnState.FAILED
        decoded = CopilotEventCodec.decode(events[0].event)
        assert isinstance(decoded, ErrorRaised)
        assert decoded.kind.value == "error"
        assert decoded.code == "copilot_failed"

    async def test_a_typed_completion_failure_records_its_category(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(
            tmp_path, monkeypatch, completion=RateLimitedCompletion()
        ) as shell:
            turns = shell.container.turns
            assert turns is not None
            session = await shell.container.services.copilot_sessions.create(owner="alice")
            turn = await turns.open(session.id, "alice")
            turns.start(turn.turn_id, CopilotPrompt(question="Anything due?"))
            result = await turns.wait(turn.turn_id)
            events = await turns.events(turn.turn_id)

        assert result.state is TurnState.FAILED
        decoded = CopilotEventCodec.decode(events[0].event)
        assert isinstance(decoded, ErrorRaised)
        assert decoded.code == "copilot_rate_limited"

    async def test_cancel_keeps_the_events_already_stored(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = GatedCompletion()
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            turns = shell.container.turns
            assert turns is not None
            session = await shell.container.services.copilot_sessions.create(owner="alice")
            turn = await turns.open(session.id, "alice")
            store = shell.container.repositories.copilot_turns
            assert store is not None
            await store.append(
                TurnAppend(turn_id=turn.turn_id, expected_seq=0, events=(EVENT_ONE,))
            )
            turns.start(turn.turn_id, CopilotPrompt(question="Please wait."))
            await asyncio.wait_for(completion.started.wait(), timeout=5)
            record = await turns.cancel(turn.turn_id)
            events = await turns.events(turn.turn_id)

        assert record is not None and record.state is TurnState.CANCELLED
        assert [event.seq for event in events] == [1]

    async def test_the_lease_is_renewed_while_the_completion_runs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = GatedCompletion()
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            store = ActiveRecordTurnStore(shell.container.storage, lease_seconds=2.0)
            service = CopilotTurnService(
                store,
                shell.container.copilot,
                Clock(),
                lease_seconds=2.0,
                renew_interval=0.1,
            )
            session = await shell.container.services.copilot_sessions.create(owner="alice")
            turn = await service.open(session.id, "alice")
            before = turn.lease_expires_at
            service.start(turn.turn_id, CopilotPrompt(question="Keep the lease."))
            await asyncio.wait_for(completion.started.wait(), timeout=5)
            await asyncio.sleep(0.25)
            during = await service.record(turn.turn_id)
            completion.release.set()
            result = await service.wait(turn.turn_id)

        assert during is not None
        assert during.lease_expires_at > before
        assert result.state is TurnState.COMPLETED

    async def test_startup_interrupts_a_lapsed_turn(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = MutableClock(datetime(2026, 12, 23, 9, 0, tzinfo=UTC))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            store = Store.of(shell, clock, lease_seconds=60)
            service = CopilotTurnService(store, None, clock)
            session = await shell.container.services.copilot_sessions.create(owner="alice")
            turn = await service.open(session.id, "alice")
            clock.advance(61)
            expired = await service.startup()
            record = await service.record(turn.turn_id)

        assert [item.turn_id for item in expired] == [turn.turn_id]
        assert record is not None and record.state is TurnState.INTERRUPTED

    async def test_a_disconnected_request_only_cancels_the_wait(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = GatedCompletion("Late answer.")
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                pending = asyncio.create_task(
                    client.post(
                        f"{shell.base}/edit/{created['document']['id']}/assist",
                        data={"csrf_token": CSRF_ALICE, "message": "Take your time."},
                        cookies=shell.cookies(),
                    )
                )
                await asyncio.wait_for(completion.started.wait(), timeout=5)
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
                turns = await CopilotTurnModel.find_all()
                assert len(turns) == 1
                turn_id = turns[0].turn_id
                completion.release.set()
                waited = await shell.container.turns.wait(turn_id)
                record = await shell.container.turns.record(turn_id)

        assert waited.state is TurnState.COMPLETED
        assert record is not None and record.state is TurnState.COMPLETED

    async def test_shutdown_cancels_and_marks_a_running_turn(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = GatedCompletion()
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            turns = shell.container.turns
            assert turns is not None
            session = await shell.container.services.copilot_sessions.create(owner="alice")
            turn = await turns.open(session.id, "alice")
            turns.start(turn.turn_id, CopilotPrompt(question="Wait for the shutdown."))
            await asyncio.wait_for(completion.started.wait(), timeout=5)
            await turns.shutdown()
            record = await turns.record(turn.turn_id)

        assert record is not None and record.state is TurnState.CANCELLED


# ── The feed: heartbeat, live tail and the terminal frame ───────────────────


class TestFeed:
    """The async item stream under the SSE framing, without a transport."""

    async def test_a_live_feed_heartbeats_then_ends_with_the_turn(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = MutableClock(datetime(2026, 12, 23, 9, 0, tzinfo=UTC))
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            store = Store.of(shell, clock)
            service = CopilotTurnService(store, None, clock, heartbeat_seconds=0.01)
            turn = await store.open(TurnOpen(session_id=Sessions.fresh(), owner="alice"))
            stream = service.feed(turn.turn_id).items()

            idle = await anext(stream)
            assert idle.kind is TurnFeedKind.HEARTBEAT

            await store.append(
                TurnAppend(turn_id=turn.turn_id, expected_seq=0, events=(EVENT_ONE,))
            )
            delivered = await anext(stream)
            assert delivered.kind is TurnFeedKind.EVENT
            assert delivered.event is not None and delivered.event.seq == 1

            await store.finish(turn.turn_id, TurnState.COMPLETED, expected_seq=1)
            ended = await anext(stream)
            assert ended.kind is TurnFeedKind.DONE
            assert ended.state is TurnState.COMPLETED
            with pytest.raises(StopAsyncIteration):
                await anext(stream)

    async def test_the_hub_wakes_each_subscriber_on_its_own(self) -> None:
        hub = CopilotTurnHub()
        turn_id = uuid4()
        first = hub.subscribe(turn_id)
        second = hub.subscribe(turn_id)
        hub.unsubscribe(turn_id, first)
        hub.publish(turn_id)

        assert await second.wait(1) is True
        assert hub.subscriber_count(turn_id) == 1


class TestHandoff:
    """The JSON answer of the composer: a started turn, or an immediate reason."""

    async def test_a_started_turn_hands_off_its_urls(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=FakeCompletion()) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                response = await Turns.start(shell, client, created["document"]["id"])
                await shell.container.turns.wait(UUID(response.json()["turn_id"]))

        body = response.json()
        assert response.status_code == 202
        assert body["outcome"] == "pending"
        assert body["turn_id"]
        assert body["events_url"].endswith(f"/turns/{body['turn_id']}/events")
        assert body["cancel_url"].endswith(f"/turns/{body['turn_id']}/cancel")

    async def test_an_unknown_reference_never_opens_a_turn(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=FakeCompletion()) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                response = await Turns.start(
                    shell,
                    client,
                    created["document"]["id"],
                    message="Look at @missing",
                )

        body = response.json()
        assert response.status_code == 200
        assert body["turn_id"] is None
        assert body["outcome"] == "unknown_reference"
        assert body["events"][0]["code"] == "unknown_reference"

    async def test_without_a_client_the_handoff_says_unavailable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                response = await Turns.start(shell, client, created["document"]["id"])

        body = response.json()
        assert body["turn_id"] is None
        assert body["outcome"] == "unavailable"
        assert body["events"][0]["code"] == "copilot_unavailable"


# ── SSE over the Web surface ────────────────────────────────────────────────


class TestTurnEventsRoute:
    """The resumable endpoint: replay, Last-Event-ID, two readers, access."""

    async def test_last_event_id_replays_only_what_follows(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=FakeCompletion()) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                document_id = created["document"]["id"]
                started = await Turns.start(shell, client, document_id)
                assert started.status_code == 202
                handoff = started.json()
                turn_id = handoff["turn_id"]
                assert handoff["events_url"].endswith(f"/turns/{turn_id}/events")
                assert handoff["cancel_url"].endswith(f"/turns/{turn_id}/cancel")
                # The executor finishes on its own loop turn; the replay below
                # waits for the terminal frame either way.
                full = await client.get(
                    f"{shell.base}{handoff['events_url'].removeprefix(shell.base)}",
                    cookies=shell.cookies(),
                )
                resumed = await client.get(
                    f"{shell.base}{handoff['events_url'].removeprefix(shell.base)}",
                    headers={"Last-Event-ID": "1"},
                    cookies=shell.cookies(),
                )

        assert Turns.ids(full.text) == (1,)
        assert "event: done" in full.text
        assert Turns.ids(resumed.text) == ()
        assert "event: done" in resumed.text

    async def test_two_subscribers_each_replay_the_whole_stream(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=FakeCompletion()) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                document_id = created["document"]["id"]
                handoff = (await Turns.start(shell, client, document_id)).json()
                await shell.container.turns.wait(UUID(handoff["turn_id"]))
                url = f"{shell.base}/edit/{document_id}/turns/{handoff['turn_id']}/events"
                first, second = await asyncio.gather(
                    client.get(url, cookies=shell.cookies()),
                    client.get(url, cookies=shell.cookies()),
                )

        for response in (first, second):
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            assert Turns.ids(response.text) == (1,)
            assert "event: done" in response.text
            assert "keep-alive" not in response.text

    async def test_another_user_gets_the_ordinary_404(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=FakeCompletion()) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client, public=True)
                document_id = created["document"]["id"]
                handoff = (await Turns.start(shell, client, document_id)).json()
                await shell.container.turns.wait(UUID(handoff["turn_id"]))
                url = f"{shell.base}/edit/{document_id}/turns/{handoff['turn_id']}/events"
                owner = await client.get(url, cookies=shell.cookies())
                stranger = await client.get(url, cookies=shell.cookies("bob"))

        assert owner.status_code == 200
        assert stranger.status_code == 404

    async def test_anonymous_is_redirected_to_login(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                response = await client.get(
                    f"{shell.base}/edit/{UUID(int=1)}/turns/{UUID(int=2)}/events"
                )

        assert response.status_code == 303
        assert response.headers["location"].startswith("/auth/login?")

    async def test_a_missing_turn_is_a_404(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                response = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}/turns/{uuid4()}/events",
                    cookies=shell.cookies(),
                )

        assert response.status_code == 404


# ── The cancel endpoint ─────────────────────────────────────────────────────


class TestCancelRoute:
    """The stop button's endpoint: CSRF, owner check and a terminal state."""

    async def test_cancel_stops_the_turn_and_keeps_its_events(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = GatedCompletion()
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                document_id = created["document"]["id"]
                handoff = (await Turns.start(shell, client, document_id)).json()
                await asyncio.wait_for(completion.started.wait(), timeout=5)
                turn_id = UUID(handoff["turn_id"])
                cancelled = await client.post(
                    f"{shell.base}{handoff['cancel_url'].removeprefix(shell.base)}",
                    headers={"X-CSRF-Token": CSRF_ALICE},
                    cookies=shell.cookies(),
                )
                replay = await client.get(
                    f"{shell.base}{handoff['events_url'].removeprefix(shell.base)}",
                    cookies=shell.cookies(),
                )

        assert cancelled.status_code == 200
        assert cancelled.json()["state"] == TurnState.CANCELLED.value
        assert cancelled.json()["turn_id"] == str(turn_id)
        assert "event: done" in replay.text
        assert '"state": "cancelled"' in replay.text

    async def test_cancel_without_the_csrf_token_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = GatedCompletion()
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                handoff = (await Turns.start(shell, client, created["document"]["id"])).json()
                await asyncio.wait_for(completion.started.wait(), timeout=5)
                refused = await client.post(
                    f"{shell.base}{handoff['cancel_url'].removeprefix(shell.base)}",
                    cookies=shell.cookies(),
                )
                completion.release.set()
                await shell.container.turns.wait(UUID(handoff["turn_id"]))

        assert refused.status_code == 403


# ── The browser contract, asserted statically ──────────────────────────────


class TestBrowserContract:
    """The shipped script and stylesheet keep the accessibility promises."""

    @staticmethod
    def script() -> str:
        return (STATIC / "editor.js").read_text(encoding="utf-8")

    def test_the_answer_is_followed_with_eventsource(self) -> None:
        script = self.script()
        assert "new EventSource" in script
        assert ".onmessage" in script
        assert 'addEventListener("done"' in script

    def test_a_reconnect_resumes_from_the_last_event_id(self) -> None:
        script = self.script()
        assert "lastEventId" in script
        assert "last_event_id=" in script

    def test_the_streaming_message_is_announced_as_busy(self) -> None:
        script = self.script()
        assert 'setAttribute("aria-busy", "true")' in script
        assert 'removeAttribute("aria-busy")' in script
        assert "data-assist-status" in (STATIC.parent / "templates/editor.html").read_text(
            encoding="utf-8"
        )
        assert 'aria-live="polite"' in (STATIC.parent / "templates/editor.html").read_text(
            encoding="utf-8"
        )

    def test_the_stop_button_calls_the_cancel_endpoint(self) -> None:
        script = self.script()
        assert "data-assist-stop" in script
        assert "cancelUrl" in script
        assert "X-CSRF-Token" in script

    def test_reduced_motion_removes_the_typing_caret(self) -> None:
        css = (STATIC / "cms.css").read_text(encoding="utf-8")
        section = css.split("copilot turn stream", 1)[1]
        assert "prefers-reduced-motion: reduce" in section
        assert "animation: none;" in section
        assert ".chat-message--streaming .chat-message__body::after" in section
