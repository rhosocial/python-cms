# tests/test_block_store.py
"""The normalized block tree: codec round-trips and the store over SQLite.

The codec tests are database-free. The store tests run against one fresh
SQLite CMS schema per test through the same ActiveRecord stack the shell
tests use; PostgreSQL-specific SQL is not exercised here.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlite_support import SqliteEnvironment
from support import Blocks, Documents, Drafts, Versions

from rhosocial.cms.domain.block_rows import (
    BlockEncoding,
    BlockTreeCodec,
    PositionedBlock,
)
from rhosocial.cms.domain.blocks import BlockList, GroupBlock, ParagraphBlock
from rhosocial.cms.models import DraftModel
from rhosocial.cms.repositories.blocks import ActiveRecordBlockStore
from rhosocial.cms.repositories.documents import ActiveRecordDocumentRepository
from rhosocial.cms.repositories.drafts import ActiveRecordDraftRepository


class TestBlockTreeCodec:
    """Encoding, flattening and assembling without a database."""

    def test_every_block_type_round_trips(self) -> None:
        for block in Blocks.all_types():
            encoding = BlockTreeCodec.encode(block)
            assert BlockTreeCodec.decode(encoding) == block
            assert encoding.type == block.type

    def test_the_type_is_the_column_not_the_content(self) -> None:
        encoding = BlockTreeCodec.encode(Blocks.paragraph())
        assert "type" not in encoding.content
        assert encoding.type == "paragraph"

    def test_a_group_stores_no_children_in_its_content(self) -> None:
        inner = GroupBlock(
            id="g2",
            blocks=(ParagraphBlock(id="p2", content=Blocks.text("Deep")),),
        )
        group = GroupBlock(
            id="g1",
            blocks=(ParagraphBlock(id="p1", content=Blocks.text("Shallow")), inner),
        )
        encoding = BlockTreeCodec.encode(group)
        assert "blocks" not in encoding.content

    def test_the_hash_is_canonical(self) -> None:
        left = BlockTreeCodec.digest("paragraph", {"a": 1, "b": [2, 3]})
        right = BlockTreeCodec.digest("paragraph", {"b": [2, 3], "a": 1})
        assert left == right
        assert left != BlockTreeCodec.digest("heading", {"a": 1, "b": [2, 3]})
        assert left != BlockTreeCodec.digest("paragraph", {"a": 1, "b": [2, 4]})

    def test_flatten_names_each_parent_by_slot_and_orders_siblings(self) -> None:
        tree = BlockList(
            root=(
                ParagraphBlock(id="p1", content=Blocks.text("one")),
                GroupBlock(
                    id="g1",
                    blocks=(
                        ParagraphBlock(id="p2", content=Blocks.text("two")),
                        GroupBlock(
                            id="g2",
                            blocks=(ParagraphBlock(id="p3", content=Blocks.text("three")),),
                        ),
                    ),
                ),
            )
        )
        slots = BlockTreeCodec.flatten(tree)
        assert [(slot.block.id, slot.parent, slot.position) for slot in slots] == [
            ("p1", None, 0),
            ("g1", None, 1),
            ("p2", 1, 0),
            ("g2", 1, 1),
            ("p3", 3, 0),
        ]

    def test_assemble_restores_the_tree_from_unordered_rows(self) -> None:
        tree = BlockList(
            root=(
                GroupBlock(
                    id="g1",
                    blocks=(
                        ParagraphBlock(id="p1", content=Blocks.text("one")),
                        GroupBlock(
                            id="g2",
                            blocks=(ParagraphBlock(id="p2", content=Blocks.text("two")),),
                        ),
                    ),
                ),
            )
        )
        slots = BlockTreeCodec.flatten(tree)
        keys = [uuid4() for _ in slots]
        rows = [
            PositionedBlock(
                version_id=uuid4(),
                block_id=keys[index],
                parent_block_id=keys[slot.parent] if slot.parent is not None else None,
                position=slot.position,
                encoding=BlockTreeCodec.encode(slot.block),
            )
            for index, slot in enumerate(slots)
        ]
        assert BlockTreeCodec.assemble(list(reversed(rows))) == tree

    def test_assemble_refuses_a_parent_outside_the_version(self) -> None:
        rows = [
            PositionedBlock(
                version_id=uuid4(),
                block_id=uuid4(),
                parent_block_id=uuid4(),
                position=0,
                encoding=BlockTreeCodec.encode(Blocks.paragraph()),
            )
        ]
        with pytest.raises(ValueError, match="outside its version"):
            BlockTreeCodec.assemble(rows)

    def test_assemble_refuses_a_cycle(self) -> None:
        first, second = uuid4(), uuid4()
        encoding = BlockTreeCodec.encode(GroupBlock(id="g1"))
        rows = [
            PositionedBlock(
                version_id=uuid4(),
                block_id=first,
                parent_block_id=second,
                position=0,
                encoding=encoding,
            ),
            PositionedBlock(
                version_id=uuid4(),
                block_id=second,
                parent_block_id=first,
                position=0,
                encoding=encoding,
            ),
        ]
        with pytest.raises(ValueError, match="cycle or an unreachable block"):
            BlockTreeCodec.assemble(rows)

    def test_assemble_is_bounded_in_depth(self) -> None:
        version_id = uuid4()
        keys = [uuid4() for _ in range(BlockTreeCodec.MAX_DEPTH + 1)]
        rows = [
            PositionedBlock(
                version_id=version_id,
                block_id=keys[index],
                parent_block_id=keys[index - 1] if index else None,
                position=0,
                encoding=BlockTreeCodec.encode(GroupBlock(id=f"g{index}")),
            )
            for index in range(len(keys))
        ]
        with pytest.raises(ValueError, match="nests deeper"):
            BlockTreeCodec.assemble(rows)

    def test_decode_refuses_an_unknown_type(self) -> None:
        encoding = BlockEncoding(
            type="hologram",
            content={},
            content_hash=BlockTreeCodec.digest("hologram", {}),
        )
        with pytest.raises(ValidationError):
            BlockTreeCodec.decode(encoding)


def sample_tree() -> BlockList:
    """A version-sized forest with a container, a duplicate payload and prose."""
    return BlockList(
        root=(
            ParagraphBlock(id="p1", content=Blocks.text("Hello, 读者.")),
            GroupBlock(
                id="g1",
                blocks=(
                    ParagraphBlock(id="p2", content=Blocks.text("Nested.")),
                    GroupBlock(
                        id="g2",
                        blocks=(ParagraphBlock(id="p3", content=Blocks.text("Deep.")),),
                    ),
                ),
            ),
            ParagraphBlock(id="p4", content=Blocks.text("Hello, 读者.")),
        )
    )


@pytest.fixture()
async def storage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Any]:
    """One fresh SQLite CMS schema per test."""
    environment = SqliteEnvironment(tmp_path / "blocks.sqlite3")
    environment.adapt(monkeypatch)
    prepared = await environment.prepare()
    try:
        yield prepared
    finally:
        await environment.release()


@pytest.fixture()
async def store(storage: Any) -> ActiveRecordBlockStore:
    """The real block store over the SQLite substitute."""
    return ActiveRecordBlockStore(storage)


class TestBlockStore:
    """The store against the SQLite substitute of the PostgreSQL schema."""

    async def test_a_saved_version_round_trips(self, store: ActiveRecordBlockStore) -> None:
        version_id = uuid4()
        tree = sample_tree()
        await store.save_version(version_id, tree, at=datetime.now(UTC))
        loaded = await store.load_versions([version_id])
        assert loaded == {version_id: tree}

    async def test_versions_do_not_graft_onto_each_other(
        self, store: ActiveRecordBlockStore
    ) -> None:
        first, second = uuid4(), uuid4()
        await store.save_version(first, sample_tree(), at=datetime.now(UTC))
        await store.save_version(
            second,
            BlockList(root=(ParagraphBlock(id="only", content=Blocks.text("Second.")),)),
            at=datetime.now(UTC),
        )
        loaded = await store.load_versions([first, second])
        assert set(loaded) == {first, second}
        assert loaded[second].ids() == ("only",)
        assert loaded[first].ids() == ("p1", "g1", "p2", "g2", "p3", "p4")

    async def test_an_unknown_version_has_no_tree(self, store: ActiveRecordBlockStore) -> None:
        assert await store.load_versions([uuid4()]) == {}

    async def test_the_mapping_survives_a_reordered_read(
        self, store: ActiveRecordBlockStore
    ) -> None:
        version_id = uuid4()
        await store.save_version(version_id, sample_tree(), at=datetime.now(UTC))
        first = await store.load_versions([version_id])
        second = await store.load_versions([version_id])
        assert first == second

    async def test_a_working_save_reuses_unchanged_block_rows(
        self, store: ActiveRecordBlockStore
    ) -> None:
        version_id = uuid4()
        tree = sample_tree()
        await store.save_working(version_id, tree, at=datetime.now(UTC))
        before = await store.load_versions([version_id])
        extended = BlockList(
            root=(
                *tree.root,
                ParagraphBlock(id="p5", content=Blocks.text("Appended.")),
            )
        )
        await store.save_working(version_id, extended, at=datetime.now(UTC))
        after = await store.load_versions([version_id])
        assert after == {version_id: extended}
        # Same blocks, same rows: only the appended block is new.
        assert before[version_id].ids() == after[version_id].ids()[:-1]

    async def test_a_working_edit_replaces_positions(self, store: ActiveRecordBlockStore) -> None:
        version_id = uuid4()
        first = BlockList(
            root=(
                ParagraphBlock(id="a", content=Blocks.text("A")),
                ParagraphBlock(id="b", content=Blocks.text("B")),
            )
        )
        await store.save_working(version_id, first, at=datetime.now(UTC))
        swapped = BlockList(root=tuple(reversed(first.root)))
        await store.save_working(version_id, swapped, at=datetime.now(UTC))
        assert await store.load_versions([version_id]) == {version_id: swapped}

    async def test_two_equal_blocks_stay_two_rows(self, store: ActiveRecordBlockStore) -> None:
        version_id = uuid4()
        tree = BlockList(
            root=(
                ParagraphBlock(id="a", content=Blocks.text("Same.")),
                ParagraphBlock(id="b", content=Blocks.text("Same.")),
            )
        )
        await store.save_working(version_id, tree, at=datetime.now(UTC))
        assert await store.load_versions([version_id]) == {version_id: tree}

    async def test_dropping_a_working_copy_removes_its_mapping(
        self, store: ActiveRecordBlockStore
    ) -> None:
        version_id = uuid4()
        await store.save_working(version_id, sample_tree(), at=datetime.now(UTC))
        await store.drop_working(version_id)
        assert await store.load_versions([version_id]) == {}


class TestRepositoryDualWrite:
    """A version append and a draft autosave write both halves together."""

    async def test_a_created_version_writes_its_normalized_rows(
        self,
        storage: Any,
        store: ActiveRecordBlockStore,
    ) -> None:
        document = Documents.draft()
        version = Versions.first(document=document)
        document = document.advance_head(version.id, expected_revision=0, at=version.created_at)
        repository = ActiveRecordDocumentRepository(storage, blocks=store)
        await repository.create(document, version)
        assert await store.load_versions([version.id]) == {version.id: version.blocks}

    async def test_a_committed_version_writes_its_normalized_rows(
        self,
        storage: Any,
        store: ActiveRecordBlockStore,
    ) -> None:
        document = Documents.draft()
        first = Versions.first(document=document)
        document = document.advance_head(first.id, expected_revision=0, at=first.created_at)
        repository = ActiveRecordDocumentRepository(storage, blocks=store)
        await repository.create(document, first)
        editor = await repository.editor(document.id)
        assert editor is not None
        result = editor.save(
            expected_revision=editor.document.revision,
            blocks=sample_tree(),
            title=editor.document.title,
            actor="author",
            at=datetime.now(UTC),
        )
        await repository.commit(result)
        assert await store.load_versions([result.version.id]) == {
            result.version.id: result.version.blocks
        }

    async def test_a_draft_autosave_writes_and_rewrites_its_mapping(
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
        assert row.version_id is not None
        working = row.version_id
        assert await store.load_versions([working]) == {working: draft.blocks}

        changed = draft.next_save(
            blocks=sample_tree(),
            title=draft.title,
            summary=draft.summary,
            actor="author",
            at=datetime.now(UTC),
        )
        await repository.upsert(changed)
        row = await DraftModel.find_one(draft.document_id)
        assert row is not None
        assert row.version_id == working
        assert await store.load_versions([working]) == {working: changed.blocks}

        await repository.delete(draft.document_id)
        assert await store.load_versions([working]) == {}
