# src/rhosocial/cms/views.py
"""Protocol-neutral result envelopes (the V layer).

A V is plain data: no HTTP types, no rendering, no template names. Adapters
turn one into JSON, HTML or an MCP result; the action that builds it never
knows which. Projections here are read-only snapshots of domain values, so a
domain change cannot silently mutate an already-returned envelope.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from .domain import (
    BlockDiff,
    BlockList,
    Collection,
    Document,
    DocumentVersion,
    Draft,
    HeadingBlock,
    PublicArticle,
    Publication,
    Suggestion,
    SuggestionAcceptance,
    SuggestionStatus,
    Visibility,
)


class DocumentView(BaseModel):
    """Projection of one document's metadata and head state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    slug: str
    locale: str
    language: str
    translation_group: UUID
    title: str
    summary: str | None
    status: str
    tags: tuple[str, ...]
    collection_id: UUID | None
    metadata: dict[str, Any]
    metadata_schema_version: int | None
    visibility: Visibility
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
            language=document.language,
            translation_group=document.translation_group,
            title=document.title,
            summary=document.summary,
            status=document.status.value,
            tags=document.tags,
            collection_id=document.collection_id,
            metadata=document.metadata,
            metadata_schema_version=document.metadata_schema_version,
            visibility=document.visibility,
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


class CollectionView(BaseModel):
    """Projection of one collection and its schema version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    parent_id: UUID | None
    slug: str
    name: str
    description: str | None
    metadata_schema: dict[str, Any]
    schema_version: int
    visibility: Visibility
    created_by: str
    updated_by: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_collection(cls, collection: Collection) -> CollectionView:
        """Project a domain collection."""
        return cls(
            id=collection.id,
            parent_id=collection.parent_id,
            slug=collection.slug,
            name=collection.name,
            description=collection.description,
            metadata_schema=collection.metadata_schema.definition,
            schema_version=collection.metadata_schema.version,
            visibility=collection.visibility,
            created_by=collection.created_by,
            updated_by=collection.updated_by,
            created_at=collection.created_at,
            updated_at=collection.updated_at,
        )


class CollectionListView(BaseModel):
    """Bounded list of collections: the V envelope of ``collection.list``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[CollectionView, ...]
    total: int
    truncated: bool


class DocumentListView(BaseModel):
    """Bounded list of document metadata: the V envelope of ``document.list``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[DocumentView, ...]
    truncated: bool


class DraftView(BaseModel):
    """Projection of the mutable autosave row (never a version)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    base_version_id: UUID | None
    title: str
    summary: str | None
    blocks: BlockList
    block_schema_version: int
    revision: int
    updated_by: str
    updated_at: datetime

    @classmethod
    def from_draft(cls, draft: Draft) -> DraftView:
        """Project a domain autosave."""
        return cls(
            document_id=draft.document_id,
            base_version_id=draft.base_version_id,
            title=draft.title,
            summary=draft.summary,
            blocks=draft.blocks,
            block_schema_version=draft.block_schema_version,
            revision=draft.revision,
            updated_by=draft.updated_by,
            updated_at=draft.updated_at,
        )


class PublicationView(BaseModel):
    """Projection of one publication pointer row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    document_id: UUID
    version_id: UUID
    channel: str
    published_at: datetime
    published_by: str
    active: bool
    deactivated_at: datetime | None
    deactivated_by: str | None

    @classmethod
    def from_publication(cls, publication: Publication) -> PublicationView:
        """Project a domain pointer."""
        return cls(
            id=publication.id,
            document_id=publication.document_id,
            version_id=publication.version_id,
            channel=publication.channel,
            published_at=publication.published_at,
            published_by=publication.published_by,
            active=publication.active,
            deactivated_at=publication.deactivated_at,
            deactivated_by=publication.deactivated_by,
        )


class PublicArticleView(BaseModel):
    """The public projection: only public visibility plus an active pointer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: DocumentView
    version: VersionView
    publication: PublicationView

    @classmethod
    def from_public_article(cls, article: PublicArticle) -> PublicArticleView:
        """Project an already-checked public article."""
        return cls(
            document=DocumentView.from_document(article.document),
            version=VersionView.from_version(article.version),
            publication=PublicationView.from_publication(article.publication),
        )


class SuggestionView(BaseModel):
    """Projection of one stored suggestion; never a version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    document_id: UUID
    base_version_id: UUID
    action: str
    origin: str
    origin_model: str | None
    proposed_blocks: BlockList
    proposed_title: str | None
    note: str | None
    status: str
    created_by: str
    created_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    applied_version_id: UUID | None

    @classmethod
    def from_suggestion(cls, suggestion: Suggestion) -> SuggestionView:
        """Project a domain suggestion."""
        return cls(
            id=suggestion.id,
            document_id=suggestion.document_id,
            base_version_id=suggestion.base_version_id,
            action=suggestion.action.value,
            origin=suggestion.origin.value,
            origin_model=suggestion.origin_model,
            proposed_blocks=suggestion.proposed_blocks,
            proposed_title=suggestion.proposed_title,
            note=suggestion.note,
            status=suggestion.status.value,
            created_by=suggestion.created_by,
            created_at=suggestion.created_at,
            decided_by=suggestion.decided_by,
            decided_at=suggestion.decided_at,
            applied_version_id=suggestion.applied_version_id,
        )


class SectionView(BaseModel):
    """One section of one immutable version, bounded to ``max_chars``.

    The text is a plain projection (the block kind in brackets, then its
    readable payload), not HTML: an adapter that renders markup does so
    separately, and nothing here can exceed the requested budget.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    version_id: UUID
    version_no: int
    anchor: str
    title: str | None
    text: str
    truncated: bool

    @classmethod
    def from_section(
        cls,
        version: DocumentVersion,
        *,
        anchor: str,
        section: BlockList,
        max_chars: int,
    ) -> SectionView:
        """Project ``section`` of ``version``, cutting it at ``max_chars``."""
        full = "\n\n".join(cls.line_of(block) for block in section.blocks())
        opening = section.root[0] if section.root else None
        return cls(
            document_id=version.document_id,
            version_id=version.id,
            version_no=version.version_no,
            anchor=anchor,
            title=opening.text if isinstance(opening, HeadingBlock) else None,
            text=full[:max_chars],
            truncated=len(full) > max_chars,
        )

    @staticmethod
    def line_of(block: Any) -> str:
        """One block as a readable line: its kind, text and remaining payload."""
        payload = block.model_dump(mode="json")
        kind = str(payload.pop("type", "block"))
        payload.pop("id", None)
        text = payload.pop("text", None)
        if isinstance(text, str):
            rest = f" {json.dumps(payload, ensure_ascii=False)}" if payload else ""
            return f"[{kind}] {text}{rest}"
        return f"[{kind}] {json.dumps(payload, ensure_ascii=False)}"


class VersionTimelineView(BaseModel):
    """The immutable history of one document, newest first."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: DocumentView
    head_version_id: UUID | None
    versions: tuple[VersionView, ...]

    @classmethod
    def from_history(
        cls,
        document: Document,
        versions: tuple[DocumentVersion, ...],
    ) -> VersionTimelineView:
        """Project a full history, ordered by descending version number."""
        ordered = sorted(versions, key=lambda item: item.version_no, reverse=True)
        return cls(
            document=DocumentView.from_document(document),
            head_version_id=document.head_version_id,
            versions=tuple(VersionView.from_version(item) for item in ordered),
        )


class VersionDiffView(BaseModel):
    """A block-level comparison of two immutable versions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    from_version: VersionView
    to_version: VersionView
    diff: BlockDiff

    @classmethod
    def from_versions(
        cls,
        before: DocumentVersion,
        after: DocumentVersion,
    ) -> VersionDiffView:
        """Compare two snapshots of the same document."""
        return cls(
            document_id=before.document_id,
            from_version=VersionView.from_version(before),
            to_version=VersionView.from_version(after),
            diff=BlockDiff.between(before.blocks, after.blocks),
        )


class SuggestionReviewView(BaseModel):
    """One pending suggestion with its diff against the version it targets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    suggestion: SuggestionView
    base_version_no: int
    effective_status: SuggestionStatus
    stale: bool
    diff: BlockDiff


class SuggestionListView(BaseModel):
    """The pending suggestions of one document, oldest first."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: DocumentView
    head_version_id: UUID | None
    head_version_no: int | None = None
    items: tuple[SuggestionReviewView, ...]

    @property
    def total(self) -> int:
        """How many pending suggestions the page carries."""
        return len(self.items)


class SuggestionDecisionView(BaseModel):
    """The outcome of accepting one suggestion: decided proposal and new head."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    suggestion: SuggestionView
    document: DocumentView
    head: VersionView

    @classmethod
    def from_acceptance(cls, acceptance: SuggestionAcceptance) -> SuggestionDecisionView:
        """Project the atomic acceptance the editor produced."""
        return cls(
            suggestion=SuggestionView.from_suggestion(acceptance.suggestion),
            document=DocumentView.from_document(acceptance.document),
            head=VersionView.from_version(acceptance.version),
        )


class DraftCreatedView(BaseModel):
    """The MCP draft-creation envelope: ids plus the links a client opens."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    article_id: UUID
    version: int
    url: str
    edit_url: str
