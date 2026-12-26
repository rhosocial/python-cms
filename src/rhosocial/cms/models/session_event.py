# src/rhosocial/cms/models/session_event.py
"""Row model of ``cms.session_events``: the editing session's timeline.

One row per lifecycle transition (begin, takeover, commit, discard, stale).
The holder metadata is a snapshot taken at that moment, so "who took this
session over, from where" stays answerable after the session's holder changes.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import SESSION_EVENTS
from .base import CmsRowModel


class SessionEventModel(CmsRowModel):
    """One row of ``cms.session_events``."""

    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    session_id: UUID
    kind: str
    actor: str
    at: datetime
    holder_label: str | None = None
    holder_user_agent: str | None = None
    holder_ip: str | None = None

    @classmethod
    def table_name(cls) -> str:
        return SESSION_EVENTS
