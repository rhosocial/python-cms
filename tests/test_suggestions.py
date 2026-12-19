# tests/test_suggestions.py
"""Lifecycle invariants of suggestions, including stale and rebase paths."""

import pytest
from pydantic import ValidationError
from support import Blocks, Documents, Identifiers, Suggestions, Times

from rhosocial.cms.domain import (
    Suggestion,
    SuggestionOrigin,
    SuggestionStatus,
)
from rhosocial.cms.errors import StaleSuggestionError, SuggestionStateError


@pytest.fixture()
def suggestion() -> Suggestion:
    return Suggestions.open(
        document=Documents.draft(),
        base_version_id=Identifiers.VERSION_1,
    )


@pytest.fixture()
def accepted(suggestion: Suggestion) -> Suggestion:
    return suggestion.accept(
        applied_version_id=Identifiers.VERSION_2,
        decided_by="reviewer",
        decided_at=Times.EDIT_3,
        head_version_id=Identifiers.VERSION_1,
    )


@pytest.fixture()
def rejected(suggestion: Suggestion) -> Suggestion:
    return suggestion.reject(decided_by="reviewer", decided_at=Times.EDIT_3)


def test_new_suggestion_is_open(suggestion: Suggestion) -> None:
    assert suggestion.status is SuggestionStatus.OPEN
    assert suggestion.decided_by is None
    assert suggestion.decided_at is None
    assert suggestion.applied_version_id is None


def test_open_suggestion_matches_its_base(suggestion: Suggestion) -> None:
    assert not suggestion.is_stale_against(Identifiers.VERSION_1)
    assert suggestion.effective_status(Identifiers.VERSION_1) is SuggestionStatus.OPEN


def test_open_suggestion_is_stale_against_another_head(suggestion: Suggestion) -> None:
    assert suggestion.is_stale_against(Identifiers.VERSION_2)
    assert suggestion.effective_status(Identifiers.VERSION_2) is SuggestionStatus.STALE


def test_mark_stale_sets_the_status(suggestion: Suggestion) -> None:
    assert suggestion.mark_stale().status is SuggestionStatus.STALE


def test_mark_stale_rejects_a_decided_suggestion(accepted: Suggestion) -> None:
    with pytest.raises(SuggestionStateError):
        accepted.mark_stale()


def test_rebase_reopens_onto_a_new_base(suggestion: Suggestion) -> None:
    rebased = suggestion.mark_stale().rebase(Identifiers.VERSION_2)
    assert rebased.status is SuggestionStatus.OPEN
    assert rebased.base_version_id == Identifiers.VERSION_2
    assert not rebased.is_stale_against(Identifiers.VERSION_2)


def test_rebase_can_replace_the_proposal(suggestion: Suggestion) -> None:
    replacement = Blocks.single("Rebased text.")
    rebased = suggestion.rebase(Identifiers.VERSION_2, replacement)
    assert rebased.proposed_blocks == replacement


def test_rebase_rejects_a_terminal_suggestion(rejected: Suggestion) -> None:
    with pytest.raises(SuggestionStateError):
        rejected.rebase(Identifiers.VERSION_2)


def test_check_decidable_accepts_the_head(suggestion: Suggestion) -> None:
    suggestion.check_decidable(Identifiers.VERSION_1)


def test_check_decidable_rejects_a_stale_base(suggestion: Suggestion) -> None:
    with pytest.raises(StaleSuggestionError) as caught:
        suggestion.check_decidable(Identifiers.VERSION_2)
    assert caught.value.base_version_id == Identifiers.VERSION_1
    assert caught.value.head_version_id == Identifiers.VERSION_2


def test_check_decidable_rejects_a_stored_stale_status(suggestion: Suggestion) -> None:
    with pytest.raises(StaleSuggestionError):
        suggestion.mark_stale().check_decidable(Identifiers.VERSION_1)


def test_check_decidable_rejects_a_decided_suggestion(accepted: Suggestion) -> None:
    with pytest.raises(SuggestionStateError):
        accepted.check_decidable(Identifiers.VERSION_1)


def test_accept_records_the_decision(accepted: Suggestion) -> None:
    assert accepted.status is SuggestionStatus.ACCEPTED
    assert accepted.applied_version_id == Identifiers.VERSION_2
    assert accepted.decided_by == "reviewer"
    assert accepted.decided_at == Times.EDIT_3


def test_accept_rejects_a_stale_base(suggestion: Suggestion) -> None:
    with pytest.raises(StaleSuggestionError):
        suggestion.accept(
            applied_version_id=Identifiers.VERSION_2,
            decided_by="reviewer",
            decided_at=Times.EDIT_3,
            head_version_id=Identifiers.VERSION_2,
        )


def test_reject_from_open(rejected: Suggestion) -> None:
    assert rejected.status is SuggestionStatus.REJECTED
    assert rejected.applied_version_id is None


def test_reject_from_stale(suggestion: Suggestion) -> None:
    rejected = suggestion.mark_stale().reject(
        decided_by="reviewer",
        decided_at=Times.EDIT_3,
    )
    assert rejected.status is SuggestionStatus.REJECTED
    assert rejected.applied_version_id is None


def test_reject_rejects_a_decided_suggestion(accepted: Suggestion) -> None:
    with pytest.raises(SuggestionStateError):
        accepted.reject(decided_by="reviewer", decided_at=Times.EDIT_3)


def test_accepted_requires_an_applied_version(accepted: Suggestion) -> None:
    with pytest.raises(ValidationError):
        Suggestion.model_validate({**accepted.model_dump(), "applied_version_id": None})


def test_rejected_forbids_an_applied_version(rejected: Suggestion) -> None:
    with pytest.raises(ValidationError):
        Suggestion.model_validate(
            {**rejected.model_dump(), "applied_version_id": str(Identifiers.VERSION_2)}
        )


def test_open_forbids_decision_fields(suggestion: Suggestion) -> None:
    with pytest.raises(ValidationError):
        Suggestion.model_validate(
            {
                **suggestion.model_dump(),
                "decided_by": "reviewer",
                "decided_at": Times.EDIT_3,
            }
        )


def test_model_origin_requires_a_model() -> None:
    with pytest.raises(ValidationError):
        Suggestions.open(
            document=Documents.draft(),
            base_version_id=Identifiers.VERSION_1,
            origin=SuggestionOrigin.MODEL,
        )


def test_human_origin_forbids_a_model() -> None:
    with pytest.raises(ValidationError):
        Suggestions.open(
            document=Documents.draft(),
            base_version_id=Identifiers.VERSION_1,
            origin=SuggestionOrigin.HUMAN,
            origin_model="some-model",
        )


def test_decision_cannot_precede_creation(suggestion: Suggestion) -> None:
    with pytest.raises(ValidationError):
        suggestion.accept(
            applied_version_id=Identifiers.VERSION_2,
            decided_by="reviewer",
            decided_at=Times.START,
            head_version_id=Identifiers.VERSION_1,
        )


def test_terminal_status_survives_head_drift(accepted: Suggestion) -> None:
    assert accepted.effective_status(Identifiers.VERSION_3) is SuggestionStatus.ACCEPTED


def test_suggestion_is_frozen(suggestion: Suggestion) -> None:
    with pytest.raises(ValidationError):
        suggestion.status = SuggestionStatus.REJECTED
