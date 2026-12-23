# src/rhosocial/cms/adapters/identity/__init__.py
"""Identity adapters, one per selectable identity system.

Only the shared seam is exported here: importing this package must not require
either identity system's dependencies. Import ``.local`` or ``.agentplane``
explicitly for the implementation a deployment selected.
"""

from .base import Credentials, IdentityResolver, Principal

__all__ = ["Credentials", "IdentityResolver", "Principal"]
