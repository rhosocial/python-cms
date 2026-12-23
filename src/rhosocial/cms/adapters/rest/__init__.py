# src/rhosocial/cms/adapters/rest/__init__.py
"""REST adapter extensions over the agentplane-generated routes.

The shell generates one FastAPI route per ``ActionSpec``; this package adds
what is specific to the CMS's REST face. The first such concern is
representation negotiation on the document read (``format`` and ``scope``),
implemented by projecting the V envelope the action already returned.
"""

from .representation import CmsRestRepresentations, DocumentReadEndpoint

__all__ = ["CmsRestRepresentations", "DocumentReadEndpoint"]
