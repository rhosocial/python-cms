# tests/test_block_maintenance.py
"""The maintenance jobs and the normalized read switch, over SQLite.

One fresh SQLite CMS schema per test. The search projector is the in-memory
implementation, so the projection-from-the-tree path is exercised without a
PostgreSQL server.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlite_support import SqliteEnvironment
from support import Blocks, Documents, Drafts, Versions

from rhosocial.cms.domain import BlockList, Document, DocumentVersion
from rhosocial.cms.domain.search import SearchTextProjector
from rhosocial.cms.models import (
    BlockModel,
    DocumentVersionModel,
    DraftModel,
)
from rhosocial.cms.repositories.block_maintenance import ActiveRecordBlockMaintenance
from rhosocial.cms.repositories.blocks import ActiveRecordBlockStore
from rhosocial.cms.repositories.documents import ActiveRecordDocumentRepository
from rhosocial.cms.repositories.drafts import ActiveRecordDraftRepository
from rhosocial.cms.repositories.search import InMemorySearchRepository

NOW = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)


@pytest.fixture()
async def storage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Any]:
    """One fresh SQLite CMS schema per test."""
    environment = SqliteEnvironment(tmp_path / "maintenance.sqlite3")
    environment.adapt(monkeypatch)
    prepared = await environment.prepare()
    try:
        yield prepared
    finally:
        await environment.release()


@pytest.fixture()
async def store(storage: Any) -> ActiveRecordBlockStore:
    return ActiveRecordBlockStore(storage)


@pytest.fixture()
async def maintenance(storage: Any, store: ActiveRecordBlockStore) -> ActiveRecordBlockMaintenance:
    return ActiveRecordBlockMaintenance(storage, store=store)


async def seed(storage: Any, store: ActiveRecordBlockStore) -> tuple[Document, DocumentVersion]:
    """A committed document with one version, written through the repository."""
    document = Documents.draft()
    version = Versions.first(document=document)
    document = document.advance_head(version.id, expected_revision=0, at=version.created_at)
    await ActiveRecordDocumentRepository(storage, blocks=store).create(document, version)
    return document, version


async def seed_jsonb_only(document: Document, version: DocumentVersion) -> None:
    """A version row as a pre-normalization database has it: JSONB only."""
    from rhosocial.cms.repositories.documents import DocumentRowMapper

    document = document.advance_head(version.id, expected_revision=0, at=version.created_at)
    await DocumentRowMapper.from_document(document).save()
    await DocumentRowMapper.from_version(version).save()


class TestBackfill:
    """Historical JSONB snapshots become normalized rows, idempotently."""

    async def test_a_historical_version_is_expanded_once(
        self,
        maintenance: ActiveRecordBlockMaintenance,
        store: ActiveRecordBlockStore,
    ) -> None:
        document = Documents.draft()
        version = Versions.first(document=document)
        await seed_jsonb_only(document, version)

        assert await maintenance.backfill() == 1
        assert await store.load_versions([version.id]) == {version.id: version.blocks}
        assert await maintenance.backfill() == 0

    async def test_an_already_normalized_version_is_skipped(
        self,
        storage: Any,
        store: ActiveRecordBlockStore,
        maintenance: ActiveRecordBlockMaintenance,
    ) -> None:
        _, version = await seed(storage, store)
        assert await maintenance.backfill() == 0
        assert await store.load_versions([version.id]) == {version.id: version.blocks}


class TestProjection:
    """The search projection is written from the assembled tree."""

    async def test_projection_reads_the_normalized_tree(
        self,
        storage: Any,
        store: ActiveRecordBlockStore,
        maintenance: ActiveRecordBlockMaintenance,
    ) -> None:
        _, version = await seed(storage, store)
        row = await DocumentVersionModel.find_one(version.id)
        assert row is not None
        row.blocks = [block.model_dump(mode="json") for block in Blocks.single("Archived.").root]
        await row.save()

        projector = InMemorySearchRepository()
        assert await maintenance.project_search(projector) == 1
        assert projector.projection_of(version) == SearchTextProjector.project(version.blocks)

    async def test_projection_falls_back_to_the_archive(
        self,
        storage: Any,
        maintenance: ActiveRecordBlockMaintenance,
    ) -> None:
        document = Documents.draft()
        version = Versions.first(document=document)
        await seed_jsonb_only(document, version)
        projector = InMemorySearchRepository()
        assert await maintenance.project_search(projector) == 1
        assert projector.projection_of(version) == SearchTextProjector.project(version.blocks)


class TestOrphanCollection:
    """Unreferenced block rows are collected, referenced ones never are."""

    async def test_a_dropped_working_copy_is_collected(
        self,
        store: ActiveRecordBlockStore,
        maintenance: ActiveRecordBlockMaintenance,
    ) -> None:
        version_id = uuid4()
        await store.save_working(version_id, Blocks.single(), at=NOW - timedelta(days=1))
        await store.drop_working(version_id)
        assert await maintenance.collect_orphans(grace=timedelta(0)) == 1
        assert await BlockModel.find_all() == []

    async def test_a_referenced_block_is_kept(
        self,
        store: ActiveRecordBlockStore,
        maintenance: ActiveRecordBlockMaintenance,
    ) -> None:
        version_id = uuid4()
        await store.save_version(version_id, Blocks.single(), at=NOW)
        assert await maintenance.collect_orphans(grace=timedelta(0)) == 0
        assert len(await BlockModel.find_all()) == 1

    async def test_the_grace_window_keeps_fresh_rows(
        self,
        store: ActiveRecordBlockStore,
        maintenance: ActiveRecordBlockMaintenance,
    ) -> None:
        version_id = uuid4()
        await store.save_working(version_id, Blocks.single(), at=datetime.now(UTC))
        await store.drop_working(version_id)
        assert await maintenance.collect_orphans(grace=timedelta(hours=1)) == 0


class TestReadSwitch:
    """Reads assemble the tree from the mapping, archive JSONB notwithstanding."""

    async def test_a_version_reads_its_normalized_rows(
        self,
        storage: Any,
        store: ActiveRecordBlockStore,
    ) -> None:
        document, version = await seed(storage, store)
        row = await DocumentVersionModel.find_one(version.id)
        assert row is not None
        row.blocks = [block.model_dump(mode="json") for block in Blocks.single("Archived.").root]
        await row.save()
        repository = ActiveRecordDocumentRepository(storage, blocks=store)
        detail = await repository.get(document.id)
        assert detail is not None
        assert detail.head is not None
        assert detail.head.blocks == version.blocks

    async def test_a_version_without_mapping_falls_back_to_the_archive(
        self,
        storage: Any,
    ) -> None:
        document = Documents.draft()
        version = Versions.first(document=document)
        await seed_jsonb_only(document, version)
        repository = ActiveRecordDocumentRepository(
            storage,
            blocks=ActiveRecordBlockStore(storage),
        )
        detail = await repository.get(document.id)
        assert detail is not None
        assert detail.head is not None
        assert detail.head.blocks == version.blocks

    async def test_a_draft_reads_its_normalized_rows(
        self,
        storage: Any,
        store: ActiveRecordBlockStore,
    ) -> None:
        version = Versions.first(document=Documents.draft())
        repository = ActiveRecordDraftRepository(storage, blocks=store)
        draft = Drafts.from_version(version)
        await repository.upsert(draft)
        row = await DraftModel.find_one(draft.document_id)
        assert row is not None
        row.blocks = [block.model_dump(mode="json") for block in Blocks.single("Archived.").root]
        await row.save()
        assert await repository.get(draft.document_id) == draft

    async def test_an_editor_assembles_every_version(
        self,
        storage: Any,
        store: ActiveRecordBlockStore,
    ) -> None:
        document, first = await seed(storage, store)
        repository = ActiveRecordDocumentRepository(storage, blocks=store)
        editor = await repository.editor(document.id)
        assert editor is not None
        result = editor.save(
            expected_revision=editor.document.revision,
            blocks=BlockList(
                root=(
                    *first.blocks.root,
                    *Blocks.single("Second.", block_id="b9").root,
                )
            ),
            title=editor.document.title,
            actor="author",
            at=NOW,
        )
        await repository.commit(result)
        reloaded = await repository.editor(document.id)
        assert reloaded is not None
        assert reloaded.history.latest() is not None
        assert reloaded.history.latest().blocks == result.version.blocks
        assert len(reloaded.history) == 2


class TestProjectionWiring:
    """A repository with a projector writes the projection in the same write."""

    async def test_creating_a_version_projects_it(
        self,
        storage: Any,
        store: ActiveRecordBlockStore,
    ) -> None:
        projector = InMemorySearchRepository()
        document = Documents.draft()
        version = Versions.first(document=document)
        document = document.advance_head(version.id, expected_revision=0, at=version.created_at)
        repository = ActiveRecordDocumentRepository(
            storage,
            blocks=store,
            projection=projector,
        )
        await repository.create(document, version)
        assert projector.projection_of(version) == SearchTextProjector.project(version.blocks)
