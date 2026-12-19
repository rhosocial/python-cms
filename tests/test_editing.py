# tests/test_editing.py
"""Atomic head changes: saves, rollbacks and suggestion decisions."""

import pytest
from pydantic import ValidationError
from support import Blocks, Documents, Editors, Identifiers, Suggestions, Times

from rhosocial.cms.domain import (
    DocumentEditor,
    Suggestion,
    SuggestionStatus,
    VersionHistory,
    VersionSource,
)
from rhosocial.cms.errors import (
    RevisionConflictError,
    StaleSuggestionError,
    SuggestionDocumentMismatchError,
    SuggestionStateError,
    VersionNotFoundError,
)


@pytest.fixture()
def editor() -> DocumentEditor:
    initial = Editors.empty()
    result = initial.save(
        expected_revision=0,
        blocks=Blocks.single("First draft."),
        title="Getting started",
        actor="author",
        at=Times.EDIT,
    )
    return DocumentEditor(document=result.document, history=result.history)


@pytest.fixture()
def suggestion(editor: DocumentEditor) -> Suggestion:
    head = editor.document.head_version_id
    assert head is not None
    return Suggestions.open(document=editor.document, base_version_id=head)


@pytest.fixture()
def advanced(editor: DocumentEditor) -> DocumentEditor:
    result = editor.save(
        expected_revision=1,
        blocks=Blocks.single("Second draft."),
        title="Getting started",
        actor="author",
        at=Times.EDIT_2,
    )
    return DocumentEditor(document=result.document, history=result.history)


def test_first_save_creates_version_one() -> None:
    result = Editors.empty().save(
        expected_revision=0,
        blocks=Blocks.single(),
        title="Getting started",
        actor="author",
        at=Times.EDIT,
    )
    assert result.version.version_no == 1
    assert result.version.base_version_id is None
    assert result.version.source is VersionSource.EDIT
    assert result.document.head_version_id == result.version.id
    assert result.document.revision == 1
    assert len(result.history) == 1


def test_save_rejects_a_stale_revision() -> None:
    editor = Editors.empty()
    with pytest.raises(RevisionConflictError):
        editor.save(
            expected_revision=1,
            blocks=Blocks.single(),
            title="Getting started",
            actor="author",
            at=Times.EDIT,
        )
    assert editor.document.head_version_id is None
    assert len(editor.history) == 0


def test_second_save_builds_on_the_head(editor: DocumentEditor) -> None:
    head = editor.document.head_version_id
    result = editor.save(
        expected_revision=1,
        blocks=Blocks.single("Revised."),
        title="Getting started",
        actor="author",
        at=Times.EDIT_2,
    )
    assert result.version.version_no == 2
    assert result.version.base_version_id == head
    assert result.document.revision == 2
    assert result.document.head_version_id == result.version.id


def test_save_cannot_move_time_backwards(editor: DocumentEditor) -> None:
    with pytest.raises(ValueError):
        editor.save(
            expected_revision=1,
            blocks=Blocks.single(),
            title="Getting started",
            actor="author",
            at=Times.START,
        )


def test_editor_rejects_a_foreign_history() -> None:
    with pytest.raises(ValidationError):
        DocumentEditor(
            document=Documents.draft(document_id=Identifiers.OTHER_DOCUMENT),
            history=VersionHistory(document_id=Identifiers.DOCUMENT),
        )


def test_editor_rejects_a_revision_without_versions() -> None:
    with pytest.raises(ValidationError):
        DocumentEditor(
            document=Documents.draft(
                head_version_id=Identifiers.VERSION_1,
                revision=1,
            ),
            history=VersionHistory(document_id=Identifiers.DOCUMENT),
        )


def test_editor_rejects_a_head_that_is_not_latest(editor: DocumentEditor) -> None:
    with pytest.raises(ValidationError):
        DocumentEditor(
            document=Documents.draft(
                head_version_id=Identifiers.VERSION_2,
                revision=1,
            ),
            history=editor.history,
        )


def test_accept_creates_a_version_and_decides(
    editor: DocumentEditor,
    suggestion: Suggestion,
) -> None:
    head = editor.document.head_version_id
    result = editor.accept_suggestion(
        suggestion,
        expected_revision=1,
        actor="reviewer",
        at=Times.EDIT_2,
    )
    assert result.version.version_no == 2
    assert result.version.source is VersionSource.SUGGESTION
    assert result.version.suggestion_id == suggestion.id
    assert result.version.base_version_id == head
    assert result.suggestion.status is SuggestionStatus.ACCEPTED
    assert result.suggestion.applied_version_id == result.version.id
    assert result.document.head_version_id == result.version.id
    assert result.document.revision == 2
    assert len(result.history) == 2


def test_accept_rejects_a_stale_suggestion(
    advanced: DocumentEditor,
    suggestion: Suggestion,
) -> None:
    with pytest.raises(StaleSuggestionError):
        advanced.accept_suggestion(
            suggestion,
            expected_revision=2,
            actor="reviewer",
            at=Times.EDIT_3,
        )


def test_rebase_then_accept(
    advanced: DocumentEditor,
    suggestion: Suggestion,
) -> None:
    rebased = advanced.rebase_suggestion(
        suggestion,
        proposed_blocks=Blocks.single("Rebased text."),
    )
    assert rebased.base_version_id == advanced.document.head_version_id
    assert rebased.status is SuggestionStatus.OPEN
    result = advanced.accept_suggestion(
        rebased,
        expected_revision=2,
        actor="reviewer",
        at=Times.EDIT_3,
    )
    assert result.version.blocks == rebased.proposed_blocks
    assert result.suggestion.status is SuggestionStatus.ACCEPTED


def test_accept_checks_the_revision(
    editor: DocumentEditor,
    suggestion: Suggestion,
) -> None:
    head = editor.document.head_version_id
    with pytest.raises(RevisionConflictError):
        editor.accept_suggestion(
            suggestion,
            expected_revision=0,
            actor="reviewer",
            at=Times.EDIT_2,
        )
    assert editor.document.head_version_id == head


def test_accept_rejects_a_foreign_suggestion(editor: DocumentEditor) -> None:
    head = editor.document.head_version_id
    assert head is not None
    foreign = Suggestions.open(
        document=Documents.draft(document_id=Identifiers.OTHER_DOCUMENT),
        base_version_id=head,
    )
    with pytest.raises(SuggestionDocumentMismatchError):
        editor.accept_suggestion(
            foreign,
            expected_revision=1,
            actor="reviewer",
            at=Times.EDIT_2,
        )


def test_reject_leaves_the_document_untouched(
    editor: DocumentEditor,
    suggestion: Suggestion,
) -> None:
    head = editor.document.head_version_id
    rejected = editor.reject_suggestion(
        suggestion,
        actor="reviewer",
        at=Times.EDIT_2,
    )
    assert rejected.status is SuggestionStatus.REJECTED
    assert editor.document.head_version_id == head
    assert editor.document.revision == 1


def test_reject_allows_a_stale_suggestion(
    advanced: DocumentEditor,
    suggestion: Suggestion,
) -> None:
    rejected = advanced.reject_suggestion(
        suggestion,
        actor="reviewer",
        at=Times.EDIT_3,
    )
    assert rejected.status is SuggestionStatus.REJECTED


def test_rollback_appends_a_copy_of_an_old_version(advanced: DocumentEditor) -> None:
    target = advanced.history.versions[0]
    old_head = advanced.document.head_version_id
    result = advanced.rollback(
        target_version_id=target.id,
        expected_revision=2,
        actor="author",
        at=Times.EDIT_3,
        note="Restore the first draft.",
    )
    assert result.version.version_no == 3
    assert result.version.source is VersionSource.ROLLBACK
    assert result.version.blocks == target.blocks
    assert result.version.base_version_id == target.id
    assert result.version.base_version_id != old_head
    assert result.document.head_version_id == result.version.id
    assert result.document.revision == 3


def test_rollback_requires_an_existing_target(editor: DocumentEditor) -> None:
    with pytest.raises(VersionNotFoundError):
        editor.rollback(
            target_version_id=Identifiers.VERSION_3,
            expected_revision=1,
            actor="author",
            at=Times.EDIT_2,
        )


def test_an_accepted_suggestion_cannot_be_decided_again(
    editor: DocumentEditor,
    suggestion: Suggestion,
) -> None:
    accepted = editor.accept_suggestion(
        suggestion,
        expected_revision=1,
        actor="reviewer",
        at=Times.EDIT_2,
    )
    with pytest.raises(SuggestionStateError):
        editor.reject_suggestion(
            accepted.suggestion,
            actor="reviewer",
            at=Times.EDIT_3,
        )


def test_suggestion_on_an_empty_document_is_stale() -> None:
    editor = Editors.empty()
    suggestion = Suggestions.open(
        document=editor.document,
        base_version_id=Identifiers.VERSION_1,
    )
    with pytest.raises(StaleSuggestionError):
        editor.accept_suggestion(
            suggestion,
            expected_revision=0,
            actor="reviewer",
            at=Times.EDIT_2,
        )
