# src/rhosocial/cms/controllers/base.py
"""Shared controller contract for the CMS action groups.

A controller declares its actions once and, for an action that exists on some
surfaces but not others, the names a client of the missing surface may still
ask for. The MCP adapter turns that inventory into the explicit
``unsupported`` answer instead of the SDK's generic unknown-tool failure.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.controller.async_ import AsyncController

from ..domain import Viewer

__all__ = ["CmsController"]


class CmsController(AsyncController):
    """Async controller that also states which MCP tool names it refuses."""

    #: MCP tool name -> action id for actions this group does not bind to MCP.
    unsupported_mcp_tools: ClassVar[Mapping[str, str]] = {}

    @staticmethod
    def viewer(ctx: ActionContext) -> Viewer:
        """The caller as an audience reader, built from the verified principal.

        Group membership is part of the credential (a claim), never a request
        parameter, so an action can only ever evaluate the audience of the
        caller it actually authenticated.
        """
        identity = ctx.require_identity()
        return Viewer.from_claims(identity.subject, identity.claims)
