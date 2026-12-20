# src/rhosocial/cms/models/suggestion.py
"""Row model of ``cms.suggestions``: proposed changes with a lifecycle.

A suggestion is anchored to the version it was written against
(``base_version_id``). Deciding one changes only its own status fields: an
accepted suggestion also names the version it produced, but the version itself
is inserted by the acceptance transaction, never here (project rule 3).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from pydantic import Field
from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import SUGGESTIONS
from .base import CmsRowModel, JsonbFieldsMixin


class SuggestionModel(JsonbFieldsMixin, CmsRowModel):
    """One row of ``cms.suggestions``.

    ``proposed_blocks`` is the full block list the document would have after
    acceptance; ``status`` is one of the domain's lifecycle states and is
    enforced there. Once decided, a suggestion is never rewritten in place.
    """

    __jsonb_fields__: ClassVar[tuple[str, ...]] = ("proposed_blocks",)
    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    document_id: UUID
    base_version_id: UUID
    action: str
    origin: str
    origin_model: str | None = None
    proposed_blocks: list[dict[str, Any]] = Field(default_factory=list)
    proposed_title: str | None = None
    note: str | None = None
    status: str = "open"
    created_by: str
    created_at: datetime
    decided_by: str | None = None
    decided_at: datetime | None = None
    applied_version_id: UUID | None = None

    @classmethod
    def table_name(cls) -> str:
        return SUGGESTIONS
