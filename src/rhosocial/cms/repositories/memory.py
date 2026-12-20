# src/rhosocial/cms/repositories/memory.py
"""In-memory fake of the document port.

Deterministic and I/O-free: it stores the domain aggregates it is given and
answers reads from them, so an action's contract can be tested without a
database or a driver. It is a test double, not a production backend.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from .documents import DocumentDetail, DocumentRepository


class InMemoryDocumentRepository(DocumentRepository):
    """A dictionary-backed :class:`DocumentRepository`."""

    def __init__(self, details: Iterable[DocumentDetail] = ()) -> None:
        self._details: dict[UUID, DocumentDetail] = {
            detail.document.id: detail for detail in details
        }

    async def get(self, document_id: UUID) -> DocumentDetail | None:
        return self._details.get(document_id)
