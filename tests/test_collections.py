# tests/test_collections.py
"""Collection metadata schemas, their versioning and the collection tree."""

import pytest
from pydantic import ValidationError
from support import Collections, Documents, Identifiers, Times

from rhosocial.cms.domain import (
    Collection,
    CollectionSchema,
    CollectionTree,
    Document,
    MetadataRule,
)
from rhosocial.cms.errors import CollectionNotFoundError, MetadataError, MetadataSchemaError

ARTICLE_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 200},
        "year": {"type": "integer", "minimum": 1900},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "source": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    "required": ["title"],
    "additionalProperties": False,
}


def schema(version: int = 1, definition: dict | None = None) -> CollectionSchema:
    return CollectionSchema(
        definition=definition if definition is not None else ARTICLE_SCHEMA,
        version=version,
    )


class TestMetadataValidation:
    """The JSON Schema subset applied to article metadata."""

    def test_valid_metadata_passes_unchanged(self) -> None:
        metadata = {"title": "Clause 3", "year": 2026, "keywords": ["legal"]}
        assert schema().validate_metadata(metadata) == metadata

    def test_missing_required_property(self) -> None:
        with pytest.raises(MetadataError) as caught:
            schema().validate_metadata({"year": 2026})
        assert caught.value.path == "$"
        assert "title" in caught.value.reason

    def test_wrong_type_names_the_path(self) -> None:
        with pytest.raises(MetadataError) as caught:
            schema().validate_metadata({"title": 5})
        assert caught.value.path == "$.title"

    def test_additional_properties_are_rejected(self) -> None:
        with pytest.raises(MetadataError) as caught:
            schema().validate_metadata({"title": "ok", "extra": True})
        assert caught.value.path == "$.extra"

    def test_numeric_range_is_enforced(self) -> None:
        with pytest.raises(MetadataError) as caught:
            schema().validate_metadata({"title": "ok", "year": 1800})
        assert caught.value.path == "$.year"

    def test_array_items_are_validated(self) -> None:
        with pytest.raises(MetadataError) as caught:
            schema().validate_metadata({"title": "ok", "keywords": ["ok", 3]})
        assert caught.value.path == "$.keywords[1]"

    def test_nested_object_required(self) -> None:
        with pytest.raises(MetadataError) as caught:
            schema().validate_metadata({"title": "ok", "source": {}})
        assert caught.value.path == "$.source"

    def test_an_empty_schema_accepts_anything(self) -> None:
        assert CollectionSchema().validate_metadata({"anything": [1, 2]}) == {"anything": [1, 2]}

    def test_an_unsupported_type_is_refused(self) -> None:
        with pytest.raises(ValueError):
            MetadataRule.from_definition({"type": "date"})


class TestSchemaVersioning:
    """Additive changes bump the version; breaking ones are refused."""

    def test_an_added_optional_property_is_compatible(self) -> None:
        base = schema()
        extended = schema(
            version=2,
            definition={
                **ARTICLE_SCHEMA,
                "properties": {
                    **ARTICLE_SCHEMA["properties"],
                    "doi": {"type": "string"},
                },
            },
        )
        assert extended.is_compatible_with(base)

    def test_next_version_bumps_the_number(self) -> None:
        base = schema()
        extended = base.next_version(
            {
                **ARTICLE_SCHEMA,
                "properties": {**ARTICLE_SCHEMA["properties"], "doi": {"type": "string"}},
            }
        )
        assert extended.version == 2
        assert extended.is_compatible_with(base)

    def test_removing_a_property_is_breaking(self) -> None:
        base = schema()
        broken = schema(
            version=2,
            definition={
                **ARTICLE_SCHEMA,
                "properties": {
                    name: rule
                    for name, rule in ARTICLE_SCHEMA["properties"].items()
                    if name != "year"
                },
            },
        )
        assert not broken.is_compatible_with(base)
        with pytest.raises(MetadataSchemaError):
            base.next_version(broken.definition)

    def test_tightening_an_existing_property_is_breaking(self) -> None:
        base = schema()
        tightened = schema(
            version=2,
            definition={
                **ARTICLE_SCHEMA,
                "properties": {
                    **ARTICLE_SCHEMA["properties"],
                    "title": {"type": "string", "minLength": 5},
                },
            },
        )
        with pytest.raises(MetadataSchemaError):
            base.next_version(tightened.definition)

    def test_a_new_enum_is_breaking(self) -> None:
        base = schema()
        restricted = schema(
            version=2,
            definition={
                **ARTICLE_SCHEMA,
                "properties": {
                    **ARTICLE_SCHEMA["properties"],
                    "title": {"type": "string", "enum": ["only"]},
                },
            },
        )
        with pytest.raises(MetadataSchemaError):
            base.next_version(restricted.definition)

    def test_a_new_required_property_is_breaking(self) -> None:
        base = schema()
        breaking = schema(
            version=2,
            definition={
                **ARTICLE_SCHEMA,
                "properties": {
                    **ARTICLE_SCHEMA["properties"],
                    "doi": {"type": "string"},
                },
                "required": ["title", "doi"],
            },
        )
        with pytest.raises(MetadataSchemaError):
            base.next_version(breaking.definition)

    def test_forbidding_extras_is_breaking(self) -> None:
        base = schema(definition={"type": "object"})
        restrictive = schema(
            version=2,
            definition={"type": "object", "additionalProperties": False},
        )
        with pytest.raises(MetadataSchemaError):
            base.next_version(restrictive.definition)


class TestArticleMetadata:
    """The article records the schema version in force when it was written."""

    def test_metadata_is_stamped_with_the_write_time_version(self) -> None:
        collection = Collections.root(schema_definition=ARTICLE_SCHEMA, schema_version=2)
        document = Documents.draft(collection_id=collection.id)
        updated = document.with_metadata(
            {"title": "Clause"},
            collection.metadata_schema,
            Times.EDIT,
        )
        assert updated.metadata == {"title": "Clause"}
        assert updated.metadata_schema_version == 2
        assert updated.updated_at == Times.EDIT

    def test_a_later_schema_version_does_not_restamp_an_old_article(self) -> None:
        collection = Collections.root(schema_definition=ARTICLE_SCHEMA, schema_version=2)
        document = Documents.draft(collection_id=collection.id).with_metadata(
            {"title": "Clause"},
            collection.metadata_schema,
            Times.EDIT,
        )
        grown = collection.metadata_schema.next_version(
            {
                **ARTICLE_SCHEMA,
                "properties": {**ARTICLE_SCHEMA["properties"], "doi": {"type": "string"}},
            }
        )
        assert grown.version == 3
        assert document.metadata_schema_version == 2

    def test_invalid_metadata_raises_before_any_new_document(self) -> None:
        collection = Collections.root(schema_definition=ARTICLE_SCHEMA)
        document = Documents.draft(collection_id=collection.id)
        with pytest.raises(MetadataError):
            document.with_metadata({"year": 2026}, collection.metadata_schema, Times.EDIT)

    def test_metadata_requires_the_schema_version(self) -> None:
        with pytest.raises(ValidationError):
            Document.model_validate(
                {**Documents.draft().model_dump(), "metadata": {"title": "Clause"}}
            )

    def test_metadata_must_be_json_serialisable(self) -> None:
        with pytest.raises(ValidationError):
            Document.model_validate(
                {
                    **Documents.draft().model_dump(),
                    "metadata": {"bad": object()},
                    "metadata_schema_version": 1,
                }
            )


class TestCollectionTree:
    """Nesting is validated across the whole forest, not per node."""

    def test_path_runs_from_the_root_to_the_leaf(self) -> None:
        root = Collections.root()
        child = Collections.child(root)
        leaf = child.child(
            collection_id=Identifiers.VERSION_1,
            slug="leaf",
            name="Leaf",
            actor="author",
            at=Times.EDIT,
        )
        tree = CollectionTree(collections=(root, child, leaf))
        assert tree.roots() == (root,)
        assert tree.children_of(root.id) == (child,)
        assert [node.slug for node in tree.path(leaf.id)] == ["handbook", "child", "leaf"]

    def test_unknown_collection_has_no_path(self) -> None:
        tree = CollectionTree(collections=(Collections.root(),))
        with pytest.raises(CollectionNotFoundError):
            tree.path(Identifiers.CHILD_COLLECTION)

    def test_a_missing_parent_is_rejected(self) -> None:
        orphan = Collections.child(Collections.root(), collection_id=Identifiers.CHILD_COLLECTION)
        orphan = Collection.model_validate(
            {
                **orphan.model_dump(),
                "parent_id": Identifiers.OTHER_GROUP,
            }
        )
        with pytest.raises(ValidationError):
            CollectionTree(collections=(orphan,))

    def test_a_cycle_is_rejected(self) -> None:
        first = Collections.root()
        second = Collections.child(first)
        first = Collection.model_validate({**first.model_dump(), "parent_id": second.id})
        with pytest.raises(ValidationError):
            CollectionTree(collections=(first, second))

    def test_duplicate_root_slugs_are_rejected(self) -> None:
        first = Collections.root()
        second = Collections.root(collection_id=Identifiers.CHILD_COLLECTION)
        with pytest.raises(ValidationError):
            CollectionTree(collections=(first, second))

    def test_same_slug_under_different_parents_is_allowed(self) -> None:
        root = Collections.root()
        child = Collections.child(root, slug="handbook")
        tree = CollectionTree(collections=(root, child))
        assert len(tree.collections) == 2

    def test_a_collection_cannot_be_its_own_parent(self) -> None:
        with pytest.raises(ValidationError):
            Collection(
                id=Identifiers.COLLECTION,
                parent_id=Identifiers.COLLECTION,
                slug="loop",
                name="Loop",
                created_by="author",
                updated_by="author",
                created_at=Times.START,
                updated_at=Times.START,
            )
