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
    CreateDraft,
    DocumentsController,
    GetDocument,
    GetDocumentVersion,
    ListDocuments,
    ReadDocumentSection,
)
from .drafts import DRAFTS_WRITE, AutosaveDraft, DraftsController, SaveDraft
from .editing_sessions import (
    BeginEdit,
    DiscardEdit,
    EditingSessionsController,
    ListEditingSessions,
    TakeOverEdit,
)
from .publications import (
    PUBLICATIONS_WRITE,
    PublicationsController,
    PublishDocument,
    UnpublishDocument,
)
from .suggestions import SUGGESTIONS_WRITE, CreateSuggestion, SuggestionsController

__all__ = [
    "COLLECTIONS_READ",
    "COLLECTIONS_WRITE",
    "DOCUMENTS_READ",
    "DOCUMENTS_WRITE",
    "DRAFTS_WRITE",
    "PUBLICATIONS_WRITE",
    "SUGGESTIONS_WRITE",
    "AutosaveDraft",
    "CollectionsController",
    "CreateCollection",
    "CreateDocument",
    "CreateDraft",
    "CreateSuggestion",
    "DocumentsController",
    "DraftsController",
    "BeginEdit",
    "DiscardEdit",
    "EditingSessionsController",
    "ListEditingSessions",
    "TakeOverEdit",
    "GetDocument",
    "GetDocumentVersion",
    "ListCollections",
    "ListDocuments",
    "PublicationsController",
    "PublishDocument",
    "ReadDocumentSection",
    "SaveDraft",
    "SuggestionsController",
    "UnpublishDocument",
]
