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
from rhosocial.agentplane.controller.async_ import AsyncController
from rhosocial.agentplane.views import V

from ..errors import DocumentNotFoundError
from ..inputs import DocumentGetInput
from ..repositories import DocumentRepository
from ..views import DocumentDetailView

#: Scope that authorises reading documents; the vocabulary is the CMS's own.
DOCUMENTS_READ = "cms.documents:read"


class GetDocument(AsyncAction):
    """Read one document together with its head version.

    The caller's identity is not an input: it is already in the context, put
    there by the security kernel from the bearer token (project rule 1).
    """

    def __init__(self, repository: DocumentRepository) -> None:
        self._repository = repository

    async def run(self, ctx: ActionContext) -> V:
        request = DocumentGetInput.coerce(ctx.input)
        detail = await self._repository.get(request.document_id)
        if detail is None:
            raise DocumentNotFoundError(request.document_id)
        return DocumentDetailView.from_parts(detail.document, detail.head)


class DocumentsController(AsyncController):
    """The document domain's actions, declared once for every surface."""

    def __init__(self, repository: DocumentRepository) -> None:
        self._actions = (
            ActionSpec(
                id="document.get",
                action=GetDocument(repository),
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
        )
