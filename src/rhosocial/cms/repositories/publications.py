# src/rhosocial/cms/repositories/publications.py
"""The publication port and its ActiveRecord implementation.

The active row of ``(document_id, channel)`` is the public pointer. Publishing
a new version deactivates the previous pointer and inserts a new row, so the
history stays complete; unpublishing only deactivates. Neither path touches the
document or its versions.

Concurrent publishes are serialised by the partial unique index on the active
pair: the loser's INSERT fails instead of creating a second pointer.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import cast
from uuid import UUID

from pydantic import AwareDatetime

from ..domain import DocumentVersion, PublicArticle, Publication
from ..errors import PublicationNotFoundError
from ..models import DocumentModel, DocumentVersionModel, PublicationModel
from .documents import DocumentRowMapper


class PublicationRepository(ABC):
    """Persistence port of the publication pointers."""

    @abstractmethod
    async def get_active(self, document_id: UUID, channel: str) -> Publication | None:
        """Return the active pointer of a channel, or ``None``."""

    @abstractmethod
    async def history(self, document_id: UUID) -> tuple[Publication, ...]:
        """Every pointer row of a document, oldest first."""

    @abstractmethod
    async def publish(self, publication: Publication) -> Publication:
        """Make ``publication`` the active pointer of its channel."""

    @abstractmethod
    async def unpublish(
        self,
        document_id: UUID,
        channel: str,
        *,
        actor: str,
        at: AwareDatetime,
    ) -> Publication:
        """Deactivate the active pointer and return its inactive copy."""

    @abstractmethod
    async def public_article(
        self,
        document_id: UUID,
        channel: str,
        at: AwareDatetime | None = None,
    ) -> PublicArticle | None:
        """Project the published version only when it is public and active."""


class ActiveRecordPublicationRepository(PublicationRepository):
    """Reads and writes publication pointers through ``cms.publications``."""

    async def get_active(self, document_id: UUID, channel: str) -> Publication | None:
        row = cast(
            PublicationModel | None,
            await PublicationModel.find_one(
                {"document_id": document_id, "channel": channel, "active": True}
            ),
        )
        if row is None:
            return None
        return DocumentRowMapper.to_publication(row)

    async def history(self, document_id: UUID) -> tuple[Publication, ...]:
        rows = cast(
            list[PublicationModel],
            await PublicationModel.find_all({"document_id": document_id}),
        )
        publications = [DocumentRowMapper.to_publication(row) for row in rows]
        return tuple(sorted(publications, key=lambda item: item.published_at))

    async def publish(self, publication: Publication) -> Publication:
        active_rows = cast(
            list[PublicationModel],
            await PublicationModel.find_all(
                {
                    "document_id": publication.document_id,
                    "channel": publication.channel,
                    "active": True,
                }
            ),
        )
        for row in active_rows:
            row.active = False
            row.deactivated_at = publication.published_at
            row.deactivated_by = publication.published_by
            await row.save()
        await DocumentRowMapper.from_publication(publication).save()
        return publication

    async def unpublish(
        self,
        document_id: UUID,
        channel: str,
        *,
        actor: str,
        at: AwareDatetime,
    ) -> Publication:
        row = cast(
            PublicationModel | None,
            await PublicationModel.find_one(
                {"document_id": document_id, "channel": channel, "active": True}
            ),
        )
        if row is None:
            raise PublicationNotFoundError(document_id, channel)
        deactivated = DocumentRowMapper.to_publication(row).deactivate(actor=actor, at=at)
        row.active = False
        row.deactivated_at = deactivated.deactivated_at
        row.deactivated_by = deactivated.deactivated_by
        await row.save()
        return deactivated

    async def public_article(
        self,
        document_id: UUID,
        channel: str,
        at: AwareDatetime | None = None,
    ) -> PublicArticle | None:
        document_row = cast(DocumentModel | None, await DocumentModel.find_one(document_id))
        if document_row is None or document_row.deleted_at is not None:
            return None
        publication_row = cast(
            PublicationModel | None,
            await PublicationModel.find_one(
                {"document_id": document_id, "channel": channel, "active": True}
            ),
        )
        if publication_row is None:
            return None
        version_row = cast(
            DocumentVersionModel | None,
            await DocumentVersionModel.find_one(publication_row.version_id),
        )
        if version_row is None:
            return None
        version: DocumentVersion = DocumentRowMapper.to_version(version_row)
        return PublicArticle.project(
            document=DocumentRowMapper.to_document(document_row),
            version=version,
            publication=DocumentRowMapper.to_publication(publication_row),
            at=at,
        )
