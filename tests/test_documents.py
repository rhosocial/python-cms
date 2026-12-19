# tests/test_documents.py
"""Invariants of documents, locales and translation groups."""

import pytest
from pydantic import ValidationError
from support import Documents, Identifiers, Times

from rhosocial.cms.domain import DocumentStatus, Locale, TranslationSet
from rhosocial.cms.errors import (
    DuplicateLocaleError,
    RevisionConflictError,
    TranslationGroupMismatchError,
)


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("en", "en"),
        ("zh-cn", "zh-CN"),
        ("zh-hans-cn", "zh-Hans-CN"),
        ("es-419", "es-419"),
        ("pt-br", "pt-BR"),
    ],
)
def test_locale_is_normalised(raw: str, canonical: str) -> None:
    assert Locale(raw).root == canonical


@pytest.mark.parametrize("raw", ["x", "en_US", "en-", "-en", "en--US", "1234"])
def test_locale_rejects_invalid_tags(raw: str) -> None:
    with pytest.raises(ValidationError):
        Locale(raw)


def test_locale_renders_as_its_tag() -> None:
    assert str(Locale("zh-cn")) == "zh-CN"


def test_document_without_head_has_zero_revision() -> None:
    document = Documents.draft()
    assert document.head_version_id is None
    assert document.revision == 0
    assert document.status is DocumentStatus.DRAFT


def test_document_rejects_head_with_zero_revision() -> None:
    with pytest.raises(ValidationError):
        Documents.draft(head_version_id=Identifiers.VERSION_1, revision=0)


def test_document_rejects_revision_without_head() -> None:
    with pytest.raises(ValidationError):
        Documents.draft(revision=1)


def test_check_revision_accepts_the_current_value() -> None:
    Documents.draft().check_revision(0)


def test_check_revision_raises_a_conflict() -> None:
    document = Documents.draft()
    with pytest.raises(RevisionConflictError) as caught:
        document.check_revision(3)
    assert caught.value.document_id == document.id
    assert caught.value.expected == 3
    assert caught.value.actual == 0


def test_advance_head_moves_the_pointer_and_bumps_revision() -> None:
    document = Documents.draft()
    updated = document.advance_head(Identifiers.VERSION_1, 0, Times.EDIT)
    assert updated.head_version_id == Identifiers.VERSION_1
    assert updated.revision == 1
    assert updated.updated_at == Times.EDIT
    assert document.head_version_id is None
    assert document.revision == 0


def test_advance_head_rejects_a_stale_revision() -> None:
    document = Documents.draft()
    with pytest.raises(RevisionConflictError):
        document.advance_head(Identifiers.VERSION_1, 1, Times.EDIT)


def test_advance_head_cannot_move_time_backwards() -> None:
    document = Documents.draft(updated_at=Times.EDIT)
    with pytest.raises(ValueError):
        document.advance_head(Identifiers.VERSION_1, 0, Times.START)


def test_document_rejects_inverted_timestamps() -> None:
    with pytest.raises(ValidationError):
        Documents.draft(created_at=Times.EDIT, updated_at=Times.START)


def test_document_rejects_duplicate_tags() -> None:
    with pytest.raises(ValidationError):
        Documents.draft(tags=("cms", "cms"))


def test_translation_set_links_variants() -> None:
    english = Documents.draft()
    chinese = Documents.draft(
        document_id=Identifiers.OTHER_DOCUMENT,
        locale="zh-cn",
        slug="getting-started-zh",
    )
    variants = TranslationSet(
        translation_group=Identifiers.TRANSLATION_GROUP,
        documents=(english, chinese),
    )
    assert variants.for_locale(Locale("en")) == english
    assert variants.for_locale(Locale("zh-CN")) == chinese
    assert variants.for_locale(Locale("fr")) is None


def test_translation_set_rejects_a_duplicate_locale() -> None:
    first = Documents.draft()
    second = Documents.draft(
        document_id=Identifiers.OTHER_DOCUMENT,
        slug="getting-started-copy",
    )
    with pytest.raises(ValidationError):
        TranslationSet(
            translation_group=Identifiers.TRANSLATION_GROUP,
            documents=(first, second),
        )


def test_translation_set_rejects_a_foreign_group() -> None:
    with pytest.raises(ValidationError):
        TranslationSet(
            translation_group=Identifiers.TRANSLATION_GROUP,
            documents=(Documents.draft(translation_group=Identifiers.OTHER_GROUP),),
        )


def test_translation_set_add_returns_a_new_set() -> None:
    variants = TranslationSet(translation_group=Identifiers.TRANSLATION_GROUP)
    chinese = Documents.draft(
        document_id=Identifiers.OTHER_DOCUMENT,
        locale="zh-cn",
        slug="getting-started-zh",
    )
    extended = variants.add(chinese)
    assert len(variants.documents) == 0
    assert extended.for_locale(Locale("zh-CN")) == chinese


def test_translation_set_add_rejects_a_foreign_group() -> None:
    variants = TranslationSet(translation_group=Identifiers.TRANSLATION_GROUP)
    foreign = Documents.draft(translation_group=Identifiers.OTHER_GROUP)
    with pytest.raises(TranslationGroupMismatchError):
        variants.add(foreign)


def test_translation_set_add_rejects_a_duplicate_locale() -> None:
    variants = TranslationSet(
        translation_group=Identifiers.TRANSLATION_GROUP,
        documents=(Documents.draft(),),
    )
    duplicate = Documents.draft(
        document_id=Identifiers.OTHER_DOCUMENT,
        slug="another-slug",
    )
    with pytest.raises(DuplicateLocaleError):
        variants.add(duplicate)


def test_documents_are_frozen() -> None:
    document = Documents.draft()
    with pytest.raises(ValidationError):
        document.title = "Changed"
