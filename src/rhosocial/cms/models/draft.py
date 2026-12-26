# src/rhosocial/cms/models/draft.py
"""Row model of ``cms.drafts``: the mutable autosave working copy.

One row per document (``document_id`` is the primary key), overwritten by
autosave; ``session_id`` names the editing session that owns it. It is
deliberately not a version table: there is no version number, no append-only
history and no head pointer here.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from pydantic import Field
from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import DRAFTS
from .base import CmsRowModel, JsonbFieldsMixin


class DraftModel(JsonbFieldsMixin, CmsRowModel):
    """One row of ``cms.drafts``.

    ``version_id`` is the working copy's mapping namespace: the draft's blocks
    live in ``cms.version_blocks`` under this id (a draft is not a version row,
    so the id is not a foreign key). ``blocks`` stays as the JSONB snapshot
    until the normalized read is switched on, then as archive.
    """

    __jsonb_fields__: ClassVar[tuple[str, ...]] = ("blocks",)
    __primary_key__: ClassVar[str] = "document_id"

    c: ClassVar[FieldProxy] = FieldProxy()

    document_id: UUID
    session_id: UUID
    version_id: UUID | None = None
    base_version_id: UUID | None = None
    title: str
    summary: str | None = None
    blocks: list[dict[str, Any]] = Field(default_factory=list)
    block_schema_version: int = 1
    revision: int = 0
    updated_by: str
    updated_at: datetime

    @classmethod
    def table_name(cls) -> str:
        return DRAFTS
