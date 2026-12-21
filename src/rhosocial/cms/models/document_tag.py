# src/rhosocial/cms/models/document_tag.py
"""Row model of ``cms.document_tags``: article membership in a tag.

The pair ``(document_id, tag_id)`` is unique; the surrogate ``id`` keeps the
row addressable by the ActiveRecord primary key conventions.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import DOCUMENT_TAGS
from .base import CmsRowModel


class DocumentTagModel(CmsRowModel):
    """One membership row of ``cms.document_tags``."""

    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    document_id: UUID
    tag_id: UUID
    assigned_by: str
    assigned_at: datetime

    @classmethod
    def table_name(cls) -> str:
        return DOCUMENT_TAGS
