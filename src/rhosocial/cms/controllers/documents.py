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

from ..inputs import (
    DocumentCreateInput,
    DocumentDiffInput,
    DocumentGetInput,
    DocumentListInput,
    DocumentRestoreInput,
    DocumentSectionInput,
    DocumentShareInput,
    DocumentVersionGetInput,
    DocumentVersionListInput,
)
from ..services import DocumentService
from ..site import SiteConfig
from ..views import (
    DocumentDetailView,
    DocumentListView,
    DraftCreatedView,
    SectionView,
    VersionDiffView,
    VersionTimelineView,
    VersionView,
)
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
        viewer = CmsController.viewer(ctx)
        request = DocumentGetInput.coerce(ctx.input)
        return await self._service.get(request, viewer=viewer)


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
        viewer = CmsController.viewer(ctx)
        request = DocumentListInput.coerce(ctx.input)
        return await self._service.list_items(request, viewer=viewer)


class GetDocumentVersion(AsyncAction):
    """Read one immutable version by number or id (the permalink read)."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        viewer = CmsController.viewer(ctx)
        request = DocumentVersionGetInput.coerce(ctx.input)
        return await self._service.get_version(request, viewer=viewer)


class ReadDocumentSection(AsyncAction):
    """Read one section of one version, bounded to the requested budget."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        viewer = CmsController.viewer(ctx)
        request = DocumentSectionInput.coerce(ctx.input)
        return await self._service.read_section(request, viewer=viewer)


class ListDocumentVersions(AsyncAction):
    """Read the immutable history of one document, newest first."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        viewer = CmsController.viewer(ctx)
        request = DocumentVersionListInput.coerce(ctx.input)
        return await self._service.timeline(request, viewer=viewer)


class DiffDocumentVersions(AsyncAction):
    """Compare two versions of one document at block level."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        viewer = CmsController.viewer(ctx)
        request = DocumentDiffInput.coerce(ctx.input)
        return await self._service.diff(request, viewer=viewer)


class RestoreDocumentVersion(AsyncAction):
    """Append an old version's content as a new head version."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        viewer = CmsController.viewer(ctx)
        actor = ctx.require_identity().subject
        request = DocumentRestoreInput.coerce(ctx.input)
        return await self._service.restore(request, viewer=viewer, actor=actor)


class ShareDocument(AsyncAction):
    """Replace the visibility policy of one document."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        viewer = CmsController.viewer(ctx)
        actor = ctx.require_identity().subject
        request = DocumentShareInput.coerce(ctx.input)
        return await self._service.share(request, viewer=viewer, actor=actor)


class CreateDraft(AsyncAction):
    """Create a draft article and return the links a client opens."""

    def __init__(self, service: DocumentService, site: SiteConfig) -> None:
        self._service = service
        self._site = site

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = DocumentCreateInput.coerce(ctx.input)
        detail = await self._service.create(request, actor=actor)
        version = detail.head.version_no if detail.head is not None else 0
        return DraftCreatedView(
            article_id=detail.document.id,
            version=version,
            url=self._site.url(f"{detail.document.locale}/a/{detail.document.slug}"),
            edit_url=self._site.url(f"edit/{detail.document.id}"),
        )


class DocumentsController(CmsController):
    """The document domain's actions, declared once for every surface."""

    #: The REST-only permalink read; MCP reads sections instead of whole versions.
    unsupported_mcp_tools = {"cms_documents_version": "document.version"}

    def __init__(self, service: DocumentService, site: SiteConfig) -> None:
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
            ActionSpec(
                id="document.version",
                action=GetDocumentVersion(service),
                track="async",
                summary="Read one immutable version by number or id",
                input=DocumentVersionGetInput,
                output=VersionView,
                scopes=frozenset({DOCUMENTS_READ}),
                effect="read",
                surfaces=frozenset({"rest"}),
                rest=RestBinding(
                    path="/documents/{document_id}/versions/{version}",
                    method="GET",
                ),
            ),
            ActionSpec(
                id="document.versions",
                action=ListDocumentVersions(service),
                track="async",
                summary="List the immutable version history of a document",
                input=DocumentVersionListInput,
                output=VersionTimelineView,
                scopes=frozenset({DOCUMENTS_READ}),
                effect="read",
                bounded=True,
                surfaces=frozenset({"rest"}),
                rest=RestBinding(path="/documents/{document_id}/versions", method="GET"),
            ),
            ActionSpec(
                id="document.diff",
                action=DiffDocumentVersions(service),
                track="async",
                summary="Compare two versions at block level",
                input=DocumentDiffInput,
                output=VersionDiffView,
                scopes=frozenset({DOCUMENTS_READ}),
                effect="read",
                surfaces=frozenset({"rest"}),
                rest=RestBinding(path="/documents/{document_id}/diff", method="GET"),
            ),
            ActionSpec(
                id="document.restore",
                action=RestoreDocumentVersion(service),
                track="async",
                summary="Restore an old version as a new immutable version",
                input=DocumentRestoreInput,
                output=DocumentDetailView,
                scopes=frozenset({DOCUMENTS_WRITE}),
                effect="write",
                idempotent=False,
                # A head change is a management operation, like save and publish.
                surfaces=frozenset({"rest"}),
                rest=RestBinding(
                    path="/documents/{document_id}/restore",
                    method="POST",
                    status=201,
                ),
            ),
            ActionSpec(
                id="document.share",
                action=ShareDocument(service),
                track="async",
                summary="Replace the visibility policy of a document",
                input=DocumentShareInput,
                output=DocumentDetailView,
                scopes=frozenset({DOCUMENTS_WRITE}),
                effect="write",
                idempotent=True,
                surfaces=frozenset({"rest"}),
                rest=RestBinding(
                    path="/documents/{document_id}/visibility",
                    method="PUT",
                ),
            ),
            ActionSpec(
                id="document.section",
                action=ReadDocumentSection(service),
                track="async",
                summary="Read one bounded section by anchor",
                input=DocumentSectionInput,
                output=SectionView,
                scopes=frozenset({DOCUMENTS_READ}),
                effect="read",
                bounded=True,
                surfaces=frozenset({"mcp"}),
                mcp=McpBinding(
                    tool="cms_documents_section",
                    title="Read document section",
                    description=(
                        "Read one section of a CMS version by its anchor block id; "
                        "the text is bounded and the truncated flag says when it was cut."
                    ),
                    read_only_hint=True,
                ),
            ),
            ActionSpec(
                id="document.create_draft",
                action=CreateDraft(service, site),
                track="async",
                summary="Create a draft and return its links",
                input=DocumentCreateInput,
                output=DraftCreatedView,
                scopes=frozenset({DOCUMENTS_WRITE}),
                effect="write",
                idempotent=False,
                surfaces=frozenset({"mcp"}),
                mcp=McpBinding(
                    tool="cms_documents_create_draft",
                    title="Create draft",
                    description=(
                        "Create a CMS draft article and return "
                        "{article_id, version, url, edit_url}."
                    ),
                    destructive_hint=False,
                ),
            ),
        )
