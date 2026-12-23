# tests/test_content_rows.py
"""Domain/row mapping and V projections of the content-core tables.

No database: the mapper is exercised in both directions and every view is
projected from a real domain value.
"""

import pytest
from pydantic import ValidationError
from support import (
    Blocks,
    Collections,
    Documents,
    Drafts,
    Editors,
    Identifiers,
    Publications,
    Tags,
    Times,
)

from rhosocial.cms.domain import (
    Audience,
    DocumentEditor,
    PublicArticle,
    Visibility,
)
from rhosocial.cms.inputs import (
    CollectionCreateInput,
    DocumentMetadataInput,
    DraftAutosaveInput,
    PublishInput,
    UnpublishInput,
)
from rhosocial.cms.models import DraftModel
from rhosocial.cms.repositories import DocumentRowMapper
from rhosocial.cms.views import (
    CollectionView,
    DocumentView,
    DraftView,
    PublicArticleView,
    PublicationView,
)

ARTICLE_SCHEMA: dict = {
    "type": "object",
    "properties": {"title": {"type": "string"}},
    "required": ["title"],
}


def documented() -> tuple:
    collection = Collections.root(schema_definition=ARTICLE_SCHEMA, schema_version=3)
    document = Documents.draft(collection_id=collection.id).with_metadata(
        {"title": "Clause 3"},
        collection.metadata_schema,
        Times.EDIT,
    )
    return collection, document


class TestRowMapping:
    """Both directions of every domain/row pair, without a database."""

    def test_collection_round_trip(self) -> None:
        collection = Collections.root(
            schema_definition=ARTICLE_SCHEMA,
            schema_version=2,
            visibility=Visibility(audience=Audience.ORGANIZATION),
        )
        row = DocumentRowMapper.from_collection(collection)
        assert row.schema_name() is None
        assert row.table_name() == "collections"
        assert row.schema_version == 2
        assert DocumentRowMapper.to_collection(row) == collection

    def test_tag_round_trip(self) -> None:
        tag = Tags.make()
        row = DocumentRowMapper.from_tag(tag)
        assert row.table_name() == "tags"
        assert row.normalized_name == "cms"
        assert DocumentRowMapper.to_tag(row) == tag

    def test_tag_assignment_round_trip(self) -> None:
        assignment = Tags.assignment()
        row = DocumentRowMapper.from_tag_assignment(assignment)
        assert row.table_name() == "document_tags"
        assert DocumentRowMapper.to_tag_assignment(row) == assignment

    def test_draft_round_trip(self) -> None:
        editor = Editors.with_versions(1)
        draft = Drafts.from_version(editor.history.versions[0])
        row = DocumentRowMapper.from_draft(draft)
        assert row.table_name() == "drafts"
        assert DraftModel.primary_key() == "document_id"
        assert DocumentRowMapper.to_draft(row) == draft

    def test_publication_round_trip(self) -> None:
        publication = Publications.publish(Editors.with_versions(1))
        row = DocumentRowMapper.from_publication(publication)
        assert row.table_name() == "publications"
        assert DocumentRowMapper.to_publication(row) == publication

    def test_document_round_trip_carries_article_metadata(self) -> None:
        collection, document = documented()
        row = DocumentRowMapper.from_document(document)
        assert row.collection_id == collection.id
        assert row.metadata == {"title": "Clause 3"}
        assert row.metadata_schema_version == 3
        assert row.visibility == {
            "audience": "private",
            "subjects": [],
            "expires_at": None,
        }
        assert DocumentRowMapper.to_document(row) == document


class TestViews:
    """V projections expose the new fields without leaking row shapes."""

    def test_document_view_projects_language_and_metadata(self) -> None:
        collection, document = documented()
        view = DocumentView.from_document(document)
        assert view.locale == "en"
        assert view.language == "en"
        assert view.collection_id == collection.id
        assert view.metadata == {"title": "Clause 3"}
        assert view.metadata_schema_version == 3
        assert view.visibility.audience is Audience.PRIVATE

    def test_collection_view_projects_the_schema(self) -> None:
        collection = Collections.root(schema_definition=ARTICLE_SCHEMA, schema_version=4)
        view = CollectionView.from_collection(collection)
        assert view.metadata_schema == ARTICLE_SCHEMA
        assert view.schema_version == 4
        assert view.parent_id is None

    def test_draft_view_is_an_autosave(self) -> None:
        editor = Editors.with_versions(1)
        draft = Drafts.from_version(editor.history.versions[0])
        view = DraftView.from_draft(draft)
        assert view.document_id == editor.document.id
        assert view.base_version_id == editor.history.versions[0].id
        assert view.revision == 0

    def test_publication_view_projects_the_pointer(self) -> None:
        publication = Publications.publish(Editors.with_versions(1))
        view = PublicationView.from_publication(publication)
        assert view.version_id == publication.version_id
        assert view.channel == "web"
        assert view.active

    def test_public_article_view_requires_the_public_projection(self) -> None:
        editor = Editors.with_versions(1)
        editor = DocumentEditor(
            document=editor.document.with_visibility(
                Visibility(audience=Audience.PUBLIC),
                Times.EDIT_3,
            ),
            history=editor.history,
        )
        version = editor.history.versions[0]
        publication = Publications.publish(editor, version_id=version.id)
        article = PublicArticle.project(
            document=editor.document,
            version=version,
            publication=publication,
        )
        assert article is not None
        view = PublicArticleView.from_public_article(article)
        assert view.document.id == editor.document.id
        assert view.publication.version_id == version.id


class TestInputs:
    """Typed inputs validate in the model and never name the caller."""

    def test_collection_create_input_defaults(self) -> None:
        request = CollectionCreateInput(slug="handbook", name="Handbook")
        assert request.parent_id is None
        assert request.schema_version == 1
        assert request.visibility.audience is Audience.PRIVATE

    def test_collection_create_input_rejects_an_invalid_slug(self) -> None:
        with pytest.raises(ValidationError):
            CollectionCreateInput(slug="Not A Slug", name="Handbook")

    def test_publish_input_defaults_to_the_web_channel(self) -> None:
        request = PublishInput(
            document_id=Identifiers.DOCUMENT,
            version_id=Identifiers.VERSION_1,
        )
        assert request.channel == "web"

    def test_unpublish_input_rejects_a_bad_channel(self) -> None:
        with pytest.raises(ValidationError):
            UnpublishInput(document_id=Identifiers.DOCUMENT, channel="Not A Channel")

    def test_draft_autosave_input_carries_typed_blocks(self) -> None:
        request = DraftAutosaveInput(
            document_id=Identifiers.DOCUMENT,
            title="Getting started",
            blocks=Blocks.single(),
        )
        assert request.blocks.root[0].type == "paragraph"

    def test_no_input_names_the_caller(self) -> None:
        for model in (
            CollectionCreateInput,
            DocumentMetadataInput,
            DraftAutosaveInput,
            PublishInput,
            UnpublishInput,
        ):
            assert "user_id" not in model.model_fields
            assert "tenant_id" not in model.model_fields
