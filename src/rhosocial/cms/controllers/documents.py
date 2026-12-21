# src/rhosocial/cms/controllers/documents.py
"""Document actions and their single declaration source.

An Action is one use case: it reads typed input from ``ActionContext``, calls
the domain or the persistence port, and assembles a V. ``ActionSpec`` declares
the same action once for every surface -- REST route, MCP tool, and later the
Web entry -- so no protocol carries its own copy of a business rule (project
rules 10-11).
"""

from __future__ import annotations

from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.actions import ActionSpec, McpBinding, RestBinding
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.views import V

from ..inputs import DocumentCreateInput, DocumentGetInput, DocumentListInput
from ..services import DocumentService
from ..views import DocumentDetailView, DocumentListView
from .base import CmsController

#: Scope that authorises reading documents; the vocabulary is the CMS's own.
DOCUMENTS_READ = "cms.documents:read"
#: Scope that authorises creating and changing documents.
DOCUMENTS_WRITE = "cms.documents:write"


class GetDocument(AsyncAction):
    """Read one document together with its head version.

    The caller's identity is not an input: it is already in the context, put
    there by the security kernel from the bearer token (project rule 1).
    """

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = DocumentGetInput.coerce(ctx.input)
        return await self._service.get(request, actor=actor)


class CreateDocument(AsyncAction):
    """Create a document and its first immutable version."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = DocumentCreateInput.coerce(ctx.input)
        return await self._service.create(request, actor=actor)


class ListDocuments(AsyncAction):
    """List live documents, one bounded page."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = DocumentListInput.coerce(ctx.input)
        return await self._service.list_items(request, actor=actor)


class DocumentsController(CmsController):
    """The document domain's actions, declared once for every surface."""

    def __init__(self, service: DocumentService) -> None:
        self._actions = (
            ActionSpec(
                id="document.get",
                action=GetDocument(service),
                track="async",
                summary="Read one document together with its head version",
                input=DocumentGetInput,
                output=DocumentDetailView,
                scopes=frozenset({DOCUMENTS_READ}),
                effect="read",
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/documents/{document_id}", method="GET"),
                mcp=McpBinding(
                    tool="cms_documents_get",
                    title="Get document",
                    description="Read one CMS document and its head version.",
                    read_only_hint=True,
                ),
            ),
            ActionSpec(
                id="document.create",
                action=CreateDocument(service),
                track="async",
                summary="Create a document and its first version",
                input=DocumentCreateInput,
                output=DocumentDetailView,
                scopes=frozenset({DOCUMENTS_WRITE}),
                effect="write",
                idempotent=False,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/documents", method="POST", status=201),
                mcp=McpBinding(
                    tool="cms_documents_create",
                    title="Create document",
                    description="Create a CMS document and its first immutable version.",
                    destructive_hint=False,
                ),
            ),
            ActionSpec(
                id="document.list",
                action=ListDocuments(service),
                track="async",
                summary="List documents",
                input=DocumentListInput,
                output=DocumentListView,
                scopes=frozenset({DOCUMENTS_READ}),
                effect="read",
                bounded=True,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/documents", method="GET"),
                mcp=McpBinding(
                    tool="cms_documents_list",
                    title="List documents",
                    description="List CMS documents, bounded to one page.",
                    read_only_hint=True,
                ),
            ),
        )
