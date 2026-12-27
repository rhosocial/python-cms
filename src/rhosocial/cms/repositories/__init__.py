# src/rhosocial/cms/repositories/__init__.py
"""Persistence ports and their implementations.

The ports are domain-typed; :class:`DocumentRowMapper` is the only place where
domain objects and ``cms.*`` rows meet.
"""

from .accessibility import (
    AccessibilityAckRepository,
    ActiveRecordAccessibilityAckRepository,
    InMemoryAccessibilityAckRepository,
)
from .block_maintenance import (
    ActiveRecordBlockMaintenance,
    BlockMaintenance,
    VersionProjector,
)
from .blocks import ActiveRecordBlockStore, BlockStore, VersionBlocksQuery
from .collection_members import (
    ActiveRecordCollectionMemberRepository,
    CollectionMemberRepository,
)
from .collections import (
    ActiveRecordCollectionRepository,
    CollectionLabelDirectory,
    CollectionRepository,
)
from .copilot_sessions import (
    ActiveRecordCopilotSessionRepository,
    CopilotSessionRepository,
    CopilotSessionRowMapper,
    InMemoryCopilotSessionRepository,
)
from .copilot_turns import ActiveRecordTurnStore, TurnRowMapper
from .documents import (
    ActiveRecordDocumentRepository,
    DocumentDetail,
    DocumentRepository,
    DocumentRowMapper,
    VersionProjection,
)
from .drafts import ActiveRecordDraftRepository, DraftRepository
from .embeddings import (
    ActiveRecordEmbeddingRepository,
    EmbeddingRepository,
    InMemoryEmbeddingRepository,
)
from .memory import (
    InMemoryCollectionMemberRepository,
    InMemoryCollectionRepository,
    InMemoryDocumentRepository,
    InMemoryDraftRepository,
    InMemoryPublicationRepository,
    InMemorySuggestionRepository,
    InMemoryTagRepository,
)
from .publications import ActiveRecordPublicationRepository, PublicationRepository
from .routes import (
    ActiveRecordSiteRouteRepository,
    InMemorySiteRouteRepository,
    SiteRouteRepository,
)
from .search import (
    ActiveRecordSearchRepository,
    InMemorySearchRepository,
    SearchRepository,
)
from .sessions import (
    ActiveRecordDraftChangeRepository,
    ActiveRecordSessionEventRepository,
    ActiveRecordSessionRepository,
    DraftChangeRepository,
    EditingSessionRepository,
    InMemoryDraftChangeRepository,
    InMemorySessionEventRepository,
    InMemorySessionRepository,
    SessionEventRepository,
    SessionRowMapper,
)
from .suggestions import ActiveRecordSuggestionRepository, SuggestionRepository
from .tags import ActiveRecordTagRepository, TagLabelDirectory, TagRepository

__all__ = [
    "AccessibilityAckRepository",
    "ActiveRecordAccessibilityAckRepository",
    "ActiveRecordBlockMaintenance",
    "ActiveRecordBlockStore",
    "ActiveRecordCollectionMemberRepository",
    "ActiveRecordCollectionRepository",
    "ActiveRecordCopilotSessionRepository",
    "ActiveRecordDocumentRepository",
    "ActiveRecordDraftChangeRepository",
    "ActiveRecordSessionEventRepository",
    "ActiveRecordSessionRepository",
    "DraftChangeRepository",
    "EditingSessionRepository",
    "InMemoryDraftChangeRepository",
    "InMemorySessionEventRepository",
    "InMemorySessionRepository",
    "SessionEventRepository",
    "SessionRowMapper",
    "ActiveRecordEmbeddingRepository",
    "ActiveRecordDraftRepository",
    "ActiveRecordPublicationRepository",
    "ActiveRecordSearchRepository",
    "ActiveRecordSuggestionRepository",
    "ActiveRecordTagRepository",
    "ActiveRecordTurnStore",
    "CollectionLabelDirectory",
    "CollectionMemberRepository",
    "CollectionRepository",
    "CopilotSessionRepository",
    "CopilotSessionRowMapper",
    "DocumentDetail",
    "DocumentRepository",
    "DocumentRowMapper",
    "DraftRepository",
    "EmbeddingRepository",
    "InMemoryAccessibilityAckRepository",
    "InMemoryCollectionMemberRepository",
    "InMemoryCollectionRepository",
    "InMemoryCopilotSessionRepository",
    "InMemoryDocumentRepository",
    "InMemoryEmbeddingRepository",
    "InMemoryDraftRepository",
    "InMemoryPublicationRepository",
    "InMemorySearchRepository",
    "InMemorySuggestionRepository",
    "InMemoryTagRepository",
    "PublicationRepository",
    "SearchRepository",
    "SuggestionRepository",
    "ActiveRecordTagRepository",
    "TagLabelDirectory",
    "SiteRouteRepository",
    "ActiveRecordSiteRouteRepository",
    "InMemorySiteRouteRepository",
    "TagRepository",
    "TurnRowMapper",
    "BlockStore",
    "VersionBlocksQuery",
    "BlockMaintenance",
    "VersionProjection",
    "VersionProjector",
]
