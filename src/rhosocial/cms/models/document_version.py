# src/rhosocial/cms/models/document_version.py
"""Row model of ``cms.document_versions``: the immutable snapshots.

A version is only ever INSERTed. Nothing in this package updates or deletes a
row of this table (project rule 2); a content change -- a rollback included --
is a new row and a moved head pointer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from pydantic import Field
from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import DOCUMENT_VERSIONS
from .base import CmsRowModel, JsonbFieldsMixin


class DocumentVersionModel(JsonbFieldsMixin, CmsRowModel):
    """One row of ``cms.document_versions``.

    ``blocks`` is an ordered JSONB snapshot of the block list
    (``block_schema_version`` says which shape it has). ``base_version_id``
    records the parent snapshot; the first version has none.
    """

    __jsonb_fields__: ClassVar[tuple[str, ...]] = ("blocks",)
    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    document_id: UUID
    version_no: int
    title: str
    summary: str | None = None
    blocks: list[dict[str, Any]] = Field(default_factory=list)
    block_schema_version: int = 1
    note: str | None = None
    source: str = "edit"
    base_version_id: UUID | None = None
    suggestion_id: UUID | None = None
    created_by: str
    created_at: datetime

    @classmethod
    def table_name(cls) -> str:
        return DOCUMENT_VERSIONS
