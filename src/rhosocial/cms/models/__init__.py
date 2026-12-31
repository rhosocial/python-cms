# src/rhosocial/cms/models/__init__.py
"""ActiveRecord row models of the CMS tables, all in the ``cms`` schema.

The PostgreSQL declarations of these tables live beside the models, in
:mod:`rhosocial.cms.models.impl.postgres`; this package holds the vendor-neutral
half, so no vendor type appears here.
"""

from .accessibility_ack import AccessibilityAckModel
from .base import CmsRowModel, JsonbFieldsMixin
from .block import BlockModel
from .collection import CollectionModel
from .collection_member import CollectionMemberModel
from .copilot_session import CopilotMessageModel, CopilotSessionModel
from .copilot_turn import CopilotTurnEventModel, CopilotTurnModel
from .document import DocumentModel
from .document_search import DocumentSearchModel
from .document_tag import DocumentTagModel
from .document_version import DocumentVersionModel
from .draft import DraftModel
from .publication import PublicationModel
from .search_embedding import SearchEmbeddingJobModel, SearchEmbeddingModel
from .suggestion import SuggestionModel
from .tag import TagModel
from .version_block import VersionBlockModel

#: Every model this package owns, in dependency order.
MODELS: tuple[type[CmsRowModel], ...] = (
    CollectionModel,
    DocumentModel,
    DocumentVersionModel,
    BlockModel,
    VersionBlockModel,
    DocumentSearchModel,
    SearchEmbeddingModel,
    SearchEmbeddingJobModel,
    CollectionMemberModel,
    SuggestionModel,
    TagModel,
    DocumentTagModel,
    DraftModel,
    CopilotSessionModel,
    CopilotMessageModel,
    CopilotTurnModel,
    CopilotTurnEventModel,
    PublicationModel,
    AccessibilityAckModel,
)

__all__ = [
    "MODELS",
    "AccessibilityAckModel",
    "BlockModel",
    "CmsRowModel",
    "CollectionMemberModel",
    "CollectionModel",
    "CopilotMessageModel",
    "CopilotSessionModel",
    "CopilotTurnEventModel",
    "CopilotTurnModel",
    "DocumentModel",
    "DocumentSearchModel",
    "DocumentTagModel",
    "DocumentVersionModel",
    "DraftModel",
    "JsonbFieldsMixin",
    "PublicationModel",
    "SearchEmbeddingJobModel",
    "SearchEmbeddingModel",
    "SuggestionModel",
    "TagModel",
    "VersionBlockModel",
]
