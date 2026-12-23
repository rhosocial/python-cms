# src/rhosocial/cms/app/features.py
"""Cross-cutting features shared by the CMS surfaces.

The error-mapping feature is what keeps a domain error from reaching a shell as
an unhandled exception: every Action runs inside it, and it rewrites a
``CmsError`` into the framework's typed equivalent before the adapter renders.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rhosocial.agentplane.context import ActionContext, Outcome

from ..errors import CmsError
from .errors import CmsErrorMapping

__all__ = [
    "AsyncErrorMappingFeature",
    "ErrorMappingConfig",
    "ErrorMappingFeature",
]


@dataclass(frozen=True)
class ErrorMappingConfig:
    """Configuration of the mapping feature (the table is fixed)."""


class ErrorMappingFeature:
    """Synchronous error mapping wrapper (the CLI track, when it arrives)."""

    def __init__(self, config: ErrorMappingConfig | None = None) -> None:
        self.config = config or ErrorMappingConfig()

    def wrap(self, action: Any, ctx: ActionContext) -> Any:
        try:
            return action(ctx)
        except CmsError as error:
            raise CmsErrorMapping.to_agentplane(error) from error

    def observe(self, ctx: ActionContext, outcome: Outcome) -> None:
        return None


class AsyncErrorMappingFeature:
    """Asynchronous error mapping wrapper (REST and MCP)."""

    def __init__(self, config: ErrorMappingConfig | None = None) -> None:
        self.config = config or ErrorMappingConfig()

    async def wrap(self, action: Any, ctx: ActionContext) -> Any:
        try:
            return await action(ctx)
        except CmsError as error:
            raise CmsErrorMapping.to_agentplane(error) from error

    async def observe(self, ctx: ActionContext, outcome: Outcome) -> None:
        return None
