# src/rhosocial/cms/repositories/__init__.py
"""Persistence ports and their implementations.

The ports are domain-typed; :class:`DocumentRowMapper` is the only place where
domain objects and ``cms.*`` rows meet.
"""

from .collections import ActiveRecordCollectionRepository, CollectionRepository
from .documents import (
    ActiveRecordDocumentRepository,
    DocumentDetail,
    DocumentRepository,
    DocumentRowMapper,
)
from .drafts import ActiveRecordDraftRepository, DraftRepository
from .memory import (
    InMemoryCollectionRepository,
    InMemoryDocumentRepository,
    InMemoryDraftRepository,
    InMemoryPublicationRepository,
)
from .publications import ActiveRecordPublicationRepository, PublicationRepository

__all__ = [
    "ActiveRecordCollectionRepository",
    "ActiveRecordDocumentRepository",
    "ActiveRecordDraftRepository",
    "ActiveRecordPublicationRepository",
    "CollectionRepository",
    "DocumentDetail",
    "DocumentRepository",
    "DocumentRowMapper",
    "DraftRepository",
    "InMemoryCollectionRepository",
    "InMemoryDocumentRepository",
    "InMemoryDraftRepository",
    "InMemoryPublicationRepository",
    "PublicationRepository",
]
