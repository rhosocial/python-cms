# src/rhosocial/cms/controllers/__init__.py
"""Controllers: one action group per domain, each declaring its ActionSpecs."""

from .collections import (
    COLLECTIONS_READ,
    COLLECTIONS_WRITE,
    CollectionsController,
    CreateCollection,
    ListCollections,
)
from .documents import (
    DOCUMENTS_READ,
    DOCUMENTS_WRITE,
    CreateDocument,
    DocumentsController,
    GetDocument,
    ListDocuments,
)
from .drafts import DRAFTS_WRITE, AutosaveDraft, DraftsController
from .publications import (
    PUBLICATIONS_WRITE,
    PublicationsController,
    PublishDocument,
    UnpublishDocument,
)

__all__ = [
    "COLLECTIONS_READ",
    "COLLECTIONS_WRITE",
    "DOCUMENTS_READ",
    "DOCUMENTS_WRITE",
    "DRAFTS_WRITE",
    "PUBLICATIONS_WRITE",
    "AutosaveDraft",
    "CollectionsController",
    "CreateCollection",
    "CreateDocument",
    "DocumentsController",
    "DraftsController",
    "GetDocument",
    "ListCollections",
    "ListDocuments",
    "PublicationsController",
    "PublishDocument",
    "UnpublishDocument",
]
