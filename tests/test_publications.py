# tests/test_publications.py
"""Publication pointers: chosen versions, immutability under edits, projections."""

import pytest
from pydantic import ValidationError
from support import Blocks, Documents, Editors, Identifiers, Publications, Times, Versions

from rhosocial.cms.domain import (
    Audience,
    DocumentEditor,
    PublicArticle,
    Publication,
    Visibility,
)
from rhosocial.cms.errors import (
    PublicationNotFoundError,
    PublicationStateError,
    VersionNotFoundError,
)
from rhosocial.cms.repositories import InMemoryPublicationRepository


def public_editor(editor: DocumentEditor) -> DocumentEditor:
    """The same history with a public visibility policy."""
    document = editor.document.with_visibility(
        Visibility(audience=Audience.PUBLIC),
        Times.EDIT_3,
    )
    return DocumentEditor(document=document, history=editor.history)


class TestPublicationPointer:
    """Publishing binds a chosen immutable version and moves nothing else."""

    def test_publish_points_at_the_chosen_version(self) -> None:
        editor = Editors.with_versions(2)
        first = editor.history.versions[0]
        publication = Publications.publish(editor, version_id=first.id)
        assert publication.document_id == editor.document.id
        assert publication.version_id == first.id
        assert publication.channel == "web"
        assert publication.active
        assert publication.deactivated_at is None

    def test_publish_does_not_move_the_head(self) -> None:
        editor = Editors.with_versions(2)
        head_before = editor.document.head_version_id
        revision_before = editor.document.revision
        Publications.publish(editor, version_id=editor.history.versions[0].id)
        assert editor.document.head_version_id == head_before
        assert editor.document.revision == revision_before

    def test_publish_rejects_a_version_of_another_document(self) -> None:
        editor = Editors.with_versions(1)
        foreign = Versions.first(document=Documents.draft(document_id=Identifiers.OTHER_DOCUMENT))
        with pytest.raises(VersionNotFoundError):
            Publication.publish(
                editor,
                foreign.id,
                channel="web",
                actor="publisher",
                at=Times.EDIT_3,
            )

    def test_editing_after_publish_never_moves_the_pointer(self) -> None:
        editor = Editors.with_versions(1)
        publication = Publications.publish(editor, version_id=editor.history.versions[0].id)
        result = editor.save(
            expected_revision=editor.document.revision,
            blocks=Blocks.single("Edited after publishing."),
            title=editor.document.title,
            actor="author",
            at=Times.EDIT_4,
        )
        assert result.document.head_version_id != publication.version_id
        assert publication.version_id == editor.history.versions[0].id
        assert publication.published_at == Times.EDIT_3
        assert publication.active

    def test_the_pointer_is_frozen(self) -> None:
        publication = Publications.publish(Editors.with_versions(1))
        with pytest.raises(ValidationError):
            publication.version_id = Identifiers.VERSION_3

    def test_deactivate_marks_the_pointer_inactive(self) -> None:
        publication = Publications.publish(Editors.with_versions(1))
        inactive = publication.deactivate(actor="publisher", at=Times.EDIT_4)
        assert not inactive.active
        assert inactive.deactivated_at == Times.EDIT_4
        assert inactive.deactivated_by == "publisher"
        assert inactive.version_id == publication.version_id
        assert publication.active

    def test_deactivate_twice_is_refused(self) -> None:
        inactive = Publications.publish(Editors.with_versions(1)).deactivate(
            actor="publisher",
            at=Times.EDIT_4,
        )
        with pytest.raises(PublicationStateError):
            inactive.deactivate(actor="publisher", at=Times.EDIT_4)

    def test_deactivate_cannot_precede_publish(self) -> None:
        publication = Publications.publish(Editors.with_versions(1))
        with pytest.raises(ValueError):
            publication.deactivate(actor="publisher", at=Times.START)


class TestPublicProjection:
    """Only a public document with an active pointer feeds the projection."""

    def test_public_and_active_projects(self) -> None:
        editor = public_editor(Editors.with_versions(1))
        version = editor.history.versions[0]
        publication = Publications.publish(editor, version_id=version.id)
        article = PublicArticle.project(
            document=editor.document,
            version=version,
            publication=publication,
        )
        assert article is not None
        assert article.version.id == version.id
        assert article.publication.id == publication.id

    def test_a_shared_audience_is_not_projected(self) -> None:
        editor = Editors.with_versions(1)
        editor = DocumentEditor(
            document=editor.document.with_visibility(
                Visibility(audience=Audience.GROUPS, subjects=("editors",)),
                Times.EDIT_3,
            ),
            history=editor.history,
        )
        version = editor.history.versions[0]
        publication = Publications.publish(editor, version_id=version.id)
        assert (
            PublicArticle.project(
                document=editor.document,
                version=version,
                publication=publication,
            )
            is None
        )

    def test_an_expired_public_policy_is_not_projected(self) -> None:
        editor = public_editor(Editors.with_versions(1))
        document = editor.document.with_visibility(
            Visibility(audience=Audience.PUBLIC, expires_at=Times.EDIT_4),
            Times.EDIT_4,
        )
        version = editor.history.versions[0]
        publication = Publications.publish(editor, version_id=version.id)
        assert (
            PublicArticle.project(
                document=document,
                version=version,
                publication=publication,
                at=Times.EDIT_4,
            )
            is None
        )

    def test_an_inactive_pointer_is_not_projected(self) -> None:
        editor = public_editor(Editors.with_versions(1))
        version = editor.history.versions[0]
        publication = Publications.publish(editor, version_id=version.id).deactivate(
            actor="publisher",
            at=Times.EDIT_4,
        )
        assert (
            PublicArticle.project(
                document=editor.document,
                version=version,
                publication=publication,
            )
            is None
        )

    def test_a_foreign_version_is_not_projected(self) -> None:
        editor = public_editor(Editors.with_versions(1))
        version = editor.history.versions[0]
        publication = Publications.publish(editor, version_id=version.id)
        foreign = Versions.first(document=Documents.draft(document_id=Identifiers.OTHER_DOCUMENT))
        assert (
            PublicArticle.project(
                document=editor.document,
                version=foreign,
                publication=publication,
            )
            is None
        )


class TestPublicationRepository:
    """The in-memory port enforces the same pointer rules as the index."""

    async def test_republish_moves_the_pointer_and_keeps_history(self) -> None:
        editor = Editors.with_versions(2)
        first, second = editor.history.versions
        repository = InMemoryPublicationRepository(editors=[editor])
        pointer = Publications.publish(editor, version_id=first.id)
        await repository.publish(pointer)
        moved = Publications.publish(editor, version_id=second.id, at=Times.EDIT_4)
        await repository.publish(moved)
        assert await repository.get_active(editor.document.id, "web") == moved
        history = await repository.history(editor.document.id)
        assert len(history) == 2
        assert history[0].version_id == first.id
        assert history[0].active is False
        assert history[1] == moved

    async def test_unpublish_deactivates_and_keeps_versions(self) -> None:
        editor = Editors.with_versions(2)
        history_before = editor.history
        repository = InMemoryPublicationRepository(editors=[editor])
        await repository.publish(Publications.publish(editor))
        inactive = await repository.unpublish(
            editor.document.id,
            "web",
            actor="publisher",
            at=Times.EDIT_4,
        )
        assert not inactive.active
        assert await repository.get_active(editor.document.id, "web") is None
        assert editor.history == history_before
        assert len(editor.history) == 2

    async def test_unpublish_without_a_pointer_is_an_error(self) -> None:
        editor = Editors.with_versions(1)
        repository = InMemoryPublicationRepository(editors=[editor])
        with pytest.raises(PublicationNotFoundError):
            await repository.unpublish(
                editor.document.id,
                "web",
                actor="publisher",
                at=Times.EDIT_4,
            )

    async def test_private_document_is_not_projected_even_when_active(self) -> None:
        editor = Editors.with_versions(1)
        repository = InMemoryPublicationRepository(editors=[editor])
        await repository.publish(Publications.publish(editor))
        assert await repository.public_article(editor.document.id, "web") is None

    async def test_public_active_document_is_projected(self) -> None:
        editor = public_editor(Editors.with_versions(1))
        repository = InMemoryPublicationRepository(editors=[editor])
        pointer = Publications.publish(editor)
        await repository.publish(pointer)
        article = await repository.public_article(editor.document.id, "web")
        assert article is not None
        assert article.publication.id == pointer.id

    async def test_editing_does_not_move_the_stored_pointer(self) -> None:
        editor = Editors.with_versions(1)
        repository = InMemoryPublicationRepository(editors=[editor])
        pointer = Publications.publish(editor)
        await repository.publish(pointer)
        editor.save(
            expected_revision=editor.document.revision,
            blocks=Blocks.single("More work."),
            title=editor.document.title,
            actor="author",
            at=Times.EDIT_4,
        )
        assert await repository.get_active(editor.document.id, "web") == pointer
