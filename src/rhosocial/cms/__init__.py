# src/rhosocial/cms/__init__.py
"""rhosocial.cms - the RhoSocial content management system.

The package currently carries the pure domain core (blocks, documents,
versions and suggestions) under :mod:`rhosocial.cms.domain`; protocol
adapters and persistence arrive in later waves. See ``AGENTS.md`` for the
project rules and ``.claude/plan/`` for the initiation plan.
"""

from . import domain

__version__ = "0.1.0"

__all__ = ["__version__", "domain"]
