# src/rhosocial/cms/__init__.py
"""rhosocial.cms - the RhoSocial content management system.

The package carries the pure domain core (blocks, documents, versions and
suggestions) under :mod:`rhosocial.cms.domain`, the ``cms``-schema persistence
layer (:mod:`rhosocial.cms.models`, its PostgreSQL declarations under
:mod:`rhosocial.cms.models.impl.postgres`, :mod:`rhosocial.cms.repositories`)
and the first controller slice (:mod:`rhosocial.cms.controllers`). Protocol
adapters arrive in later waves.
See ``AGENTS.md`` for the project rules and ``.claude/plan/`` for the
initiation plan.
"""

from . import domain

__version__ = "0.1.0"

__all__ = ["__version__", "domain"]
