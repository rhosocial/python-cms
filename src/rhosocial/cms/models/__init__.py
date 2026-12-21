# src/rhosocial/cms/models/__init__.py
"""ActiveRecord row models of the CMS tables, all in the ``cms`` schema."""

from .base import CmsRowModel, JsonbFieldsMixin
from .collection import CollectionModel
from .document import DocumentModel
from .document_tag import DocumentTagModel
from .document_version import DocumentVersionModel
from .draft import DraftModel
from .publication import PublicationModel
from .suggestion import SuggestionModel
from .tag import TagModel

#: Every model this package owns, in dependency order.
MODELS: tuple[type[CmsRowModel], ...] = (
    CollectionModel,
    DocumentModel,
    DocumentVersionModel,
    SuggestionModel,
    TagModel,
    DocumentTagModel,
    DraftModel,
    PublicationModel,
)

__all__ = [
    "MODELS",
    "CmsRowModel",
    "CollectionModel",
    "DocumentModel",
    "DocumentTagModel",
    "DocumentVersionModel",
    "DraftModel",
    "JsonbFieldsMixin",
    "PublicationModel",
    "SuggestionModel",
    "TagModel",
]
