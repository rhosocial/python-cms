# src/rhosocial/cms/repositories/collections.py
"""The collection port and its ActiveRecord implementation.

Reads return domain collections; a soft-deleted row is invisible, exactly like
a deleted document.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast
from uuid import UUID

from ..domain import Collection
from ..models import CollectionModel
from ..storage import ConnectionSource
from .documents import DocumentRowMapper


class CollectionRepository(ABC):
    """Persistence port of the collection tree."""

    @abstractmethod
    async def get(self, collection_id: UUID) -> Collection | None:
        """Return one live collection, or ``None``."""

    @abstractmethod
    async def list_all(self) -> tuple[Collection, ...]:
        """Return every live collection."""

    @abstractmethod
    async def add(self, collection: Collection) -> Collection:
        """Persist a new collection and return it."""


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

    async def list_all(self) -> tuple[Collection, ...]:
        async with self._scope():
            rows = cast(list[CollectionModel], await CollectionModel.find_all())
        return tuple(DocumentRowMapper.to_collection(row) for row in rows if row.deleted_at is None)

    async def add(self, collection: Collection) -> Collection:
        async with self._scope():
            row = DocumentRowMapper.from_collection(collection)
            await row.save()
        return collection
