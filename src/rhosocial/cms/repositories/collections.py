# src/rhosocial/cms/repositories/collections.py
"""The collection port and its ActiveRecord implementation.

Reads return domain collections; a soft-deleted row is invisible, exactly like
a deleted document.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import ClassVar, cast
from uuid import UUID

from ..domain import Collection, LabelCandidate, LabelSnapshot
from ..errors import CollectionNotFoundError
from ..models import CollectionModel
from ..storage import ConnectionSource
from .documents import DocumentRowMapper


class CollectionRepository(ABC):
    """Persistence port of the collection tree."""

    @abstractmethod
    async def get(self, collection_id: UUID) -> Collection | None:
        """Return one live collection, or ``None``."""

    @abstractmethod
    async def get_many(self, collection_ids: Sequence[UUID]) -> tuple[Collection, ...]:
        """Return the named live collections; missing ones are omitted."""

    @abstractmethod
    async def get_by_slug(self, slug: str) -> Collection | None:
        """Return the live root collection with this slug, or ``None``."""

    @abstractmethod
    async def list_all(self) -> tuple[Collection, ...]:
        """Return every live collection."""

    @abstractmethod
    async def add(self, collection: Collection) -> Collection:
        """Persist a new collection and return it."""

    @abstractmethod
    async def update(self, collection: Collection) -> Collection:
        """Persist changes to an existing collection and return it."""


class CollectionLabelDirectory:
    """The collection vocabulary as a bounded, case-insensitive label source.

    Collections are a small tree, so one read lists the live rows and every
    named label is matched against it: exact folded name first, then prefixes,
    at most ``LIMIT`` candidates. Nothing is matched by slug or id -- a model
    names a collection the way a reader does.
    """

    LIMIT: ClassVar[int] = LabelSnapshot.LIMIT

    def __init__(self, collections: CollectionRepository) -> None:
        self._collections = collections

    async def load(self, labels: Sequence[str]) -> LabelSnapshot:
        """Read the live collections once and fill every named label."""
        rows = await self._collections.list_all()
        entries: dict[str, tuple[LabelCandidate, ...]] = {}
        for label in labels:
            key = label.strip().casefold()
            if not key or key in entries:
                continue
            entries[key] = self.ordered(key, rows)
        return LabelSnapshot(entries)

    @classmethod
    def ordered(
        cls,
        key: str,
        rows: Sequence[Collection],
    ) -> tuple[LabelCandidate, ...]:
        """Exact folded names first, then prefixes, in folded-name order."""
        exact: list[Collection] = []
        prefix: list[Collection] = []
        for row in rows:
            folded = row.name.casefold()
            if folded == key:
                exact.append(row)
            elif folded.startswith(key):
                prefix.append(row)
        ordered = sorted(exact, key=cls.sort_key) + sorted(prefix, key=cls.sort_key)
        return tuple(LabelCandidate(id=row.id, label=row.name) for row in ordered[: cls.LIMIT])

    @staticmethod
    def sort_key(collection: Collection) -> tuple[str, str]:
        """Deterministic order: folded name, then id."""
        return collection.name.casefold(), str(collection.id)


class ActiveRecordCollectionRepository(CollectionRepository):
    """Reads and writes collections through ``cms.collections``."""

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self) -> AsyncIterator[None]:
        if self._connections is None:
            yield
            return
        async with self._connections.connection():
            yield

    async def get(self, collection_id: UUID) -> Collection | None:
        async with self._scope():
            row = cast(CollectionModel | None, await CollectionModel.find_one(collection_id))
        if row is None or row.deleted_at is not None:
            return None
        return DocumentRowMapper.to_collection(row)

    async def get_many(self, collection_ids: Sequence[UUID]) -> tuple[Collection, ...]:
        """Read the named collections in one query, dropping soft-deleted rows."""
        wanted = list(collection_ids)
        if not wanted:
            return ()
        async with self._scope():
            rows = cast(
                list[CollectionModel],
                await CollectionModel.find_all(CollectionModel.c.id.in_(wanted)),
            )
        return tuple(DocumentRowMapper.to_collection(row) for row in rows if row.deleted_at is None)

    async def get_by_slug(self, slug: str) -> Collection | None:
        async with self._scope():
            rows = cast(list[CollectionModel], await CollectionModel.find_all({"slug": slug}))
        for row in rows:
            if row.deleted_at is None and row.parent_id is None:
                return DocumentRowMapper.to_collection(row)
        return None

    async def list_all(self) -> tuple[Collection, ...]:
        async with self._scope():
            rows = cast(list[CollectionModel], await CollectionModel.find_all())
        return tuple(DocumentRowMapper.to_collection(row) for row in rows if row.deleted_at is None)

    async def add(self, collection: Collection) -> Collection:
        async with self._scope():
            row = DocumentRowMapper.from_collection(collection)
            await row.save()
        return collection

    async def update(self, collection: Collection) -> Collection:
        async with self._scope():
            row = cast(CollectionModel | None, await CollectionModel.find_one(collection.id))
            if row is None:
                raise CollectionNotFoundError(collection.id)
            updated = DocumentRowMapper.from_collection(collection)
            for name in (
                "parent_id",
                "slug",
                "name",
                "description",
                "metadata_schema",
                "schema_version",
                "visibility",
                "numbering_scope",
                "toc_depth",
                "default_media_mode",
                "updated_by",
                "updated_at",
                "deleted_at",
            ):
                setattr(row, name, getattr(updated, name))
            await row.save()
        return collection
