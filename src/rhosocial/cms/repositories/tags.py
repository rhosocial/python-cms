# src/rhosocial/cms/repositories/tags.py
"""The tag-vocabulary port and its ActiveRecord implementation.

Two tables meet here. ``cms.tags`` is the vocabulary and ``cms.document_tags``
is the membership: the mapping is authoritative, and the JSONB ``documents.tags``
list is kept as a compatibility mirror written by the same transaction. Every
write that changes the classification stamp of a document therefore updates the
document row's mirror, ``updated_by`` and ``updated_at`` -- never its ``revision``,
head or version history, because a tag is operational classification, not content.

The port is async-only, like every other CMS persistence port: the first release
runs on the async track (FastAPI + MCP), and a synchronous twin arrives with the CLI.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import ClassVar, cast
from uuid import UUID

from pydantic import AwareDatetime

from ..domain import LabelCandidate, LabelSnapshot, Tag, TagRules
from ..errors import DocumentNotFoundError, TagNotFoundError
from ..models import DocumentModel, DocumentTagModel, TagModel
from ..storage import ConnectionSource
from .documents import DocumentRowMapper


class TagHydration:
    """One place that turns the mapping into the display names a read carries.

    ``None`` means the mapping holds no row at all for a document (a
    pre-mapping row), so a caller falls back to the JSONB mirror. An empty tuple
    means the mapping was read and holds no membership: the mirror is ignored,
    which is what makes the mapping authoritative.
    """

    @classmethod
    async def names(cls, document_id: UUID) -> tuple[str, ...] | None:
        """Hydrate one document's tag display names from the mapping."""
        rows = cast(
            list[DocumentTagModel],
            await DocumentTagModel.find_all(DocumentTagModel.c.document_id == document_id),
        )
        if not rows:
            return None
        return cls.ordered(await cls.tag_rows(rows))

    @classmethod
    async def names_many(
        cls,
        document_ids: Sequence[UUID],
    ) -> dict[UUID, tuple[str, ...] | None]:
        """Batch hydration: one membership read and one vocabulary read."""
        if not document_ids:
            return {}
        wanted = set(document_ids)
        rows = cast(list[DocumentTagModel], await DocumentTagModel.find_all())
        tag_rows = cast(list[TagModel], await TagModel.find_all())
        by_id = {row.id: row for row in tag_rows}
        grouped: dict[UUID, list[TagModel]] = {}
        present: set[UUID] = set()
        for row in rows:
            if row.document_id in wanted:
                present.add(row.document_id)
                if row.tag_id in by_id:
                    grouped.setdefault(row.document_id, []).append(by_id[row.tag_id])
        result: dict[UUID, tuple[str, ...] | None] = {}
        for document_id in wanted:
            if document_id in grouped:
                result[document_id] = cls.ordered(grouped[document_id])
            elif document_id in present:
                result[document_id] = ()
            else:
                result[document_id] = None
        return result

    @staticmethod
    async def tag_rows(rows: Sequence[DocumentTagModel]) -> list[TagModel]:
        """Resolve the vocabulary rows a membership read names."""
        if not rows:
            return []
        tag_rows = cast(list[TagModel], await TagModel.find_all())
        by_id = {row.id: row for row in tag_rows}
        return [by_id[row.tag_id] for row in rows if row.tag_id in by_id]

    @staticmethod
    def ordered(rows: Sequence[TagModel]) -> tuple[str, ...]:
        """The deterministic display order: folded name, then id."""
        return tuple(
            row.name for row in sorted(rows, key=lambda row: (row.normalized_name, str(row.id)))
        )


class TagRepository(ABC):
    """Persistence port of the vocabulary and the document memberships."""

    @abstractmethod
    async def get(self, tag_id: UUID) -> Tag | None:
        """One tag row, tombstone included, or ``None``."""

    @abstractmethod
    async def get_by_key(self, normalized_name: str) -> Tag | None:
        """The tag whose folded key is ``normalized_name``, or ``None``."""

    @abstractmethod
    async def get_by_slug(self, slug: str) -> Tag | None:
        """The tag whose archive slug is ``slug``, or ``None``."""

    @abstractmethod
    async def list(
        self,
        *,
        prefix: str | None = None,
        limit: int = 100,
    ) -> tuple[Tag, ...]:
        """Tags in folded-name order, optionally those starting with ``prefix``."""

    @abstractmethod
    async def add(self, tag: Tag) -> Tag:
        """Insert one vocabulary entry."""

    @abstractmethod
    async def rename(self, tag: Tag, *, actor: str, at: AwareDatetime) -> Tag:
        """Persist a rename and refresh the mirrors of its documents together."""

    @abstractmethod
    async def resolve(self, tag_id: UUID) -> Tag | None:
        """Follow one ``merged_into_id`` hop and return the surviving tag."""

    @abstractmethod
    async def merge(
        self,
        source_id: UUID,
        target_id: UUID,
        *,
        actor: str,
        at: AwareDatetime,
    ) -> Tag:
        """Re-point every membership of ``source_id`` at ``target_id``."""

    @abstractmethod
    async def replace(
        self,
        document_id: UUID,
        tags: Sequence[Tag],
        *,
        actor: str,
        at: AwareDatetime,
        primary_tag_id: UUID | None = None,
    ) -> tuple[Tag, ...]:
        """Rewrite one document's memberships and its mirror in one transaction.

        ``tags`` also carries the presentation order: each membership stores its
        index, and ``primary_tag_id`` marks the one tag the document presents
        first (at most one per document).
        """

    @abstractmethod
    async def update(self, tag: Tag, *, actor: str, at: AwareDatetime) -> Tag:
        """Persist a tag's archive and SEO fields without touching its name."""

    @abstractmethod
    async def for_document(self, document_id: UUID) -> tuple[Tag, ...]:
        """The tags of one document, in folded-name order."""

    @abstractmethod
    async def primary_for(self, document_id: UUID) -> UUID | None:
        """The tag id the document presents first, or ``None``."""

    @abstractmethod
    async def documents_for(self, tag_ids: Sequence[UUID]) -> dict[UUID, tuple[UUID, ...]]:
        """The document ids of each requested tag."""

    @abstractmethod
    async def cleanup(self, *, dry_run: bool = False) -> tuple[UUID, ...]:
        """Delete tags nothing references; return the ids (or the would-be ids)."""


class TagLabelDirectory:
    """The tag vocabulary as a bounded, case-insensitive label source.

    One intent names at most a few dozen labels; each is read through the
    repository's prefix query with a ``LIMIT``, its exact folded match first.
    The snapshot it returns holds only rows this lookup actually read, so the
    compiler can never resolve a label to an id that was not just fetched.
    """

    LIMIT: ClassVar[int] = LabelSnapshot.LIMIT

    def __init__(self, tags: TagRepository) -> None:
        self._tags = tags

    async def load(self, labels: Sequence[str]) -> LabelSnapshot:
        """Read one bounded page per distinct label and freeze the result."""
        entries: dict[str, tuple[LabelCandidate, ...]] = {}
        for label in labels:
            key = self.key(label)
            if not key or key in entries:
                continue
            rows = await self._tags.list(prefix=key, limit=self.LIMIT)
            entries[key] = self.ordered(key, rows)
        return LabelSnapshot(entries)

    @classmethod
    def key(cls, label: str) -> str:
        """The folded key a tag label is compared by."""
        try:
            return TagRules.normalize_key(label)
        except ValueError:
            return label.strip().casefold()

    @classmethod
    def ordered(
        cls,
        key: str,
        rows: Sequence[Tag],
    ) -> tuple[LabelCandidate, ...]:
        """Exact folded matches first, then prefixes; tombstones never match."""
        live = [row for row in rows if not row.is_tombstone]
        exact = [row for row in live if row.normalized_name == key]
        prefix = [row for row in live if row.normalized_name != key]
        return tuple(
            LabelCandidate(id=row.id, label=row.name) for row in (exact + prefix)[: cls.LIMIT]
        )


class ActiveRecordTagRepository(TagRepository):
    """Reads and writes the vocabulary and memberships through the CMS models."""

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self, *, write: bool = False) -> AsyncIterator[None]:
        """Borrow a connection for one section, in a transaction when writing."""
        if self._connections is None:
            yield
            return
        async with self._connections.connection() as backend:
            if write:
                async with backend.transaction():
                    yield
            else:
                yield

    @staticmethod
    def _order(rows: Sequence[TagModel]) -> tuple[TagModel, ...]:
        """Deterministic order: folded name, then id."""
        return tuple(sorted(rows, key=lambda row: (row.normalized_name, str(row.id))))

    @staticmethod
    def _tag_order(tags: Sequence[Tag]) -> tuple[Tag, ...]:
        """Deterministic order of domain tags: folded name, then id."""
        return tuple(sorted(tags, key=lambda tag: (tag.normalized_name, str(tag.id))))

    async def get(self, tag_id: UUID) -> Tag | None:
        async with self._scope():
            row = cast(TagModel | None, await TagModel.find_one(tag_id))
        return None if row is None else DocumentRowMapper.to_tag(row)

    async def get_by_key(self, normalized_name: str) -> Tag | None:
        async with self._scope():
            rows = cast(
                list[TagModel],
                await TagModel.find_all(TagModel.c.normalized_name == normalized_name),
            )
        return None if not rows else DocumentRowMapper.to_tag(rows[0])

    async def get_by_slug(self, slug: str) -> Tag | None:
        async with self._scope():
            rows = cast(
                list[TagModel],
                await TagModel.find_all(TagModel.c.slug == slug),
            )
        return None if not rows else DocumentRowMapper.to_tag(rows[0])

    async def list(
        self,
        *,
        prefix: str | None = None,
        limit: int = 100,
    ) -> tuple[Tag, ...]:
        async with self._scope():
            rows = cast(list[TagModel], await TagModel.find_all())
        if prefix:
            rows = [row for row in rows if row.normalized_name.startswith(prefix)]
        return tuple(DocumentRowMapper.to_tag(row) for row in self._order(rows)[:limit])

    async def add(self, tag: Tag) -> Tag:
        async with self._scope(write=True):
            await DocumentRowMapper.from_tag(tag).save()
        return tag

    async def update(self, tag: Tag, *, actor: str, at: AwareDatetime) -> Tag:
        """Write the archive and SEO fields; the name and key stay untouched."""
        async with self._scope(write=True):
            row = cast(TagModel | None, await TagModel.find_one(tag.id))
            if row is None:
                raise TagNotFoundError(tag.id)
            row.slug = tag.slug
            row.description = tag.description
            row.cover_media_id = tag.cover_media_id
            row.seo_title = tag.seo_title
            row.seo_description = tag.seo_description
            row.noindex = tag.noindex
            row.is_internal = tag.is_internal
            row.updated_by = actor
            row.updated_at = at
            await row.save()
        return DocumentRowMapper.to_tag(row)

    async def rename(self, tag: Tag, *, actor: str, at: AwareDatetime) -> Tag:
        """Write the new name and rewrite every affected document's mirror."""
        async with self._scope(write=True):
            row = cast(TagModel | None, await TagModel.find_one(tag.id))
            if row is None:
                raise TagNotFoundError(tag.id)
            row.name = tag.name
            row.normalized_name = tag.normalized_name
            row.updated_by = tag.updated_by
            row.updated_at = tag.updated_at
            await row.save()
            memberships = cast(
                list[DocumentTagModel],
                await DocumentTagModel.find_all(DocumentTagModel.c.tag_id == tag.id),
            )
            for membership in memberships:
                await self._sync_mirror(membership.document_id, actor=actor, at=at)
        return tag

    async def resolve(self, tag_id: UUID) -> Tag | None:
        async with self._scope():
            row = cast(TagModel | None, await TagModel.find_one(tag_id))
            if row is None:
                return None
            if row.merged_into_id is not None:
                target = cast(TagModel | None, await TagModel.find_one(row.merged_into_id))
                if target is None:
                    raise TagNotFoundError(row.merged_into_id)
                return DocumentRowMapper.to_tag(target)
            return DocumentRowMapper.to_tag(row)

    async def merge(
        self,
        source_id: UUID,
        target_id: UUID,
        *,
        actor: str,
        at: AwareDatetime,
    ) -> Tag:
        """Re-point memberships, refresh the mirrors and leave a tombstone."""
        async with self._scope(write=True):
            source_row = cast(TagModel | None, await TagModel.find_one(source_id))
            target_row = cast(TagModel | None, await TagModel.find_one(target_id))
            if source_row is None:
                raise TagNotFoundError(source_id)
            if target_row is None:
                raise TagNotFoundError(target_id)
            source_rows = cast(
                list[DocumentTagModel],
                await DocumentTagModel.find_all(DocumentTagModel.c.tag_id == source_id),
            )
            target_rows = cast(
                list[DocumentTagModel],
                await DocumentTagModel.find_all(DocumentTagModel.c.tag_id == target_id),
            )
            existing = {row.document_id for row in target_rows}
            by_document = {row.document_id: row for row in target_rows}
            primary = {row.document_id for row in target_rows if row.is_primary}
            affected: set[UUID] = set()
            for row in source_rows:
                affected.add(row.document_id)
                if row.document_id not in existing:
                    new_primary = row.is_primary and row.document_id not in primary
                    await DocumentTagModel.model_validate(
                        {
                            "document_id": row.document_id,
                            "tag_id": target_id,
                            "assigned_by": row.assigned_by,
                            "assigned_at": row.assigned_at,
                            "position": row.position,
                            "is_primary": new_primary,
                        }
                    ).save()
                    existing.add(row.document_id)
                    if new_primary:
                        primary.add(row.document_id)
                else:
                    existing_member = by_document[row.document_id]
                    if row.is_primary and row.document_id not in primary:
                        existing_member.position = row.position
                        existing_member.is_primary = True
                        await existing_member.save()
                        primary.add(row.document_id)
                await row.delete()
            source = DocumentRowMapper.to_tag(source_row).merged_into(
                target_id,
                actor=actor,
                at=at,
            )
            source_row.merged_into_id = source.merged_into_id
            source_row.updated_by = source.updated_by
            source_row.updated_at = source.updated_at
            await source_row.save()
            for document_id in affected:
                await self._sync_mirror(document_id, actor=actor, at=at)
            return DocumentRowMapper.to_tag(target_row)

    async def replace(
        self,
        document_id: UUID,
        tags: Sequence[Tag],
        *,
        actor: str,
        at: AwareDatetime,
        primary_tag_id: UUID | None = None,
    ) -> tuple[Tag, ...]:
        """Rewrite the memberships, then stamp the document and its mirror."""
        async with self._scope(write=True):
            document_row = cast(DocumentModel | None, await DocumentModel.find_one(document_id))
            if document_row is None or document_row.deleted_at is not None:
                raise DocumentNotFoundError(document_id)
            current = cast(
                list[DocumentTagModel],
                await DocumentTagModel.find_all(DocumentTagModel.c.document_id == document_id),
            )
            by_tag = {row.tag_id: row for row in current}
            wanted = {tag.id for tag in tags}
            for row in current:
                if row.tag_id not in wanted:
                    await row.delete()
            for index, tag in enumerate(tags):
                is_primary = tag.id == primary_tag_id
                member = by_tag.get(tag.id)
                if member is None:
                    await DocumentTagModel.model_validate(
                        {
                            "document_id": document_id,
                            "tag_id": tag.id,
                            "assigned_by": actor,
                            "assigned_at": at,
                            "position": index,
                            "is_primary": is_primary,
                        }
                    ).save()
                elif member.position != index or member.is_primary != is_primary:
                    member.position = index
                    member.is_primary = is_primary
                    await member.save()
            ordered = self._tag_order(tags)
            await self._write_mirror(document_row, ordered, actor=actor, at=at)
        return ordered

    async def for_document(self, document_id: UUID) -> tuple[Tag, ...]:
        async with self._scope():
            rows = cast(
                list[DocumentTagModel],
                await DocumentTagModel.find_all(DocumentTagModel.c.document_id == document_id),
            )
            tags = await self._tags_of(rows)
        return tuple(DocumentRowMapper.to_tag(row) for row in self._order(tags))

    async def primary_for(self, document_id: UUID) -> UUID | None:
        async with self._scope():
            rows = cast(
                list[DocumentTagModel],
                await DocumentTagModel.find_all(DocumentTagModel.c.document_id == document_id),
            )
        for row in rows:
            if row.is_primary:
                return row.tag_id
        return None

    async def documents_for(self, tag_ids: Sequence[UUID]) -> dict[UUID, tuple[UUID, ...]]:
        wanted = set(tag_ids)
        async with self._scope():
            rows = cast(list[DocumentTagModel], await DocumentTagModel.find_all())
        grouped: dict[UUID, list[UUID]] = {tag_id: [] for tag_id in wanted}
        for row in rows:
            if row.tag_id in wanted:
                grouped[row.tag_id].append(row.document_id)
        return {tag_id: tuple(sorted(values, key=str)) for tag_id, values in grouped.items()}

    async def cleanup(self, *, dry_run: bool = False) -> tuple[UUID, ...]:
        async with self._scope(write=not dry_run):
            tag_rows = cast(list[TagModel], await TagModel.find_all())
            membership_rows = cast(list[DocumentTagModel], await DocumentTagModel.find_all())
            used = {row.tag_id for row in membership_rows}
            unused = [row for row in tag_rows if row.id not in used and row.merged_into_id is None]
            if not dry_run:
                for row in unused:
                    await row.delete()
        return tuple(row.id for row in unused)

    async def _tags_of(self, rows: Sequence[DocumentTagModel]) -> Sequence[TagModel]:
        """Resolve the tag rows a membership read names, skipping unknown ids."""
        if not rows:
            return ()
        tag_rows = cast(list[TagModel], await TagModel.find_all())
        by_id = {row.id: row for row in tag_rows}
        return [by_id[row.tag_id] for row in rows if row.tag_id in by_id]

    async def _sync_mirror(self, document_id: UUID, *, actor: str, at: AwareDatetime) -> None:
        """Recompute one document's mirror from the mapping, in this transaction."""
        document_row = cast(DocumentModel | None, await DocumentModel.find_one(document_id))
        if document_row is None:
            return
        rows = cast(
            list[DocumentTagModel],
            await DocumentTagModel.find_all(DocumentTagModel.c.document_id == document_id),
        )
        names = [row.name for row in self._order(await self._tags_of(rows))]
        await self._write_mirror(document_row, names, actor=actor, at=at)

    @staticmethod
    async def _write_mirror(
        document_row: DocumentModel,
        tags: Sequence[Tag] | Sequence[str],
        *,
        actor: str,
        at: AwareDatetime,
    ) -> None:
        """Write the compatibility mirror and the stamp; never the revision."""
        mirror = [item if isinstance(item, str) else item.name for item in tags]
        document_row.tags = mirror
        document_row.updated_by = actor
        document_row.updated_at = at
        await document_row.save()
