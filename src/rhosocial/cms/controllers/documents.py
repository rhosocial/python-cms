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
    CmsInput,
    DocumentCreateInput,
    DocumentDiffInput,
    DocumentGetInput,
    DocumentListInput,
    DocumentNarrationInput,
    DocumentRestoreInput,
    DocumentSectionInput,
    DocumentShareInput,
    DocumentTagsInput,
    DocumentVersionGetInput,
    DocumentVersionListInput,
    SearchQueryInput,
    SearchSuggestInput,
    SiteRouteBindInput,
    SiteRouteUnbindInput,
    TagCleanupInput,
    TagListInput,
    TagMergeInput,
    TagRenameInput,
    TagUpdateInput,
)
from ..services import DocumentService, SearchService, SiteRouteService, TagService
from ..site import SiteConfig
from ..views import (
    DocumentDetailView,
    DocumentListView,
    DocumentTagsView,
    DraftCreatedView,
    NarrationView,
    SearchResultListView,
    SearchSuggestionListView,
    SectionView,
    SiteRouteListView,
    SiteRouteView,
    TagCleanupView,
    TagListView,
    TagView,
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


class GetDocumentNarration(AsyncAction):
    """Project one version (the head by default) to its spoken plan."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        viewer = CmsController.viewer(ctx)
        request = DocumentNarrationInput.coerce(ctx.input)
        return await self._service.narration(request, viewer=viewer)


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


class SetDocumentTags(AsyncAction):
    """Replace one document's classification vocabulary set."""

    def __init__(self, service: TagService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        viewer = CmsController.viewer(ctx)
        actor = ctx.require_identity().subject
        request = DocumentTagsInput.coerce(ctx.input)
        return await self._service.assign(request, viewer=viewer, actor=actor)


class ListTags(AsyncAction):
    """List the vocabulary with viewer-admitted usage counts."""

    def __init__(self, service: TagService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        viewer = CmsController.viewer(ctx)
        request = TagListInput.coerce(ctx.input)
        return await self._service.list(request, viewer=viewer)


class UpdateTag(AsyncAction):
    """Replace one tag's archive and SEO fields."""

    def __init__(self, service: TagService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = TagUpdateInput.coerce(ctx.input)
        return await self._service.update(request, actor=actor)


class RenameTag(AsyncAction):
    """Rename one tag in place."""

    def __init__(self, service: TagService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = TagRenameInput.coerce(ctx.input)
        return await self._service.rename(request, actor=actor)


class MergeTags(AsyncAction):
    """Fold one tag into another and leave a tombstone."""

    def __init__(self, service: TagService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = TagMergeInput.coerce(ctx.input)
        return await self._service.merge(request, actor=actor)


class CleanupTags(AsyncAction):
    """Delete tags nothing references, or report how many would go."""

    def __init__(self, service: TagService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        request = TagCleanupInput.coerce(ctx.input)
        removed = await self._service.cleanup(dry_run=request.dry_run)
        return TagCleanupView(removed=removed, dry_run=request.dry_run)


class ListSiteRoutes(AsyncAction):
    """List the site slots and the pages bound to them."""

    def __init__(self, service: SiteRouteService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        routes = await self._service.routes()
        return SiteRouteListView(items=tuple(SiteRouteView.from_route(route) for route in routes))


class BindSiteRoute(AsyncAction):
    """Bind one site slot to one page document."""

    def __init__(self, service: SiteRouteService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        actor = ctx.require_identity().subject
        request = SiteRouteBindInput.coerce(ctx.input)
        route = await self._service.bind(
            purpose=request.purpose,
            locale=request.locale.root,
            document_id=request.document_id,
            route=request.route,
            actor=actor,
        )
        return SiteRouteView.from_route(route)


class UnbindSiteRoute(AsyncAction):
    """Free one site slot and return the remaining bindings."""

    def __init__(self, service: SiteRouteService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        request = SiteRouteUnbindInput.coerce(ctx.input)
        await self._service.unbind(request.purpose, request.locale.root)
        routes = await self._service.routes()
        return SiteRouteListView(items=tuple(SiteRouteView.from_route(route) for route in routes))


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


class SearchDocuments(AsyncAction):
    """Search the corpus, optionally asking for a cited answer.

    The viewer is read from the context like every other action: the audience
    predicate is evaluated for the caller the credential named, never for a
    subject in the request (project rule 1).
    """

    def __init__(self, service: SearchService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        viewer = CmsController.viewer(ctx)
        request = SearchQueryInput.coerce(ctx.input)
        return await self._service.query(request, viewer=viewer)


class SuggestDocuments(AsyncAction):
    """Complete a title or tag prefix over the vocabulary the caller may see."""

    def __init__(self, service: SearchService) -> None:
        self._service = service

    async def run(self, ctx: ActionContext) -> V:
        viewer = CmsController.viewer(ctx)
        request = SearchSuggestInput.coerce(ctx.input)
        return await self._service.suggest(request, viewer=viewer)


class DocumentsController(CmsController):
    """The document domain's actions, declared once for every surface."""

    #: The REST-only permalink read; MCP reads sections instead of whole versions.
    unsupported_mcp_tools = {"cms_documents_version": "document.version"}

    def __init__(
        self,
        service: DocumentService,
        site: SiteConfig,
        tags: TagService,
        search: SearchService,
        site_routes: SiteRouteService,
    ) -> None:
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
                id="document.narration",
                action=GetDocumentNarration(service),
                track="async",
                summary="Project a version to the spoken plan",
                input=DocumentNarrationInput,
                output=NarrationView,
                scopes=frozenset({DOCUMENTS_READ}),
                effect="read",
                surfaces=frozenset({"rest"}),
                rest=RestBinding(path="/documents/{document_id}/narration", method="GET"),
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
                id="document.tags",
                action=SetDocumentTags(tags),
                track="async",
                summary="Replace the tags of a document without a version",
                input=DocumentTagsInput,
                output=DocumentTagsView,
                scopes=frozenset({DOCUMENTS_WRITE}),
                effect="write",
                idempotent=True,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(
                    path="/documents/{document_id}/tags",
                    method="PUT",
                ),
                mcp=McpBinding(
                    tool="cms_documents_tags",
                    title="Set document tags",
                    description=(
                        "Replace the tag set of a CMS document; names are folded and "
                        "missing vocabulary entries are created. No version is created."
                    ),
                    destructive_hint=False,
                    idempotent_hint=True,
                ),
            ),
            ActionSpec(
                id="tag.list",
                action=ListTags(tags),
                track="async",
                summary="List the tag vocabulary with admitted usage counts",
                input=TagListInput,
                output=TagListView,
                scopes=frozenset({DOCUMENTS_READ}),
                effect="read",
                bounded=True,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/tags", method="GET"),
                mcp=McpBinding(
                    tool="cms_tags_list",
                    title="List tags",
                    description="List the tag vocabulary, optionally by prefix.",
                    destructive_hint=False,
                    idempotent_hint=True,
                ),
            ),
            ActionSpec(
                id="tag.update",
                action=UpdateTag(tags),
                track="async",
                summary="Replace the archive and SEO fields of one tag",
                input=TagUpdateInput,
                output=TagView,
                scopes=frozenset({DOCUMENTS_WRITE}),
                effect="write",
                idempotent=True,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/tags/{tag_id}", method="PUT"),
                mcp=McpBinding(
                    tool="cms_tags_update",
                    title="Update tag",
                    description=(
                        "Replace a tag's slug, description, cover image, SEO fields and "
                        "visibility flags. Its name and memberships are untouched."
                    ),
                    destructive_hint=False,
                    idempotent_hint=True,
                ),
            ),
            ActionSpec(
                id="tag.rename",
                action=RenameTag(tags),
                track="async",
                summary="Rename one tag without changing its memberships",
                input=TagRenameInput,
                output=TagView,
                scopes=frozenset({DOCUMENTS_WRITE}),
                effect="write",
                idempotent=False,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/tags/{tag_id}/rename", method="POST"),
                mcp=McpBinding(
                    tool="cms_tags_rename",
                    title="Rename tag",
                    description="Change a tag's display name; the archive slug stays.",
                    destructive_hint=False,
                    idempotent_hint=False,
                ),
            ),
            ActionSpec(
                id="tag.merge",
                action=MergeTags(tags),
                track="async",
                summary="Fold one tag into another and leave a tombstone",
                input=TagMergeInput,
                output=TagView,
                scopes=frozenset({DOCUMENTS_WRITE}),
                effect="write",
                idempotent=False,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/tags/{tag_id}/merge", method="POST"),
                mcp=McpBinding(
                    tool="cms_tags_merge",
                    title="Merge tags",
                    description="Re-point every membership of the source tag at the target.",
                    destructive_hint=True,
                    idempotent_hint=False,
                ),
            ),
            ActionSpec(
                id="tag.cleanup",
                action=CleanupTags(tags),
                track="async",
                summary="Delete tags no document references",
                input=TagCleanupInput,
                output=TagCleanupView,
                scopes=frozenset({DOCUMENTS_WRITE}),
                effect="write",
                idempotent=True,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/tags/cleanup", method="POST"),
                mcp=McpBinding(
                    tool="cms_tags_cleanup",
                    title="Clean up tags",
                    description="Delete zero-membership tags; dry_run reports the count.",
                    destructive_hint=True,
                    idempotent_hint=True,
                ),
            ),
            ActionSpec(
                id="site.route.list",
                action=ListSiteRoutes(site_routes),
                track="async",
                summary="List the site slots and the pages bound to them",
                input=CmsInput,
                output=SiteRouteListView,
                scopes=frozenset({DOCUMENTS_READ}),
                effect="read",
                bounded=True,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/site-routes", method="GET"),
                mcp=McpBinding(
                    tool="cms_site_routes_list",
                    title="List site routes",
                    description="List the purpose-to-page bindings of the site.",
                    destructive_hint=False,
                    idempotent_hint=True,
                ),
            ),
            ActionSpec(
                id="site.route.bind",
                action=BindSiteRoute(site_routes),
                track="async",
                summary="Bind one site slot to one page document",
                input=SiteRouteBindInput,
                output=SiteRouteView,
                scopes=frozenset({DOCUMENTS_WRITE}),
                effect="write",
                idempotent=True,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(path="/site-routes", method="PUT"),
                mcp=McpBinding(
                    tool="cms_site_routes_bind",
                    title="Bind a site route",
                    description=(
                        "Bind home, posts or another slot in one locale to a page document. "
                        "Only a page document may be bound."
                    ),
                    destructive_hint=False,
                    idempotent_hint=True,
                ),
            ),
            ActionSpec(
                id="site.route.unbind",
                action=UnbindSiteRoute(site_routes),
                track="async",
                summary="Free one site slot",
                input=SiteRouteUnbindInput,
                output=SiteRouteListView,
                scopes=frozenset({DOCUMENTS_WRITE}),
                effect="write",
                idempotent=True,
                surfaces=frozenset({"rest", "mcp"}),
                rest=RestBinding(
                    path="/site-routes/{purpose}/{locale}",
                    method="DELETE",
                ),
                mcp=McpBinding(
                    tool="cms_site_routes_unbind",
                    title="Unbind a site route",
                    description="Remove the page binding of one purpose and locale.",
                    destructive_hint=True,
                    idempotent_hint=True,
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
            ActionSpec(
                id="search.query",
                action=SearchDocuments(search),
                track="async",
                summary="Search documents, and optionally answer a question with citations",
                input=SearchQueryInput,
                output=SearchResultListView,
                scopes=frozenset({DOCUMENTS_READ}),
                effect="read",
                bounded=True,
                surfaces=frozenset({"mcp"}),
                mcp=McpBinding(
                    tool="cms_search_query",
                    title="Search documents",
                    description=(
                        "Search CMS documents by text and structured filters. "
                        "Call it in rounds: start broad, then narrow with tags, "
                        "collections, locales and block types. A query is a "
                        "pgroonga expression, so short alternatives joined by "
                        "OR reach more documents than one long sentence; quoted "
                        "phrases and a leading - also apply. Use "
                        "cms_search_suggest and cms_tags_list to resolve the "
                        "corpus vocabulary, and prefer mode=lexical when you "
                        "have already chosen the terms. Hybrid fuses lexical "
                        "and vector ranks when a vector backend is wired; every "
                        "request reports the mode that actually ran."
                    ),
                    read_only_hint=True,
                ),
            ),
            ActionSpec(
                id="search.suggest",
                action=SuggestDocuments(search),
                track="async",
                summary="Complete a document title or tag prefix",
                input=SearchSuggestInput,
                output=SearchSuggestionListView,
                scopes=frozenset({DOCUMENTS_READ}),
                effect="read",
                bounded=True,
                surfaces=frozenset({"mcp"}),
                mcp=McpBinding(
                    tool="cms_search_suggest",
                    title="Suggest documents",
                    description=(
                        "Complete a title or tag prefix over the vocabulary the "
                        "caller may read. Returns suggestions, never document content."
                    ),
                    read_only_hint=True,
                ),
            ),
        )
