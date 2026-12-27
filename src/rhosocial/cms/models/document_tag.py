# src/rhosocial/cms/models/document_tag.py
"""Row model of ``cms.document_tags``: article membership in a tag.

The natural key ``(document_id, tag_id)`` is the primary key, so the model uses
the composite-key mixin (the same shape as ``cms.collection_members``) instead
of a surrogate id. A membership has no state beyond its audit stamp.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy
from rhosocial.activerecord.field import CompositePKMixin

from ..tables import DOCUMENT_TAGS
from .base import CmsRowModel


class DocumentTagModel(CompositePKMixin, CmsRowModel):  # type: ignore[misc]
    """One membership row of ``cms.document_tags``."""

    __primary_key__: ClassVar[tuple[str, str]] = ("document_id", "tag_id")

    c: ClassVar[FieldProxy] = FieldProxy()

    document_id: UUID
    tag_id: UUID
    assigned_by: str
    assigned_at: datetime
    position: int = 0
    is_primary: bool = False

    @classmethod
    def table_name(cls) -> str:
        return DOCUMENT_TAGS
