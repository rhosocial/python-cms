# src/rhosocial/cms/domain/__init__.py
"""Pure domain core of rhosocial.cms.

Nothing here knows about HTTP, MCP, Jinja or the database: the models own the
v0.1 invariants for blocks, documents, versions, suggestions, collections,
drafts and publications, and :class:`DocumentEditor` performs head changes as
atomic value transitions.
"""

from .blocks import (
    BaseBlock,
    Block,
    BlockId,
    BlockList,
    BlockMeta,
    BlockMetaRules,
    BlockSchema,
    BlockText,
    CodeBlock,
    DividerBlock,
    EmbedBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    MarkdownBlock,
    MermaidBlock,
    ParagraphBlock,
    QuoteBlock,
    RequiredBlockText,
    TableBlock,
    TextRules,
)
from .collections import (
    Collection,
    CollectionSchema,
    CollectionTree,
    MetadataRule,
    MetadataType,
    Tag,
    TagAssignment,
)
from .diff import BlockChange, BlockDiff, DiffKind
from .documents import Document, DocumentStatus, Locale, Slug, TranslationSet
from .drafts import Draft
from .editing import DocumentEditor, SaveResult, SuggestionAcceptance
from .publications import PublicArticle, Publication
from .suggestions import (
    Suggestion,
    SuggestionAction,
    SuggestionOrigin,
    SuggestionStatus,
)
from .versions import DocumentVersion, VersionHistory, VersionSource
from .visibility import Audience, Viewer, Visibility

__all__ = [
    "Audience",
    "BaseBlock",
    "Block",
    "BlockChange",
    "BlockDiff",
    "BlockId",
    "BlockList",
    "BlockMeta",
    "BlockMetaRules",
    "BlockSchema",
    "BlockText",
    "CodeBlock",
    "Collection",
    "CollectionSchema",
    "CollectionTree",
    "DividerBlock",
    "Document",
    "DocumentEditor",
    "DocumentStatus",
    "DocumentVersion",
    "DiffKind",
    "Draft",
    "EmbedBlock",
    "HeadingBlock",
    "ImageBlock",
    "LatexBlock",
    "ListBlock",
    "Locale",
    "MarkdownBlock",
    "MermaidBlock",
    "MetadataRule",
    "MetadataType",
    "ParagraphBlock",
    "PublicArticle",
    "Publication",
    "QuoteBlock",
    "RequiredBlockText",
    "SaveResult",
    "Slug",
    "Suggestion",
    "SuggestionAcceptance",
    "SuggestionAction",
    "SuggestionOrigin",
    "SuggestionStatus",
    "TableBlock",
    "Tag",
    "TagAssignment",
    "TextRules",
    "TranslationSet",
    "VersionHistory",
    "VersionSource",
    "Viewer",
    "Visibility",
]
