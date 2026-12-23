# src/rhosocial/cms/controllers/publications.py
"""Publication pointer actions: REST-only management operations.

The design keeps publishing off the MCP surface: an agent may draft and
suggest, but binding a version to the public channel is a human management
decision. The specs therefore declare ``rest`` only, and asking for them on
another surface is an explicit ``unsupported`` answer.
"""

from __future__ import annotations

from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.actions import ActionSpec, RestBinding
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.views import V

from ..inputs import PublishInput, UnpublishInput
from ..services import PublicationService
from ..views import PublicationView
from .base import CmsController

#: Scope that authorises moving or stopping a publication pointer.
PUBLICATIONS_WRITE = "cms.publications:write"


class PublishDocument(AsyncAction):
    """Bind one immutable version to a channel."""

    def __init__(self, service: PublicationService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = PublishInput.coerce(ctx.input)
        return await self._service.publish(request, actor=actor)


class UnpublishDocument(AsyncAction):
    """Deactivate the active pointer of a document and channel."""

    def __init__(self, service: PublicationService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = UnpublishInput.coerce(ctx.input)
        return await self._service.unpublish(request, actor=actor)


class PublicationsController(CmsController):
    """The publication domain's actions, declared once for every surface."""

    #: MCP names a client may ask for although these actions are REST-only.
    #: The MCP adapter answers them with the explicit ``unsupported`` error.
    unsupported_mcp_tools = {
        "cms_documents_publish": "document.publish",
        "cms_documents_unpublish": "document.unpublish",
    }

    def __init__(self, service: PublicationService) -> None:
        self._actions = (
            ActionSpec(
                id="document.publish",
                action=PublishDocument(service),
                track="async",
                summary="Publish a chosen version of a document",
                input=PublishInput,
                output=PublicationView,
                scopes=frozenset({PUBLICATIONS_WRITE}),
                effect="write",
                idempotent=False,
                surfaces=frozenset({"rest"}),
                rest=RestBinding(
                    path="/documents/{document_id}/publications",
                    method="POST",
                    status=201,
                ),
            ),
            ActionSpec(
                id="document.unpublish",
                action=UnpublishDocument(service),
                track="async",
                summary="Unpublish a document channel",
                input=UnpublishInput,
                output=PublicationView,
                scopes=frozenset({PUBLICATIONS_WRITE}),
                effect="write",
                idempotent=True,
                surfaces=frozenset({"rest"}),
                rest=RestBinding(
                    path="/documents/{document_id}/publications/{channel}",
                    method="DELETE",
                ),
            ),
        )
