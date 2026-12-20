# src/rhosocial/cms/models/__init__.py
"""ActiveRecord row models of the CMS tables, all in the ``cms`` schema."""

from .base import CmsRowModel, JsonbFieldsMixin
from .document import DocumentModel
from .document_version import DocumentVersionModel
from .suggestion import SuggestionModel

#: Every model this package owns, in dependency order.
MODELS: tuple[type[CmsRowModel], ...] = (
    DocumentModel,
    DocumentVersionModel,
    SuggestionModel,
)

__all__ = [
    "MODELS",
    "CmsRowModel",
    "DocumentModel",
    "DocumentVersionModel",
    "JsonbFieldsMixin",
    "SuggestionModel",
]
