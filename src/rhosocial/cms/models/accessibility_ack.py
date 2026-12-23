# src/rhosocial/cms/models/accessibility_ack.py
"""Row model of ``cms.accessibility_acks``: one accepted warning.

The natural key ``(version_id, code, actor)`` is the primary key, so the table
uses the composite-key mixin instead of a surrogate id. A row has no state
beyond its reason and its timestamp: it is written once and never updated.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy
from rhosocial.activerecord.field import CompositePKMixin

from ..tables import ACCESSIBILITY_ACKS
from .base import CmsRowModel


class AccessibilityAckModel(CompositePKMixin, CmsRowModel):  # type: ignore[misc]
    """One acknowledgement row of ``cms.accessibility_acks``."""

    __primary_key__: ClassVar[tuple[str, str, str]] = ("version_id", "code", "actor")

    c: ClassVar[FieldProxy] = FieldProxy()

    document_id: UUID
    version_id: UUID
    code: str
    actor: str
    reason: str
    created_at: datetime

    @classmethod
    def table_name(cls) -> str:
        return ACCESSIBILITY_ACKS
