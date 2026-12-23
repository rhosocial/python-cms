# src/rhosocial/cms/controllers/collections.py
"""Collection actions and their single declaration source."""

from __future__ import annotations

from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.actions import ActionSpec, McpBinding, RestBinding
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.views import V

from ..inputs import CollectionCreateInput, CollectionListInput
from ..services import CollectionService
from ..views import CollectionListView, CollectionView
from .base import CmsController

#: Scope vocabulary of the collection aggregate.
COLLECTIONS_READ = "cms.collections:read"
COLLECTIONS_WRITE = "cms.collections:write"


class CreateCollection(AsyncAction):
    """Create one node of the collection tree as the authenticated caller."""

    def __init__(self, service: CollectionService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = CollectionCreateInput.coerce(ctx.input)
        return await self._service.create(request, actor=actor)


class ListCollections(AsyncAction):
    """List the collections this deployment holds, one bounded page."""

    def __init__(self, service: CollectionService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = CollectionListInput.coerce(ctx.input)
        return await self._service.list_items(request, actor=actor)


class CollectionsController(CmsController):
    """The collection domain's actions, declared once for every surface."""

    def __init__(self, service: CollectionService) -> None:
        self._actions = (
            ActionSpec(
                id="collection.create",
                action=CreateCollection(service),
                track="async",
                summary="Create a collection",
                input=CollectionCreateInput,
                output=CollectionView,
                scopes=frozenset({COLLECTIONS_WRITE}),
                effect="write",
                idempotent=False,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/collections", method="POST", status=201),
                mcp=McpBinding(
                    tool="cms_collections_create",
                    title="Create collection",
                    description="Create a CMS collection, optionally nested under a parent.",
                    destructive_hint=False,
                ),
            ),
            ActionSpec(
                id="collection.list",
                action=ListCollections(service),
                track="async",
                summary="List collections",
                input=CollectionListInput,
                output=CollectionListView,
                scopes=frozenset({COLLECTIONS_READ}),
                effect="read",
                bounded=True,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/collections", method="GET"),
                mcp=McpBinding(
                    tool="cms_collections_list",
                    title="List collections",
                    description="List CMS collections, bounded to one page.",
                    read_only_hint=True,
                ),
            ),
        )
