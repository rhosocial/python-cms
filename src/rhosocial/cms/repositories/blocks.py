# src/rhosocial/cms/repositories/blocks.py
"""The block store: normalized block rows and one version's mapping.

A version is an immutable snapshot, and so is every block row it names. This
store is the persistence half of the design:

- :meth:`ActiveRecordBlockStore.save_version` appends a whole snapshot: block
  rows first, then the mapping rows that make them visible in the version.
- :meth:`ActiveRecordBlockStore.save_working` is the draft path: a working
  copy may be edited in place, so its mapping is rewritten and unchanged block
  rows are reused by content hash instead of being duplicated on every
  autosave.
- :meth:`ActiveRecordBlockStore.load_versions` is the bounded read: one
  recursive query per call, assembled back into a ``BlockList`` per version.

Every statement is a node of the expression layer; no SQL text is assembled
here. The recursive read is the one shape the ORM cannot express, which is
exactly what the expression layer exists for.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, ClassVar, cast
from uuid import UUID, uuid4

from rhosocial.activerecord.backend.expression import (
    Column,
    ComparisonPredicate,
    CTEClause,
    DeleteStatement,
    InPredicate,
    IsNullPredicate,
    JoinClause,
    LogicalPredicate,
    NamedRelationRef,
    OrderByClause,
    Parameter,
    QueryStatement,
    SetOperation,
    WithStatement,
)
from rhosocial.activerecord.backend.expression.column_types import IntegerColumn
from rhosocial.activerecord.backend.expression.functions.cast_expression import (
    CastExpression,
)
from rhosocial.activerecord.backend.expression.objects import Table
from rhosocial.activerecord.backend.expression.sources.query_sources import SetOperationKind
from rhosocial.activerecord.backend.expression.types import IntegerType

from ..domain.block_rows import BlockEncoding, BlockTreeCodec, PositionedBlock
from ..domain.blocks import BlockList
from ..models import BlockModel, VersionBlockModel
from ..storage import ConnectionSource
from ..tables import BLOCKS, VERSION_BLOCKS

if TYPE_CHECKING:
    from rhosocial.activerecord.backend.expression.bases import SQLValue

__all__ = [
    "ActiveRecordBlockStore",
    "BlockStore",
    "VersionBlocksQuery",
]


class BlockStore(ABC):
    """Persistence port of the normalized block rows."""

    @abstractmethod
    async def save_version(
        self,
        version_id: UUID,
        blocks: BlockList,
        *,
        at: datetime | None = None,
    ) -> None:
        """Append one version's snapshot: block rows and mapping rows together."""

    @abstractmethod
    async def save_working(
        self,
        version_id: UUID,
        blocks: BlockList,
        *,
        at: datetime | None = None,
    ) -> None:
        """Rewrite a working copy's mapping, reusing unchanged block rows."""

    @abstractmethod
    async def load_versions(
        self,
        version_ids: Sequence[UUID],
    ) -> dict[UUID, BlockList]:
        """Assemble the trees of the named versions that have mapping rows."""

    @abstractmethod
    async def drop_working(self, version_id: UUID) -> None:
        """Forget a working copy's mapping; its block rows become collectable."""


class VersionBlocksQuery:
    """The bounded recursive read of one or more versions' mapping rows.

    The seed is every root mapping row of the named versions; the recursive
    member follows ``parent_block_id`` *within the same version* (a block id is
    only unique inside a version, so a cross-version join would graft another
    version's subtree). ``depth`` is carried along and capped, so a corrupt
    mapping cannot recurse without a bound.
    """

    MAX_DEPTH: ClassVar[int] = BlockTreeCodec.MAX_DEPTH

    def __init__(
        self,
        dialect: Any,
        version_ids: Sequence[UUID],
        schema: str | None = None,
    ) -> None:
        if not version_ids:
            raise ValueError("a version read names at least one version")
        self._version_ids = tuple(version_ids)
        self._dialect = dialect
        self._schema = schema

    def to_sql(self) -> Any:
        """Render this read: the dialect is a property of the tree, no argument."""
        return self.build(self._dialect, self._version_ids, self._schema).to_sql()

    @classmethod
    def source(cls, dialect: Any, name: str, schema: str | None, alias: str) -> Any:
        """One table (or CTE) as a FROM source, schema-qualified when given."""
        return NamedRelationRef(dialect, Table(dialect, name, schema_name=schema), alias=alias)

    @classmethod
    def version_filter(cls, dialect: Any, version_ids: Sequence[UUID]) -> Any:
        """``version_id IN (...)`` with one bind parameter per id."""
        return InPredicate(
            dialect,
            Column(dialect, "version_id", "vb"),
            cast(Any, [Parameter(dialect, version_id) for version_id in version_ids]),
        )

    @classmethod
    def build(
        cls,
        dialect: Any,
        version_ids: Sequence[UUID],
        schema: str | None = None,
    ) -> Any:
        """The ``WITH RECURSIVE ... SELECT`` statement of one read."""
        versions = cls.version_filter(dialect, version_ids)
        tree = CTEClause(
            dialect,
            name="tree",
            query=SetOperation(
                dialect,
                left=cls.seed(dialect, versions, schema),
                right=cls.step(dialect, versions, schema),
                op=SetOperationKind.UNION_ALL,
            ),
            columns=["version_id", "block_id", "parent_block_id", "position", "depth"],
        )
        return WithStatement(
            dialect,
            ctes=[tree],
            query=cls.projection(dialect, schema),
            recursive=True,
        )

    @classmethod
    def seed(cls, dialect: Any, versions: Any, schema: str | None) -> Any:
        """The root mapping rows of the named versions, at depth zero."""
        return QueryStatement(
            dialect,
            select=[
                Column(dialect, "version_id", "vb").as_("version_id"),
                Column(dialect, "block_id", "vb").as_("block_id"),
                Column(dialect, "parent_block_id", "vb").as_("parent_block_id"),
                Column(dialect, "position", "vb").as_("position"),
                CastExpression(
                    dialect,
                    cast("SQLValue", Parameter(dialect, 0)),
                    IntegerType(dialect),
                ).as_("depth"),
            ],
            from_=cls.source(dialect, VERSION_BLOCKS, schema, "vb"),
            where=LogicalPredicate(
                dialect,
                "AND",
                versions,
                IsNullPredicate(dialect, Column(dialect, "parent_block_id", "vb")),
            ),
        )

    @classmethod
    def step(cls, dialect: Any, versions: Any, schema: str | None) -> Any:
        """The children of the rows already in the tree, one level deeper."""
        return QueryStatement(
            dialect,
            select=[
                Column(dialect, "version_id", "vb").as_("version_id"),
                Column(dialect, "block_id", "vb").as_("block_id"),
                Column(dialect, "parent_block_id", "vb").as_("parent_block_id"),
                Column(dialect, "position", "vb").as_("position"),
                CastExpression(
                    dialect,
                    IntegerColumn(dialect, "depth", "tree") + 1,
                    IntegerType(dialect),
                ).as_("depth"),
            ],
            from_=JoinClause(
                dialect,
                left_table=cls.source(dialect, VERSION_BLOCKS, schema, "vb"),
                right_table=cls.source(dialect, "tree", None, "tree"),
                join_type="INNER JOIN",
                condition=LogicalPredicate(
                    dialect,
                    "AND",
                    ComparisonPredicate(
                        dialect,
                        "=",
                        Column(dialect, "parent_block_id", "vb"),
                        Column(dialect, "block_id", "tree"),
                    ),
                    ComparisonPredicate(
                        dialect,
                        "=",
                        Column(dialect, "version_id", "vb"),
                        Column(dialect, "version_id", "tree"),
                    ),
                ),
            ),
            where=LogicalPredicate(
                dialect,
                "AND",
                versions,
                ComparisonPredicate(
                    dialect,
                    "<",
                    Column(dialect, "depth", "tree"),
                    cast("SQLValue", Parameter(dialect, cls.MAX_DEPTH)),
                ),
            ),
        )

    @classmethod
    def projection(cls, dialect: Any, schema: str | None) -> Any:
        """The mapping joined to the block payload, in tree order."""
        return QueryStatement(
            dialect,
            select=[
                Column(dialect, "version_id", "tree"),
                Column(dialect, "block_id", "tree"),
                Column(dialect, "parent_block_id", "tree"),
                Column(dialect, "position", "tree"),
                Column(dialect, "type", "b"),
                Column(dialect, "content", "b"),
                Column(dialect, "content_hash", "b"),
            ],
            from_=JoinClause(
                dialect,
                left_table=cls.source(dialect, "tree", None, "tree"),
                right_table=cls.source(dialect, BLOCKS, schema, "b"),
                join_type="INNER JOIN",
                condition=ComparisonPredicate(
                    dialect,
                    "=",
                    Column(dialect, "id", "b"),
                    Column(dialect, "block_id", "tree"),
                ),
            ),
            order_by=OrderByClause(
                dialect,
                expressions=[
                    (Column(dialect, "version_id", "tree"), "ASC"),
                    (Column(dialect, "depth", "tree"), "ASC"),
                    (Column(dialect, "position", "tree"), "ASC"),
                ],
            ),
        )


class ActiveRecordBlockStore(BlockStore):
    """Block rows through the CMS models and the expression layer.

    ``connections`` is the container's pool. When it is given every write runs
    inside one borrowed connection and one transaction; without it (unit tests,
    DDL scripts) the class-level backend is used directly.
    """

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self, *, write: bool = False) -> AsyncIterator[Any]:
        if self._connections is None:
            backend = BlockModel.backend()
            if write:
                async with backend.transaction():
                    yield backend
            else:
                yield backend
            return
        async with self._connections.connection() as backend:
            if write:
                async with backend.transaction():
                    yield backend
            else:
                yield backend

    @classmethod
    def schema_of(cls, backend: Any) -> str | None:
        """The connection's effective schema, for the raw expression queries."""
        return cast("str | None", backend.get_default_schema())

    async def save_version(
        self,
        version_id: UUID,
        blocks: BlockList,
        *,
        at: datetime | None = None,
    ) -> None:
        """Append the snapshot: block rows then mapping rows, in one write."""
        created_at = at if at is not None else datetime.now(UTC)
        async with self._scope(write=True):
            rows = self.rows(version_id, blocks, created_at=created_at)
            await self.insert(rows)

    async def save_working(
        self,
        version_id: UUID,
        blocks: BlockList,
        *,
        at: datetime | None = None,
    ) -> None:
        """Rewrite the working mapping, reusing a block row with the same hash.

        A working copy is not a version: its mapping is edited in place while
        the editor autosaves. Reuse keeps an unchanged block from being copied
        on every keystroke; a changed block is a new row, and the old one is
        left to the maintenance collector.
        """
        created_at = at if at is not None else datetime.now(UTC)
        async with self._scope(write=True) as backend:
            reusable = await self.reusable(version_id, backend)
            fresh: list[BlockModel] = []
            mapping: list[VersionBlockModel] = []
            keys: list[UUID] = []
            for slot in BlockTreeCodec.flatten(blocks):
                encoding = BlockTreeCodec.encode(slot.block)
                pool = reusable.get(encoding.content_hash)
                chosen = pool.pop() if pool else None
                if chosen is None:
                    chosen = uuid4()
                    fresh.append(self.block_row(chosen, encoding, created_at))
                keys.append(chosen)
                mapping.append(
                    self.mapping_row(
                        version_id=version_id,
                        block_id=chosen,
                        parent_block_id=keys[slot.parent] if slot.parent is not None else None,
                        position=slot.position,
                    )
                )
            if fresh:
                await BlockModel.bulk_create(cast("list[Any]", fresh))
            await self.delete_mapping(backend, version_id)
            if mapping:
                await VersionBlockModel.bulk_create(cast("list[Any]", mapping))

    async def load_versions(
        self,
        version_ids: Sequence[UUID],
    ) -> dict[UUID, BlockList]:
        """Assemble every named version that has mapping rows."""
        if not version_ids:
            return {}
        async with self._scope() as backend:
            query = VersionBlocksQuery(backend.dialect, version_ids, self.schema_of(backend))
            sql, params = query.to_sql()
            result = await backend.execute(sql, params)
        rows = result.data or []
        grouped: dict[UUID, list[PositionedBlock]] = {}
        for row in rows:
            version_id = row["version_id"]
            if not isinstance(version_id, UUID):
                version_id = UUID(str(version_id))
            grouped.setdefault(version_id, []).append(
                PositionedBlock(
                    version_id=version_id,
                    block_id=self.uuid_of(row["block_id"]),
                    parent_block_id=(
                        None
                        if row["parent_block_id"] is None
                        else self.uuid_of(row["parent_block_id"])
                    ),
                    position=int(row["position"]),
                    encoding=BlockEncoding(
                        type=str(row["type"]),
                        content=BlockTreeCodec.content_of(row["content"]),
                        content_hash=bytes(row["content_hash"]),
                    ),
                )
            )
        return {
            version_id: BlockTreeCodec.assemble(positioned)
            for version_id, positioned in grouped.items()
        }

    async def drop_working(self, version_id: UUID) -> None:
        """Delete a working copy's mapping rows in one statement."""
        async with self._scope(write=True) as backend:
            await self.delete_mapping(backend, version_id)

    @classmethod
    async def delete_mapping(cls, backend: Any, version_id: UUID) -> None:
        """Remove every mapping row of one version, in one statement.

        One statement matters: the table's parent reference is checked at the
        end of it, so deleting a parent and its children together is legal
        even though the rows are removed in no particular order.
        """
        dialect = backend.dialect
        statement = DeleteStatement(
            dialect,
            tables=Table(dialect, VERSION_BLOCKS, schema_name=cls.schema_of(backend)),
            where=ComparisonPredicate(
                dialect,
                "=",
                Column(dialect, "version_id"),
                cast("SQLValue", Parameter(dialect, version_id)),
            ),
        )
        sql, params = statement.to_sql()
        await backend.execute(sql, params)

    @classmethod
    def block_row(
        cls,
        key: UUID,
        encoding: BlockEncoding,
        created_at: datetime,
    ) -> BlockModel:
        """One immutable block row from its encoded payload."""
        return BlockModel.model_validate(
            {
                "id": key,
                "type": encoding.type,
                "content": encoding.content,
                "content_hash": encoding.content_hash,
                "created_at": created_at,
            }
        )

    @classmethod
    def rows(
        cls,
        version_id: UUID,
        blocks: BlockList,
        *,
        created_at: datetime,
    ) -> tuple[list[BlockModel], list[VersionBlockModel]]:
        """The block rows and mapping rows of one snapshot, parents first."""
        block_rows: list[BlockModel] = []
        mapping_rows: list[VersionBlockModel] = []
        keys: list[UUID] = []
        for slot in BlockTreeCodec.flatten(blocks):
            key = uuid4()
            keys.append(key)
            block_rows.append(cls.block_row(key, BlockTreeCodec.encode(slot.block), created_at))
            mapping_rows.append(
                cls.mapping_row(
                    version_id=version_id,
                    block_id=key,
                    parent_block_id=keys[slot.parent] if slot.parent is not None else None,
                    position=slot.position,
                )
            )
        return block_rows, mapping_rows

    @classmethod
    def mapping_row(
        cls,
        *,
        version_id: UUID,
        block_id: UUID,
        parent_block_id: UUID | None,
        position: int,
    ) -> VersionBlockModel:
        """One mapping row; the model's fields are validated by the model."""
        return VersionBlockModel.model_validate(
            {
                "version_id": version_id,
                "block_id": block_id,
                "parent_block_id": parent_block_id,
                "position": position,
            }
        )

    @classmethod
    async def insert(cls, rows: tuple[list[BlockModel], list[VersionBlockModel]]) -> None:
        """Write a snapshot: blocks first (the mapping references them)."""
        block_rows, mapping_rows = rows
        if block_rows:
            await BlockModel.bulk_create(cast("list[Any]", block_rows))
        if mapping_rows:
            await VersionBlockModel.bulk_create(cast("list[Any]", mapping_rows))

    @classmethod
    async def reusable(cls, version_id: UUID, backend: Any) -> dict[bytes, list[UUID]]:
        """The working copy's block rows, grouped by content hash.

        One query joins the mapping to the block rows; a hash with several rows
        keeps a list, because each row may be reused at most once (the mapping
        primary key forbids the same block twice in one version).
        """
        dialect = backend.dialect
        schema = cls.schema_of(backend)
        query = QueryStatement(
            dialect,
            select=[
                Column(dialect, "block_id", "vb"),
                Column(dialect, "content_hash", "b"),
            ],
            from_=JoinClause(
                dialect,
                left_table=NamedRelationRef(
                    dialect, Table(dialect, VERSION_BLOCKS, schema_name=schema), alias="vb"
                ),
                right_table=NamedRelationRef(
                    dialect, Table(dialect, BLOCKS, schema_name=schema), alias="b"
                ),
                join_type="INNER JOIN",
                condition=ComparisonPredicate(
                    dialect,
                    "=",
                    Column(dialect, "id", "b"),
                    Column(dialect, "block_id", "vb"),
                ),
            ),
            where=ComparisonPredicate(
                dialect,
                "=",
                Column(dialect, "version_id", "vb"),
                cast("SQLValue", Parameter(dialect, version_id)),
            ),
        )
        sql, params = query.to_sql()
        result = await backend.execute(sql, params)
        reusable: dict[bytes, list[UUID]] = {}
        for row in result.data or []:
            reusable.setdefault(bytes(row["content_hash"]), []).append(cls.uuid_of(row["block_id"]))
        return reusable

    @staticmethod
    def uuid_of(value: object) -> UUID:
        """A UUID column as a UUID.

        The PostgreSQL driver hands back a UUID; a text-backed substitute hands
        back its canonical string. Both are the same stored value.
        """
        if isinstance(value, UUID):
            return value
        return UUID(str(value))
