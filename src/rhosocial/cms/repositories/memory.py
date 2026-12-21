# src/rhosocial/cms/repositories/memory.py
"""In-memory fakes of the content ports.

Deterministic and I/O-free: they store the domain values they are given and
answer reads from them, so a contract can be tested without a database or a
driver. They are test doubles, not production backends, but they enforce the
same pointer uniqueness the database index does.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from pydantic import AwareDatetime

from ..domain import (
    Collection,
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
    VersionHistory,
)
from ..errors import DocumentNotFoundError, PublicationConflictError, PublicationNotFoundError
from .collections import CollectionRepository
from .documents import DocumentDetail, DocumentRepository
from .drafts import DraftRepository
from .publications import PublicationRepository
from .suggestions import SuggestionRepository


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

    async def create(self, document: Document, version: DocumentVersion) -> DocumentDetail:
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

    async def list_all(self) -> tuple[Collection, ...]:
        return tuple(self._collections.values())

    async def add(self, collection: Collection) -> Collection:
        self._collections[collection.id] = collection
        return collection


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
