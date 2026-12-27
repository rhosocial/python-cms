# tests/test_editing_sessions.py
"""Editing sessions: one live attempt per document, its holder and its history."""

import pytest
from support import Blocks, Editors, Times

from rhosocial.cms.domain import (
    Actor,
    CommandBatch,
    ReplaceBlocks,
    SessionEventKind,
    SessionSecret,
    SessionStatus,
)
from rhosocial.cms.errors import (
    AutosaveConflictError,
    EditingSessionClosedError,
    EditingSessionConflictError,
    EditingSessionSupersededError,
    StaleVersionError,
)
from rhosocial.cms.inputs import DocumentSaveInput, DraftAutosaveInput
from rhosocial.cms.repositories import (
    DocumentDetail,
    InMemoryDocumentRepository,
    InMemoryDraftChangeRepository,
    InMemoryDraftRepository,
    InMemorySessionEventRepository,
    InMemorySessionRepository,
)
from rhosocial.cms.services import EditingSessionService, FixedClock
from rhosocial.cms.services.content import DraftService


class TestSessionPresentation:
    """Masking and idleness are display facts, never status changes."""

    def test_ipv4_keeps_the_network_octets(self) -> None:
        from rhosocial.cms.domain import SessionClient

        assert SessionClient.mask_ip("203.0.113.7") == "203.0.113.*"

    def test_ipv6_keeps_the_host_groups(self) -> None:
        from rhosocial.cms.domain import SessionClient

        assert SessionClient.mask_ip("240e:318:1346:7f00::59") == "…:7f00::59"

    def test_idle_only_marks_open_sessions(self) -> None:
        from datetime import timedelta
        from uuid import uuid4

        from rhosocial.cms.domain import EditingSession, SessionHolder

        session = EditingSession(
            id=uuid4(),
            document_id=uuid4(),
            created_by="alice",
            created_at=Times.START,
            updated_at=Times.START,
            holder=SessionHolder(
                secret_hash="a" * 64,
                seen_at=Times.START,
            ),
        )
        assert session.idle_for(Times.START + timedelta(minutes=29)) is None
        assert session.idle_for(Times.START + timedelta(hours=11)) == timedelta(hours=11)
        closed = session.model_copy(update={"status": SessionStatus.COMMITTED})
        assert closed.idle_for(Times.START + timedelta(hours=11)) is None


class Harness:
    """One document, its session stores and the two services over them."""

    def __init__(self, versions: int = 2) -> None:
        self.editor = Editors.with_versions(versions)
        self.documents = InMemoryDocumentRepository(
            details=[
                DocumentDetail(document=self.editor.document, head=self.editor.history.latest())
            ],
            editors=[self.editor],
        )
        self.drafts = InMemoryDraftRepository()
        self.changes = InMemoryDraftChangeRepository()
        self.events = InMemorySessionEventRepository()
        self.clock = FixedClock(Times.EDIT_3)
        self.sessions = EditingSessionService(
            self.documents,
            self.drafts,
            InMemorySessionRepository(),
            self.events,
            self.clock,
        )
        self.drafts_service = DraftService(
            self.documents, self.drafts, self.changes, self.sessions, self.clock
        )


async def test_begin_creates_an_open_session_and_a_draft() -> None:
    harness = Harness()
    issued = await harness.sessions.begin(harness.editor.document.id, "author")

    assert issued.session.status is SessionStatus.OPEN
    assert issued.session.document_id == harness.editor.document.id
    assert issued.session.base_version_id == harness.editor.document.head_version_id
    assert SessionSecret.matches(issued.secret, issued.session.holder.secret_hash)
    draft = await harness.drafts.get(harness.editor.document.id)
    assert draft is not None and draft.session_id == issued.session.id
    assert draft.blocks == harness.editor.history.latest().blocks
    events = await harness.events.for_session(issued.session.id)
    assert [event.kind for event in events] == [SessionEventKind.BEGIN]


async def test_a_document_has_only_one_open_session() -> None:
    harness = Harness()
    await harness.sessions.begin(harness.editor.document.id, "author")

    with pytest.raises(EditingSessionConflictError):
        await harness.sessions.begin(harness.editor.document.id, "author")


async def test_takeover_rotates_the_holder_secret() -> None:
    harness = Harness()
    first = await harness.sessions.begin(harness.editor.document.id, "author")
    second = await harness.sessions.resume(first.session.id, "author")

    assert not SessionSecret.matches(first.secret, second.session.holder.secret_hash)
    assert SessionSecret.matches(second.secret, second.session.holder.secret_hash)
    with pytest.raises(EditingSessionSupersededError):
        await harness.sessions.verify(first.session.id, first.secret)
    assert await harness.sessions.verify(first.session.id, second.secret) is not None
    kinds = [event.kind for event in await harness.events.for_session(first.session.id)]
    assert kinds == [SessionEventKind.BEGIN, SessionEventKind.TAKEOVER]


async def test_discard_drops_the_draft_and_keeps_the_session() -> None:
    harness = Harness()
    issued = await harness.sessions.begin(harness.editor.document.id, "author")
    session = await harness.sessions.discard(issued.session.id, "author")

    assert session.status is SessionStatus.DISCARDED
    assert await harness.drafts.get(harness.editor.document.id) is None
    kinds = [event.kind for event in await harness.events.for_session(issued.session.id)]
    assert kinds[-1] is SessionEventKind.DISCARD


async def test_a_written_version_marks_the_older_session_stale() -> None:
    harness = Harness()
    await harness.sessions.begin(harness.editor.document.id, "author")
    editor = harness.editor
    result = editor.save(
        expected_revision=editor.document.revision,
        blocks=Blocks.single("New head"),
        title=editor.document.title,
        actor="author",
        at=Times.EDIT_3,
    )
    await harness.documents.commit(result)

    session = (await harness.sessions.for_document(harness.editor.document.id))[0]

    assert session.status is SessionStatus.STALE
    kinds = [event.kind for event in await harness.events.for_session(session.id)]
    assert kinds[-1] is SessionEventKind.STALE


async def test_a_stale_session_can_be_discarded() -> None:
    harness = Harness()
    await harness.sessions.begin(harness.editor.document.id, "author")
    editor = harness.editor
    result = editor.save(
        expected_revision=editor.document.revision,
        blocks=Blocks.single("New head"),
        title=editor.document.title,
        actor="author",
        at=Times.EDIT_3,
    )
    await harness.documents.commit(result)
    stale = (await harness.sessions.for_document(harness.editor.document.id))[0]
    assert stale.status is SessionStatus.STALE

    discarded = await harness.sessions.discard(stale.id, "author")

    assert discarded.status is SessionStatus.DISCARDED
    assert await harness.drafts.get(harness.editor.document.id) is None
    kinds = [event.kind for event in await harness.events.for_session(stale.id)]
    assert kinds[-2:] == [SessionEventKind.STALE, SessionEventKind.DISCARD]


async def test_an_abandoned_open_session_expires_on_read() -> None:
    from datetime import timedelta

    from rhosocial.cms.domain import EditingSession

    harness = Harness()
    issued = await harness.sessions.begin(harness.editor.document.id, "author")
    harness.clock._instant = Times.EDIT_3 + EditingSession.EXPIRE_AFTER + timedelta(hours=1)

    sessions = await harness.sessions.for_document(harness.editor.document.id)

    assert sessions[0].status is SessionStatus.DISCARDED
    assert await harness.drafts.get(harness.editor.document.id) is None
    kinds = [event.kind for event in await harness.events.for_session(issued.session.id)]
    assert kinds[-1] is SessionEventKind.DISCARD


async def test_an_abandoned_stale_session_expires_on_read() -> None:
    from datetime import timedelta

    from rhosocial.cms.domain import EditingSession

    harness = Harness()
    issued = await harness.sessions.begin(harness.editor.document.id, "author")
    editor = harness.editor
    result = editor.save(
        expected_revision=editor.document.revision,
        blocks=Blocks.single("New head"),
        title=editor.document.title,
        actor="author",
        at=Times.EDIT_3,
    )
    await harness.documents.commit(result)
    stale = (await harness.sessions.for_document(harness.editor.document.id))[0]
    assert stale.status is SessionStatus.STALE
    harness.clock._instant = Times.EDIT_3 + EditingSession.EXPIRE_AFTER + timedelta(hours=1)

    sessions = await harness.sessions.for_document(harness.editor.document.id)

    assert sessions[0].status is SessionStatus.DISCARDED
    assert await harness.drafts.get(harness.editor.document.id) is None
    kinds = [event.kind for event in await harness.events.for_session(issued.session.id)]
    assert kinds[-2:] == [SessionEventKind.STALE, SessionEventKind.DISCARD]


async def test_a_session_cannot_be_written_after_it_closes() -> None:
    harness = Harness()
    issued = await harness.sessions.begin(harness.editor.document.id, "author")
    await harness.sessions.discard(issued.session.id, "author")

    with pytest.raises(EditingSessionClosedError):
        await harness.sessions.resume(issued.session.id, "author")


async def test_autosave_opens_a_session_when_none_exists_and_logs_the_change() -> None:
    harness = Harness()
    request = DraftAutosaveInput(
        document_id=harness.editor.document.id,
        title=harness.editor.document.title,
        blocks=Blocks.single("Edited"),
    )
    draft = await harness.drafts_service.autosave(request, actor="author")

    session = await harness.sessions.open(harness.editor.document.id)
    assert session is not None and session.is_open
    assert draft.session_id == session.id
    assert draft.revision == 1
    changes = await harness.changes.for_session(session.id)
    assert len(changes) == 1
    commands = changes[0].commands
    assert commands[0].kind == "replace_blocks"


async def test_a_retried_batch_is_a_no_op_across_requests() -> None:
    harness = Harness()
    issued = await harness.sessions.begin(harness.editor.document.id, "author")
    draft = await harness.drafts.get(harness.editor.document.id)
    assert draft is not None
    batch = CommandBatch(
        base_revision=draft.revision,
        idempotency_key="retry-1",
        actor=Actor(kind="human", principal="author"),
        commands=(ReplaceBlocks(blocks=Blocks.single("Once")),),
    )
    first = await harness.drafts_service.apply_commands(
        harness.editor.document.id, batch, actor="author"
    )
    second = await harness.drafts_service.apply_commands(
        harness.editor.document.id, batch, actor="author"
    )

    assert first.draft.revision == 1
    assert second.result.deduplicated
    assert second.draft.revision == 1
    changes = await harness.changes.for_session(issued.session.id)
    assert len(changes) == 1


async def test_save_checks_the_draft_revision_and_commits() -> None:
    harness = Harness()
    issued = await harness.sessions.begin(harness.editor.document.id, "author")
    request = DraftAutosaveInput(
        document_id=harness.editor.document.id,
        title=harness.editor.document.title,
        blocks=Blocks.single("Commit me"),
    )
    draft = await harness.drafts_service.autosave(request, actor="author")
    document = harness.editor.document

    with pytest.raises(AutosaveConflictError):
        await harness.drafts_service.commit(
            DocumentSaveInput(
                document_id=document.id,
                expected_revision=document.revision,
                expected_draft_revision=draft.revision - 1,
            ),
            actor="author",
        )

    detail = await harness.drafts_service.commit(
        DocumentSaveInput(
            document_id=document.id,
            expected_revision=document.revision,
            expected_draft_revision=draft.revision,
        ),
        actor="author",
    )

    session = await harness.sessions.get(issued.session.id)
    assert session is not None and session.status is SessionStatus.COMMITTED
    assert detail.head is not None
    assert session.committed_version_id == detail.head.id
    assert await harness.drafts.get(document.id) is None
    assert detail.head.blocks.root[0].text == "Commit me"


async def test_save_refuses_a_session_based_on_an_older_head() -> None:
    harness = Harness()
    await harness.sessions.begin(
        harness.editor.document.id,
        "author",
        base_version_id=harness.editor.history.versions[0].id,
    )
    result = harness.editor.save(
        expected_revision=harness.editor.document.revision,
        blocks=Blocks.single("New head"),
        title=harness.editor.document.title,
        actor="author",
        at=Times.EDIT_3,
    )
    await harness.documents.commit(result)
    draft = await harness.drafts.get(harness.editor.document.id)
    assert draft is not None

    with pytest.raises(StaleVersionError):
        await harness.drafts_service.commit(
            DocumentSaveInput(
                document_id=harness.editor.document.id,
                expected_revision=result.document.revision,
                expected_draft_revision=draft.revision,
            ),
            actor="author",
        )
