# src/rhosocial/cms/models/draft_change.py
"""Row model of ``cms.draft_changes``: the editing session's append-only log.

One row per working-copy change; the primary key is ``(session_id, revision)``
and ``(session_id, idempotency_key)`` is unique, so a retried command batch is
a no-op and never a second edit. The service trims the log by entry count; rows
are never removed by age.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from pydantic import Field
from rhosocial.activerecord.base.field_proxy import FieldProxy
from rhosocial.activerecord.field import CompositePKMixin

from ..tables import DRAFT_CHANGES
from .base import CmsRowModel, JsonbFieldsMixin


class DraftChangeModel(JsonbFieldsMixin, CompositePKMixin, CmsRowModel):  # type: ignore[misc]
    """One row of ``cms.draft_changes``."""

    __jsonb_fields__: ClassVar[tuple[str, ...]] = ("commands",)
    __primary_key__: ClassVar[tuple[str, str]] = ("session_id", "revision")

    c: ClassVar[FieldProxy] = FieldProxy()

    session_id: UUID
    revision: int
    idempotency_key: str
    actor: str
    at: datetime
    commands: list[dict[str, Any]] = Field(default_factory=list)

    @classmethod
    def table_name(cls) -> str:
        return DRAFT_CHANGES
