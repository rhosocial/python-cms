# src/rhosocial/cms/repositories/drafts.py
"""The autosave port and its ActiveRecord implementation.

An upsert is the only write: ``cms.drafts`` is keyed by the document, so a
second autosave overwrites the first row instead of appending. Nothing here
touches ``cms.document_versions`` or the document head.

A draft is also a block-mapping namespace (``drafts.version_id``): its blocks
are ``cms.version_blocks`` rows under that id, rewritten in place on every
autosave while unchanged block rows are reused. The JSONB snapshot on the draft
row is written alongside until the normalized read is switched on, then stays
as archive.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast
from uuid import UUID, uuid4

from ..domain import Draft
from ..models import DraftModel
from ..storage import ConnectionSource
from .blocks import BlockStore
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
    """Upserts autosaves through ``cms.drafts``.

    ``blocks`` is the normalized block store. When it is present the draft's
    working copy is written there as well (mapping rows under the draft's
    ``version_id``); without it the row keeps only the JSONB snapshot, which is
    what a unit test or a JSONB-only deployment needs.
    """

    def __init__(
        self,
        connections: ConnectionSource | None = None,
        *,
        blocks: BlockStore | None = None,
    ) -> None:
        self._connections = connections
        self._blocks = blocks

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
            blocks = None
            if row is not None and self._blocks is not None and row.version_id is not None:
                trees = await self._blocks.load_versions([row.version_id])
                blocks = trees.get(row.version_id)
        if row is None:
            return None
        return DocumentRowMapper.to_draft(row, blocks=blocks)

    async def upsert(self, draft: Draft) -> Draft:
        async with self._scope(write=True):
            row = cast(DraftModel | None, await DraftModel.find_one(draft.document_id))
            if row is None:
                version_id = self.working_id(None)
                if self._blocks is not None and version_id is not None:
                    await self._blocks.save_working(
                        version_id,
                        draft.blocks,
                        at=draft.updated_at,
                    )
                await DocumentRowMapper.from_draft(draft, version_id=version_id).save()
                return draft
            if self._blocks is not None:
                if row.version_id is None:
                    row.version_id = uuid4()
                await self._blocks.save_working(
                    row.version_id,
                    draft.blocks,
                    at=draft.updated_at,
                )
            row.session_id = draft.session_id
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
            if row is None:
                return
            if self._blocks is not None and row.version_id is not None:
                await self._blocks.drop_working(row.version_id)
            await row.delete()

    def working_id(self, existing: UUID | None) -> UUID | None:
        """The mapping namespace of a draft: reused when known, else fresh.

        Without a block store there is no mapping, so no id is minted.
        """
        if self._blocks is None:
            return existing
        return existing if existing is not None else uuid4()
