# src/rhosocial/cms/repositories/documents.py
"""The document read port and the row mapper of every content table.

The port speaks domain objects only: callers never see a row model, and the
mapping between the two lives in :class:`DocumentRowMapper` in one place. The
ActiveRecord implementation runs on the async track, matching the first
release's async-only surface set (FastAPI + MCP); a synchronous twin arrives
with the CLI fourth surface.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, Protocol, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain import (
    BlockList,
    Collection,
    CollectionMember,
    CollectionRole,
    CollectionSchema,
    Document,
    DocumentEditor,
    DocumentKind,
    DocumentStatus,
    DocumentVersion,
    Draft,
    Locale,
    PageLayout,
    Publication,
    RoutePurpose,
    SaveResult,
    SiteRoute,
    Suggestion,
    SuggestionAcceptance,
    SuggestionAction,
    SuggestionOrigin,
    SuggestionStatus,
    Tag,
    TagAssignment,
    VersionHistory,
    VersionSource,
    Visibility,
)
from ..domain.rendering import MediaMode, NumberingScope
from ..errors import (
    DocumentNotFoundError,
    RevisionConflictError,
    SuggestionNotFoundError,
    SuggestionStateError,
    VersionNotFoundError,
)
from ..models import (
    CollectionMemberModel,
    CollectionModel,
    DocumentModel,
    DocumentTagModel,
    DocumentVersionModel,
    DraftModel,
    PublicationModel,
    SiteRouteModel,
    SuggestionModel,
    TagModel,
)
from ..storage import ConnectionSource
from .blocks import BlockStore


class DocumentDetail(BaseModel):
    """A document together with its head version: the read shape of ``document.get``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: Document
    head: DocumentVersion | None = None


class VersionProjection(Protocol):
    """Writes one version's search projection in the caller's transaction.

    The version repository owns the transaction; the search implementation
    owns the projection statement. Passing the backend keeps the projection in
    the same transaction as the version it describes -- the one reason this
    seam exists instead of the plain repository port.
    """

    async def project_in(
        self,
        backend: Any,
        document: Document,
        version: DocumentVersion,
    ) -> None:
        """Insert the projection row of ``version`` through ``backend``."""
        ...


class DocumentRowMapper:
    """Converts between CMS domain objects and ``cms.*`` row models.

    Every pair is bidirectional: ``to_*`` projects a row into the domain value
    a reader gets, ``from_*`` builds the row a write would persist. Keeping both
    directions here means a column change is one edit, not a search.
    """

    @staticmethod
    def to_document(row: DocumentModel, tags: tuple[str, ...] | None = None) -> Document:
        """Project a ``cms.documents`` row into the domain document.

        ``tags`` is the hydrated vocabulary read of the mapping. ``None`` means
        no mapping row exists for this document at all -- a row written before
        the mapping shipped -- and the legacy ``documents.tags`` JSONB column is
        read instead. A document whose mapping is present but empty has an
        empty tag list; the mirror is never consulted in that case, so drift
        between the two cannot leak into a read.
        """
        return Document(
            id=row.id,
            slug=row.slug,
            locale=Locale(row.locale),
            translation_group=row.translation_group,
            title=row.title,
            summary=row.summary,
            kind=DocumentKind(row.kind),
            layout=PageLayout(row.layout),
            status=DocumentStatus(row.status),
            tags=tuple(row.tags) if tags is None else tags,
            collection_id=row.collection_id,
            metadata=dict(row.metadata),
            metadata_schema_version=row.metadata_schema_version,
            visibility=Visibility.model_validate(row.visibility),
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
                "kind": document.kind.value,
                "layout": document.layout.value,
                "status": document.status.value,
                "tags": list(document.tags),
                "collection_id": document.collection_id,
                "metadata": document.metadata,
                "metadata_schema_version": document.metadata_schema_version,
                "visibility": document.visibility.model_dump(mode="json"),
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
    def to_version(row: DocumentVersionModel, blocks: BlockList | None = None) -> DocumentVersion:
        """Project a ``cms.document_versions`` row into the domain version.

        ``blocks`` is the tree assembled from the normalized mapping rows. When
        it is absent (a version written before the normalized model, not yet
        backfilled) the JSONB snapshot on the row is read instead -- the
        archive column stays readable, it is just no longer the live path.
        """
        return DocumentVersion(
            id=row.id,
            document_id=row.document_id,
            version_no=row.version_no,
            title=row.title,
            summary=row.summary,
            blocks=BlockList.model_validate(row.blocks) if blocks is None else blocks,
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

    @staticmethod
    def to_collection(row: CollectionModel) -> Collection:
        """Project a ``cms.collections`` row into the domain collection."""
        return Collection(
            id=row.id,
            parent_id=row.parent_id,
            slug=row.slug,
            name=row.name,
            description=row.description,
            landing_document_id=row.landing_document_id,
            metadata_schema=CollectionSchema(
                definition=dict(row.metadata_schema),
                version=row.schema_version,
            ),
            visibility=Visibility.model_validate(row.visibility),
            numbering_scope=NumberingScope(row.numbering_scope),
            toc_depth=row.toc_depth,
            default_media_mode=MediaMode(row.default_media_mode),
            created_by=row.created_by,
            updated_by=row.updated_by,
            created_at=row.created_at,
            updated_at=row.updated_at,
            deleted_at=row.deleted_at,
        )

    @staticmethod
    def from_collection(collection: Collection) -> CollectionModel:
        """Build the row a write of ``collection`` persists."""
        return CollectionModel.model_validate(
            {
                "id": collection.id,
                "parent_id": collection.parent_id,
                "slug": collection.slug,
                "name": collection.name,
                "description": collection.description,
                "landing_document_id": collection.landing_document_id,
                "metadata_schema": collection.metadata_schema.definition,
                "schema_version": collection.metadata_schema.version,
                "visibility": collection.visibility.model_dump(mode="json"),
                "numbering_scope": collection.numbering_scope.value,
                "toc_depth": collection.toc_depth,
                "default_media_mode": collection.default_media_mode.value,
                "created_by": collection.created_by,
                "updated_by": collection.updated_by,
                "created_at": collection.created_at,
                "updated_at": collection.updated_at,
                "deleted_at": collection.deleted_at,
            }
        )

    @staticmethod
    def to_site_route(row: SiteRouteModel) -> SiteRoute:
        """Project a ``cms.site_routes`` row into the domain route."""
        return SiteRoute(
            id=row.id,
            purpose=RoutePurpose(row.purpose),
            locale=Locale(row.locale),
            route=row.route,
            document_id=row.document_id,
            created_by=row.created_by,
            created_at=row.created_at,
            updated_by=row.updated_by,
            updated_at=row.updated_at,
        )

    @staticmethod
    def from_site_route(route: SiteRoute) -> SiteRouteModel:
        """Build the row a route write persists."""
        return SiteRouteModel.model_validate(
            {
                "id": route.id,
                "purpose": route.purpose.value,
                "locale": route.locale.root,
                "route": route.route,
                "document_id": route.document_id,
                "created_by": route.created_by,
                "created_at": route.created_at,
                "updated_by": route.updated_by,
                "updated_at": route.updated_at,
            }
        )

    @staticmethod
    def to_collection_member(row: CollectionMemberModel) -> CollectionMember:
        """Project a ``cms.collection_members`` row into the domain member."""
        return CollectionMember(
            collection_id=row.collection_id,
            document_id=row.document_id,
            position=row.position,
            role=CollectionRole(row.role),
            pinned_version_id=row.pinned_version_id,
            excluded=row.excluded,
        )

    @staticmethod
    def from_collection_member(member: CollectionMember) -> CollectionMemberModel:
        """Build the row a write of ``member`` persists."""
        return CollectionMemberModel.model_validate(
            {
                "collection_id": member.collection_id,
                "document_id": member.document_id,
                "position": member.position,
                "role": member.role.value,
                "pinned_version_id": member.pinned_version_id,
                "excluded": member.excluded,
            }
        )

    @staticmethod
    def to_tag(row: TagModel) -> Tag:
        """Project a ``cms.tags`` row into the domain tag."""
        return Tag(
            id=row.id,
            name=row.name,
            normalized_name=row.normalized_name,
            slug=row.slug,
            description=row.description,
            cover_media_id=row.cover_media_id,
            seo_title=row.seo_title,
            seo_description=row.seo_description,
            noindex=row.noindex,
            is_internal=row.is_internal,
            merged_into_id=row.merged_into_id,
            created_by=row.created_by,
            created_at=row.created_at,
            updated_by=row.updated_by,
            updated_at=row.updated_at,
        )

    @staticmethod
    def from_tag(tag: Tag) -> TagModel:
        """Build the row a write of ``tag`` persists."""
        return TagModel.model_validate(
            {
                "id": tag.id,
                "name": tag.name,
                "normalized_name": tag.normalized_name,
                "slug": tag.slug,
                "description": tag.description,
                "cover_media_id": tag.cover_media_id,
                "seo_title": tag.seo_title,
                "seo_description": tag.seo_description,
                "noindex": tag.noindex,
                "is_internal": tag.is_internal,
                "merged_into_id": tag.merged_into_id,
                "created_by": tag.created_by,
                "created_at": tag.created_at,
                "updated_by": tag.updated_by,
                "updated_at": tag.updated_at,
            }
        )

    @staticmethod
    def to_tag_assignment(row: DocumentTagModel) -> TagAssignment:
        """Project a ``cms.document_tags`` row into the domain membership."""
        return TagAssignment(
            document_id=row.document_id,
            tag_id=row.tag_id,
            assigned_by=row.assigned_by,
            assigned_at=row.assigned_at,
            position=row.position,
            is_primary=row.is_primary,
        )

    @staticmethod
    def from_tag_assignment(assignment: TagAssignment) -> DocumentTagModel:
        """Build the membership row a write persists."""
        return DocumentTagModel.model_validate(
            {
                "document_id": assignment.document_id,
                "tag_id": assignment.tag_id,
                "assigned_by": assignment.assigned_by,
                "assigned_at": assignment.assigned_at,
                "position": assignment.position,
                "is_primary": assignment.is_primary,
            }
        )

    @staticmethod
    def to_draft(row: DraftModel, blocks: BlockList | None = None) -> Draft:
        """Project a ``cms.drafts`` row into the domain autosave.

        ``blocks`` is the working tree assembled from the draft's mapping
        rows; without it (no block store, or a row written before the
        normalized model) the JSONB snapshot on the row is read instead.
        """
        return Draft(
            session_id=row.session_id,
            document_id=row.document_id,
            base_version_id=row.base_version_id,
            title=row.title,
            summary=row.summary,
            blocks=BlockList.model_validate(row.blocks) if blocks is None else blocks,
            block_schema_version=row.block_schema_version,
            revision=row.revision,
            updated_by=row.updated_by,
            updated_at=row.updated_at,
        )

    @staticmethod
    def from_draft(draft: Draft, *, version_id: UUID | None = None) -> DraftModel:
        """Build the row an autosave upserts.

        ``version_id`` is the working copy's block-mapping namespace; it is a
        persistence detail of the draft, not a field of the domain value.
        """
        return DraftModel.model_validate(
            {
                "session_id": draft.session_id,
                "document_id": draft.document_id,
                "version_id": version_id,
                "base_version_id": draft.base_version_id,
                "title": draft.title,
                "summary": draft.summary,
                "blocks": draft.blocks.model_dump(mode="json"),
                "block_schema_version": draft.block_schema_version,
                "revision": draft.revision,
                "updated_by": draft.updated_by,
                "updated_at": draft.updated_at,
            }
        )

    @staticmethod
    def to_publication(row: PublicationModel) -> Publication:
        """Project a ``cms.publications`` row into the domain pointer."""
        return Publication(
            id=row.id,
            document_id=row.document_id,
            version_id=row.version_id,
            channel=row.channel,
            published_at=row.published_at,
            published_by=row.published_by,
            active=row.active,
            deactivated_at=row.deactivated_at,
            deactivated_by=row.deactivated_by,
        )

    @staticmethod
    def from_publication(publication: Publication) -> PublicationModel:
        """Build the row a publish or deactivation persists."""
        return PublicationModel.model_validate(
            {
                "id": publication.id,
                "document_id": publication.document_id,
                "version_id": publication.version_id,
                "channel": publication.channel,
                "published_at": publication.published_at,
                "published_by": publication.published_by,
                "active": publication.active,
                "deactivated_at": publication.deactivated_at,
                "deactivated_by": publication.deactivated_by,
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

    @abstractmethod
    async def editor(self, document_id: UUID) -> DocumentEditor | None:
        """Return the document with its whole version history, or ``None``."""

    @abstractmethod
    async def create(
        self,
        document: Document,
        version: DocumentVersion,
        *,
        tags: Sequence[Tag] = (),
    ) -> DocumentDetail:
        """Persist a new document, its first version and its tag memberships."""

    @abstractmethod
    async def commit(self, result: SaveResult) -> DocumentDetail:
        """Persist one head change: update the document, append the version."""

    @abstractmethod
    async def update_document(self, document: Document) -> Document:
        """Persist metadata-only changes that move neither head nor revision."""

    @abstractmethod
    async def accept_suggestion(self, acceptance: SuggestionAcceptance) -> DocumentDetail:
        """Persist one acceptance atomically: head, version and suggestion."""

    @abstractmethod
    async def list_documents(
        self,
        *,
        collection_id: UUID | None = None,
        limit: int = 50,
    ) -> tuple[Document, ...]:
        """Return live documents, newest first, at most ``limit`` of them."""


class ActiveRecordDocumentRepository(DocumentRepository):
    """Reads and writes document aggregates through the ``cms.*`` models.

    ``connections`` is the container's pool. When it is given every statement
    runs inside one borrowed connection, so the pool -- not the model class --
    owns the connection lifetime; without it (unit tests, DDL scripts) the
    class-level backend is used directly.

    ``blocks`` is the normalized block store: every version append also writes
    its block and mapping rows in the same transaction, and every version read
    assembles its tree from them (the JSONB snapshot stays as archive).

    ``projection`` writes the search projection from the assembled tree: the
    database trigger cannot assemble a tree, so the projection is the
    application's job, in the same transaction as the version it describes.
    """

    def __init__(
        self,
        connections: ConnectionSource | None = None,
        *,
        blocks: BlockStore | None = None,
        projection: VersionProjection | None = None,
    ) -> None:
        self._connections = connections
        self._blocks = blocks
        self._projection = projection

    @asynccontextmanager
    async def _scope(self) -> AsyncIterator[None]:
        """Borrow a connection for one SQL section, if a pool is configured."""
        if self._connections is None:
            yield
            return
        async with self._connections.connection():
            yield

    @asynccontextmanager
    async def _write_scope(self) -> AsyncIterator[Any]:
        """A transactional connection for a multi-row write."""
        if self._connections is None:
            backend = DocumentModel.backend()
            async with backend.transaction():
                yield backend
            return
        async with self._connections.connection() as backend:
            async with backend.transaction():
                yield backend

    async def get(self, document_id: UUID) -> DocumentDetail | None:
        async with self._scope():
            # ``find_one`` is declared to return the framework base record; the
            # cast restores what the class actually is.
            row = cast(DocumentModel | None, await DocumentModel.find_one(document_id))
            if row is None or row.deleted_at is not None:
                return None
            hydrated = await self._tag_names_for(document_id)
            head: DocumentVersion | None = None
            if row.head_version_id is not None:
                version_row = cast(
                    DocumentVersionModel | None,
                    await DocumentVersionModel.find_one(row.head_version_id),
                )
                if version_row is None:
                    raise VersionNotFoundError(document_id, row.head_version_id)
                trees = await self._load_trees([version_row.id])
                head = DocumentRowMapper.to_version(version_row, blocks=trees.get(version_row.id))
            return DocumentDetail(
                document=DocumentRowMapper.to_document(row, hydrated),
                head=head,
            )

    async def editor(self, document_id: UUID) -> DocumentEditor | None:
        async with self._scope():
            row = cast(DocumentModel | None, await DocumentModel.find_one(document_id))
            if row is None or row.deleted_at is not None:
                return None
            hydrated = await self._tag_names_for(document_id)
            version_rows = cast(
                list[DocumentVersionModel],
                await DocumentVersionModel.find_all({"document_id": document_id}),
            )
            trees = await self._load_trees([item.id for item in version_rows])
        document = DocumentRowMapper.to_document(row, hydrated)
        history = VersionHistory(
            document_id=document_id,
            versions=tuple(
                sorted(
                    (
                        DocumentRowMapper.to_version(item, blocks=trees.get(item.id))
                        for item in version_rows
                    ),
                    key=lambda version: version.version_no,
                )
            ),
        )
        return DocumentEditor(document=document, history=history)

    async def create(
        self,
        document: Document,
        version: DocumentVersion,
        *,
        tags: Sequence[Tag] = (),
    ) -> DocumentDetail:
        """Persist the document, its first version and the memberships together.

        The JSONB ``documents.tags`` mirror is written by the document row and
        the memberships are inserted in the same transaction, so the two cannot
        disagree at the moment the create commits.
        """
        async with self._write_scope() as backend:
            await DocumentRowMapper.from_document(document).save()
            await DocumentRowMapper.from_version(version).save()
            await self._save_blocks(version)
            await self._project(backend, document, version)
            for tag in tags:
                await DocumentRowMapper.from_tag_assignment(
                    TagAssignment(
                        document_id=document.id,
                        tag_id=tag.id,
                        assigned_by=document.created_by,
                        assigned_at=document.created_at,
                    )
                ).save()
        return DocumentDetail(document=document, head=version)

    async def _tag_names_for(self, document_id: UUID) -> tuple[str, ...] | None:
        """Hydrate one document's display names; see :class:`TagHydration`."""
        from .tags import TagHydration

        return await TagHydration.names(document_id)

    async def _save_blocks(self, version: DocumentVersion) -> None:
        """Dual-write the normalized rows of one appended version.

        The JSONB snapshot is written by the version row itself; this is the
        second half, in the same transaction. Without a block store (unit
        tests, JSONB-only deployment) it is a no-op.
        """
        if self._blocks is None:
            return
        await self._blocks.save_version(
            version.id,
            version.blocks,
            at=version.created_at,
        )

    async def _load_trees(self, version_ids: Sequence[UUID]) -> dict[UUID, BlockList]:
        """The assembled trees of the named versions, empty without a store."""
        if self._blocks is None or not version_ids:
            return {}
        return await self._blocks.load_versions(version_ids)

    async def _project(
        self,
        backend: Any,
        document: Document,
        version: DocumentVersion,
    ) -> None:
        """Write the search projection of one version, in this transaction."""
        if self._projection is None:
            return
        await self._projection.project_in(backend, document, version)

    @staticmethod
    def _apply_head_change(row: DocumentModel, document: Document) -> None:
        """Copy the mutable side of a head change onto its row."""
        updated = DocumentRowMapper.from_document(document)
        row.head_version_id = updated.head_version_id
        row.revision = updated.revision
        row.title = updated.title
        row.summary = updated.summary
        row.status = updated.status
        row.tags = updated.tags
        row.metadata = updated.metadata
        row.metadata_schema_version = updated.metadata_schema_version
        row.visibility = updated.visibility
        row.updated_by = updated.updated_by
        row.updated_at = updated.updated_at

    async def commit(self, result: SaveResult) -> DocumentDetail:
        """Update the head row and insert the version in one transaction.

        The version row is only ever inserted: a committed head change never
        rewrites an existing snapshot (project rule 2). The document row is the
        one mutable side of the pair, and it is updated from the domain value
        the editor already validated.
        """
        async with self._write_scope() as backend:
            row = cast(DocumentModel | None, await DocumentModel.find_one(result.document.id))
            if row is None:
                raise DocumentNotFoundError(result.document.id)
            if row.revision != result.document.revision - 1:
                # Another commit advanced the head between the editor's read
                # and this write; the caller's lock token is stale.
                raise RevisionConflictError(
                    document_id=result.document.id,
                    expected=result.document.revision - 1,
                    actual=row.revision,
                )
            self._apply_head_change(row, result.document)
            await row.save()
            await DocumentRowMapper.from_version(result.version).save()
            await self._save_blocks(result.version)
            await self._project(backend, result.document, result.version)
        return DocumentDetail(document=result.document, head=result.version)

    async def update_document(self, document: Document) -> Document:
        """Persist metadata-only changes: no version, no head, no revision.

        Visibility is metadata, not content: changing who may see a document
        must not create a version (the audience is not a permission and not a
        snapshot). The row's own updated fields are the only ones written.
        """
        async with self._write_scope():
            row = cast(DocumentModel | None, await DocumentModel.find_one(document.id))
            if row is None:
                raise DocumentNotFoundError(document.id)
            updated = DocumentRowMapper.from_document(document)
            row.visibility = updated.visibility
            row.updated_by = updated.updated_by
            row.updated_at = updated.updated_at
            await row.save()
        return document

    async def accept_suggestion(self, acceptance: SuggestionAcceptance) -> DocumentDetail:
        """Write the whole acceptance in one transaction.

        Three rows change together: the document head and revision, the new
        immutable version, and the suggestion's decision fields. The document
        revision is re-checked against the row, so a concurrent head change is
        a conflict rather than a lost update, and no half-accepted suggestion
        can be observed.
        """
        async with self._write_scope() as backend:
            row = cast(DocumentModel | None, await DocumentModel.find_one(acceptance.document.id))
            if row is None:
                raise DocumentNotFoundError(acceptance.document.id)
            if row.revision != acceptance.document.revision - 1:
                raise RevisionConflictError(
                    document_id=acceptance.document.id,
                    expected=acceptance.document.revision - 1,
                    actual=row.revision,
                )
            suggestion_row = cast(
                SuggestionModel | None,
                await SuggestionModel.find_one(acceptance.suggestion.id),
            )
            if suggestion_row is None:
                raise SuggestionNotFoundError(acceptance.suggestion.id)
            if suggestion_row.status != SuggestionStatus.OPEN.value:
                raise SuggestionStateError(
                    acceptance.suggestion.id,
                    suggestion_row.status,
                    "accept",
                )
            self._apply_head_change(row, acceptance.document)
            await row.save()
            await DocumentRowMapper.from_version(acceptance.version).save()
            await self._save_blocks(acceptance.version)
            await self._project(backend, acceptance.document, acceptance.version)
            suggestion_row.status = acceptance.suggestion.status.value
            suggestion_row.decided_by = acceptance.suggestion.decided_by
            suggestion_row.decided_at = acceptance.suggestion.decided_at
            suggestion_row.applied_version_id = acceptance.suggestion.applied_version_id
            await suggestion_row.save()
        return DocumentDetail(document=acceptance.document, head=acceptance.version)

    async def list_documents(
        self,
        *,
        collection_id: UUID | None = None,
        limit: int = 50,
    ) -> tuple[Document, ...]:
        filters = {"collection_id": collection_id} if collection_id is not None else None
        async with self._scope():
            rows = cast(list[DocumentModel], await DocumentModel.find_all(filters))
            hydrated = await self._tag_names_for_many([row.id for row in rows])
        documents = [
            DocumentRowMapper.to_document(row, hydrated.get(row.id))
            for row in rows
            if row.deleted_at is None
        ]
        documents.sort(key=lambda item: item.updated_at, reverse=True)
        return tuple(documents[:limit])

    async def _tag_names_for_many(
        self,
        document_ids: Sequence[UUID],
    ) -> dict[UUID, tuple[str, ...] | None]:
        """Batch hydration of tag names; see :class:`TagHydration`."""
        from .tags import TagHydration

        return await TagHydration.names_many(document_ids)
