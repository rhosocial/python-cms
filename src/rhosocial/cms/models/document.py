# src/rhosocial/cms/models/document.py
"""Row model of ``cms.documents``: one locale variant and its head pointer.

The row carries metadata and the pointer to the current head version; the
version snapshots themselves are rows of ``cms.document_versions`` and are
append-only (project rule 2). ``revision`` is the optimistic-lock counter, not
the edit version number.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from pydantic import Field
from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import DOCUMENTS
from .base import CmsRowModel, JsonbFieldsMixin


class DocumentModel(JsonbFieldsMixin, CmsRowModel):
    """One row of ``cms.documents``.

    ``head_version_id`` is a plain UUID rather than a foreign key: the head
    points into ``document_versions`` while every version points back at its
    document, so a database-level constraint would be circular. The head is
    validated in the same transaction that advances it, and the domain model
    refuses a head that does not belong to the document.
    """

    __jsonb_fields__: ClassVar[tuple[str, ...]] = ("tags", "metadata", "visibility")
    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    slug: str
    locale: str
    translation_group: UUID
    title: str
    summary: str | None = None
    kind: str = "article"
    layout: str = "article"
    status: str = "draft"
    tags: list[str] = Field(default_factory=list)
    collection_id: UUID | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    metadata_schema_version: int | None = None
    visibility: dict[str, Any] = Field(default_factory=dict)
    head_version_id: UUID | None = None
    revision: int = 0
    created_by: str
    updated_by: str
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None

    @classmethod
    def table_name(cls) -> str:
        return DOCUMENTS
