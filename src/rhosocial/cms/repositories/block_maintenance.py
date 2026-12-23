# src/rhosocial/cms/repositories/block_maintenance.py
"""Maintenance of the normalized block model: backfill, projection, collection.

Three jobs that run outside the request path, each idempotent and bounded:

- **backfill** expands a historical version's JSONB snapshot into block and
  mapping rows. A version that already has mapping rows is skipped, so a
  re-run after a partial run converges instead of duplicating.
- **project_search** rewrites the search projection of versions that have none
  from the *assembled tree* -- the trigger cannot assemble a tree, so this is
  the application-side replacement for it. The projector is the search
  repository's port, injected.
- **collect_orphans** deletes block rows no mapping names any more, with a
  grace window: a block row is written before its mapping in the same
  transaction, but a concurrent working-copy rewrite must not have its fresh
  rows collected from under it while it is still in flight.

Every statement is a node of the expression layer, except the ORM row reads and
writes that already own their SQL.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol, cast
from uuid import UUID

from rhosocial.activerecord.backend.expression import (
    Column,
    ComparisonPredicate,
    DeleteStatement,
    InPredicate,
    IsNullPredicate,
    JoinClause,
    LimitOffsetClause,
    LogicalPredicate,
    NamedRelationRef,
    OrderByClause,
    Parameter,
    QueryStatement,
    Subquery,
)
from rhosocial.activerecord.backend.expression.objects import Table

from ..domain import BlockList, Document, DocumentVersion
from ..models import (
    DocumentModel,
    DocumentVersionModel,
)
from ..storage import ConnectionSource
from ..tables import BLOCKS, DOCUMENT_SEARCH, DOCUMENT_VERSIONS, VERSION_BLOCKS
from .blocks import ActiveRecordBlockStore, BlockStore
from .documents import DocumentRowMapper

if TYPE_CHECKING:
    from rhosocial.activerecord.backend.expression.bases import SQLValue

__all__ = [
    "ActiveRecordBlockMaintenance",
    "BlockMaintenance",
    "VersionProjector",
]


class VersionProjector(Protocol):
    """Writes one version's search projection row."""

    async def project(self, document: Document, version: DocumentVersion) -> None:
        """Insert the projection row of ``version``, idempotently."""
        ...


class BlockMaintenance(ABC):
    """Port of the normalized-block maintenance jobs."""

    @abstractmethod
    async def backfill(self, *, limit: int = 100) -> int:
        """Expand unbackfilled versions' JSONB snapshots; returns the count."""

    @abstractmethod
    async def project_search(
        self,
        projector: VersionProjector,
        *,
        limit: int = 100,
    ) -> int:
        """Project unprojected versions from their assembled trees."""

    @abstractmethod
    async def collect_orphans(
        self,
        *,
        grace: timedelta = timedelta(hours=1),
        limit: int = 1_000,
    ) -> int:
        """Delete unreferenced block rows older than ``grace``; returns the count."""


class ActiveRecordBlockMaintenance(BlockMaintenance):
    """The maintenance jobs over the CMS models and the block store."""

    def __init__(
        self,
        connections: ConnectionSource | None = None,
        *,
        store: BlockStore | None = None,
    ) -> None:
        self._connections = connections
        self._store = store

    @asynccontextmanager
    async def _scope(self) -> AsyncIterator[Any]:
        if self._connections is None:
            yield DocumentModel.backend()
            return
        async with self._connections.connection() as backend:
            yield backend

    @property
    def store(self) -> BlockStore:
        """The block store the backfill and the reads use."""
        if self._store is None:
            raise ValueError("block maintenance needs a block store")
        return self._store

    @classmethod
    def source(cls, dialect: Any, name: str, schema: str | None, alias: str) -> Any:
        """One table as a FROM source, schema-qualified when given."""
        return NamedRelationRef(dialect, Table(dialect, name, schema_name=schema), alias=alias)

    async def backfill(self, *, limit: int = 100) -> int:
        """Expand the JSONB snapshot of versions without mapping rows."""
        async with self._scope() as backend:
            ids = await self.ids(backend, self.unbackfilled(backend, limit))
        expanded = 0
        for version_id in ids:
            row = cast(DocumentVersionModel | None, await DocumentVersionModel.find_one(version_id))
            if row is None:
                continue
            await self.store.save_version(
                version_id,
                BlockList.model_validate(row.blocks),
                at=row.created_at,
            )
            expanded += 1
        return expanded

    async def project_search(
        self,
        projector: VersionProjector,
        *,
        limit: int = 100,
    ) -> int:
        """Project versions the projection table does not name yet.

        The tree comes from the normalized mapping when it exists, and from
        the JSONB archive otherwise -- the projector only sees a ``BlockList``
        either way.
        """
        async with self._scope() as backend:
            ids = await self.ids(backend, self.unprojected(backend, limit))
        projected = 0
        for version_id in ids:
            row = cast(DocumentVersionModel | None, await DocumentVersionModel.find_one(version_id))
            if row is None:
                continue
            document_row = cast(DocumentModel | None, await DocumentModel.find_one(row.document_id))
            if document_row is None:
                continue
            trees = await self._store.load_versions([version_id]) if self._store else {}
            version = DocumentRowMapper.to_version(row, blocks=trees.get(version_id))
            await projector.project(
                DocumentRowMapper.to_document(document_row),
                version,
            )
            projected += 1
        return projected

    async def collect_orphans(
        self,
        *,
        grace: timedelta = timedelta(hours=1),
        limit: int = 1_000,
    ) -> int:
        """Delete unreferenced blocks older than the grace window."""
        cutoff = datetime.now(UTC) - grace
        async with self._scope() as backend:
            dialect = backend.dialect
            statement = DeleteStatement(
                dialect,
                tables=Table(dialect, BLOCKS, schema_name=backend.get_default_schema()),
                where=InPredicate(
                    dialect,
                    Column(dialect, "id"),
                    Subquery(dialect, self.orphan_candidates(backend, cutoff, limit)),
                ),
            )
            sql, params = statement.to_sql()
            result = await backend.execute(sql, params)
        return int(result.affected_rows or 0)

    @classmethod
    def orphan_candidates(cls, backend: Any, cutoff: datetime, limit: int) -> Any:
        """The oldest unreferenced block rows, at most ``limit`` of them."""
        dialect = backend.dialect
        schema = backend.get_default_schema()
        return QueryStatement(
            dialect,
            select=[Column(dialect, "id", "b")],
            from_=JoinClause(
                dialect,
                left_table=cls.source(dialect, BLOCKS, schema, "b"),
                right_table=cls.source(dialect, VERSION_BLOCKS, schema, "vb"),
                join_type="LEFT JOIN",
                condition=ComparisonPredicate(
                    dialect,
                    "=",
                    Column(dialect, "block_id", "vb"),
                    Column(dialect, "id", "b"),
                ),
            ),
            where=LogicalPredicate(
                dialect,
                "AND",
                IsNullPredicate(dialect, Column(dialect, "block_id", "vb")),
                ComparisonPredicate(
                    dialect,
                    "<",
                    Column(dialect, "created_at", "b"),
                    cast("SQLValue", Parameter(dialect, cutoff)),
                ),
            ),
            order_by=OrderByClause(
                dialect,
                expressions=[(Column(dialect, "created_at", "b"), "ASC")],
            ),
            limit_offset=LimitOffsetClause(dialect, limit=Parameter(dialect, limit)),
        )

    @classmethod
    def unbackfilled(cls, backend: Any, limit: int) -> Any:
        """Version ids with no mapping row, oldest first."""
        dialect = backend.dialect
        schema = backend.get_default_schema()
        return QueryStatement(
            dialect,
            select=[Column(dialect, "id", "v")],
            from_=JoinClause(
                dialect,
                left_table=cls.source(dialect, DOCUMENT_VERSIONS, schema, "v"),
                right_table=cls.source(dialect, VERSION_BLOCKS, schema, "vb"),
                join_type="LEFT JOIN",
                condition=ComparisonPredicate(
                    dialect,
                    "=",
                    Column(dialect, "version_id", "vb"),
                    Column(dialect, "id", "v"),
                ),
            ),
            where=IsNullPredicate(dialect, Column(dialect, "version_id", "vb")),
            order_by=OrderByClause(
                dialect,
                expressions=[(Column(dialect, "created_at", "v"), "ASC")],
            ),
            limit_offset=LimitOffsetClause(dialect, limit=Parameter(dialect, limit)),
        )

    @classmethod
    def unprojected(cls, backend: Any, limit: int) -> Any:
        """Version ids with no search projection row, oldest first."""
        dialect = backend.dialect
        schema = backend.get_default_schema()
        return QueryStatement(
            dialect,
            select=[Column(dialect, "id", "v")],
            from_=JoinClause(
                dialect,
                left_table=cls.source(dialect, DOCUMENT_VERSIONS, schema, "v"),
                right_table=cls.source(dialect, DOCUMENT_SEARCH, schema, "s"),
                join_type="LEFT JOIN",
                condition=ComparisonPredicate(
                    dialect,
                    "=",
                    Column(dialect, "version_id", "s"),
                    Column(dialect, "id", "v"),
                ),
            ),
            where=IsNullPredicate(dialect, Column(dialect, "version_id", "s")),
            order_by=OrderByClause(
                dialect,
                expressions=[(Column(dialect, "created_at", "v"), "ASC")],
            ),
            limit_offset=LimitOffsetClause(dialect, limit=Parameter(dialect, limit)),
        )

    @classmethod
    async def ids(cls, backend: Any, statement: Any) -> tuple[UUID, ...]:
        """Run an id query and normalize the column to UUIDs."""
        sql, params = statement.to_sql()
        result = await backend.execute(sql, params)
        return tuple(ActiveRecordBlockStore.uuid_of(row["id"]) for row in result.data or [])
