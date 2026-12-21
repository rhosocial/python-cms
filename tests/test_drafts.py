# tests/test_drafts.py
"""Autosave rows: mutable, keyed by document, and never versions."""

import pytest
from support import Blocks, Drafts, Editors, Times

from rhosocial.cms.domain import DocumentVersion, Draft
from rhosocial.cms.errors import AutosaveConflictError
from rhosocial.cms.repositories import InMemoryDraftRepository
from rhosocial.cms.tables import DOCUMENT_VERSIONS, DRAFTS


def test_autosave_is_not_a_version() -> None:
    editor = Editors.with_versions(1)
    draft = Drafts.from_version(editor.history.versions[0])
    assert isinstance(draft, Draft)
    assert not isinstance(draft, DocumentVersion)
    assert "version_no" not in Draft.model_fields
    assert DRAFTS != DOCUMENT_VERSIONS


def test_autosave_keeps_the_version_it_came_from() -> None:
    editor = Editors.with_versions(1)
    version = editor.history.versions[0]
    draft = Drafts.from_version(version)
    assert draft.base_version_id == version.id
    assert draft.document_id == version.document_id
    assert draft.blocks == version.blocks


def test_autosave_row_is_mutable() -> None:
    editor = Editors.with_versions(1)
    draft = Drafts.from_version(editor.history.versions[0])
    draft.title = "Changed in place"
    assert draft.title == "Changed in place"


def test_next_save_bumps_only_the_autosave_revision() -> None:
    editor = Editors.with_versions(1)
    draft = Drafts.from_version(editor.history.versions[0])
    saved = draft.next_save(
        blocks=Blocks.single("Autosaved."),
        title=editor.document.title,
        summary=None,
        actor="author",
        at=Times.EDIT_3,
    )
    assert saved.revision == 1
    assert draft.revision == 0
    assert saved.updated_at == Times.EDIT_3


def test_next_save_checks_the_expected_revision() -> None:
    editor = Editors.with_versions(1)
    draft = Drafts.from_version(editor.history.versions[0])
    with pytest.raises(AutosaveConflictError):
        draft.next_save(
            blocks=Blocks.single(),
            title=editor.document.title,
            summary=None,
            actor="author",
            at=Times.EDIT_3,
            expected_revision=7,
        )


def test_next_save_cannot_move_time_backwards() -> None:
    editor = Editors.with_versions(1)
    draft = Drafts.from_version(editor.history.versions[0], at=Times.EDIT_2)
    with pytest.raises(ValueError):
        draft.next_save(
            blocks=Blocks.single(),
            title=editor.document.title,
            summary=None,
            actor="author",
            at=Times.START,
        )


async def test_upsert_overwrites_the_single_row() -> None:
    editor = Editors.with_versions(2)
    repository = InMemoryDraftRepository()
    draft = Drafts.from_version(editor.history.versions[1])
    await repository.upsert(draft)
    saved = draft.next_save(
        blocks=Blocks.single("Second autosave."),
        title=editor.document.title,
        summary=None,
        actor="author",
        at=Times.EDIT_3,
    )
    await repository.upsert(saved)
    stored = await repository.get(editor.document.id)
    assert stored is not None
    assert stored.revision == 1
    assert stored.blocks == Blocks.single("Second autosave.")


async def test_autosave_does_not_append_a_version() -> None:
    editor = Editors.with_versions(1)
    history_before = editor.history
    head_before = editor.document.head_version_id
    repository = InMemoryDraftRepository()
    draft = Drafts.from_version(editor.history.versions[0])
    await repository.upsert(draft)
    await repository.upsert(
        draft.next_save(
            blocks=Blocks.single("Work in progress."),
            title=editor.document.title,
            summary=None,
            actor="author",
            at=Times.EDIT_3,
        )
    )
    assert editor.history == history_before
    assert editor.document.head_version_id == head_before
    assert len(editor.history) == 1


def test_a_draft_can_be_started_from_any_version() -> None:
    editor = Editors.with_versions(2)
    first, second = editor.history.versions
    assert Drafts.from_version(first).base_version_id == first.id
    assert Drafts.from_version(second).base_version_id == second.id
