# src/rhosocial/cms/models/editing_session.py
"""Row model of ``cms.editing_sessions``: which version is being edited.

At most one row per document is ``open`` (a partial unique index enforces it).
The row carries the current holder's secret hash and the last-seen client
metadata; the raw secret is never stored. Terminal rows are kept as the
audit trail of the editing attempt.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import EDITING_SESSIONS
from .base import CmsRowModel


class EditingSessionModel(CmsRowModel):
    """One row of ``cms.editing_sessions``."""

    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    document_id: UUID
    base_version_id: UUID | None = None
    status: str
    created_by: str
    created_at: datetime
    updated_at: datetime
    committed_version_id: UUID | None = None
    holder_secret_hash: str
    holder_label: str | None = None
    holder_user_agent: str | None = None
    holder_ip: str | None = None
    holder_seen_at: datetime

    @classmethod
    def table_name(cls) -> str:
        return EDITING_SESSIONS
