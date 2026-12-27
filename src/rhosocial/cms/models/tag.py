# src/rhosocial/cms/models/tag.py
"""Row model of ``cms.tags``: the cross-collection classification vocabulary.

A tag is an entity so articles can be members of it through
``cms.document_tags``; the document's own ``tags`` JSONB column is a
compatibility mirror of that mapping, written by the same transaction.
``normalized_name`` carries the unique index; ``merged_into_id`` is the
one-hop tombstone a merge leaves behind.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import TAGS
from .base import CmsRowModel


class TagModel(CmsRowModel):
    """One row of ``cms.tags``."""

    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    name: str
    normalized_name: str
    slug: str
    description: str | None = None
    cover_media_id: UUID | None = None
    seo_title: str | None = None
    seo_description: str | None = None
    noindex: bool = False
    is_internal: bool = False
    merged_into_id: UUID | None = None
    created_by: str
    created_at: datetime
    updated_by: str | None = None
    updated_at: datetime | None = None

    @classmethod
    def table_name(cls) -> str:
        return TAGS
