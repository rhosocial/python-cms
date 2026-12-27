# src/rhosocial/cms/services/tags.py
"""Use cases of the tag vocabulary and its document memberships.

The service owns the checks neither a value object nor a repository can make:
a name is folded before the vocabulary is touched, a missing entry is created
only by an explicit write, a rename onto an existing folded name is a conflict
rather than a silent merge, and counts are computed over the documents the
requesting viewer actually admits. A private article's tag therefore never leaks
its existence through a public count.

Tags are classification, not content: ``assign`` rewrites the mapping and the
document's JSONB mirror in one transaction and never moves the head, bumps the
revision or appends a version.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from ..domain import Document, Tag, TagRules, TagSlugRules, Viewer
from ..errors import (
    DocumentNotFoundError,
    TagLimitError,
    TagNameConflictError,
    TagNotFoundError,
    TagStateError,
)
from ..inputs import (
    DocumentTagsInput,
    TagListInput,
    TagMergeInput,
    TagRenameInput,
    TagUpdateInput,
)
from ..repositories import DocumentRepository, TagRepository
from ..views import DocumentTagsView, DocumentView, TagListView, TagView
from .content import Clock

__all__ = ["TagPageData", "TagService"]


class TagPageData(BaseModel):
    """One tag page: the tag, its admitted documents, and the paging facts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tag: Tag
    documents: tuple[Document, ...]
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    limit: int = Field(ge=1)
    has_next: bool
    has_previous: bool


class TagService:
    """Vocabulary use cases over one async tag and document repository pair."""

    #: How many documents one count or tag page scans. The list port is bounded
    #: for a caller; an internal audience scan may be wider because it must see
    #: every candidate whose membership it counts.
    SCAN_LIMIT = 1_000

    def __init__(
        self,
        tags: TagRepository,
        documents: DocumentRepository,
        clock: Clock,
    ) -> None:
        self._tags = tags
        self._documents = documents
        self._clock = clock

    # --- writes -----------------------------------------------------------

    async def ensure(self, names: Sequence[str], *, actor: str) -> tuple[Tag, ...]:
        """Resolve names to vocabulary entries, creating the missing ones."""
        if len(names) > Document.MAX_TAGS:
            raise TagLimitError(Document.MAX_TAGS, len(names))
        now = self._clock.now()
        resolved: list[Tag] = []
        seen: set[UUID] = set()
        for raw in names:
            name = TagRules.validate(raw)
            key = TagRules.normalize_key(name)
            tag = await self._tags.get_by_key(key)
            if tag is None:
                tag_id = uuid4()
                tag = Tag(
                    id=tag_id,
                    name=name,
                    slug=await self._unique_slug(name, tag_id),
                    created_by=actor,
                    created_at=now,
                )
                tag = await self._tags.add(tag)
            elif tag.is_tombstone:
                survivor = await self._tags.resolve(tag.id)
                if survivor is None:
                    assert tag.merged_into_id is not None
                    raise TagNotFoundError(tag.merged_into_id)
                tag = survivor
            if tag.id not in seen:
                resolved.append(tag)
                seen.add(tag.id)
        return tuple(resolved)

    async def _unique_slug(self, name: str, tag_id: UUID) -> str:
        """The first slug candidate no other tag owns."""
        base = TagSlugRules.from_name(name, fallback=f"tag-{str(tag_id)[:8]}")
        candidate = base
        for attempt in range(2, 52):
            owner = await self._tags.get_by_slug(candidate)
            if owner is None or owner.id == tag_id:
                return candidate
            candidate = f"{base[:150]}-{attempt}"
        raise TagStateError(tag_id, "derive a unique slug")

    @staticmethod
    def _primary_of(request: DocumentTagsInput, ensured: Sequence[Tag]) -> UUID | None:
        """The ensured tag the request names as primary, if any."""
        if request.primary is None:
            return None
        key = TagRules.normalize_key(request.primary)
        for tag in ensured:
            if tag.normalized_name == key:
                return tag.id
        return None

    async def assign(
        self,
        request: DocumentTagsInput,
        *,
        viewer: Viewer,
        actor: str,
    ) -> DocumentTagsView:
        """Replace one document's tag set; no version and no revision change."""
        detail = await self._documents.get(request.document_id)
        if detail is None or not detail.document.is_visible_to(viewer):
            raise DocumentNotFoundError(request.document_id)
        if request.expected_revision is not None:
            detail.document.check_revision(request.expected_revision)
        now = self._clock.now()
        ensured = await self.ensure(request.tags, actor=actor)
        primary_tag_id = self._primary_of(request, ensured)
        stored = await self._tags.replace(
            request.document_id,
            ensured,
            actor=actor,
            at=now,
            primary_tag_id=primary_tag_id,
        )
        refreshed = await self._documents.get(request.document_id)
        if refreshed is None:
            raise DocumentNotFoundError(request.document_id)
        return DocumentTagsView.from_parts(refreshed.document, stored)

    async def rename(self, request: TagRenameInput, *, actor: str) -> TagView:
        """Rename one tag in place; a folded-name collision is a conflict."""
        tag = await self._tags.get(request.tag_id)
        if tag is None:
            raise TagNotFoundError(request.tag_id)
        if tag.is_tombstone:
            raise TagStateError(tag.id, "rename a merged tag")
        canonical = TagRules.validate(request.name)
        key = TagRules.normalize_key(canonical)
        other = await self._tags.get_by_key(key)
        if other is not None and other.id != tag.id:
            raise TagNameConflictError(canonical, other.id)
        now = self._clock.now()
        renamed = tag.renamed(canonical, actor=actor, at=now)
        stored = await self._tags.rename(renamed, actor=actor, at=now)
        return TagView.from_tag(stored)

    async def update(self, request: TagUpdateInput, *, actor: str) -> TagView:
        """Replace one tag's archive and SEO fields; the name and key stay."""
        tag = await self._tags.get(request.tag_id)
        if tag is None:
            raise TagNotFoundError(request.tag_id)
        if tag.is_tombstone:
            raise TagStateError(tag.id, "edit a merged tag")
        slug = tag.slug
        if request.slug is not None and request.slug != tag.slug:
            owner = await self._tags.get_by_slug(request.slug)
            if owner is not None and owner.id != tag.id:
                raise TagStateError(tag.id, f"slug {request.slug!r} is taken")
            slug = request.slug
        now = self._clock.now()
        updated = Tag.model_validate(
            {
                **tag.model_dump(),
                "slug": slug,
                "description": request.description,
                "cover_media_id": request.cover_media_id,
                "seo_title": request.seo_title,
                "seo_description": request.seo_description,
                "noindex": request.noindex,
                "is_internal": request.is_internal,
                "updated_by": actor,
                "updated_at": now,
            }
        )
        stored = await self._tags.update(updated, actor=actor, at=now)
        return TagView.from_tag(stored)

    async def merge(self, request: TagMergeInput, *, actor: str) -> TagView:
        """Fold the source tag into the target and leave a tombstone."""
        source = await self._tags.get(request.source_tag_id)
        target = await self._tags.get(request.target_tag_id)
        if source is None:
            raise TagNotFoundError(request.source_tag_id)
        if target is None:
            raise TagNotFoundError(request.target_tag_id)
        if source.id == target.id:
            raise TagStateError(source.id, "merge into itself")
        if source.is_tombstone:
            raise TagStateError(source.id, "merge a merged tag")
        if target.is_tombstone:
            survivor = await self._tags.resolve(target.id)
            if survivor is None:
                assert target.merged_into_id is not None
                raise TagNotFoundError(target.merged_into_id)
            target = survivor
        now = self._clock.now()
        stored = await self._tags.merge(
            source.id,
            target.id,
            actor=actor,
            at=now,
        )
        return TagView.from_tag(stored)

    async def cleanup(self, *, dry_run: bool = False) -> int:
        """Delete tags no document references; return how many (or would be)."""
        return len(await self._tags.cleanup(dry_run=dry_run))

    # --- reads ------------------------------------------------------------

    async def list(self, request: TagListInput, *, viewer: Viewer) -> TagListView:
        """One bounded vocabulary page with viewer-admitted usage counts."""
        try:
            prefix = TagRules.normalize_key(request.prefix) if request.prefix else None
        except ValueError:
            return TagListView(items=(), truncated=False)
        rows = await self._tags.list(prefix=prefix, limit=request.limit)
        rows = tuple(tag for tag in rows if not tag.is_tombstone)
        counts = await self._counts(rows, viewer)
        items = tuple(
            TagView.from_tag(tag, count=counts.get(tag.id, 0))
            for tag in rows
            if request.include_empty or counts.get(tag.id, 0) > 0
        )
        return TagListView(items=items, truncated=len(rows) == request.limit)

    async def autocomplete(self, query: str, *, viewer: Viewer, limit: int = 10) -> TagListView:
        """A bounded prefix page for the editor's autocomplete."""
        clamped = query.strip()[: TagRules.MAX_LENGTH]
        return await self.list(
            TagListInput(prefix=clamped or None, limit=limit, include_empty=False),
            viewer=viewer,
        )

    async def tags_for(self, document_id: UUID) -> tuple[Tag, ...]:
        """The vocabulary rows of one document, in folded-name order."""
        return await self._tags.for_document(document_id)

    async def primary_name(self, document_id: UUID) -> str | None:
        """The display name of the document's primary tag, if it has one."""
        tag_id = await self._tags.primary_for(document_id)
        if tag_id is None:
            return None
        tag = await self._tags.get(tag_id)
        return None if tag is None else tag.name

    async def resolve_name(self, name: str) -> Tag | None:
        """The tag a display name folds to, following a tombstone once."""
        try:
            key = TagRules.normalize_key(name)
        except ValueError:
            return None
        tag = await self._tags.get_by_key(key)
        if tag is None:
            return None
        if tag.is_tombstone:
            return await self._tags.resolve(tag.id)
        return tag

    async def resolve_slug(self, slug: str) -> Tag | None:
        """The tag one archive slug addresses, following a tombstone once."""
        tag = await self._tags.get_by_slug(slug)
        if tag is None:
            return None
        if tag.is_tombstone:
            return await self._tags.resolve(tag.id)
        return tag

    async def page(
        self,
        tag_id: UUID,
        *,
        viewer: Viewer,
        page: int = 1,
        limit: int = 20,
    ) -> TagPageData:
        """One tag page: its admitted documents, newest first, paginated."""
        tag = await self._tags.get(tag_id)
        if tag is None:
            raise TagNotFoundError(tag_id)
        if tag.is_tombstone:
            survivor = await self._tags.resolve(tag.id)
            if survivor is None:
                assert tag.merged_into_id is not None
                raise TagNotFoundError(tag.merged_into_id)
            tag = survivor
        memberships = (await self._tags.documents_for([tag.id])).get(tag.id, ())
        wanted = set(memberships)
        admitted = sorted(
            (document for document in await self._admitted(viewer) if document.id in wanted),
            key=lambda document: (document.updated_at, str(document.id)),
            reverse=True,
        )
        offset = (page - 1) * limit
        window = tuple(admitted[offset : offset + limit])
        return TagPageData(
            tag=tag,
            documents=window,
            total=len(admitted),
            page=page,
            limit=limit,
            has_next=offset + len(window) < len(admitted),
            has_previous=page > 1,
        )

    async def documents_named(
        self,
        name: str,
        *,
        viewer: Viewer,
        limit: int = 100,
    ) -> tuple[Tag | None, tuple[DocumentView, ...]]:
        """The documents carrying a tag display name, for the list filter."""
        tag = await self.resolve_name(name)
        if tag is None:
            return None, ()
        page = await self.page(tag.id, viewer=viewer, page=1, limit=limit)
        return page.tag, tuple(DocumentView.from_document(document) for document in page.documents)

    async def _admitted(self, viewer: Viewer) -> tuple[Document, ...]:
        """Every live document the viewer's audience admits."""
        candidates = await self._documents.list_documents(limit=self.SCAN_LIMIT)
        return tuple(
            document
            for document in candidates
            if document.is_visible_to(viewer) and not document.is_page
        )

    async def _counts(self, tags: Sequence[Tag], viewer: Viewer) -> dict[UUID, int]:
        """Per-tag counts of admitted documents, never a global tally."""
        if not tags:
            return {}
        memberships = await self._tags.documents_for([tag.id for tag in tags])
        admitted = {document.id for document in await self._admitted(viewer)}
        return {tag.id: len(admitted.intersection(memberships.get(tag.id, ()))) for tag in tags}
