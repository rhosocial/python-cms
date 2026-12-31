# src/rhosocial/cms/models/copilot_session.py
"""Row models of the copilot conversation tables.

``CopilotSessionModel`` is the owner row with the optimistic-lock counter and
the summary boundary; ``CopilotMessageModel`` is one append-only thread entry
whose typed parts live in a JSONB column as assist JSON -- every part carries
its ``schema_version`` and is decoded through ``MessagePart.from_json`` (see
:class:`rhosocial.cms.domain.copilot.CopilotPartCodec`). Neither model knows a
protocol: the service decides transitions, the repository maps rows to domain
values.

The table names come from :mod:`rhosocial.cms.tables`; this table's PostgreSQL
declaration lives in
:mod:`rhosocial.cms.models.impl.postgres.copilot_sessions`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from pydantic import Field
from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import COPILOT_MESSAGES, COPILOT_SESSIONS
from .base import CmsRowModel, JsonbFieldsMixin


class CopilotSessionModel(CmsRowModel):
    """One row of ``copilot_sessions``."""

    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    document_id: UUID | None = None
    created_by: str
    title: str | None = None
    context_summary: str | None = None
    summarized_through: UUID | None = None
    revision: int = 0
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None

    @classmethod
    def table_name(cls) -> str:
        return COPILOT_SESSIONS


class CopilotMessageModel(JsonbFieldsMixin, CmsRowModel):
    """One row of ``copilot_messages``; ``(session_id, seq)`` is unique."""

    __jsonb_fields__: ClassVar[tuple[str, ...]] = ("parts",)
    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    session_id: UUID
    seq: int
    role: str
    parts: list[dict[str, Any]] = Field(default_factory=list)
    model: str | None = None
    provider_request_id: str | None = None
    token_count: int | None = None
    interrupted: bool = False
    created_at: datetime

    @classmethod
    def table_name(cls) -> str:
        return COPILOT_MESSAGES
