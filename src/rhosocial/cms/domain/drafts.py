# src/rhosocial/cms/domain/drafts.py
"""Autosave drafts: the mutable working copy, never a version.

A draft row is upserted at whatever rate the editor autosaves; a version row is
append-only and is created only by an explicit commit (save, accepted
suggestion, rollback, publish). Keeping them in separate tables is what makes
"autosave is not a version" a structural fact rather than a convention: a draft
has no version number, is keyed by the document, and is overwritten in place.

The draft remembers the version it was derived from (``base_version_id``), which
is what a later commit uses for conflict detection.
"""

from __future__ import annotations

from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from ..errors import AutosaveConflictError
from .blocks import BlockList, BlockSchema
from .documents import Document
from .versions import DocumentVersion


class Draft(BaseModel):
    """One document's mutable autosave snapshot.

    Unlike :class:`~rhosocial.cms.domain.versions.DocumentVersion` this model is
    not frozen: the row is updated in place on every autosave. ``revision``
    counts autosaves of this draft (an optimistic-lock token for concurrent
    editors), not document head changes; ``base_version_id`` is the immutable
    version the draft started from.
    """

    model_config = ConfigDict(extra="forbid")

    session_id: UUID
    document_id: UUID
    base_version_id: UUID | None = None
    title: str = Field(min_length=1, max_length=Document.MAX_TITLE_LENGTH)
    summary: str | None = Field(default=None, max_length=Document.MAX_SUMMARY_LENGTH)
    blocks: BlockList
    block_schema_version: int = Field(default=BlockSchema.VERSION, ge=1)
    revision: int = Field(default=0, ge=0)
    updated_by: str = Field(min_length=1, max_length=255)
    updated_at: AwareDatetime

    @model_validator(mode="after")
    def enforce_base(self) -> Draft:
        if self.base_version_id == self.document_id:
            raise ValueError("a draft's base is a version id, not the document id")
        return self

    @classmethod
    def from_version(
        cls,
        version: DocumentVersion,
        *,
        session_id: UUID,
        actor: str,
        at: AwareDatetime,
    ) -> Draft:
        """Start a session's draft from an immutable version."""
        return cls(
            session_id=session_id,
            document_id=version.document_id,
            base_version_id=version.id,
            title=version.title,
            summary=version.summary,
            blocks=version.blocks,
            block_schema_version=version.block_schema_version,
            revision=0,
            updated_by=actor,
            updated_at=at,
        )

    def next_save(
        self,
        *,
        blocks: BlockList,
        title: str,
        summary: str | None,
        actor: str,
        at: AwareDatetime,
        expected_revision: int | None = None,
    ) -> Draft:
        """Return this autosave's successor.

        ``expected_revision`` is the autosave revision the caller last saw; a
        mismatch raises ``AutosaveConflictError`` before any new value exists.
        """
        if expected_revision is not None and expected_revision != self.revision:
            raise AutosaveConflictError(
                self.document_id,
                expected_revision,
                self.revision,
            )
        if at < self.updated_at:
            raise ValueError("an autosave cannot move time backwards")
        return Draft(
            session_id=self.session_id,
            document_id=self.document_id,
            base_version_id=self.base_version_id,
            title=title,
            summary=summary,
            blocks=blocks,
            block_schema_version=self.block_schema_version,
            revision=self.revision + 1,
            updated_by=actor,
            updated_at=at,
        )
