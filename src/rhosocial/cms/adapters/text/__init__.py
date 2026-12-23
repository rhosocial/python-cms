# src/rhosocial/cms/adapters/text/__init__.py
"""Representation projections shared by the REST and MCP adapters.

The package owns the caller-selected representation of a document read: the
block-level Markdown and plain-text renderers, the format/scope vocabulary the
two machine protocols accept, and the projection that applies a selection to
one V envelope. The HTML arm delegates to the existing Web renderer instead of
growing a second one.
"""

from .render import (
    BlockTextRenderer,
    DocumentFormat,
    DocumentProjection,
    DocumentReadParameters,
    ReadScope,
    ReadScopeKind,
    ScopeNotFoundError,
)

__all__ = [
    "BlockTextRenderer",
    "DocumentFormat",
    "DocumentProjection",
    "DocumentReadParameters",
    "ReadScope",
    "ReadScopeKind",
    "ScopeNotFoundError",
]
