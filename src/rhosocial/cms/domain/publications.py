# src/rhosocial/cms/domain/publications.py
"""Publication pointers and the public projection they feed.

Public state is its own row, not a column of the document: publishing binds a
chosen immutable version to a channel, and editing the article afterwards moves
neither the pointer nor the versions. Unpublishing deactivates the pointer and
keeps every version. Only ``public`` visibility plus an active pointer feeds the
public projection.
"""

from __future__ import annotations

from typing import Any, ClassVar, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from ..errors import PublicationStateError
from .documents import Document
from .editing import DocumentEditor
from .versions import DocumentVersion


class Publication(BaseModel):
    """One publication pointer row.

    The active row for ``(document_id, channel)`` is the public pointer; older
    rows stay as history with ``active`` false. A pointer names one immutable
    version and never changes when a draft or a new head version appears.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_CHANNEL_LENGTH: ClassVar[int] = 50

    id: UUID
    document_id: UUID
    version_id: UUID
    channel: str = Field(
        min_length=1,
        max_length=MAX_CHANNEL_LENGTH,
        pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$",
    )
    published_at: AwareDatetime
    published_by: str = Field(min_length=1, max_length=255)
    active: bool = True
    deactivated_at: AwareDatetime | None = None
    deactivated_by: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def enforce_pointer_state(self) -> Self:
        if self.active:
            if self.deactivated_at is not None or self.deactivated_by is not None:
                raise ValueError("an active pointer carries no deactivation")
        else:
            if self.deactivated_at is None or self.deactivated_by is None:
                raise ValueError("an inactive pointer requires deactivated_at and deactivated_by")
            if self.deactivated_at < self.published_at:
                raise ValueError("deactivated_at cannot precede published_at")
        return self

    @classmethod
    def publish(
        cls,
        editor: DocumentEditor,
        version_id: UUID,
        *,
        channel: str,
        actor: str,
        at: AwareDatetime,
    ) -> Publication:
        """Point ``channel`` at a chosen version of ``editor``'s document.

        The version must exist in the document's immutable history; it does not
        have to be the head, and publishing never moves the head.
        """
        version = editor.history.get(version_id)
        return cls(
            id=uuid4(),
            document_id=editor.document.id,
            version_id=version.id,
            channel=channel,
            published_at=at,
            published_by=actor,
        )

    def deactivate(self, *, actor: str, at: AwareDatetime) -> Publication:
        """Return the inactive copy of this pointer."""
        if not self.active:
            raise PublicationStateError(self.id, "inactive", "deactivate")
        if at < self.published_at:
            raise ValueError("a deactivation cannot move time backwards")
        return Publication.model_validate(
            {
                **self.model_dump(),
                "active": False,
                "deactivated_at": at,
                "deactivated_by": actor,
            }
        )


class PublicArticle(BaseModel):
    """The only article shape a public projection may expose.

    Constructed through :meth:`project`, which returns ``None`` unless the
    pointer is active, names this version, and the document's visibility grants
    the public audience at the requested instant.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: Document
    version: DocumentVersion
    publication: Publication

    @classmethod
    def project(
        cls,
        *,
        document: Document,
        version: DocumentVersion,
        publication: Publication,
        at: AwareDatetime | None = None,
    ) -> PublicArticle | None:
        """Project the triple, or ``None`` when it is not public and active."""
        if not publication.active:
            return None
        if publication.document_id != document.id:
            return None
        if version.document_id != document.id:
            return None
        if publication.version_id != version.id:
            return None
        if not document.visibility.is_public_at(at):
            return None
        return cls(document=document, version=version, publication=publication)

    def as_dict(self) -> dict[str, Any]:
        """Plain JSON data for any protocol adapter."""
        return self.model_dump(mode="json")
