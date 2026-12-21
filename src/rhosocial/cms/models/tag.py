# src/rhosocial/cms/models/tag.py
"""Row model of ``cms.tags``: the cross-collection classification vocabulary.

A tag is an entity so articles can be members of it through
``cms.document_tags``; the document's own ``tags`` JSONB column stays the
denormalised article-level list used by reads.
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
    created_by: str
    created_at: datetime

    @classmethod
    def table_name(cls) -> str:
        return TAGS
