# src/rhosocial/cms/models/collection_member.py
"""Row model of ``cms.collection_members``: one document's place in a collection.

The natural key ``(collection_id, document_id)`` is the primary key, so the
model uses the composite-key mixin instead of a surrogate id. ``position`` is
unique per collection (a deferrable constraint, so a reorder can rewrite the
whole list in one transaction); ``pinned_version_id`` names an immutable
version and is never resolved to a head here.
"""

from __future__ import annotations

from typing import ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy
from rhosocial.activerecord.field import CompositePKMixin

from ..tables import COLLECTION_MEMBERS
from .base import CmsRowModel


class CollectionMemberModel(CompositePKMixin, CmsRowModel):
    """One row of ``cms.collection_members``."""

    __primary_key__: ClassVar[tuple[str, str]] = ("collection_id", "document_id")

    c: ClassVar[FieldProxy] = FieldProxy()

    collection_id: UUID
    document_id: UUID
    position: int
    role: str = "chapter"
    pinned_version_id: UUID | None = None
    excluded: bool = False

    @classmethod
    def table_name(cls) -> str:
        return COLLECTION_MEMBERS
