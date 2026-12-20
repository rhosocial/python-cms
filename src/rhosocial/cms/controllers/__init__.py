# src/rhosocial/cms/controllers/__init__.py
"""Controllers: one action group per domain, each declaring its ActionSpecs."""

from .documents import DOCUMENTS_READ, DocumentsController, GetDocument

__all__ = [
    "DOCUMENTS_READ",
    "DocumentsController",
    "GetDocument",
]
