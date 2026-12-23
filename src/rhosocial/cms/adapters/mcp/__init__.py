# src/rhosocial/cms/adapters/mcp/__init__.py
"""MCP adapter extensions over the agentplane-generated tools.

The shell registers one tool per ``ActionSpec``; this package adds what is
specific to the CMS's MCP face. The first such concern is the document read's
explicit representation choice (``format`` required, ``scope`` optional),
implemented by replacing that one tool with a typed wrapper over the same
action.
"""

from .representation import CmsMcpRepresentations, DocumentReadArguments, McpDocumentRead

__all__ = ["CmsMcpRepresentations", "DocumentReadArguments", "McpDocumentRead"]
