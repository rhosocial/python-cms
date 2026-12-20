# src/rhosocial/cms/repositories/__init__.py
"""Persistence ports and their implementations.

The port is domain-typed; :class:`DocumentRowMapper` is the only place where
domain objects and ``cms.*`` rows meet.
"""

from .documents import (
    ActiveRecordDocumentRepository,
    DocumentDetail,
    DocumentRepository,
    DocumentRowMapper,
)
from .memory import InMemoryDocumentRepository

__all__ = [
    "ActiveRecordDocumentRepository",
    "DocumentDetail",
    "DocumentRepository",
    "DocumentRowMapper",
    "InMemoryDocumentRepository",
]
