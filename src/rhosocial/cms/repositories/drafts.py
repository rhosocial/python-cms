# src/rhosocial/cms/repositories/drafts.py
"""The autosave port and its ActiveRecord implementation.

An upsert is the only write: ``cms.drafts`` is keyed by the document, so a
second autosave overwrites the first row instead of appending. Nothing here
touches ``cms.document_versions`` or the document head.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import cast
from uuid import UUID

from ..domain import Draft
from ..models import DraftModel
from .documents import DocumentRowMapper


class DraftRepository(ABC):
    """Persistence port of mutable autosave rows."""

    @abstractmethod
    async def get(self, document_id: UUID) -> Draft | None:
        """Return the stored autosave of a document, or ``None``."""

    @abstractmethod
    async def upsert(self, draft: Draft) -> Draft:
        """Insert or overwrite the single autosave row of the document."""


class ActiveRecordDraftRepository(DraftRepository):
    """Upserts autosaves through ``cms.drafts``."""

    async def get(self, document_id: UUID) -> Draft | None:
        row = cast(DraftModel | None, await DraftModel.find_one(document_id))
        if row is None:
            return None
        return DocumentRowMapper.to_draft(row)

    async def upsert(self, draft: Draft) -> Draft:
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
