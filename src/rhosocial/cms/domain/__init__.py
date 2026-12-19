# src/rhosocial/cms/domain/__init__.py
"""Pure domain core of rhosocial.cms.

Nothing here knows about HTTP, MCP, Jinja or the database: the models own the
v0.1 invariants for blocks, documents, versions and suggestions, and
:class:`DocumentEditor` performs head changes as atomic value transitions.
"""

from .blocks import (
    BaseBlock,
    Block,
    BlockId,
    BlockList,
    BlockSchema,
    BlockText,
    CodeBlock,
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
from .documents import Document, DocumentStatus, Locale, Slug, TranslationSet
from .editing import DocumentEditor, SaveResult, SuggestionAcceptance
from .suggestions import (
    Suggestion,
    SuggestionAction,
    SuggestionOrigin,
    SuggestionStatus,
)
from .versions import DocumentVersion, VersionHistory, VersionSource

__all__ = [
    "BaseBlock",
    "Block",
    "BlockId",
    "BlockList",
    "BlockSchema",
    "BlockText",
    "CodeBlock",
    "Document",
    "DocumentEditor",
    "DocumentStatus",
    "DocumentVersion",
    "HeadingBlock",
    "ImageBlock",
    "LatexBlock",
    "ListBlock",
    "Locale",
    "MarkdownBlock",
    "MermaidBlock",
    "ParagraphBlock",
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
    "TextRules",
    "TranslationSet",
    "VersionHistory",
    "VersionSource",
]
