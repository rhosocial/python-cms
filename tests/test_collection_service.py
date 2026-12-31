# tests/test_collection_service.py
"""The collection composition service: settings, members and compilation.

Everything runs against in-memory ports (no database) plus one SQLite-backed
round trip of the real ActiveRecord repositories. The clock is fixed, so the
timestamps a flow writes are exact values.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect
from sqlite_support import SqliteEnvironment
from support import Documents, Identifiers, Times, Versions

from rhosocial.cms.domain import (
    Collection,
    CollectionMember,
    CollectionRole,
    DocumentEditor,
    VersionHistory,
)
from rhosocial.cms.domain.rendering import MediaMode, NumberingScope
from rhosocial.cms.errors import (
    CollectionMemberNotFoundError,
    CollectionNotFoundError,
    CollectionRoleConflictError,
    CollectionSlugConflictError,
    DocumentNotFoundError,
    DuplicateCollectionMemberError,
    NestedCollectionError,
    UnpinnedCollectionMemberError,
    VersionNotFoundError,
)
from rhosocial.cms.models.impl.postgres.schema import CmsSchema
from rhosocial.cms.repositories import (
    ActiveRecordCollectionMemberRepository,
    ActiveRecordCollectionRepository,
    DocumentDetail,
    InMemoryCollectionMemberRepository,
    InMemoryCollectionRepository,
    InMemoryDocumentRepository,
)
from rhosocial.cms.services import (
    CollectionChanges,
    CollectionCompositionService,
    CollectionSettings,
    FixedClock,
    MemberAddition,
)
from rhosocial.cms.tables import ALL_TABLES

SETTINGS = CollectionSettings(slug="handbook", title="Handbook")


class Fixture:
    """One service over in-memory ports, with two documents to compose."""

    def __init__(self) -> None:
        first = Documents.draft(
            document_id=Identifiers.DOCUMENT,
            head_version_id=Identifiers.VERSION_1,
            revision=1,
        )
        second = Documents.draft(
            document_id=Identifiers.OTHER_DOCUMENT,
            slug="other",
            translation_group=Identifiers.OTHER_GROUP,
            head_version_id=Identifiers.VERSION_2,
            revision=1,
        )
        first_version = Versions.first(document=first, version_id=Identifiers.VERSION_1)
        second_version = Versions.first(
            document=second,
            version_id=Identifiers.VERSION_2,
        )
        self.documents = InMemoryDocumentRepository(
            details=[
                DocumentDetail(document=first, head=first_version),
                DocumentDetail(document=second, head=second_version),
            ],
            editors=[
                DocumentEditor(
                    document=first,
                    history=VersionHistory(
                        document_id=first.id,
                        versions=(first_version,),
                    ),
                ),
                DocumentEditor(
                    document=second,
                    history=VersionHistory(
                        document_id=second.id,
                        versions=(second_version,),
                    ),
                ),
            ],
        )
        self.collections = InMemoryCollectionRepository()
        self.members = InMemoryCollectionMemberRepository()
        self.service = CollectionCompositionService(
            self.collections,
            self.members,
            self.documents,
            FixedClock(Times.START),
        )

    async def collection(self) -> Collection:
        return await self.service.create(SETTINGS, actor="author")


class TestCollectionLifecycle:
    """Create and update the collection's own settings."""

    async def test_create_persists_the_settings(self) -> None:
        fixture = Fixture()
        stored = await fixture.collection()
        assert stored.slug == "handbook"
        assert stored.title == "Handbook"
        assert stored.numbering_scope is NumberingScope.COLLECTION
        assert stored.toc_depth == 0
        assert stored.default_media_mode is MediaMode.LINKED
        assert stored.created_by == "author"
        assert await fixture.collections.get(stored.id) == stored

    async def test_a_duplicate_slug_is_refused(self) -> None:
        fixture = Fixture()
        await fixture.collection()
        with pytest.raises(CollectionSlugConflictError):
            await fixture.service.create(SETTINGS, actor="author")

    async def test_update_changes_settings_and_stamps_the_editor(self) -> None:
        fixture = Fixture()
        stored = await fixture.collection()
        updated = await fixture.service.update(
            stored.id,
            CollectionChanges(
                title="Field guide",
                toc_depth=3,
                numbering_scope=NumberingScope.DOCUMENT,
                default_media_mode=MediaMode.OMIT,
            ),
            actor="editor",
        )
        assert updated.name == "Field guide"
        assert updated.toc_depth == 3
        assert updated.numbering_scope is NumberingScope.DOCUMENT
        assert updated.default_media_mode is MediaMode.OMIT
        assert updated.updated_by == "editor"
        assert updated.created_at == Times.START

    async def test_update_can_clear_the_description(self) -> None:
        fixture = Fixture()
        stored = await fixture.service.create(
            CollectionSettings(slug="handbook", title="Handbook", description="Old"),
            actor="author",
        )
        kept = await fixture.service.update(
            stored.id,
            CollectionChanges(title="Renamed"),
            actor="editor",
        )
        assert kept.description == "Old"  # absent means "keep"
        cleared = await fixture.service.update(
            stored.id,
            CollectionChanges.model_validate({"description": None}),
            actor="editor",
        )
        assert cleared.description is None

    async def test_update_refuses_a_slug_taken_by_another_collection(self) -> None:
        fixture = Fixture()
        first = await fixture.collection()
        await fixture.service.create(
            CollectionSettings(slug="field-guide", title="Field guide"),
            actor="author",
        )
        with pytest.raises(CollectionSlugConflictError):
            await fixture.service.update(
                first.id,
                CollectionChanges(slug="field-guide"),
                actor="editor",
            )

    async def test_an_unknown_collection_is_refused(self) -> None:
        fixture = Fixture()
        with pytest.raises(CollectionNotFoundError):
            await fixture.service.update(
                Identifiers.COLLECTION,
                CollectionChanges(title="Nowhere"),
                actor="editor",
            )


class TestMembers:
    """Add, remove, reorder and re-describe members through the aggregate."""

    async def test_add_appends_in_order(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        first = await fixture.service.add_member(
            collection.id,
            MemberAddition(document_id=Identifiers.DOCUMENT),
        )
        second = await fixture.service.add_member(
            collection.id,
            MemberAddition(document_id=Identifiers.OTHER_DOCUMENT),
        )
        assert (first.position, second.position) == (0, 1)
        assert [item.document_id for item in await fixture.members.list_for(collection.id)] == [
            Identifiers.DOCUMENT,
            Identifiers.OTHER_DOCUMENT,
        ]

    async def test_add_at_a_position_renumbers(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        await fixture.service.add_member(
            collection.id, MemberAddition(document_id=Identifiers.DOCUMENT)
        )
        inserted = await fixture.service.add_member(
            collection.id,
            MemberAddition(document_id=Identifiers.OTHER_DOCUMENT, position=0),
        )
        assert inserted.position == 0
        stored = await fixture.members.list_for(collection.id)
        assert [item.document_id for item in stored] == [
            Identifiers.OTHER_DOCUMENT,
            Identifiers.DOCUMENT,
        ]
        assert [item.position for item in stored] == [0, 1]

    async def test_an_unknown_document_is_refused(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        with pytest.raises(DocumentNotFoundError):
            await fixture.service.add_member(
                collection.id,
                MemberAddition(document_id=Identifiers.VERSION_3),
            )

    async def test_a_collection_cannot_be_a_member(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        other = await fixture.service.create(
            CollectionSettings(slug="other", title="Other"),
            actor="author",
        )
        with pytest.raises(NestedCollectionError):
            await fixture.service.add_member(
                collection.id,
                MemberAddition(document_id=other.id),
            )

    async def test_a_duplicate_member_is_refused(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        await fixture.service.add_member(
            collection.id, MemberAddition(document_id=Identifiers.DOCUMENT)
        )
        with pytest.raises(DuplicateCollectionMemberError):
            await fixture.service.add_member(
                collection.id, MemberAddition(document_id=Identifiers.DOCUMENT)
            )

    async def test_a_pin_must_belong_to_the_member_document(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        with pytest.raises(VersionNotFoundError):
            await fixture.service.add_member(
                collection.id,
                MemberAddition(
                    document_id=Identifiers.DOCUMENT,
                    pinned_version_id=Identifiers.VERSION_2,
                ),
            )
        stored = await fixture.service.add_member(
            collection.id,
            MemberAddition(
                document_id=Identifiers.DOCUMENT,
                pinned_version_id=Identifiers.VERSION_1,
            ),
        )
        assert stored.pinned_version_id == Identifiers.VERSION_1

    async def test_remove_closes_the_gap(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        for document_id in (Identifiers.DOCUMENT, Identifiers.OTHER_DOCUMENT):
            await fixture.service.add_member(collection.id, MemberAddition(document_id=document_id))
        await fixture.service.remove_member(collection.id, Identifiers.DOCUMENT)
        stored = await fixture.members.list_for(collection.id)
        assert [item.document_id for item in stored] == [Identifiers.OTHER_DOCUMENT]
        assert stored[0].position == 0

    async def test_removing_an_unknown_member_is_refused(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        with pytest.raises(CollectionMemberNotFoundError):
            await fixture.service.remove_member(collection.id, Identifiers.DOCUMENT)

    async def test_reorder_rewrites_positions(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        for document_id in (Identifiers.DOCUMENT, Identifiers.OTHER_DOCUMENT):
            await fixture.service.add_member(collection.id, MemberAddition(document_id=document_id))
        stored = await fixture.service.reorder(
            collection.id,
            [Identifiers.OTHER_DOCUMENT, Identifiers.DOCUMENT],
        )
        assert [item.document_id for item in stored] == [
            Identifiers.OTHER_DOCUMENT,
            Identifiers.DOCUMENT,
        ]
        assert [item.position for item in stored] == [0, 1]

    async def test_role_change_enforces_singleton_roles(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        for document_id in (Identifiers.DOCUMENT, Identifiers.OTHER_DOCUMENT):
            await fixture.service.add_member(collection.id, MemberAddition(document_id=document_id))
        await fixture.service.set_role(collection.id, Identifiers.DOCUMENT, CollectionRole.COVER)
        with pytest.raises(CollectionRoleConflictError):
            await fixture.service.set_role(
                collection.id, Identifiers.OTHER_DOCUMENT, CollectionRole.COVER
            )

    async def test_pin_and_exclusion_are_settable(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        await fixture.service.add_member(
            collection.id, MemberAddition(document_id=Identifiers.DOCUMENT)
        )
        pinned = await fixture.service.set_pinned_version(
            collection.id, Identifiers.DOCUMENT, Identifiers.VERSION_1
        )
        assert pinned.pinned_version_id == Identifiers.VERSION_1
        excluded = await fixture.service.set_excluded(collection.id, Identifiers.DOCUMENT, True)
        assert excluded.excluded is True
        unpinned = await fixture.service.set_pinned_version(
            collection.id, Identifiers.DOCUMENT, None
        )
        assert unpinned.pinned_version_id is None


class TestCompilation:
    """The manifest is deterministic, refuses gaps, and skips exclusions."""

    async def test_an_unpinned_member_refuses_compilation(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        await fixture.service.add_member(
            collection.id, MemberAddition(document_id=Identifiers.DOCUMENT)
        )
        with pytest.raises(UnpinnedCollectionMemberError):
            await fixture.service.manifest(collection.id)

    async def test_the_manifest_is_deterministic_and_ordered(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        await fixture.service.add_member(
            collection.id,
            MemberAddition(
                document_id=Identifiers.OTHER_DOCUMENT,
                pinned_version_id=Identifiers.VERSION_2,
                role=CollectionRole.APPENDIX,
            ),
        )
        await fixture.service.add_member(
            collection.id,
            MemberAddition(
                document_id=Identifiers.DOCUMENT,
                pinned_version_id=Identifiers.VERSION_1,
                role=CollectionRole.COVER,
                position=0,
            ),
        )
        first = await fixture.service.manifest(collection.id)
        second = await fixture.service.manifest(collection.id)
        assert first == second
        assert first.digest == second.digest
        assert first.compilation_id == second.compilation_id
        assert first.document_ids() == (Identifiers.DOCUMENT, Identifiers.OTHER_DOCUMENT)
        assert first.roles() == (CollectionRole.COVER, CollectionRole.APPENDIX)

    async def test_excluded_members_do_not_need_a_pin(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        await fixture.service.add_member(
            collection.id,
            MemberAddition(
                document_id=Identifiers.DOCUMENT,
                pinned_version_id=Identifiers.VERSION_1,
            ),
        )
        await fixture.service.add_member(
            collection.id,
            MemberAddition(document_id=Identifiers.OTHER_DOCUMENT, excluded=True),
        )
        manifest = await fixture.service.manifest(collection.id)
        assert manifest.document_ids() == (Identifiers.DOCUMENT,)

    async def test_a_manifest_id_is_a_uuid(self) -> None:
        fixture = Fixture()
        collection = await fixture.collection()
        await fixture.service.add_member(
            collection.id,
            MemberAddition(
                document_id=Identifiers.DOCUMENT,
                pinned_version_id=Identifiers.VERSION_1,
            ),
        )
        manifest = await fixture.service.manifest(collection.id)
        assert isinstance(manifest.compilation_id, UUID)


class TestSchema:
    """The DDL carries the keys and ownership the aggregate relies on."""

    @staticmethod
    def statements() -> tuple[str, ...]:
        dialect = PostgresDialect(version=(18, 0, 0))
        return tuple(sql for sql, _ in CmsSchema.create_statements(dialect, "cms"))

    def test_members_table_declares_keys_and_ownership(self) -> None:
        sql = next(
            statement
            for statement in self.statements()
            if statement.startswith('CREATE TABLE IF NOT EXISTS "collection_members"')
        )
        assert 'PRIMARY KEY ("collection_id", "document_id")' in sql
        assert (
            'CONSTRAINT "ux_collection_members_position" UNIQUE '
            '("collection_id", "position") DEFERRABLE INITIALLY DEFERRED'
        ) in sql
        assert (
            '"collection_id" UUID NOT NULL REFERENCES "collections"("id") ON DELETE CASCADE'
        ) in sql
        assert '"document_id" UUID NOT NULL REFERENCES "documents"("id") ON DELETE RESTRICT' in sql
        assert (
            '"pinned_version_id" UUID REFERENCES "document_versions"("id") ON DELETE RESTRICT'
        ) in sql

    def test_collections_table_carries_the_composition_defaults(self) -> None:
        sql = next(
            statement
            for statement in self.statements()
            if statement.startswith('CREATE TABLE IF NOT EXISTS "collections"')
        )
        assert "\"numbering_scope\" VARCHAR(20) NOT NULL DEFAULT 'collection'" in sql
        assert '"toc_depth" INTEGER NOT NULL DEFAULT 0' in sql
        assert "\"default_media_mode\" VARCHAR(20) NOT NULL DEFAULT 'linked'" in sql

    def test_members_are_created_after_their_parents(self) -> None:
        positions = {name: index for index, name in enumerate(ALL_TABLES)}
        assert (
            positions["collections"]
            < positions["documents"]
            < positions["document_versions"]
            < positions["collection_members"]
        )


class TestSqliteRoundTrip:
    """The real ActiveRecord repositories over one SQLite database."""

    async def test_collection_and_members_round_trip(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        environment = SqliteEnvironment(tmp_path / "cms.sqlite3")
        environment.adapt(monkeypatch)
        storage = await environment.prepare()
        try:
            collections = ActiveRecordCollectionRepository(storage)
            members = ActiveRecordCollectionMemberRepository(storage)
            collection = Collection(
                id=Identifiers.COLLECTION,
                slug="handbook",
                name="Handbook",
                numbering_scope=NumberingScope.DOCUMENT,
                toc_depth=2,
                default_media_mode=MediaMode.OMIT,
                created_by="author",
                updated_by="author",
                created_at=Times.START,
                updated_at=Times.START,
            )
            await collections.add(collection)
            assert await collections.get(collection.id) == collection
            assert await collections.get_by_slug("handbook") == collection
            renamed = Collection.model_validate(
                {**collection.model_dump(), "name": "Field guide", "toc_depth": 4}
            )
            await collections.update(renamed)
            assert await collections.get(collection.id) == renamed

            first = CollectionMember(
                collection_id=collection.id,
                document_id=Identifiers.DOCUMENT,
                position=0,
                pinned_version_id=Identifiers.VERSION_1,
            )
            second = CollectionMember(
                collection_id=collection.id,
                document_id=Identifiers.OTHER_DOCUMENT,
                position=1,
                role=CollectionRole.APPENDIX,
            )
            await members.add(first)
            await members.add(second)
            assert await members.list_for(collection.id) == (first, second)
            excluded = first.revised(excluded=True)
            await members.update(excluded)
            assert await members.get(collection.id, first.document_id) == excluded

            swapped = await members.replace(
                collection.id,
                (second.at(0), excluded.at(1)),
            )
            assert [item.document_id for item in swapped] == [
                Identifiers.OTHER_DOCUMENT,
                Identifiers.DOCUMENT,
            ]
            await members.remove(collection.id, Identifiers.OTHER_DOCUMENT)
            remaining = await members.list_for(collection.id)
            assert [item.document_id for item in remaining] == [Identifiers.DOCUMENT]
        finally:
            await environment.release()
