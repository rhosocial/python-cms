# src/rhosocial/cms/models/draft.py
"""Row model of ``cms.drafts``: the mutable autosave working copy.

One row per document (``document_id`` is the primary key), overwritten by
autosave. It is deliberately not a version table: there is no version number,
no append-only history and no head pointer here.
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
    """One row of ``cms.drafts``."""

    __jsonb_fields__: ClassVar[tuple[str, ...]] = ("blocks",)
    __primary_key__: ClassVar[str] = "document_id"

    c: ClassVar[FieldProxy] = FieldProxy()

    document_id: UUID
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
