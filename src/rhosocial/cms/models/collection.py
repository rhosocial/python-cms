# src/rhosocial/cms/models/collection.py
"""Row model of ``cms.collections``: the nestable article groupings.

A collection owns an article-metadata schema and its version. ``parent_id`` is
a self-reference, so a collection is either a root or a child of another one;
the tree rules (no cycle, unique sibling slug) live in the domain.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from pydantic import Field
from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import COLLECTIONS
from .base import CmsRowModel, JsonbFieldsMixin


class CollectionModel(JsonbFieldsMixin, CmsRowModel):
    """One row of ``cms.collections``."""

    __jsonb_fields__: ClassVar[tuple[str, ...]] = ("metadata_schema", "visibility")
    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    parent_id: UUID | None = None
    slug: str
    name: str
    description: str | None = None
    landing_document_id: UUID | None = None
    metadata_schema: dict[str, Any] = Field(default_factory=dict)
    schema_version: int = 1
    visibility: dict[str, Any] = Field(default_factory=dict)
    numbering_scope: str = "collection"
    toc_depth: int = 0
    default_media_mode: str = "linked"
    created_by: str
    updated_by: str
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None

    @classmethod
    def table_name(cls) -> str:
        return COLLECTIONS
