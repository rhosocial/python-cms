# src/rhosocial/cms/repositories/drafts.py
"""The autosave port and its ActiveRecord implementation.

An upsert is the only write: ``cms.drafts`` is keyed by the document, so a
second autosave overwrites the first row instead of appending. Nothing here
touches ``cms.document_versions`` or the document head.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast
from uuid import UUID

from ..domain import Draft
from ..models import DraftModel
from ..storage import ConnectionSource
from .documents import DocumentRowMapper


class DraftRepository(ABC):
    """Persistence port of mutable autosave rows."""

    @abstractmethod
    async def get(self, document_id: UUID) -> Draft | None:
        """Return the stored autosave of a document, or ``None``."""

    @abstractmethod
    async def upsert(self, draft: Draft) -> Draft:
        """Insert or overwrite the single autosave row of the document."""

    @abstractmethod
    async def delete(self, document_id: UUID) -> None:
        """Drop the autosave row; a committed draft has become a version."""


class ActiveRecordDraftRepository(DraftRepository):
    """Upserts autosaves through ``cms.drafts``."""

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self, *, write: bool = False) -> AsyncIterator[None]:
        if self._connections is None:
            yield
            return
        async with self._connections.connection() as backend:
            if write:
                async with backend.transaction():
                    yield
            else:
                yield

    async def get(self, document_id: UUID) -> Draft | None:
        async with self._scope():
            row = cast(DraftModel | None, await DraftModel.find_one(document_id))
        if row is None:
            return None
        return DocumentRowMapper.to_draft(row)

    async def upsert(self, draft: Draft) -> Draft:
        async with self._scope(write=True):
            row = cast(DraftModel | None, await DraftModel.find_one(draft.document_id))
            if row is None:
                await DocumentRowMapper.from_draft(draft).save()
                return draft
            row.base_version_id = draft.base_version_id
            row.title = draft.title
            row.summary = draft.summary
            row.blocks = [block.model_dump(mode="json") for block in draft.blocks.root]
            row.block_schema_version = draft.block_schema_version
            row.revision = draft.revision
            row.updated_by = draft.updated_by
            row.updated_at = draft.updated_at
            await row.save()
        return draft

    async def delete(self, document_id: UUID) -> None:
        async with self._scope(write=True):
            row = cast(DraftModel | None, await DraftModel.find_one(document_id))
            if row is not None:
                await row.delete()
