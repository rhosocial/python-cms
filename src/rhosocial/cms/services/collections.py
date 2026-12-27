# src/rhosocial/cms/services/collections.py
"""Use cases of the collection composition aggregate (decisions D4/D7).

The service is the only place that sees the whole aggregate *and* the stores it
points at, so it owns the checks a value object cannot make:

- a member names a live document, never a collection (no nesting);
- a pinned version belongs to that document's history;
- a slug is unique among root collections before the database index says so.

Every structural change is validated as a new :class:`CollectionAggregate`
first and persisted as one ``replace`` afterwards, so a refused change writes
nothing. Compilation refuses an unpinned included member: the head is never
followed silently.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from ..domain import (
    Collection,
    CollectionAggregate,
    CollectionMember,
    CollectionRole,
    CompilationManifest,
    Slug,
    Visibility,
)
from ..domain.rendering import MediaMode, NumberingScope
from ..errors import (
    CollectionNotFoundError,
    CollectionSlugConflictError,
    DocumentNotFoundError,
    NestedCollectionError,
)
from ..repositories import CollectionMemberRepository, CollectionRepository, DocumentRepository
from .content import Clock

__all__ = [
    "CollectionChanges",
    "CollectionCompositionService",
    "CollectionMembership",
    "CollectionSettings",
    "MemberAddition",
]


class CollectionSettings(BaseModel):
    """What creating a collection needs: identity, display and composition defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: Slug
    title: str = Field(min_length=1, max_length=Collection.MAX_NAME_LENGTH)
    description: str | None = Field(
        default=None,
        max_length=Collection.MAX_DESCRIPTION_LENGTH,
    )
    landing_document_id: UUID | None = None
    numbering_scope: NumberingScope = NumberingScope.COLLECTION
    toc_depth: int = Field(default=0, ge=0, le=Collection.MAX_TOC_DEPTH)
    default_media_mode: MediaMode = MediaMode.LINKED
    visibility: Visibility = Field(default_factory=Visibility)


class CollectionChanges(BaseModel):
    """A partial update of one collection; an absent field means "keep".

    ``description`` distinguishes absent (keep) from explicit ``None`` (clear)
    through ``model_fields_set``, so a caller can empty it on purpose.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: Slug | None = None
    title: str | None = Field(default=None, min_length=1, max_length=Collection.MAX_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=Collection.MAX_DESCRIPTION_LENGTH)
    landing_document_id: UUID | None = None
    numbering_scope: NumberingScope | None = None
    toc_depth: int | None = Field(default=None, ge=0, le=Collection.MAX_TOC_DEPTH)
    default_media_mode: MediaMode | None = None
    visibility: Visibility | None = None

    def applied_to(
        self,
        collection: Collection,
        *,
        actor: str,
        at: AwareDatetime,
    ) -> Collection:
        """The collection with these changes applied and the edit stamped."""
        data = collection.model_dump()
        if self.slug is not None:
            data["slug"] = self.slug
        if self.title is not None:
            data["name"] = self.title
        if "description" in self.model_fields_set:
            data["description"] = self.description
        if "landing_document_id" in self.model_fields_set:
            data["landing_document_id"] = self.landing_document_id
        if self.numbering_scope is not None:
            data["numbering_scope"] = self.numbering_scope
        if self.toc_depth is not None:
            data["toc_depth"] = self.toc_depth
        if self.default_media_mode is not None:
            data["default_media_mode"] = self.default_media_mode
        if self.visibility is not None:
            data["visibility"] = self.visibility
        data["updated_by"] = actor
        data["updated_at"] = at
        return Collection.model_validate(data)


class MemberAddition(BaseModel):
    """One document to add, with its role, optional pin and optional slot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    role: CollectionRole = CollectionRole.CHAPTER
    pinned_version_id: UUID | None = None
    excluded: bool = False
    position: int | None = Field(default=None, ge=0)


class CollectionMembership(BaseModel):
    """One document's place in one collection, projected for a page header.

    Only the fields a strip needs are carried; the collection aggregate stays
    behind the service. ``position`` and ``role`` keep the composition facts
    available to a caller that wants them, without a second read.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    collection_id: UUID
    title: str
    slug: str
    role: CollectionRole
    position: int = Field(ge=0)


class CollectionCompositionService:
    """Create/update collections and move their members; compile manifests."""

    def __init__(
        self,
        collections: CollectionRepository,
        members: CollectionMemberRepository,
        documents: DocumentRepository,
        clock: Clock,
    ) -> None:
        self._collections = collections
        self._members = members
        self._documents = documents
        self._clock = clock

    async def _require(self, collection_id: UUID) -> Collection:
        collection = await self._collections.get(collection_id)
        if collection is None:
            raise CollectionNotFoundError(collection_id)
        return collection

    async def _check_document(self, collection_id: UUID, document_id: UUID) -> None:
        """A member is a live document; a collection id is refused explicitly."""
        if await self._collections.get(document_id) is not None:
            raise NestedCollectionError(collection_id, document_id)
        if await self._documents.get(document_id) is None:
            raise DocumentNotFoundError(document_id)

    async def _check_pin(self, document_id: UUID, version_id: UUID) -> None:
        """The pinned version must be part of the document's own history."""
        editor = await self._documents.editor(document_id)
        if editor is None:
            raise DocumentNotFoundError(document_id)
        editor.history.get(version_id)

    async def create(self, settings: CollectionSettings, *, actor: str) -> Collection:
        """Create a flat root collection with its composition defaults."""
        existing = await self._collections.get_by_slug(settings.slug)
        if existing is not None:
            raise CollectionSlugConflictError(settings.slug, existing.id)
        now = self._clock.now()
        collection = Collection(
            id=uuid4(),
            slug=settings.slug,
            name=settings.title,
            description=settings.description,
            landing_document_id=settings.landing_document_id,
            numbering_scope=settings.numbering_scope,
            toc_depth=settings.toc_depth,
            default_media_mode=settings.default_media_mode,
            visibility=settings.visibility,
            created_by=actor,
            updated_by=actor,
            created_at=now,
            updated_at=now,
        )
        return await self._collections.add(collection)

    async def update(
        self,
        collection_id: UUID,
        changes: CollectionChanges,
        *,
        actor: str,
    ) -> Collection:
        """Apply a partial update, checking a new slug before the index does."""
        current = await self._require(collection_id)
        if changes.slug is not None and changes.slug != current.slug:
            other = await self._collections.get_by_slug(changes.slug)
            if other is not None and other.id != collection_id:
                raise CollectionSlugConflictError(changes.slug, other.id)
        updated = changes.applied_to(current, actor=actor, at=self._clock.now())
        return await self._collections.update(updated)

    async def get(self, collection_id: UUID) -> CollectionAggregate:
        """The collection with its whole member list, validated together."""
        collection = await self._require(collection_id)
        members = await self._members.list_for(collection_id)
        return CollectionAggregate(collection=collection, members=members)

    async def memberships_for(self, document_id: UUID) -> tuple[CollectionMembership, ...]:
        """Every collection this document belongs to, in title order.

        One indexed read of the memberships, then one primary-key read of the
        collections they name: the collections are never listed and filtered
        per request. A membership whose collection row is gone is dropped
        rather than reported half-resolved.
        """
        members = await self._members.list_for_document(document_id)
        if not members:
            return ()
        collections = {
            collection.id: collection
            for collection in await self._collections.get_many(
                [member.collection_id for member in members]
            )
        }
        rows = [
            CollectionMembership(
                collection_id=member.collection_id,
                title=collections[member.collection_id].title,
                slug=collections[member.collection_id].slug,
                role=member.role,
                position=member.position,
            )
            for member in members
            if member.collection_id in collections
        ]
        return tuple(sorted(rows, key=lambda row: (row.title.casefold(), str(row.collection_id))))

    async def add_member(
        self,
        collection_id: UUID,
        addition: MemberAddition,
    ) -> CollectionMember:
        """Add one document at a slot (or at the end), renumbering positions."""
        await self._require(collection_id)
        await self._check_document(collection_id, addition.document_id)
        if addition.pinned_version_id is not None:
            await self._check_pin(addition.document_id, addition.pinned_version_id)
        aggregate = await self.get(collection_id)
        member = CollectionMember(
            collection_id=collection_id,
            document_id=addition.document_id,
            position=addition.position if addition.position is not None else len(aggregate.members),
            role=addition.role,
            pinned_version_id=addition.pinned_version_id,
            excluded=addition.excluded,
        )
        if addition.position is None:
            planned = aggregate.appended(member)
        else:
            planned = aggregate.inserted(member, addition.position)
        stored = await self._members.replace(collection_id, planned.members)
        return next(item for item in stored if item.document_id == addition.document_id)

    async def remove_member(self, collection_id: UUID, document_id: UUID) -> None:
        """Remove one member and close the position gap."""
        aggregate = await self.get(collection_id)
        planned = aggregate.removed(document_id)
        await self._members.replace(collection_id, planned.members)

    async def reorder(
        self,
        collection_id: UUID,
        document_ids: Sequence[UUID],
    ) -> tuple[CollectionMember, ...]:
        """Rewrite the order; the ids must be exactly the current members."""
        aggregate = await self.get(collection_id)
        planned = aggregate.reordered(document_ids)
        return await self._members.replace(collection_id, planned.members)

    async def set_role(
        self,
        collection_id: UUID,
        document_id: UUID,
        role: CollectionRole,
    ) -> CollectionMember:
        """Change one member's role, enforcing singleton roles."""
        aggregate = await self.get(collection_id)
        planned = aggregate.replaced(aggregate.find(document_id).as_role(role))
        return await self._members.update(planned.find(document_id))

    async def set_pinned_version(
        self,
        collection_id: UUID,
        document_id: UUID,
        version_id: UUID | None,
    ) -> CollectionMember:
        """Pin one member to a version of its own document, or unpin it."""
        if version_id is not None:
            await self._check_pin(document_id, version_id)
        aggregate = await self.get(collection_id)
        planned = aggregate.replaced(aggregate.find(document_id).pinned_to(version_id))
        return await self._members.update(planned.find(document_id))

    async def set_excluded(
        self,
        collection_id: UUID,
        document_id: UUID,
        excluded: bool,
    ) -> CollectionMember:
        """Include or exclude one member without losing its place or pin."""
        aggregate = await self.get(collection_id)
        planned = aggregate.replaced(aggregate.find(document_id).with_exclusion(excluded))
        return await self._members.update(planned.find(document_id))

    async def manifest(self, collection_id: UUID) -> CompilationManifest:
        """Compile the collection: ordered, pinned, deterministic and immutable."""
        aggregate = await self.get(collection_id)
        return aggregate.compilation()

    async def check_not_nested(self, aggregate: CollectionAggregate) -> None:
        """Refuse members that name a collection, given the whole collection set."""
        collections = await self._collections.list_all()
        aggregate.check_not_nested(collection.id for collection in collections)
