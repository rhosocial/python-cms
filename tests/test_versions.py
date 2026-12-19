# tests/test_versions.py
"""Invariants of immutable version snapshots and the version chain."""

import pytest
from pydantic import ValidationError
from support import Blocks, Documents, Identifiers, Times, Versions

from rhosocial.cms.domain import (
    Document,
    DocumentVersion,
    VersionHistory,
    VersionSource,
)
from rhosocial.cms.errors import VersionChainError, VersionNotFoundError


@pytest.fixture()
def document() -> Document:
    return Documents.draft()


@pytest.fixture()
def first(document: Document) -> DocumentVersion:
    return Versions.first(document=document)


@pytest.fixture()
def history(document: Document, first: DocumentVersion) -> VersionHistory:
    return VersionHistory(document_id=document.id, versions=(first,))


def test_version_is_frozen(first: DocumentVersion) -> None:
    with pytest.raises(ValidationError):
        first.title = "Changed"


def test_first_version_cannot_have_a_base(first: DocumentVersion) -> None:
    with pytest.raises(ValidationError):
        DocumentVersion.model_validate(
            {**first.model_dump(), "base_version_id": str(Identifiers.VERSION_2)}
        )


def test_later_version_requires_a_base(first: DocumentVersion) -> None:
    with pytest.raises(ValidationError):
        DocumentVersion.model_validate({**first.model_dump(), "version_no": 2})


def test_version_cannot_be_its_own_base(first: DocumentVersion) -> None:
    with pytest.raises(ValidationError):
        DocumentVersion.model_validate(
            {
                **first.model_dump(),
                "version_no": 2,
                "base_version_id": str(first.id),
            }
        )


def test_suggestion_source_requires_a_suggestion_id(first: DocumentVersion) -> None:
    with pytest.raises(ValidationError):
        DocumentVersion.model_validate(
            {**first.model_dump(), "source": VersionSource.SUGGESTION.value}
        )


def test_suggestion_id_requires_the_suggestion_source(first: DocumentVersion) -> None:
    with pytest.raises(ValidationError):
        DocumentVersion.model_validate(
            {**first.model_dump(), "suggestion_id": str(Identifiers.SUGGESTION)}
        )


def test_suggestion_source_with_an_id_is_valid(first: DocumentVersion) -> None:
    version = DocumentVersion.model_validate(
        {
            **first.model_dump(),
            "source": VersionSource.SUGGESTION.value,
            "suggestion_id": str(Identifiers.SUGGESTION),
        }
    )
    assert version.source is VersionSource.SUGGESTION


def test_history_requires_contiguous_numbers(
    document: Document,
    history: VersionHistory,
) -> None:
    second = Versions.next(
        document=document,
        history=history,
        version_id=Identifiers.VERSION_2,
        base_version_id=Identifiers.VERSION_1,
    )
    third = DocumentVersion.model_validate(
        {**second.model_dump(), "version_no": 3, "id": str(Identifiers.VERSION_3)}
    )
    with pytest.raises(ValidationError):
        VersionHistory(
            document_id=document.id,
            versions=(history.versions[0], third),
        )


def test_history_rejects_duplicate_version_ids(
    document: Document,
    history: VersionHistory,
) -> None:
    second = Versions.next(
        document=document,
        history=history,
        version_id=Identifiers.VERSION_2,
        base_version_id=Identifiers.VERSION_1,
    )
    extended = history.append(second)
    duplicate = Versions.next(
        document=document,
        history=extended,
        version_id=Identifiers.VERSION_2,
        base_version_id=Identifiers.VERSION_1,
    )
    with pytest.raises(ValidationError):
        VersionHistory(
            document_id=document.id,
            versions=(*extended.versions, duplicate),
        )


def test_history_rejects_a_foreign_document(history: VersionHistory) -> None:
    foreign = DocumentVersion.model_validate(
        {
            **history.versions[0].model_dump(),
            "document_id": str(Identifiers.OTHER_DOCUMENT),
        }
    )
    with pytest.raises(ValidationError):
        VersionHistory(
            document_id=Identifiers.DOCUMENT,
            versions=(foreign,),
        )


def test_history_rejects_a_base_that_is_not_earlier(
    document: Document,
    history: VersionHistory,
) -> None:
    second = Versions.next(
        document=document,
        history=history,
        version_id=Identifiers.VERSION_2,
        base_version_id=Identifiers.SUGGESTION,
    )
    with pytest.raises(ValidationError):
        VersionHistory(
            document_id=document.id,
            versions=(history.versions[0], second),
        )


def test_history_accessors(history: VersionHistory) -> None:
    assert len(history) == 1
    assert history.next_version_no() == 2
    assert history.latest() == history.versions[0]
    assert history.get(Identifiers.VERSION_1) == history.versions[0]


def test_history_get_rejects_an_unknown_version(history: VersionHistory) -> None:
    with pytest.raises(VersionNotFoundError):
        history.get(Identifiers.VERSION_3)


def test_history_append_returns_a_new_history(
    document: Document,
    history: VersionHistory,
) -> None:
    second = Versions.next(
        document=document,
        history=history,
        version_id=Identifiers.VERSION_2,
        base_version_id=Identifiers.VERSION_1,
    )
    extended = history.append(second)
    assert len(extended) == 2
    assert len(history) == 1
    assert extended.latest() == second


def test_history_append_rejects_a_wrong_number(
    document: Document,
    history: VersionHistory,
) -> None:
    second = Versions.next(
        document=document,
        history=history,
        version_id=Identifiers.VERSION_2,
        base_version_id=Identifiers.VERSION_1,
    )
    wrong = DocumentVersion.model_validate({**second.model_dump(), "version_no": 3})
    with pytest.raises(VersionChainError):
        history.append(wrong)


def test_history_append_rejects_a_foreign_document(
    document: Document,
    history: VersionHistory,
) -> None:
    foreign = DocumentVersion.model_validate(
        {
            **history.versions[0].model_dump(),
            "id": str(Identifiers.VERSION_2),
            "document_id": str(Identifiers.OTHER_DOCUMENT),
            "version_no": 2,
            "base_version_id": str(Identifiers.VERSION_1),
        }
    )
    with pytest.raises(VersionChainError):
        history.append(foreign)


def test_history_append_rejects_a_duplicate_id(
    document: Document,
    history: VersionHistory,
) -> None:
    second = Versions.next(
        document=document,
        history=history,
        version_id=Identifiers.VERSION_2,
        base_version_id=Identifiers.VERSION_1,
    )
    extended = history.append(second)
    duplicate = Versions.next(
        document=document,
        history=extended,
        version_id=Identifiers.VERSION_2,
        base_version_id=Identifiers.VERSION_1,
    )
    with pytest.raises(VersionChainError):
        extended.append(duplicate)


def test_successor_builds_the_first_version(document: Document) -> None:
    version = DocumentVersion.successor(
        document=document,
        version_no=1,
        blocks=Blocks.single(),
        title=document.title,
        summary=None,
        note=None,
        source=VersionSource.EDIT,
        base_version_id=None,
        suggestion_id=None,
        actor="author",
        at=Times.EDIT,
    )
    assert version.document_id == document.id
    assert version.id != document.id
    assert version.version_no == 1
    assert version.base_version_id is None
    assert version.created_at == Times.EDIT


def test_successor_requires_a_base_after_the_first(document: Document) -> None:
    with pytest.raises(ValidationError):
        DocumentVersion.successor(
            document=document,
            version_no=2,
            blocks=Blocks.single(),
            title=document.title,
            summary=None,
            note=None,
            source=VersionSource.EDIT,
            base_version_id=None,
            suggestion_id=None,
            actor="author",
            at=Times.EDIT,
        )
