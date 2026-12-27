# src/rhosocial/cms/repositories/memory.py
"""In-memory fakes of the content ports.

Deterministic and I/O-free: they store the domain values they are given and
answer reads from them, so a contract can be tested without a database or a
driver. They are test doubles, not production backends, but they enforce the
same pointer uniqueness the database index does.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from uuid import UUID

from pydantic import AwareDatetime

from ..domain import (
    Collection,
    CollectionMember,
    Document,
    DocumentEditor,
    DocumentVersion,
    Draft,
    PublicArticle,
    Publication,
    SaveResult,
    Suggestion,
    SuggestionAcceptance,
    SuggestionStatus,
    Tag,
    TagAssignment,
    VersionHistory,
)
from ..errors import (
    CollectionMemberNotFoundError,
    CollectionNotFoundError,
    DocumentNotFoundError,
    DuplicateCollectionMemberError,
    PublicationConflictError,
    PublicationNotFoundError,
    TagNotFoundError,
)
from .collection_members import CollectionMemberRepository
from .collections import CollectionRepository
from .documents import DocumentDetail, DocumentRepository
from .drafts import DraftRepository
from .publications import PublicationRepository
from .suggestions import SuggestionRepository
from .tags import TagRepository


class InMemoryDocumentRepository(DocumentRepository):
    """A dictionary-backed :class:`DocumentRepository`."""

    def __init__(
        self,
        details: Iterable[DocumentDetail] = (),
        editors: Iterable[DocumentEditor] = (),
        suggestions: InMemorySuggestionRepository | None = None,
    ) -> None:
        self._details: dict[UUID, DocumentDetail] = {
            detail.document.id: detail for detail in details
        }
        self._editors: dict[UUID, DocumentEditor] = {
            editor.document.id: editor for editor in editors
        }
        # The acceptance touches two aggregates; the in-memory pair shares one
        # store so a test observes the same all-or-nothing outcome as SQL.
        self._suggestions = suggestions

    async def get(self, document_id: UUID) -> DocumentDetail | None:
        return self._details.get(document_id)

    async def editor(self, document_id: UUID) -> DocumentEditor | None:
        return self._editors.get(document_id)

    async def create(
        self,
        document: Document,
        version: DocumentVersion,
        *,
        tags: Sequence[Tag] = (),
    ) -> DocumentDetail:
        detail = DocumentDetail(document=document, head=version)
        self._details[document.id] = detail
        self._editors[document.id] = DocumentEditor(
            document=document,
            history=VersionHistory(document_id=document.id, versions=(version,)),
        )
        return detail

    async def commit(self, result: SaveResult) -> DocumentDetail:
        detail = DocumentDetail(document=result.document, head=result.version)
        self._details[result.document.id] = detail
        self._editors[result.document.id] = DocumentEditor(
            document=result.document,
            history=result.history,
        )
        return detail

    async def update_document(self, document: Document) -> Document:
        detail = self._details.get(document.id)
        editor = self._editors.get(document.id)
        if detail is None or editor is None:
            raise DocumentNotFoundError(document.id)
        self._details[document.id] = DocumentDetail(document=document, head=detail.head)
        self._editors[document.id] = DocumentEditor(document=document, history=editor.history)
        return document

    async def accept_suggestion(self, acceptance: SuggestionAcceptance) -> DocumentDetail:
        detail = DocumentDetail(document=acceptance.document, head=acceptance.version)
        self._details[acceptance.document.id] = detail
        self._editors[acceptance.document.id] = DocumentEditor(
            document=acceptance.document,
            history=acceptance.history,
        )
        if self._suggestions is not None:
            await self._suggestions.save(acceptance.suggestion)
        return detail

    async def list_documents(
        self,
        *,
        collection_id: UUID | None = None,
        limit: int = 50,
    ) -> tuple[Document, ...]:
        documents = [
            detail.document
            for detail in self._details.values()
            if collection_id is None or detail.document.collection_id == collection_id
        ]
        documents.sort(key=lambda item: item.updated_at, reverse=True)
        return tuple(documents[:limit])


class InMemoryCollectionRepository(CollectionRepository):
    """A dictionary-backed :class:`CollectionRepository`."""

    def __init__(self, collections: Iterable[Collection] = ()) -> None:
        self._collections: dict[UUID, Collection] = {
            collection.id: collection for collection in collections
        }

    async def get(self, collection_id: UUID) -> Collection | None:
        return self._collections.get(collection_id)

    async def get_by_slug(self, slug: str) -> Collection | None:
        for collection in self._collections.values():
            if collection.slug == slug and collection.parent_id is None:
                return collection
        return None

    async def get_many(self, collection_ids: Sequence[UUID]) -> tuple[Collection, ...]:
        wanted = set(collection_ids)
        return tuple(
            collection for collection in self._collections.values() if collection.id in wanted
        )

    async def list_all(self) -> tuple[Collection, ...]:
        return tuple(self._collections.values())

    async def add(self, collection: Collection) -> Collection:
        self._collections[collection.id] = collection
        return collection

    async def update(self, collection: Collection) -> Collection:
        if collection.id not in self._collections:
            raise CollectionNotFoundError(collection.id)
        self._collections[collection.id] = collection
        return collection


class InMemoryCollectionMemberRepository(CollectionMemberRepository):
    """A dictionary-backed :class:`CollectionMemberRepository`.

    It enforces the same natural key and position uniqueness as the table, so a
    service test observes the database's refusals without a database.
    """

    def __init__(self, members: Iterable[CollectionMember] = ()) -> None:
        self._members: dict[tuple[UUID, UUID], CollectionMember] = {}
        for member in members:
            self._members[(member.collection_id, member.document_id)] = member

    def _check_positions(self, members: Iterable[CollectionMember]) -> None:
        seen: set[tuple[UUID, int]] = set()
        for member in members:
            key = (member.collection_id, member.position)
            if key in seen:
                raise ValueError(
                    f"collection {member.collection_id}: position {member.position} is used twice"
                )
            seen.add(key)

    async def list_for(self, collection_id: UUID) -> tuple[CollectionMember, ...]:
        matching = [
            member for member in self._members.values() if member.collection_id == collection_id
        ]
        return tuple(sorted(matching, key=lambda member: member.position))

    async def list_for_document(self, document_id: UUID) -> tuple[CollectionMember, ...]:
        matching = [
            member for member in self._members.values() if member.document_id == document_id
        ]
        return tuple(sorted(matching, key=lambda member: (member.collection_id, member.position)))

    async def get(self, collection_id: UUID, document_id: UUID) -> CollectionMember | None:
        return self._members.get((collection_id, document_id))

    async def add(self, member: CollectionMember) -> CollectionMember:
        key = (member.collection_id, member.document_id)
        if key in self._members:
            raise DuplicateCollectionMemberError(member.collection_id, member.document_id)
        self._check_positions([*self._members.values(), member])
        self._members[key] = member
        return member

    async def update(self, member: CollectionMember) -> CollectionMember:
        key = (member.collection_id, member.document_id)
        if key not in self._members:
            raise CollectionMemberNotFoundError(member.collection_id, member.document_id)
        current = self._members[key]
        others = [item for item in self._members.values() if item is not current]
        self._check_positions([*others, member])
        self._members[key] = member
        return member

    async def remove(self, collection_id: UUID, document_id: UUID) -> None:
        if self._members.pop((collection_id, document_id), None) is None:
            raise CollectionMemberNotFoundError(collection_id, document_id)

    async def replace(
        self,
        collection_id: UUID,
        members: Sequence[CollectionMember],
    ) -> tuple[CollectionMember, ...]:
        for member in members:
            if member.collection_id != collection_id:
                raise CollectionMemberNotFoundError(collection_id, member.document_id)
        self._check_positions(members)
        documents: set[UUID] = set()
        for member in members:
            if member.document_id in documents:
                raise DuplicateCollectionMemberError(collection_id, member.document_id)
            documents.add(member.document_id)
        for key in [key for key in self._members if key[0] == collection_id]:
            del self._members[key]
        for member in members:
            self._members[(member.collection_id, member.document_id)] = member
        return tuple(sorted(members, key=lambda member: member.position))


class InMemoryDraftRepository(DraftRepository):
    """A dictionary-backed :class:`DraftRepository`: one row per document."""

    def __init__(self, drafts: Iterable[Draft] = ()) -> None:
        self._drafts: dict[UUID, Draft] = {draft.document_id: draft for draft in drafts}

    async def get(self, document_id: UUID) -> Draft | None:
        return self._drafts.get(document_id)

    async def upsert(self, draft: Draft) -> Draft:
        self._drafts[draft.document_id] = draft
        return draft

    async def delete(self, document_id: UUID) -> None:
        self._drafts.pop(document_id, None)


class InMemorySuggestionRepository(SuggestionRepository):
    """A dictionary-backed :class:`SuggestionRepository`."""

    def __init__(self, suggestions: Iterable[Suggestion] = ()) -> None:
        self._suggestions: dict[UUID, Suggestion] = {
            suggestion.id: suggestion for suggestion in suggestions
        }

    async def add(self, suggestion: Suggestion) -> Suggestion:
        self._suggestions[suggestion.id] = suggestion
        return suggestion

    async def get(self, suggestion_id: UUID) -> Suggestion | None:
        return self._suggestions.get(suggestion_id)

    async def list_for_document(
        self,
        document_id: UUID,
        *,
        statuses: frozenset[SuggestionStatus] | None = None,
    ) -> tuple[Suggestion, ...]:
        matching = [
            suggestion
            for suggestion in self._suggestions.values()
            if suggestion.document_id == document_id
            and (statuses is None or suggestion.status in statuses)
        ]
        matching.sort(key=lambda item: (item.created_at, str(item.id)))
        return tuple(matching)

    async def save(self, suggestion: Suggestion) -> Suggestion:
        self._suggestions[suggestion.id] = suggestion
        return suggestion


class InMemoryTagRepository(TagRepository):
    """A dictionary-backed vocabulary and membership store.

    It enforces the same natural key and folded-name uniqueness the table does,
    so a service contract can be tested without a database. It cannot write a
    document's JSONB mirror (it owns no documents), so it is only a test double
    for the vocabulary side; the mirror and the transactional bond are covered
    by the SQLite/PostgreSQL repository tests.
    """

    def __init__(
        self,
        tags: Iterable[Tag] = (),
        memberships: Iterable[TagAssignment] = (),
    ) -> None:
        self._tags: dict[UUID, Tag] = {tag.id: tag for tag in tags}
        self._memberships: dict[tuple[UUID, UUID], TagAssignment] = {
            (item.document_id, item.tag_id): item for item in memberships
        }

    @staticmethod
    def _by_key(tags: Iterable[Tag]) -> tuple[Tag, ...]:
        """Deterministic order: folded name, then id."""
        return tuple(sorted(tags, key=lambda tag: (tag.normalized_name, str(tag.id))))

    async def get(self, tag_id: UUID) -> Tag | None:
        return self._tags.get(tag_id)

    async def get_by_key(self, normalized_name: str) -> Tag | None:
        for tag in self._tags.values():
            if tag.normalized_name == normalized_name:
                return tag
        return None

    async def get_by_slug(self, slug: str) -> Tag | None:
        for tag in self._tags.values():
            if tag.slug == slug:
                return tag
        return None

    async def list(
        self,
        *,
        prefix: str | None = None,
        limit: int = 100,
    ) -> tuple[Tag, ...]:
        matching = [
            tag
            for tag in self._tags.values()
            if prefix is None or tag.normalized_name.startswith(prefix)
        ]
        return self._by_key(matching)[:limit]

    async def add(self, tag: Tag) -> Tag:
        if tag.id in self._tags or await self.get_by_key(tag.normalized_name) is not None:
            raise ValueError(f"tag {tag.name!r} already exists")
        self._tags[tag.id] = tag
        return tag

    async def save(self, tag: Tag) -> Tag:
        if tag.id not in self._tags:
            raise TagNotFoundError(tag.id)
        self._tags[tag.id] = tag
        return tag

    async def rename(self, tag: Tag, *, actor: str, at: AwareDatetime) -> Tag:
        return await self.save(tag)

    async def resolve(self, tag_id: UUID) -> Tag | None:
        tag = self._tags.get(tag_id)
        if tag is None:
            return None
        if tag.merged_into_id is None:
            return tag
        target = self._tags.get(tag.merged_into_id)
        if target is None:
            raise TagNotFoundError(tag.merged_into_id)
        return target

    async def merge(
        self,
        source_id: UUID,
        target_id: UUID,
        *,
        actor: str,
        at: AwareDatetime,
    ) -> Tag:
        source = self._tags.get(source_id)
        target = self._tags.get(target_id)
        if source is None:
            raise TagNotFoundError(source_id)
        if target is None:
            raise TagNotFoundError(target_id)
        affected: list[UUID] = []
        for key in [key for key in self._memberships if key[1] == source_id]:
            document_id = key[0]
            affected.append(document_id)
            member = self._memberships.pop(key)
            existing = (document_id, target_id)
            if existing not in self._memberships:
                self._memberships[existing] = member.model_copy(update={"tag_id": target_id})
        self._tags[source_id] = source.merged_into(target_id, actor=actor, at=at)
        return target

    async def replace(
        self,
        document_id: UUID,
        tags: Sequence[Tag],
        *,
        actor: str,
        at: AwareDatetime,
        primary_tag_id: UUID | None = None,
    ) -> tuple[Tag, ...]:
        wanted = {tag.id for tag in tags}
        for key in [key for key in self._memberships if key[0] == document_id]:
            if key[1] not in wanted:
                del self._memberships[key]
        for index, tag in enumerate(tags):
            key = (document_id, tag.id)
            is_primary = tag.id == primary_tag_id
            current = self._memberships.get(key)
            if current is not None:
                self._memberships[key] = current.model_copy(
                    update={"position": index, "is_primary": is_primary}
                )
                continue
            self._memberships[key] = TagAssignment(
                document_id=document_id,
                tag_id=tag.id,
                assigned_by=actor,
                assigned_at=at,
                position=index,
                is_primary=is_primary,
            )
        return self._by_key(tags)

    async def update(self, tag: Tag, *, actor: str, at: AwareDatetime) -> Tag:
        return await self.save(tag)

    async def for_document(self, document_id: UUID) -> tuple[Tag, ...]:
        known = {
            tag_id
            for (owner, tag_id) in self._memberships
            if owner == document_id and tag_id in self._tags
        }
        return self._by_key(self._tags[tag_id] for tag_id in known)

    async def primary_for(self, document_id: UUID) -> UUID | None:
        for (owner, _tag_id), membership in self._memberships.items():
            if owner == document_id and membership.is_primary:
                return membership.tag_id
        return None

    async def documents_for(self, tag_ids: Sequence[UUID]) -> dict[UUID, tuple[UUID, ...]]:
        wanted = set(tag_ids)
        grouped: dict[UUID, list[UUID]] = {tag_id: [] for tag_id in wanted}
        for document_id, tag_id in self._memberships:
            if tag_id in wanted:
                grouped[tag_id].append(document_id)
        return {tag_id: tuple(sorted(values, key=str)) for tag_id, values in grouped.items()}

    async def cleanup(self, *, dry_run: bool = False) -> tuple[UUID, ...]:
        used = {tag_id for (_, tag_id) in self._memberships}
        unused = [
            tag_id
            for tag_id, tag in self._tags.items()
            if tag_id not in used and tag.merged_into_id is None
        ]
        if not dry_run:
            for tag_id in unused:
                del self._tags[tag_id]
        return tuple(sorted(unused, key=str))


class InMemoryPublicationRepository(PublicationRepository):
    """A list-backed :class:`PublicationRepository` over domain editors."""

    def __init__(
        self,
        editors: Iterable[DocumentEditor] = (),
        publications: Iterable[Publication] = (),
    ) -> None:
        self._editors: dict[UUID, DocumentEditor] = {
            editor.document.id: editor for editor in editors
        }
        self._publications: list[Publication] = []
        for publication in publications:
            self._check_unique(publication)
            self._publications.append(publication)

    def _check_unique(self, candidate: Publication) -> None:
        if not candidate.active:
            return
        for existing in self._publications:
            if (
                existing.active
                and existing.id != candidate.id
                and existing.document_id == candidate.document_id
                and existing.channel == candidate.channel
            ):
                raise PublicationConflictError(
                    candidate.document_id,
                    candidate.channel,
                    existing.id,
                )

    def _active(self, document_id: UUID, channel: str) -> Publication | None:
        for publication in self._publications:
            if (
                publication.active
                and publication.document_id == document_id
                and publication.channel == channel
            ):
                return publication
        return None

    async def get_active(self, document_id: UUID, channel: str) -> Publication | None:
        return self._active(document_id, channel)

    async def history(self, document_id: UUID) -> tuple[Publication, ...]:
        matching = [
            publication
            for publication in self._publications
            if publication.document_id == document_id
        ]
        return tuple(sorted(matching, key=lambda item: item.published_at))

    async def publish(self, publication: Publication) -> Publication:
        current = self._active(publication.document_id, publication.channel)
        if current is not None:
            deactivated = current.deactivate(
                actor=publication.published_by,
                at=publication.published_at,
            )
            self._publications[self._publications.index(current)] = deactivated
        self._publications.append(publication)
        return publication

    async def unpublish(
        self,
        document_id: UUID,
        channel: str,
        *,
        actor: str,
        at: AwareDatetime,
    ) -> Publication:
        current = self._active(document_id, channel)
        if current is None:
            raise PublicationNotFoundError(document_id, channel)
        deactivated = current.deactivate(actor=actor, at=at)
        self._publications[self._publications.index(current)] = deactivated
        return deactivated

    async def public_article(
        self,
        document_id: UUID,
        channel: str,
        at: AwareDatetime | None = None,
    ) -> PublicArticle | None:
        editor = self._editors.get(document_id)
        if editor is None:
            return None
        publication = self._active(document_id, channel)
        if publication is None:
            return None
        version = editor.history.get(publication.version_id)
        return PublicArticle.project(
            document=editor.document,
            version=version,
            publication=publication,
            at=at,
        )
