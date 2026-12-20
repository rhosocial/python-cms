# src/rhosocial/cms/views.py
"""Protocol-neutral result envelopes (the V layer).

A V is plain data: no HTTP types, no rendering, no template names. Adapters
turn one into JSON, HTML or an MCP result; the action that builds it never
knows which. Projections here are read-only snapshots of domain values, so a
domain change cannot silently mutate an already-returned envelope.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from .domain import BlockList, Document, DocumentVersion


class DocumentView(BaseModel):
    """Projection of one document's metadata and head state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    slug: str
    locale: str
    translation_group: UUID
    title: str
    summary: str | None
    status: str
    tags: tuple[str, ...]
    head_version_id: UUID | None
    revision: int
    created_by: str
    updated_by: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_document(cls, document: Document) -> DocumentView:
        """Project a domain document."""
        return cls(
            id=document.id,
            slug=document.slug,
            locale=document.locale.root,
            translation_group=document.translation_group,
            title=document.title,
            summary=document.summary,
            status=document.status.value,
            tags=document.tags,
            head_version_id=document.head_version_id,
            revision=document.revision,
            created_by=document.created_by,
            updated_by=document.updated_by,
            created_at=document.created_at,
            updated_at=document.updated_at,
        )


class VersionView(BaseModel):
    """Projection of one immutable version snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    document_id: UUID
    version_no: int
    title: str
    summary: str | None
    blocks: BlockList
    block_schema_version: int
    note: str | None
    source: str
    base_version_id: UUID | None
    suggestion_id: UUID | None
    created_by: str
    created_at: datetime

    @classmethod
    def from_version(cls, version: DocumentVersion) -> VersionView:
        """Project a domain version."""
        return cls(
            id=version.id,
            document_id=version.document_id,
            version_no=version.version_no,
            title=version.title,
            summary=version.summary,
            blocks=version.blocks,
            block_schema_version=version.block_schema_version,
            note=version.note,
            source=version.source.value,
            base_version_id=version.base_version_id,
            suggestion_id=version.suggestion_id,
            created_by=version.created_by,
            created_at=version.created_at,
        )


class DocumentDetailView(BaseModel):
    """V envelope of ``document.get``: a document and its head version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: DocumentView
    head: VersionView | None = None

    @classmethod
    def from_parts(
        cls,
        document: Document,
        head: DocumentVersion | None,
    ) -> DocumentDetailView:
        """Assemble the envelope from the two domain values."""
        return cls(
            document=DocumentView.from_document(document),
            head=VersionView.from_version(head) if head is not None else None,
        )

    def as_dict(self) -> dict[str, Any]:
        """Plain JSON data for any protocol adapter."""
        return self.model_dump(mode="json")
