# src/rhosocial/cms/repositories/documents.py
"""The document read port and its ActiveRecord implementation.

The port speaks domain objects only: callers never see a row model, and the
mapping between the two lives in :class:`DocumentRowMapper` in one place. The
ActiveRecord implementation runs on the async track, matching the first
release's async-only surface set (FastAPI + MCP); a synchronous twin arrives
with the CLI fourth surface.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain import (
    BlockList,
    Document,
    DocumentStatus,
    DocumentVersion,
    Locale,
    Suggestion,
    SuggestionAction,
    SuggestionOrigin,
    SuggestionStatus,
    VersionSource,
)
from ..errors import VersionNotFoundError
from ..models import DocumentModel, DocumentVersionModel, SuggestionModel


class DocumentDetail(BaseModel):
    """A document together with its head version: the read shape of ``document.get``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: Document
    head: DocumentVersion | None = None


class DocumentRowMapper:
    """Converts between CMS domain objects and ``cms.*`` row models.

    Every pair is bidirectional: ``to_*`` projects a row into the domain value
    a reader gets, ``from_*`` builds the row a write would persist. Keeping both
    directions here means a column change is one edit, not a search.
    """

    @staticmethod
    def to_document(row: DocumentModel) -> Document:
        """Project a ``cms.documents`` row into the domain document."""
        return Document(
            id=row.id,
            slug=row.slug,
            locale=Locale(row.locale),
            translation_group=row.translation_group,
            title=row.title,
            summary=row.summary,
            status=DocumentStatus(row.status),
            tags=tuple(row.tags),
            head_version_id=row.head_version_id,
            revision=row.revision,
            created_by=row.created_by,
            updated_by=row.updated_by,
            created_at=row.created_at,
            updated_at=row.updated_at,
            deleted_at=row.deleted_at,
        )

    @staticmethod
    def from_document(document: Document) -> DocumentModel:
        """Build the row a write of ``document`` persists."""
        return DocumentModel.model_validate(
            {
                "id": document.id,
                "slug": document.slug,
                "locale": document.locale.root,
                "translation_group": document.translation_group,
                "title": document.title,
                "summary": document.summary,
                "status": document.status.value,
                "tags": list(document.tags),
                "head_version_id": document.head_version_id,
                "revision": document.revision,
                "created_by": document.created_by,
                "updated_by": document.updated_by,
                "created_at": document.created_at,
                "updated_at": document.updated_at,
                "deleted_at": document.deleted_at,
            }
        )

    @staticmethod
    def to_version(row: DocumentVersionModel) -> DocumentVersion:
        """Project a ``cms.document_versions`` row into the domain version."""
        return DocumentVersion(
            id=row.id,
            document_id=row.document_id,
            version_no=row.version_no,
            title=row.title,
            summary=row.summary,
            blocks=BlockList.model_validate(row.blocks),
            block_schema_version=row.block_schema_version,
            note=row.note,
            source=VersionSource(row.source),
            base_version_id=row.base_version_id,
            suggestion_id=row.suggestion_id,
            created_by=row.created_by,
            created_at=row.created_at,
        )

    @staticmethod
    def from_version(version: DocumentVersion) -> DocumentVersionModel:
        """Build the row an append of ``version`` inserts."""
        return DocumentVersionModel.model_validate(
            {
                "id": version.id,
                "document_id": version.document_id,
                "version_no": version.version_no,
                "title": version.title,
                "summary": version.summary,
                "blocks": version.blocks.model_dump(mode="json"),
                "block_schema_version": version.block_schema_version,
                "note": version.note,
                "source": version.source.value,
                "base_version_id": version.base_version_id,
                "suggestion_id": version.suggestion_id,
                "created_by": version.created_by,
                "created_at": version.created_at,
            }
        )

    @staticmethod
    def to_suggestion(row: SuggestionModel) -> Suggestion:
        """Project a ``cms.suggestions`` row into the domain suggestion."""
        return Suggestion(
            id=row.id,
            document_id=row.document_id,
            base_version_id=row.base_version_id,
            action=SuggestionAction(row.action),
            origin=SuggestionOrigin(row.origin),
            origin_model=row.origin_model,
            proposed_blocks=BlockList.model_validate(row.proposed_blocks),
            proposed_title=row.proposed_title,
            note=row.note,
            status=SuggestionStatus(row.status),
            created_by=row.created_by,
            created_at=row.created_at,
            decided_by=row.decided_by,
            decided_at=row.decided_at,
            applied_version_id=row.applied_version_id,
        )

    @staticmethod
    def from_suggestion(suggestion: Suggestion) -> SuggestionModel:
        """Build the row a write of ``suggestion`` persists."""
        return SuggestionModel.model_validate(
            {
                "id": suggestion.id,
                "document_id": suggestion.document_id,
                "base_version_id": suggestion.base_version_id,
                "action": suggestion.action.value,
                "origin": suggestion.origin.value,
                "origin_model": suggestion.origin_model,
                "proposed_blocks": suggestion.proposed_blocks.model_dump(mode="json"),
                "proposed_title": suggestion.proposed_title,
                "note": suggestion.note,
                "status": suggestion.status.value,
                "created_by": suggestion.created_by,
                "created_at": suggestion.created_at,
                "decided_by": suggestion.decided_by,
                "decided_at": suggestion.decided_at,
                "applied_version_id": suggestion.applied_version_id,
            }
        )


class DocumentRepository(ABC):
    """The document aggregate's persistence port.

    Implementations return domain values and ``None`` for "no such live
    document"; the controller decides which error that becomes.
    """

    @abstractmethod
    async def get(self, document_id: UUID) -> DocumentDetail | None:
        """Return the document and its head version, or ``None``."""


class ActiveRecordDocumentRepository(DocumentRepository):
    """Reads document aggregates through the ``cms.*`` ActiveRecord models."""

    async def get(self, document_id: UUID) -> DocumentDetail | None:
        # ``find_one`` is declared to return the framework base record; the
        # cast restores what the class actually is.
        row = cast(DocumentModel | None, await DocumentModel.find_one(document_id))
        if row is None or row.deleted_at is not None:
            return None
        head: DocumentVersion | None = None
        if row.head_version_id is not None:
            version_row = cast(
                DocumentVersionModel | None,
                await DocumentVersionModel.find_one(row.head_version_id),
            )
            if version_row is None:
                raise VersionNotFoundError(document_id, row.head_version_id)
            head = DocumentRowMapper.to_version(version_row)
        return DocumentDetail(
            document=DocumentRowMapper.to_document(row),
            head=head,
        )
