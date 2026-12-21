# src/rhosocial/cms/models/publication.py
"""Row model of ``cms.publications``: the publication pointer history.

At most one row per ``(document_id, channel)`` is active; a partial unique index
in the DDL enforces it. The row names an immutable version, so editing the
document can never move it.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import PUBLICATIONS
from .base import CmsRowModel


class PublicationModel(CmsRowModel):
    """One row of ``cms.publications``."""

    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    document_id: UUID
    version_id: UUID
    channel: str
    published_at: datetime
    published_by: str
    active: bool = True
    deactivated_at: datetime | None = None
    deactivated_by: str | None = None

    @classmethod
    def table_name(cls) -> str:
        return PUBLICATIONS
