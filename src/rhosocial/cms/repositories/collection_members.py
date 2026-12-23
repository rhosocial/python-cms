# src/rhosocial/cms/repositories/collection_members.py
"""The collection-member port and its ActiveRecord implementation.

Members form the composition of one collection: the port reads and rewrites
the ordered list, and the domain aggregate validates every transition before
anything is persisted. ``replace`` exists because reordering and renumbering
are one all-or-nothing operation: the whole list is deleted and re-inserted in
one transaction, which the deferrable position constraint permits.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import cast
from uuid import UUID

from ..domain import CollectionMember
from ..errors import CollectionMemberNotFoundError, DuplicateCollectionMemberError
from ..models import CollectionMemberModel
from ..storage import ConnectionSource
from .documents import DocumentRowMapper


class CollectionMemberRepository(ABC):
    """Persistence port of a collection's ordered members."""

    @abstractmethod
    async def list_for(self, collection_id: UUID) -> tuple[CollectionMember, ...]:
        """Every member of one collection, in position order."""

    @abstractmethod
    async def list_for_document(self, document_id: UUID) -> tuple[CollectionMember, ...]:
        """Every membership of one document, ordered by collection and position."""

    @abstractmethod
    async def get(self, collection_id: UUID, document_id: UUID) -> CollectionMember | None:
        """One member, or ``None``."""

    @abstractmethod
    async def add(self, member: CollectionMember) -> CollectionMember:
        """Persist a new member; a duplicate document is refused."""

    @abstractmethod
    async def update(self, member: CollectionMember) -> CollectionMember:
        """Persist one member's fields; the document and collection are its key."""

    @abstractmethod
    async def remove(self, collection_id: UUID, document_id: UUID) -> None:
        """Delete one member."""

    @abstractmethod
    async def replace(
        self,
        collection_id: UUID,
        members: Sequence[CollectionMember],
    ) -> tuple[CollectionMember, ...]:
        """Rewrite the whole member list in one transaction."""


class ActiveRecordCollectionMemberRepository(CollectionMemberRepository):
    """Reads and writes members through ``cms.collection_members``."""

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self, *, write: bool = False) -> AsyncIterator[None]:
        """Borrow a connection for one section, in a transaction when writing."""
        if self._connections is None:
            yield
            return
        async with self._connections.connection() as backend:
            if write:
                async with backend.transaction():
                    yield
            else:
                yield

    async def list_for(self, collection_id: UUID) -> tuple[CollectionMember, ...]:
        async with self._scope():
            rows = cast(
                list[CollectionMemberModel],
                await CollectionMemberModel.find_all(
                    CollectionMemberModel.c.collection_id == collection_id
                ),
            )
        members = [DocumentRowMapper.to_collection_member(row) for row in rows]
        return tuple(sorted(members, key=lambda member: member.position))

    async def list_for_document(self, document_id: UUID) -> tuple[CollectionMember, ...]:
        """Read one document's memberships through the ``document_id`` index."""
        async with self._scope():
            rows = cast(
                list[CollectionMemberModel],
                await CollectionMemberModel.find_all(
                    CollectionMemberModel.c.document_id == document_id
                ),
            )
        members = [DocumentRowMapper.to_collection_member(row) for row in rows]
        return tuple(sorted(members, key=lambda member: (member.collection_id, member.position)))

    async def get(self, collection_id: UUID, document_id: UUID) -> CollectionMember | None:
        async with self._scope():
            row = cast(
                CollectionMemberModel | None,
                await CollectionMemberModel.find_one((collection_id, document_id)),
            )
        if row is None:
            return None
        return DocumentRowMapper.to_collection_member(row)

    async def add(self, member: CollectionMember) -> CollectionMember:
        async with self._scope(write=True):
            existing = cast(
                CollectionMemberModel | None,
                await CollectionMemberModel.find_one((member.collection_id, member.document_id)),
            )
            if existing is not None:
                raise DuplicateCollectionMemberError(
                    member.collection_id,
                    member.document_id,
                )
            await DocumentRowMapper.from_collection_member(member).save()
        return member

    async def update(self, member: CollectionMember) -> CollectionMember:
        async with self._scope(write=True):
            row = cast(
                CollectionMemberModel | None,
                await CollectionMemberModel.find_one((member.collection_id, member.document_id)),
            )
            if row is None:
                raise CollectionMemberNotFoundError(
                    member.collection_id,
                    member.document_id,
                )
            row.position = member.position
            row.role = member.role.value
            row.pinned_version_id = member.pinned_version_id
            row.excluded = member.excluded
            await row.save()
        return member

    async def remove(self, collection_id: UUID, document_id: UUID) -> None:
        async with self._scope(write=True):
            row = cast(
                CollectionMemberModel | None,
                await CollectionMemberModel.find_one((collection_id, document_id)),
            )
            if row is None:
                raise CollectionMemberNotFoundError(collection_id, document_id)
            await row.delete()

    async def replace(
        self,
        collection_id: UUID,
        members: Sequence[CollectionMember],
    ) -> tuple[CollectionMember, ...]:
        for member in members:
            if member.collection_id != collection_id:
                raise CollectionMemberNotFoundError(collection_id, member.document_id)
        async with self._scope(write=True):
            rows = cast(
                list[CollectionMemberModel],
                await CollectionMemberModel.find_all(
                    CollectionMemberModel.c.collection_id == collection_id
                ),
            )
            for row in rows:
                await row.delete()
            for member in members:
                await DocumentRowMapper.from_collection_member(member).save()
        return tuple(sorted(members, key=lambda member: member.position))
