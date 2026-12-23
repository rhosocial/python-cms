# tests/test_visibility.py
"""The visibility policy: audience/subject rules and expiry semantics."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from support import Times

from rhosocial.cms.domain import Audience, Visibility


def test_the_default_policy_is_private() -> None:
    policy = Visibility()
    assert policy.audience is Audience.PRIVATE
    assert policy.subjects == ()
    assert policy.expires_at is None


@pytest.mark.parametrize("audience", [Audience.USERS, Audience.GROUPS])
def test_subject_audiences_require_subjects(audience: Audience) -> None:
    with pytest.raises(ValidationError):
        Visibility(audience=audience)
    policy = Visibility(audience=audience, subjects=("subject-1",))
    assert policy.subjects == ("subject-1",)


@pytest.mark.parametrize(
    "audience",
    [Audience.PRIVATE, Audience.ORGANIZATION, Audience.PUBLIC],
)
def test_open_audiences_forbid_subjects(audience: Audience) -> None:
    with pytest.raises(ValidationError):
        Visibility(audience=audience, subjects=("subject-1",))


def test_subjects_must_be_unique() -> None:
    with pytest.raises(ValidationError):
        Visibility(audience=Audience.USERS, subjects=("a", "a"))


def test_subjects_must_be_non_empty() -> None:
    with pytest.raises(ValidationError):
        Visibility(audience=Audience.USERS, subjects=("  ",))


def test_public_without_expiry_is_public() -> None:
    policy = Visibility(audience=Audience.PUBLIC)
    assert policy.is_public_at(Times.EDIT)
    assert policy.effective_audience(Times.EDIT) is Audience.PUBLIC


def test_public_expires_at_its_timestamp() -> None:
    policy = Visibility(audience=Audience.PUBLIC, expires_at=Times.EDIT_2)
    assert policy.is_public_at(Times.EDIT)
    assert not policy.is_public_at(Times.EDIT_2)
    assert policy.effective_audience(Times.EDIT_2) is Audience.PRIVATE


def test_organisation_is_not_the_public_audience() -> None:
    policy = Visibility(audience=Audience.ORGANIZATION)
    assert not policy.is_public_at(Times.EDIT)
    assert policy.effective_audience(Times.EDIT) is Audience.ORGANIZATION


def test_shared_audience_is_never_public() -> None:
    policy = Visibility(audience=Audience.GROUPS, subjects=("editors",))
    assert not policy.is_public_at(Times.EDIT)


def test_expiry_must_be_timezone_aware() -> None:
    with pytest.raises(ValidationError):
        Visibility(
            audience=Audience.PUBLIC,
            expires_at=datetime(2026, 12, 21, 9, 0),
        )


def test_expiry_accepts_an_aware_timestamp() -> None:
    policy = Visibility(
        audience=Audience.PUBLIC,
        expires_at=datetime(2026, 12, 21, 9, 0, tzinfo=UTC),
    )
    assert policy.expires_at is not None


def test_the_policy_is_frozen() -> None:
    policy = Visibility()
    with pytest.raises(ValidationError):
        policy.audience = Audience.PUBLIC


def test_an_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Visibility.model_validate({"is_public": True})
