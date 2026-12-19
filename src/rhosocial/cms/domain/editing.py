# src/rhosocial/cms/domain/editing.py
"""Atomic head changes: saves, rollbacks and suggestion decisions.

:class:`DocumentEditor` coordinates one document with its immutable version
history. Every operation validates first and returns a fully updated result
built from immutable values, so a raised error leaves no partial state
behind; when persistence arrives, one call maps to one transaction.
"""

from __future__ import annotations

from typing import Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, model_validator

from ..errors import StaleSuggestionError, SuggestionDocumentMismatchError
from .blocks import BlockList
from .documents import Document
from .suggestions import Suggestion
from .versions import DocumentVersion, VersionHistory, VersionSource


class SaveResult(BaseModel):
    """A committed head change: the document, the new version and the history."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: Document
    version: DocumentVersion
    history: VersionHistory

    @model_validator(mode="after")
    def enforce_head(self) -> Self:
        if self.document.head_version_id != self.version.id:
            raise ValueError("the document head must point at the new version")
        if self.history.latest() != self.version:
            raise ValueError("the new version must be the latest in the history")
        return self


class SuggestionAcceptance(BaseModel):
    """The combined outcome of accepting a suggestion.

    All four values belong to one atomic decision: the new version, the
    advanced document, the extended history and the decided suggestion.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: Document
    version: DocumentVersion
    history: VersionHistory
    suggestion: Suggestion

    @model_validator(mode="after")
    def enforce_decision(self) -> Self:
        if self.suggestion.applied_version_id != self.version.id:
            raise ValueError("the accepted suggestion must point at the new version")
        if self.document.head_version_id != self.version.id:
            raise ValueError("the document head must point at the new version")
        if self.history.latest() != self.version:
            raise ValueError("the new version must be the latest in the history")
        return self


class DocumentEditor(BaseModel):
    """One document together with its immutable version chain.

    Invariants:

    - the history belongs to the document;
    - ``revision`` equals the number of versions (every head change appends);
    - the head pointer is the latest version, or absent when there are none.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: Document
    history: VersionHistory

    @model_validator(mode="after")
    def enforce_consistency(self) -> Self:
        if self.history.document_id != self.document.id:
            raise ValueError("the history belongs to another document")
        if self.document.revision != len(self.history):
            raise ValueError("revision must equal the number of versions")
        head_id = self.document.head_version_id
        if head_id is None:
            if len(self.history):
                raise ValueError("a document without a head cannot have versions")
        else:
            latest = self.history.latest()
            if latest is None or latest.id != head_id:
                raise ValueError("the head must be the latest version")
        return self

    def commit(
        self,
        version: DocumentVersion,
        *,
        expected_revision: int,
    ) -> SaveResult:
        """Advance the head to ``version`` and append it to the history.

        The optimistic lock is checked by ``Document.advance_head`` before
        any updated value is produced.
        """
        document = self.document.advance_head(
            version.id,
            expected_revision,
            version.created_at,
        )
        history = self.history.append(version)
        return SaveResult(document=document, version=version, history=history)

    def save(
        self,
        *,
        expected_revision: int,
        blocks: BlockList,
        title: str,
        actor: str,
        at: AwareDatetime,
        summary: str | None = None,
        note: str | None = None,
    ) -> SaveResult:
        """Append an edit version based on the current head and advance it."""
        version = DocumentVersion.successor(
            document=self.document,
            version_no=self.history.next_version_no(),
            blocks=blocks,
            title=title,
            summary=summary,
            note=note,
            source=VersionSource.EDIT,
            base_version_id=self.document.head_version_id,
            suggestion_id=None,
            actor=actor,
            at=at,
        )
        return self.commit(version, expected_revision=expected_revision)

    def rollback(
        self,
        *,
        target_version_id: UUID,
        expected_revision: int,
        actor: str,
        at: AwareDatetime,
        note: str | None = None,
    ) -> SaveResult:
        """Create a new head version from the content of an older version.

        The old version is the new version's base; history is never
        rewritten, so a rollback is just another append.
        """
        target = self.history.get(target_version_id)
        version = DocumentVersion.successor(
            document=self.document,
            version_no=self.history.next_version_no(),
            blocks=target.blocks,
            title=target.title,
            summary=target.summary,
            note=note,
            source=VersionSource.ROLLBACK,
            base_version_id=target.id,
            suggestion_id=None,
            actor=actor,
            at=at,
        )
        return self.commit(version, expected_revision=expected_revision)

    def accept_suggestion(
        self,
        suggestion: Suggestion,
        *,
        expected_revision: int,
        actor: str,
        at: AwareDatetime,
    ) -> SuggestionAcceptance:
        """Accept a suggestion: create its version, advance head, decide it.

        Stale suggestions (base is not the current head) raise
        ``StaleSuggestionError``; they can only be rejected or rebased.
        """
        if suggestion.document_id != self.document.id:
            raise SuggestionDocumentMismatchError(
                suggestion_id=suggestion.id,
                document_id=self.document.id,
                actual_document_id=suggestion.document_id,
            )
        head_id = self.document.head_version_id
        suggestion.check_decidable(head_id)
        base = self.history.get(suggestion.base_version_id)
        version = DocumentVersion.successor(
            document=self.document,
            version_no=self.history.next_version_no(),
            blocks=suggestion.proposed_blocks,
            title=(
                suggestion.proposed_title if suggestion.proposed_title is not None else base.title
            ),
            summary=base.summary,
            note=suggestion.note,
            source=VersionSource.SUGGESTION,
            base_version_id=suggestion.base_version_id,
            suggestion_id=suggestion.id,
            actor=actor,
            at=at,
        )
        committed = self.commit(version, expected_revision=expected_revision)
        accepted = suggestion.accept(
            applied_version_id=version.id,
            decided_by=actor,
            decided_at=at,
            head_version_id=suggestion.base_version_id,
        )
        return SuggestionAcceptance(
            document=committed.document,
            version=version,
            history=committed.history,
            suggestion=accepted,
        )

    def reject_suggestion(
        self,
        suggestion: Suggestion,
        *,
        actor: str,
        at: AwareDatetime,
    ) -> Suggestion:
        """Reject a suggestion without touching the document or its head."""
        if suggestion.document_id != self.document.id:
            raise SuggestionDocumentMismatchError(
                suggestion_id=suggestion.id,
                document_id=self.document.id,
                actual_document_id=suggestion.document_id,
            )
        return suggestion.reject(decided_by=actor, decided_at=at)

    def rebase_suggestion(
        self,
        suggestion: Suggestion,
        *,
        proposed_blocks: BlockList | None = None,
    ) -> Suggestion:
        """Re-base a suggestion onto the current head.

        ``proposed_blocks`` should be the re-derived proposal for the new
        base; the suggestion engine, not this domain object, knows how to
        re-apply a patch.
        """
        if suggestion.document_id != self.document.id:
            raise SuggestionDocumentMismatchError(
                suggestion_id=suggestion.id,
                document_id=self.document.id,
                actual_document_id=suggestion.document_id,
            )
        head_id = self.document.head_version_id
        if head_id is None:
            raise StaleSuggestionError(
                suggestion.id,
                suggestion.base_version_id,
                None,
            )
        return suggestion.rebase(head_id, proposed_blocks)
