# src/rhosocial/cms/services/content.py
"""Application services behind the first action slice.

Each service owns one aggregate's use cases: it loads through a repository
port, applies the domain transition and persists the result. Actions stay thin
(parse typed input, call one service method, return its V) and no service knows
which protocol invoked it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ..domain import (
    Collection,
    CollectionSchema,
    Document,
    DocumentVersion,
    Draft,
    Publication,
    VersionSource,
)
from ..errors import CollectionNotFoundError, DocumentNotFoundError, MetadataError
from ..inputs import (
    CollectionCreateInput,
    CollectionListInput,
    DocumentCreateInput,
    DocumentGetInput,
    DocumentListInput,
    DraftAutosaveInput,
    PublishInput,
    UnpublishInput,
)
from ..repositories import (
    CollectionRepository,
    DocumentDetail,
    DocumentRepository,
    DraftRepository,
    PublicationRepository,
)
from ..views import (
    CollectionListView,
    CollectionView,
    DocumentDetailView,
    DocumentListView,
    DocumentView,
    DraftView,
    PublicationView,
)

__all__ = [
    "Clock",
    "CollectionService",
    "DocumentService",
    "DraftService",
    "FixedClock",
    "PublicationService",
]


class Clock:
    """The one place the services read the current instant."""

    def now(self) -> datetime:
        """The current aware UTC instant."""
        return datetime.now(UTC)


class FixedClock(Clock):
    """A clock pinned to one instant, for deterministic tests and replays."""

    def __init__(self, instant: datetime) -> None:
        self._instant = instant

    def now(self) -> datetime:
        return self._instant


class CollectionService:
    """Create and list the collection tree."""

    def __init__(self, collections: CollectionRepository, clock: Clock) -> None:
        self._collections = collections
        self._clock = clock

    async def create(self, request: CollectionCreateInput, *, actor: str) -> CollectionView:
        """Create one collection, refusing a parent that does not exist."""
        if request.parent_id is not None:
            parent = await self._collections.get(request.parent_id)
            if parent is None:
                raise CollectionNotFoundError(request.parent_id)
        now = self._clock.now()
        collection = Collection(
            id=uuid4(),
            parent_id=request.parent_id,
            slug=request.slug,
            name=request.name,
            description=request.description,
            metadata_schema=CollectionSchema(
                definition=request.metadata_schema,
                version=request.schema_version,
            ),
            visibility=request.visibility,
            created_by=actor,
            updated_by=actor,
            created_at=now,
            updated_at=now,
        )
        stored = await self._collections.add(collection)
        return CollectionView.from_collection(stored)

    async def list_items(self, request: CollectionListInput, *, actor: str) -> CollectionListView:
        """List the collections under one parent, bounded by ``limit``."""
        collections = await self._collections.list_all()
        if request.parent_id is not None:
            collections = tuple(item for item in collections if item.parent_id == request.parent_id)
        ordered = tuple(sorted(collections, key=lambda item: (item.slug, item.id)))
        page = ordered[: request.limit]
        return CollectionListView(
            items=tuple(CollectionView.from_collection(item) for item in page),
            total=len(ordered),
            truncated=len(page) < len(ordered),
        )


class DocumentService:
    """Create, read and list documents."""

    def __init__(
        self,
        documents: DocumentRepository,
        collections: CollectionRepository,
        clock: Clock,
    ) -> None:
        self._documents = documents
        self._collections = collections
        self._clock = clock

    async def get(self, request: DocumentGetInput, *, actor: str) -> DocumentDetailView:
        """Read one document together with its head version."""
        detail = await self._documents.get(request.document_id)
        if detail is None:
            raise DocumentNotFoundError(request.document_id)
        return DocumentDetailView.from_parts(detail.document, detail.head)

    async def create(self, request: DocumentCreateInput, *, actor: str) -> DocumentDetailView:
        """Create a document and its first immutable version.

        When the document names a collection, the collection's metadata schema
        validates the metadata and the document records the schema version it
        was written against. ``metadata=None`` (absent) and ``metadata={}``
        (explicitly empty) are kept distinct at the input boundary but both are
        validated: an empty mapping must still satisfy the required fields.
        Metadata without a collection is refused rather than stored
        uninterpreted.
        """
        now = self._clock.now()
        metadata: dict[str, Any] = request.metadata if request.metadata is not None else {}
        metadata_schema_version: int | None = None
        if request.collection_id is not None:
            collection = await self._collections.get(request.collection_id)
            if collection is None:
                raise CollectionNotFoundError(request.collection_id)
            metadata = collection.metadata_schema.validate_metadata(metadata)
            metadata_schema_version = collection.metadata_schema.version
        elif request.metadata:
            raise MetadataError("$", "metadata requires the collection that defines its schema")

        document = Document(
            id=uuid4(),
            slug=request.slug,
            locale=request.locale,
            translation_group=request.translation_group or uuid4(),
            title=request.title,
            summary=request.summary,
            tags=request.tags,
            collection_id=request.collection_id,
            metadata=metadata,
            metadata_schema_version=metadata_schema_version,
            visibility=request.visibility,
            revision=0,
            created_by=actor,
            updated_by=actor,
            created_at=now,
            updated_at=now,
        )
        version = DocumentVersion(
            id=uuid4(),
            document_id=document.id,
            version_no=1,
            title=request.title,
            summary=request.summary,
            blocks=request.blocks,
            source=VersionSource.EDIT,
            created_by=actor,
            created_at=now,
        )
        document = document.advance_head(version.id, expected_revision=0, at=now)
        detail = await self._documents.create(document, version)
        return DocumentDetailView.from_parts(detail.document, detail.head)

    async def list_items(self, request: DocumentListInput, *, actor: str) -> DocumentListView:
        """List live documents, newest first, bounded by ``limit``."""
        documents = await self._documents.list_documents(
            collection_id=request.collection_id,
            limit=request.limit,
        )
        return DocumentListView(
            items=tuple(DocumentView.from_document(item) for item in documents),
            truncated=len(documents) == request.limit,
        )


class DraftService:
    """Upsert the mutable autosave copy, never a version."""

    def __init__(
        self,
        documents: DocumentRepository,
        drafts: DraftRepository,
        clock: Clock,
    ) -> None:
        self._documents = documents
        self._drafts = drafts
        self._clock = clock

    async def autosave(self, request: DraftAutosaveInput, *, actor: str) -> DraftView:
        """Store the working copy, enforcing the autosave revision."""
        detail: DocumentDetail | None = await self._documents.get(request.document_id)
        if detail is None:
            raise DocumentNotFoundError(request.document_id)
        now = self._clock.now()
        existing = await self._drafts.get(request.document_id)
        if existing is None:
            draft = Draft(
                document_id=request.document_id,
                base_version_id=request.base_version_id or detail.document.head_version_id,
                title=request.title,
                summary=request.summary,
                blocks=request.blocks,
                revision=0,
                updated_by=actor,
                updated_at=now,
            )
        else:
            draft = existing.next_save(
                blocks=request.blocks,
                title=request.title,
                summary=request.summary,
                actor=actor,
                at=now,
                expected_revision=request.expected_revision,
            )
        stored = await self._drafts.upsert(draft)
        return DraftView.from_draft(stored)


class PublicationService:
    """Move and stop the publication pointer of a document."""

    def __init__(
        self,
        documents: DocumentRepository,
        publications: PublicationRepository,
        clock: Clock,
    ) -> None:
        self._documents = documents
        self._publications = publications
        self._clock = clock

    async def publish(self, request: PublishInput, *, actor: str) -> PublicationView:
        """Bind the chosen immutable version to a channel."""
        editor = await self._documents.editor(request.document_id)
        if editor is None:
            raise DocumentNotFoundError(request.document_id)
        publication: Publication = Publication.publish(
            editor,
            request.version_id,
            channel=request.channel,
            actor=actor,
            at=self._clock.now(),
        )
        stored = await self._publications.publish(publication)
        return PublicationView.from_publication(stored)

    async def unpublish(self, request: UnpublishInput, *, actor: str) -> PublicationView:
        """Deactivate the active pointer, keeping every version."""
        stored = await self._publications.unpublish(
            request.document_id,
            request.channel,
            actor=actor,
            at=self._clock.now(),
        )
        return PublicationView.from_publication(stored)
