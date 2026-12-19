# src/rhosocial/cms/domain/suggestions.py
"""Suggestions: proposed content changes with an explicit lifecycle.

A suggestion is anchored to the version it was written against
(``base_version_id``). It is never applied silently: if the document head has
moved on, the suggestion is stale and must be rejected or explicitly rebased
(project rules 3 and 4). Accepting one is a single atomic operation performed
by :class:`rhosocial.cms.domain.editing.DocumentEditor`.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from ..errors import StaleSuggestionError, SuggestionStateError
from .blocks import BlockList
from .documents import Document


class SuggestionAction(StrEnum):
    """What kind of change a suggestion proposes."""

    REWRITE = "rewrite"
    SHORTEN = "shorten"
    TRANSLATE = "translate"
    CUSTOM = "custom"


class SuggestionOrigin(StrEnum):
    """Who or what produced a suggestion."""

    HUMAN = "human"
    MODEL = "model"
    IMPORT = "import"


class SuggestionStatus(StrEnum):
    """Lifecycle states; accepted and rejected are terminal."""

    OPEN = "open"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    STALE = "stale"


class Suggestion(BaseModel):
    """A proposed block snapshot anchored to one base version.

    ``proposed_blocks`` is the full block list the document would have after
    acceptance. The suggestion engine (a later service) derives it; rebasing
    is where it re-derives the proposal against a new base.

    Invariants:

    - open and stale suggestions carry no decision fields;
    - accepted suggestions name the version they produced;
    - rejected suggestions never do;
    - decision timestamps cannot precede creation;
    - ``origin_model`` is set exactly for model-origin suggestions.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    document_id: UUID
    base_version_id: UUID
    action: SuggestionAction
    origin: SuggestionOrigin
    origin_model: str | None = Field(default=None, max_length=100)
    proposed_blocks: BlockList
    proposed_title: str | None = Field(
        default=None,
        max_length=Document.MAX_TITLE_LENGTH,
    )
    note: str | None = Field(default=None, max_length=2_000)
    status: SuggestionStatus = SuggestionStatus.OPEN
    created_by: str = Field(min_length=1, max_length=255)
    created_at: AwareDatetime
    decided_by: str | None = Field(default=None, max_length=255)
    decided_at: AwareDatetime | None = None
    applied_version_id: UUID | None = None

    @model_validator(mode="after")
    def enforce_lifecycle(self) -> Self:
        decided = self.decided_by is not None or self.decided_at is not None
        if self.status in (SuggestionStatus.ACCEPTED, SuggestionStatus.REJECTED):
            if self.decided_by is None or self.decided_at is None:
                raise ValueError("a decided suggestion requires decided_by and decided_at")
            if self.decided_at < self.created_at:
                raise ValueError("decided_at cannot precede created_at")
        elif decided or self.applied_version_id is not None:
            raise ValueError("an open or stale suggestion cannot carry decision fields")
        if self.status is SuggestionStatus.ACCEPTED and self.applied_version_id is None:
            raise ValueError("an accepted suggestion requires applied_version_id")
        if self.status is SuggestionStatus.REJECTED and self.applied_version_id is not None:
            raise ValueError("a rejected suggestion cannot carry applied_version_id")
        if self.origin is SuggestionOrigin.MODEL and self.origin_model is None:
            raise ValueError("a model-origin suggestion requires origin_model")
        if self.origin is not SuggestionOrigin.MODEL and self.origin_model is not None:
            raise ValueError("origin_model is only valid for model-origin suggestions")
        if self.proposed_title is not None and not self.proposed_title.strip():
            raise ValueError("proposed_title must be non-blank when present")
        return self

    def is_stale_against(self, head_version_id: UUID | None) -> bool:
        """Whether an open suggestion no longer matches the document head."""
        return self.status is SuggestionStatus.OPEN and self.base_version_id != head_version_id

    def effective_status(self, head_version_id: UUID | None) -> SuggestionStatus:
        """The status a reader should see, accounting for head drift.

        A suggestion whose base is no longer the head is stale even while its
        stored status is still open.
        """
        if self.is_stale_against(head_version_id):
            return SuggestionStatus.STALE
        return self.status

    def check_transition(self, requested: str, *allowed: SuggestionStatus) -> None:
        """Raise ``SuggestionStateError`` unless the status is allowed."""
        if self.status not in allowed:
            raise SuggestionStateError(
                suggestion_id=self.id,
                current=self.status.value,
                requested=requested,
            )

    def check_decidable(self, head_version_id: UUID | None) -> None:
        """Raise unless the suggestion can be accepted against the head.

        A stale stored status or a base that differs from the head both
        refuse acceptance; the explicit rebase path is ``rebase``.
        """
        if self.status is SuggestionStatus.STALE:
            raise StaleSuggestionError(
                self.id,
                self.base_version_id,
                head_version_id,
            )
        self.check_transition("accept", SuggestionStatus.OPEN)
        if self.base_version_id != head_version_id:
            raise StaleSuggestionError(
                self.id,
                self.base_version_id,
                head_version_id,
            )

    def mark_stale(self) -> Suggestion:
        """Return a stale copy of an open suggestion."""
        self.check_transition("mark stale", SuggestionStatus.OPEN)
        return Suggestion.model_validate({**self.model_dump(), "status": SuggestionStatus.STALE})

    def rebase(
        self,
        base_version_id: UUID,
        proposed_blocks: BlockList | None = None,
    ) -> Suggestion:
        """Return a copy re-based onto ``base_version_id`` and reopened.

        The suggestion engine must pass the re-derived ``proposed_blocks``
        when the old proposal no longer applies to the new base; the domain
        only enforces that rebasing is an explicit act.
        """
        self.check_transition(
            "rebase",
            SuggestionStatus.OPEN,
            SuggestionStatus.STALE,
        )
        changes: dict[str, object] = {
            "base_version_id": base_version_id,
            "status": SuggestionStatus.OPEN,
        }
        if proposed_blocks is not None:
            changes["proposed_blocks"] = proposed_blocks
        return Suggestion.model_validate({**self.model_dump(), **changes})

    def accept(
        self,
        *,
        applied_version_id: UUID,
        decided_by: str,
        decided_at: AwareDatetime,
        head_version_id: UUID | None,
    ) -> Suggestion:
        """Return the accepted copy, refusing a stale base."""
        self.check_decidable(head_version_id)
        return Suggestion.model_validate(
            {
                **self.model_dump(),
                "status": SuggestionStatus.ACCEPTED,
                "decided_by": decided_by,
                "decided_at": decided_at,
                "applied_version_id": applied_version_id,
            }
        )

    def reject(self, *, decided_by: str, decided_at: AwareDatetime) -> Suggestion:
        """Return the rejected copy.

        Rejection is allowed from open or stale: deciding against a stale
        proposal is always safe because it changes no document content.
        """
        self.check_transition(
            "reject",
            SuggestionStatus.OPEN,
            SuggestionStatus.STALE,
        )
        return Suggestion.model_validate(
            {
                **self.model_dump(),
                "status": SuggestionStatus.REJECTED,
                "decided_by": decided_by,
                "decided_at": decided_at,
            }
        )
