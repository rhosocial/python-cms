# tests/test_collections.py
"""Collection metadata schemas, versioning, the tree and the compilation aggregate."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from support import Collections, Documents, Identifiers, Times

from rhosocial.cms.domain import (
    Collection,
    CollectionAggregate,
    CollectionMember,
    CollectionRole,
    CollectionSchema,
    CollectionTree,
    Document,
    MetadataRule,
)
from rhosocial.cms.domain.rendering import MediaMode, NumberingScope
from rhosocial.cms.errors import (
    CollectionMemberError,
    CollectionMemberLimitError,
    CollectionMemberNotFoundError,
    CollectionNotFoundError,
    CollectionPositionError,
    CollectionRoleConflictError,
    DuplicateCollectionMemberError,
    MetadataError,
    MetadataSchemaError,
    NestedCollectionError,
    UnpinnedCollectionMemberError,
)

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


def collection(**overrides: object) -> Collection:
    """A valid root collection; overrides replace one field at a time."""
    values: dict[str, Any] = {
        "id": Identifiers.COLLECTION,
        "slug": "handbook",
        "name": "Handbook",
        "created_by": "author",
        "updated_by": "author",
        "created_at": Times.START,
        "updated_at": Times.START,
    }
    values.update(overrides)
    return Collection(**values)


def member(
    document_id: UUID = Identifiers.DOCUMENT,
    position: int = 0,
    **overrides: object,
) -> CollectionMember:
    """A valid member of the standard collection."""
    values: dict[str, Any] = {
        "collection_id": Identifiers.COLLECTION,
        "document_id": document_id,
        "position": position,
    }
    values.update(overrides)
    return CollectionMember(**values)


class TestCollectionSettings:
    """The compilation defaults a collection carries (D7)."""

    def test_defaults(self) -> None:
        item = collection()
        assert item.numbering_scope is NumberingScope.COLLECTION
        assert item.toc_depth == 0
        assert item.default_media_mode is MediaMode.LINKED

    def test_title_is_the_stored_display_name(self) -> None:
        assert collection(name="Field guide").title == "Field guide"

    def test_toc_depth_is_bounded(self) -> None:
        assert collection(toc_depth=Collection.MAX_TOC_DEPTH).toc_depth == 6
        with pytest.raises(ValidationError):
            collection(toc_depth=Collection.MAX_TOC_DEPTH + 1)
        with pytest.raises(ValidationError):
            collection(toc_depth=-1)

    def test_numbering_scope_is_the_render_vocabulary(self) -> None:
        assert collection(numbering_scope="document").numbering_scope is NumberingScope.DOCUMENT
        with pytest.raises(ValidationError):
            collection(numbering_scope="chapter")

    def test_media_mode_is_validated(self) -> None:
        assert collection(default_media_mode="omit").default_media_mode is MediaMode.OMIT
        with pytest.raises(ValidationError):
            collection(default_media_mode="embedded")


class TestCollectionMember:
    """One member value: defaults, bounds and frozen transitions."""

    def test_defaults(self) -> None:
        item = member()
        assert item.role is CollectionRole.CHAPTER
        assert item.pinned_version_id is None
        assert item.excluded is False

    def test_negative_position_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            member(position=-1)

    def test_the_pin_is_a_uuid_or_absent(self) -> None:
        assert member(pinned_version_id=str(Identifiers.VERSION_1)).pinned_version_id == (
            Identifiers.VERSION_1
        )
        with pytest.raises(ValidationError):
            member(pinned_version_id="head")
        with pytest.raises(ValidationError):
            member(pinned_version_id="not-a-uuid")

    def test_roles_are_the_declared_vocabulary(self) -> None:
        assert {role.value for role in CollectionRole} == {
            "cover",
            "front_matter",
            "chapter",
            "appendix",
            "references",
            "back_matter",
            "custom",
        }
        with pytest.raises(ValidationError):
            member(role="prologue")

    def test_transitions_return_new_values(self) -> None:
        item = member()
        pinned = item.pinned_to(Identifiers.VERSION_1).as_role(CollectionRole.APPENDIX).at(3)
        assert item.position == 0 and item.pinned_version_id is None
        assert pinned.position == 3
        assert pinned.role is CollectionRole.APPENDIX
        assert pinned.pinned_version_id == Identifiers.VERSION_1

    def test_singleton_roles_are_declared(self) -> None:
        singletons = {role for role in CollectionRole if role.is_singleton}
        assert singletons == {
            CollectionRole.COVER,
            CollectionRole.FRONT_MATTER,
            CollectionRole.REFERENCES,
            CollectionRole.BACK_MATTER,
        }

    def test_role_rank_follows_the_declared_order(self) -> None:
        ranks = [role.rank for role in CollectionRole]
        assert ranks == list(range(len(CollectionRole)))
        assert CollectionRole.COVER.rank < CollectionRole.CHAPTER.rank


class TestCollectionAggregate:
    """Cross-member invariants: uniqueness, contiguity, bound and roles."""

    def test_positions_must_be_contiguous(self) -> None:
        with pytest.raises(CollectionPositionError):
            CollectionAggregate(
                collection=collection(),
                members=(member(position=0), member(Identifiers.OTHER_DOCUMENT, position=2)),
            )

    def test_duplicate_document_is_rejected(self) -> None:
        with pytest.raises(DuplicateCollectionMemberError):
            CollectionAggregate(
                collection=collection(),
                members=(member(position=0), member(position=1)),
            )

    def test_member_of_another_collection_is_rejected(self) -> None:
        with pytest.raises(CollectionMemberError):
            CollectionAggregate(
                collection=collection(),
                members=(member(collection_id=Identifiers.CHILD_COLLECTION),),
            )

    def test_singleton_role_repeats(self) -> None:
        with pytest.raises(CollectionRoleConflictError):
            CollectionAggregate(
                collection=collection(),
                members=(
                    member(Identifiers.DOCUMENT, 0, role=CollectionRole.COVER),
                    member(Identifiers.OTHER_DOCUMENT, 1, role=CollectionRole.COVER),
                ),
            )

    def test_members_are_bounded(self) -> None:
        members = tuple(member(uuid4(), position) for position in range(Collection.MAX_MEMBERS + 1))
        with pytest.raises(CollectionMemberLimitError):
            CollectionAggregate(collection=collection(), members=members)

    def test_the_bound_itself_is_accepted(self) -> None:
        members = tuple(member(uuid4(), position) for position in range(Collection.MAX_MEMBERS))
        aggregate = CollectionAggregate(collection=collection(), members=members)
        assert len(aggregate.members) == Collection.MAX_MEMBERS

    def test_insert_renumbers_later_members(self) -> None:
        aggregate = CollectionAggregate(
            collection=collection(),
            members=(member(Identifiers.DOCUMENT, 0), member(Identifiers.OTHER_DOCUMENT, 1)),
        )
        added = aggregate.inserted(member(Identifiers.VERSION_1), 0)
        assert [item.document_id for item in added.ordered()] == [
            Identifiers.VERSION_1,
            Identifiers.DOCUMENT,
            Identifiers.OTHER_DOCUMENT,
        ]
        assert [item.position for item in added.ordered()] == [0, 1, 2]

    def test_removal_closes_the_gap(self) -> None:
        aggregate = CollectionAggregate(
            collection=collection(),
            members=(member(Identifiers.DOCUMENT, 0), member(Identifiers.OTHER_DOCUMENT, 1)),
        )
        remaining = aggregate.removed(Identifiers.DOCUMENT)
        assert [item.position for item in remaining.members] == [0]
        assert remaining.members[0].document_id == Identifiers.OTHER_DOCUMENT

    def test_removing_an_unknown_member_names_it(self) -> None:
        with pytest.raises(CollectionMemberNotFoundError):
            CollectionAggregate(collection=collection()).removed(Identifiers.DOCUMENT)

    def test_reorder_requires_a_permutation(self) -> None:
        aggregate = CollectionAggregate(
            collection=collection(),
            members=(member(Identifiers.DOCUMENT, 0), member(Identifiers.OTHER_DOCUMENT, 1)),
        )
        swapped = aggregate.reordered([Identifiers.OTHER_DOCUMENT, Identifiers.DOCUMENT])
        assert [item.document_id for item in swapped.ordered()] == [
            Identifiers.OTHER_DOCUMENT,
            Identifiers.DOCUMENT,
        ]
        with pytest.raises(CollectionPositionError):
            aggregate.reordered([Identifiers.DOCUMENT])
        with pytest.raises(CollectionPositionError):
            aggregate.reordered([Identifiers.DOCUMENT, Identifiers.DOCUMENT])

    def test_a_collection_member_is_refused(self) -> None:
        aggregate = CollectionAggregate(
            collection=collection(),
            members=(member(Identifiers.CHILD_COLLECTION, 0),),
        )
        with pytest.raises(NestedCollectionError):
            aggregate.check_not_nested([Identifiers.COLLECTION, Identifiers.CHILD_COLLECTION])
        aggregate.check_not_nested([Identifiers.COLLECTION])


class TestCompilationManifest:
    """A compilation is ordered pinned versions, deterministic and immutable."""

    @staticmethod
    def aggregate() -> CollectionAggregate:
        return CollectionAggregate(
            collection=collection(toc_depth=3),
            members=(
                member(
                    Identifiers.DOCUMENT,
                    0,
                    role=CollectionRole.COVER,
                    pinned_version_id=Identifiers.VERSION_1,
                ),
                member(
                    Identifiers.OTHER_DOCUMENT,
                    1,
                    pinned_version_id=Identifiers.VERSION_2,
                ),
            ),
        )

    def test_entries_are_the_ordered_pinned_versions(self) -> None:
        manifest = self.aggregate().compilation()
        assert manifest.document_ids() == (Identifiers.DOCUMENT, Identifiers.OTHER_DOCUMENT)
        assert [entry.version_id for entry in manifest.entries] == [
            Identifiers.VERSION_1,
            Identifiers.VERSION_2,
        ]
        assert manifest.toc_depth == 3
        assert manifest.numbering_scope is NumberingScope.COLLECTION

    def test_equal_inputs_give_equal_manifests(self) -> None:
        first = self.aggregate().compilation()
        second = self.aggregate().compilation()
        assert first == second
        assert first.digest == second.digest
        assert first.compilation_id == second.compilation_id

    def test_a_changed_pin_changes_the_digest(self) -> None:
        aggregate = self.aggregate()
        changed = aggregate.replaced(
            aggregate.find(Identifiers.OTHER_DOCUMENT).pinned_to(Identifiers.VERSION_3)
        )
        assert changed.compilation().digest != aggregate.compilation().digest

    def test_an_unpinned_included_member_is_refused(self) -> None:
        aggregate = self.aggregate()
        unpinned = aggregate.replaced(aggregate.find(Identifiers.DOCUMENT).pinned_to(None))
        with pytest.raises(UnpinnedCollectionMemberError) as caught:
            unpinned.compilation()
        assert caught.value.document_id == Identifiers.DOCUMENT

    def test_excluded_members_are_skipped(self) -> None:
        aggregate = self.aggregate()
        excluded = aggregate.replaced(
            aggregate.find(Identifiers.DOCUMENT).with_exclusion(True).pinned_to(None)
        )
        manifest = excluded.compilation()
        assert manifest.document_ids() == (Identifiers.OTHER_DOCUMENT,)
        assert manifest.entries[0].position == 1

    def test_role_sequence_keeps_member_order(self) -> None:
        aggregate = CollectionAggregate(
            collection=collection(),
            members=(
                member(
                    Identifiers.DOCUMENT,
                    0,
                    role=CollectionRole.APPENDIX,
                    pinned_version_id=Identifiers.VERSION_1,
                ),
                member(
                    Identifiers.OTHER_DOCUMENT,
                    1,
                    role=CollectionRole.COVER,
                    pinned_version_id=Identifiers.VERSION_2,
                ),
            ),
        )
        assert aggregate.compilation().roles() == (
            CollectionRole.APPENDIX,
            CollectionRole.COVER,
        )

    def test_the_manifest_is_frozen(self) -> None:
        manifest = self.aggregate().compilation()
        with pytest.raises(ValidationError):
            manifest.toc_depth = 1
