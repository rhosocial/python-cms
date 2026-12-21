# src/rhosocial/cms/adapters/web/pages.py
"""The CMS Web surface: FastAPI routes over Jinja pages.

The adapter is deliberately thin. It resolves the browser identity, checks
CSRF on writes, parses a typed form, calls one method of
:class:`~rhosocial.cms.controllers.web.WebPagesController` and renders the
answer -- nothing else. Every URL is built by :class:`WebLinks`, so a
deployment below ``/cms`` never drops its prefix, and every rendered string
goes through the request language's gettext lookup.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import ValidationError
from rhosocial.webui.assets import WebUIAssets
from starlette.datastructures import UploadFile

from ... import i18n
from ...container import Container
from ...controllers.web import BlockEditor, WebEditorPage, WebPagesController
from ...domain import Block, BlockList, ImageBlock, ListBlock, TableBlock
from ...errors import (
    AutosaveConflictError,
    CmsError,
    DocumentNotFoundError,
    DraftNotFoundError,
    MetadataError,
    PublicationConflictError,
    PublicationNotFoundError,
    PublicationStateError,
    RevisionConflictError,
    StaleSuggestionError,
    StaleVersionError,
    SuggestionNotFoundError,
    SuggestionStateError,
    VersionNotFoundError,
)
from ...media import (
    MediaError,
    MediaNotFoundError,
    MediaRejectedError,
    MediaTooLargeError,
    MediaUnavailableError,
)
from .base import BrowserIdentity, CsrfGuard, LoginRedirect, WebLinks
from .forms import (
    AutosaveForm,
    BlockEditorForm,
    DiffSelection,
    FormValues,
    MediaUploadForm,
    PublishForm,
    RestoreForm,
    SaveForm,
    ShareForm,
    SuggestionDecisionForm,
    UnpublishForm,
)
from .render import BlockRenderer

__all__ = ["CmsWebSurface"]

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"


@dataclass(frozen=True)
class WebAssets:
    """The stylesheet and script URLs of one deployment."""

    webui: str
    cms: str
    editor: str


class WebErrorStatus:
    """Map a CMS error to the HTTP status of the page that reports it."""

    NOT_FOUND: tuple[type[Exception], ...] = (
        DocumentNotFoundError,
        VersionNotFoundError,
        DraftNotFoundError,
        PublicationNotFoundError,
        SuggestionNotFoundError,
        MediaNotFoundError,
    )
    CONFLICT: tuple[type[Exception], ...] = (
        StaleVersionError,
        RevisionConflictError,
        AutosaveConflictError,
        PublicationStateError,
        PublicationConflictError,
        StaleSuggestionError,
        SuggestionStateError,
    )
    UNPROCESSABLE: tuple[type[Exception], ...] = (
        MetadataError,
        MediaTooLargeError,
        MediaRejectedError,
    )
    UNAVAILABLE: tuple[type[Exception], ...] = (MediaUnavailableError,)

    @classmethod
    def of(cls, exc: Exception) -> int:
        """The status for this error: 404 / 409 / 422 / 503, else 400."""
        if isinstance(exc, cls.NOT_FOUND):
            return 404
        if isinstance(exc, cls.CONFLICT):
            return 409
        if isinstance(exc, cls.UNPROCESSABLE):
            return 422
        if isinstance(exc, cls.UNAVAILABLE):
            return 503
        return 400

    @staticmethod
    def code(exc: Exception) -> str:
        """The stable code shown on the error page."""
        return str(getattr(exc, "code", "") or "invalid_request")


@dataclass(frozen=True)
class EditorRow:
    """One block as the editor template sees it.

    The row carries the block's identity, its editable text, the type-specific
    values the form shows as inputs, and everything else (including the
    namespaced domain metadata) as a preserved JSON payload.
    """

    index: int
    id: str
    type: str
    text: str
    extra: dict[str, Any]
    meta: dict[str, dict[str, Any]]
    editable: bool
    level: int | None
    language: str
    display: bool
    ordered: bool
    items_text: str
    header_text: str
    rows_text: str
    media_id: str
    media_url: str | None
    alt: str
    caption: str
    decorative: bool
    attribution: str
    url: str
    embed_title: str

    @classmethod
    def rows(
        cls,
        blocks: BlockList,
        media_urls: dict[str, str] | None = None,
    ) -> tuple[EditorRow, ...]:
        """Project every block into one editable row."""
        return tuple(
            cls.from_block(index, block, media_urls or {})
            for index, block in enumerate(blocks.blocks())
        )

    @classmethod
    def from_block(
        cls,
        index: int,
        block: Block,
        media_urls: dict[str, str],
    ) -> EditorRow:
        """One block's editable projection."""
        payload = block.model_dump(mode="json")
        text = payload.pop("text", "")
        meta = payload.get("meta", {})
        extra = {key: value for key, value in payload.items() if key not in ("id", "type", "text")}
        media_id = str(payload.get("media_id", ""))
        return cls(
            index=index,
            id=block.id,
            type=block.type,
            text=text if isinstance(text, str) else "",
            extra=extra,
            meta=meta if isinstance(meta, dict) else {},
            editable=block.type in BlockEditorForm.TEXT_TYPES,
            level=payload.get("level") if isinstance(payload.get("level"), int) else None,
            language=str(payload.get("language") or ""),
            display=bool(payload.get("display", False)),
            ordered=bool(payload.get("ordered", False)),
            items_text=("\n".join(block.items) if isinstance(block, ListBlock) else ""),
            header_text=(" | ".join(block.header) if isinstance(block, TableBlock) else ""),
            rows_text=(
                "\n".join(" | ".join(row) for row in block.rows)
                if isinstance(block, TableBlock)
                else ""
            ),
            media_id=media_id,
            media_url=media_urls.get(media_id) if isinstance(block, ImageBlock) else None,
            alt=str(payload.get("alt", "")),
            caption=str(payload.get("caption") or ""),
            decorative=bool(payload.get("decorative", False)),
            attribution=str(payload.get("attribution") or ""),
            url=str(payload.get("url") or ""),
            embed_title=str(payload.get("title") or ""),
        )


@dataclass(frozen=True)
class PaletteEntry:
    """One block kind the palette can insert, with a blank sample row."""

    kind: str
    row: EditorRow

    @classmethod
    def entries(cls) -> tuple[PaletteEntry, ...]:
        """Every insertable kind, in vocabulary order."""
        return tuple(cls(kind=kind, row=cls.sample(kind)) for kind in BlockEditor.BLOCK_TYPES)

    @classmethod
    def sample(cls, kind: str) -> EditorRow:
        """A blank row of one kind: the palette form and the JS template."""
        return EditorRow(
            index=0,
            id="",
            type=kind,
            text="",
            extra={},
            meta={},
            editable=kind in BlockEditorForm.TEXT_TYPES,
            level=2 if kind == "heading" else None,
            language="",
            display=False,
            ordered=False,
            items_text="",
            header_text="",
            rows_text="",
            media_id="",
            media_url=None,
            alt="",
            caption="",
            decorative=False,
            attribution="",
            url="",
            embed_title="",
        )


class CmsWebSurface:
    """The Web application of one CMS deployment."""

    def __init__(self, container: Container) -> None:
        self._container = container
        self._pages = WebPagesController(container.services, container.site, container.media)
        self._links = WebLinks(container.settings.base_path)
        self._login = LoginRedirect(container.settings.web_login_url)
        self._csrf = CsrfGuard(cookie_name=container.settings.web_csrf_cookie)
        self._assets = WebAssets(
            webui=self._links.url("webui"),
            cms=self._links.url("web-assets/cms.css"),
            editor=self._links.url("web-assets/editor.js"),
        )
        self._templates = Environment(
            loader=FileSystemLoader(str(TEMPLATES_DIR)),
            autoescape=select_autoescape(["html"]),
            extensions=["jinja2.ext.i18n"],
        )
        # `gettext` and `ngettext` arrive per render from the request language,
        # so the shared environment is never mutated by a request.
        self._router = APIRouter()
        self._register()

    @property
    def router(self) -> APIRouter:
        """The mounted routes, for inspection and tests."""
        return self._router

    def mount(self, app: FastAPI, *, prefix: str = "") -> None:
        """Mount the pages and their two asset trees below ``prefix``."""
        app.mount(
            f"{prefix}/webui",
            StaticFiles(directory=WebUIAssets.static_directory()),
            name="cms-webui-assets",
        )
        app.mount(
            f"{prefix}/web-assets",
            StaticFiles(directory=STATIC_DIR),
            name="cms-web-assets",
        )
        app.include_router(self._router, prefix=prefix)

    # --- language ---------------------------------------------------------

    @staticmethod
    def language(request: Request) -> i18n.WebLanguage:
        """The request's language: cookie, then header, then English."""
        return i18n.language(
            cookie=request.cookies.get(i18n.LOCALE_COOKIE),
            accept_language=request.headers.get("accept-language"),
        )

    @staticmethod
    def request_path(request: Request) -> str:
        """The current path and query, for the language switcher's ``next``."""
        query = request.url.query
        return f"{request.url.path}?{query}" if query else request.url.path

    # --- rendering ---------------------------------------------------------

    def render(
        self,
        template: str,
        request: Request,
        *,
        title: str,
        language: i18n.WebLanguage,
        identity: BrowserIdentity | None = None,
        status: int = 200,
        **context: Any,
    ) -> HTMLResponse:
        """Render one template with the deployment- and language-wide context."""
        formatter = i18n.LocaleFormat(language.locale)
        body = self._templates.get_template(template).render(
            site=self._container.site,
            links=self._links,
            assets=self._assets,
            title=title,
            identity=identity,
            csrf_token=identity.csrf_token if identity is not None else "",
            language=language,
            gettext=language.gettext,
            ngettext=language.ngettext,
            language_choices=i18n.switcher(),
            request_path=self.request_path(request),
            format_datetime=formatter.stamp,
            format_number=formatter.number,
            **context,
        )
        return HTMLResponse(body, status_code=status)

    def redirect(self, path: str, **query: str) -> RedirectResponse:
        """A post/redirect/get answer that keeps the deployment prefix."""
        return RedirectResponse(
            self._links.url(path, query=query or None),
            status_code=303,
        )

    def login_redirect(self, request: Request) -> RedirectResponse:
        """Send an anonymous browser to the identity app, remembering the page."""
        return RedirectResponse(
            self._login.location(self.request_path(request)),
            status_code=303,
        )

    def error_page(
        self,
        request: Request,
        exc: Exception,
        *,
        language: i18n.WebLanguage,
        identity: BrowserIdentity | None = None,
        status: int | None = None,
    ) -> HTMLResponse:
        """The shared error page: stable code, translated human text."""
        code = WebErrorStatus.code(exc)
        return self.render(
            "error.html",
            request,
            title=language.gettext("Request refused"),
            language=language,
            identity=identity,
            status=status or WebErrorStatus.of(exc),
            code=code,
            message=self.error_message(language, code),
            detail=str(exc),
        )

    @staticmethod
    def error_message(language: i18n.WebLanguage, code: str) -> str:
        """The human text of a stable error code (never the code itself)."""
        if code == "csrf_invalid":
            return language.gettext("The CSRF token is missing or does not match the session.")
        if code == "document_not_found":
            return language.gettext("The document was not found.")
        if code == "version_not_found":
            return language.gettext("The version was not found.")
        if code == "draft_not_found":
            return language.gettext("There is no autosaved working copy to commit.")
        if code == "publication_not_found":
            return language.gettext("There is no active publication pointer.")
        if code == "stale_version":
            return language.gettext("The working copy is based on an older version.")
        if code == "revision_conflict":
            return language.gettext("The document changed since you last saw it.")
        if code == "autosave_conflict":
            return language.gettext("A newer autosave exists; reload before editing.")
        if code == "publication_state":
            return language.gettext("The publication pointer cannot make that change.")
        if code == "publication_conflict":
            return language.gettext("Another active publication already exists.")
        if code == "metadata_invalid":
            return language.gettext("The metadata does not satisfy its schema.")
        if code == "suggestion_not_found":
            return language.gettext("The suggestion was not found.")
        if code == "stale_suggestion":
            return language.gettext(
                "The suggestion is based on an older version; reject it or rebase it explicitly."
            )
        if code == "suggestion_state":
            return language.gettext("The suggestion was already decided.")
        if code == "media_rejected":
            return language.gettext("The media file was refused (type, size or path).")
        if code == "media_too_large":
            return language.gettext("The media file is larger than the allowed limit.")
        if code == "media_unavailable":
            return language.gettext("The media provider is unavailable right now.")
        if code == "media_not_found":
            return language.gettext("The media object was not found.")
        return language.gettext("The request could not be completed.")

    def csrf_page(
        self,
        request: Request,
        language: i18n.WebLanguage,
        identity: BrowserIdentity,
    ) -> HTMLResponse:
        """The 403 answer for a missing or mismatched token."""
        return self.render(
            "error.html",
            request,
            title=language.gettext("Forbidden"),
            language=language,
            identity=identity,
            status=403,
            code="csrf_invalid",
            message=language.gettext("The CSRF token is missing or does not match the session."),
            detail="",
        )

    # --- request helpers ---------------------------------------------------

    async def identity(self, request: Request) -> BrowserIdentity | None:
        """The browser caller, or ``None`` when no session cookie resolves."""
        browser = self._container.browser
        if browser is None:
            return None
        return await browser.authenticate(request.cookies, request.headers)

    @staticmethod
    async def form_values(request: Request) -> dict[str, Any]:
        """The submitted form with repeated fields kept as lists."""
        form = await request.form()
        return FormValues.group([(key, str(value)) for key, value in form.multi_items()])

    def csrf_ok(
        self,
        request: Request,
        identity: BrowserIdentity,
        values: dict[str, Any],
    ) -> bool:
        """Double submit plus, for the local identity system, the session digest."""
        flat: dict[str, str] = {}
        for key, value in values.items():
            if isinstance(value, list):
                if value:
                    flat[key] = str(value[0])
            elif value is not None:
                flat[key] = str(value)
        return self._csrf.accepts(
            identity=identity,
            cookies=request.cookies,
            form=flat,
            header=request.headers.get(self._csrf.header_name),
        )

    # --- routes ------------------------------------------------------------

    def _register(self) -> None:
        add = self._router.add_api_route
        add("/", self._root, methods=["GET"], name="cms_web_root")
        add("/locale", self._locale, methods=["GET"], name="cms_web_locale")
        add("/documents", self._document_list, methods=["GET"], name="cms_web_documents")
        add(
            "/documents/{document_id}",
            self._document_read,
            methods=["GET"],
            name="cms_web_document",
        )
        add("/edit/{document_id}", self._editor, methods=["GET"], name="cms_web_editor")
        add(
            "/edit/{document_id}/autosave",
            self._autosave,
            methods=["POST"],
            name="cms_web_autosave",
        )
        add("/edit/{document_id}/save", self._save, methods=["POST"], name="cms_web_save")
        add(
            "/edit/{document_id}/media",
            self._media,
            methods=["POST"],
            name="cms_web_media",
        )
        add(
            "/edit/{document_id}/publish",
            self._publish,
            methods=["POST"],
            name="cms_web_publish",
        )
        add(
            "/edit/{document_id}/unpublish",
            self._unpublish,
            methods=["POST"],
            name="cms_web_unpublish",
        )
        add(
            "/edit/{document_id}/versions",
            self._versions,
            methods=["GET"],
            name="cms_web_versions",
        )
        add(
            "/edit/{document_id}/versions/diff",
            self._version_diff,
            methods=["GET"],
            name="cms_web_version_diff",
        )
        add(
            "/edit/{document_id}/versions/restore",
            self._restore,
            methods=["POST"],
            name="cms_web_restore",
        )
        add(
            "/edit/{document_id}/suggestions",
            self._suggestions,
            methods=["GET"],
            name="cms_web_suggestions",
        )
        add(
            "/edit/{document_id}/suggestions/{suggestion_id}/accept",
            self._accept_suggestion,
            methods=["POST"],
            name="cms_web_accept_suggestion",
        )
        add(
            "/edit/{document_id}/suggestions/{suggestion_id}/reject",
            self._reject_suggestion,
            methods=["POST"],
            name="cms_web_reject_suggestion",
        )
        add(
            "/edit/{document_id}/share",
            self._share,
            methods=["GET"],
            name="cms_web_share",
        )
        add(
            "/edit/{document_id}/share",
            self._share_save,
            methods=["POST"],
            name="cms_web_share_save",
        )
        add(
            "/documents/{document_id}/preview",
            self._preview,
            methods=["GET"],
            name="cms_web_preview",
        )

    async def _root(self, request: Request) -> Response:
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        return self.redirect("/documents")

    async def _locale(self, request: Request) -> Response:
        """Remember the chosen language and return to a safe local page."""
        requested = request.query_params.get("lang")
        target = request.query_params.get("next") or "/documents"
        policy = i18n.Locales.policy()
        matched = policy.match(requested)
        response = RedirectResponse(self.safe_next(target), status_code=303)
        if matched is not None:
            response.set_cookie(
                i18n.LOCALE_COOKIE,
                matched,
                max_age=365 * 24 * 3600,
                path=self._links.base_path or "/",
                httponly=True,
                samesite="lax",
            )
        return response

    def safe_next(self, target: str) -> str:
        """Only a path inside this deployment is a valid return address."""
        base = self._links.base_path or ""
        if not target.startswith("/") or target.startswith("//"):
            return self._links.url("/documents")
        if base and not (target == base or target.startswith(f"{base}/")):
            return self._links.url("/documents")
        return target

    async def _document_list(self, request: Request) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        try:
            page = await self._pages.list_documents(identity.principal)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.render(
            "documents.html",
            request,
            title=language.gettext("Documents"),
            language=language,
            identity=identity,
            page=page,
        )

    async def _document_read(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        try:
            page = await self._pages.read(
                document_id,
                identity.principal if identity is not None else None,
            )
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity, status=404)
        canonical = self._container.site.url(f"documents/{page.document.id}")
        return self.render(
            "document.html",
            request,
            title=page.document.title,
            language=language,
            identity=identity,
            page=page,
            canonical=canonical,
            structured_data=self.structured_data(page, canonical),
            blocks_html=BlockRenderer(page.media_urls).render_blocks(page.version.blocks),
        )

    @staticmethod
    def structured_data(page: Any, canonical: str) -> dict[str, Any]:
        """The schema.org Article projection of a public reading page."""
        published = page.publication.published_at if page.publication else page.version.created_at
        return {
            "@context": "https://schema.org",
            "@type": "Article",
            "headline": page.document.title,
            "datePublished": published.isoformat(),
            "dateModified": page.version.created_at.isoformat(),
            "inLanguage": page.document.language,
            "url": canonical,
            "author": {"@type": "Person", "name": page.version.created_by},
        }

    async def _editor(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        try:
            page = await self._pages.editor(document_id, identity.principal)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self._editor_page(
            request,
            page,
            identity,
            language,
            notice=self.notice(language, request),
        )

    def _editor_page(
        self,
        request: Request,
        page: WebEditorPage,
        identity: BrowserIdentity,
        language: i18n.WebLanguage,
        *,
        notice: str | None = None,
        error: str | None = None,
        status: int = 200,
    ) -> HTMLResponse:
        rows = EditorRow.rows(page.blocks, page.media_urls)
        return self.render(
            "editor.html",
            request,
            title=language.gettext("Edit %(title)s") % {"title": page.document.title},
            language=language,
            identity=identity,
            status=status,
            page=page,
            rows=rows,
            palette=PaletteEntry.entries(),
            positions=range(len(rows) + 1),
            notice=notice,
            error=error,
        )

    @staticmethod
    def notice(language: i18n.WebLanguage, request: Request) -> str | None:
        """The flash message a post/redirect/get round trip carries."""
        if request.query_params.get("autosaved"):
            return language.gettext("Working copy autosaved (no version was created).")
        if request.query_params.get("media"):
            return language.gettext("Media stored and inserted into the working copy.")
        if request.query_params.get("saved"):
            return language.gettext("Saved as a new immutable version.")
        if request.query_params.get("published"):
            return language.gettext("Publication pointer moved.")
        if request.query_params.get("unpublished"):
            return language.gettext("Publication pointer deactivated.")
        if request.query_params.get("restored"):
            return language.gettext("An old version was restored as a new version.")
        if request.query_params.get("accepted"):
            return language.gettext("Suggestion accepted and committed as a new version.")
        if request.query_params.get("rejected"):
            return language.gettext("Suggestion rejected; the document is unchanged.")
        if request.query_params.get("shared"):
            return language.gettext("Sharing updated.")
        return None

    async def _autosave(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = AutosaveForm.from_values(values)
            await self._pages.autosave(document_id, identity.principal, form)
        except (ValidationError, ValueError):
            return self.render(
                "error.html",
                request,
                title=language.gettext("Request refused"),
                language=language,
                identity=identity,
                status=422,
                code="invalid_form",
                message=language.gettext("The submitted form is invalid."),
                detail="",
            )
        except CmsError as exc:
            page = await self._pages.editor(document_id, identity.principal)
            return self._editor_page(
                request,
                page,
                identity,
                language,
                error=self.error_message(language, WebErrorStatus.code(exc)),
                status=WebErrorStatus.of(exc),
            )
        return self.redirect(f"/edit/{document_id}", autosaved="1")

    async def _save(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = SaveForm.from_values(values)
            await self._pages.save(
                document_id,
                identity.principal,
                expected_revision=form.expected_revision,
                note=form.note,
            )
        except (ValidationError, ValueError):
            return self.render(
                "error.html",
                request,
                title=language.gettext("Request refused"),
                language=language,
                identity=identity,
                status=422,
                code="invalid_form",
                message=language.gettext("The submitted form is invalid."),
                detail="",
            )
        except CmsError as exc:
            page = await self._pages.editor(document_id, identity.principal)
            return self._editor_page(
                request,
                page,
                identity,
                language,
                error=self.error_message(language, WebErrorStatus.code(exc)),
                status=WebErrorStatus.of(exc),
            )
        return self.redirect(f"/edit/{document_id}", saved="1")

    async def _media(self, request: Request, document_id: UUID) -> Response:
        """Store one uploaded file and insert its image block (an autosave)."""
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        submitted = await request.form()
        values = FormValues.group(
            [(key, value) for key, value in submitted.multi_items() if isinstance(value, str)]
        )
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        upload = submitted.get("file")
        if not isinstance(upload, UploadFile) or not upload.filename:
            return self.invalid_form_page(request, language, identity)
        data = await upload.read()
        try:
            form = MediaUploadForm.from_values(values)
            await self._pages.attach_media(
                document_id,
                identity.principal,
                form,
                data=data,
                content_type=upload.content_type,
            )
        except (ValidationError, ValueError):
            return self.invalid_form_page(request, language, identity)
        except (CmsError, MediaError) as exc:
            page = await self._pages.editor(document_id, identity.principal)
            return self._editor_page(
                request,
                page,
                identity,
                language,
                error=self.error_message(language, WebErrorStatus.code(exc)),
                status=WebErrorStatus.of(exc),
            )
        return self.redirect(f"/edit/{document_id}", media="1")

    def invalid_form_page(
        self,
        request: Request,
        language: i18n.WebLanguage,
        identity: BrowserIdentity,
    ) -> HTMLResponse:
        """The 422 answer for a form the typed models refused."""
        return self.render(
            "error.html",
            request,
            title=language.gettext("Request refused"),
            language=language,
            identity=identity,
            status=422,
            code="invalid_form",
            message=language.gettext("The submitted form is invalid."),
            detail="",
        )

    async def _publish(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = PublishForm(
                version_id=UUID(FormValues.one(values, "version_id")),
                channel=FormValues.one(values, "channel", "web"),
            )
            await self._pages.publish(
                document_id,
                identity.principal,
                version_id=form.version_id,
                channel=form.channel,
            )
        except (ValidationError, ValueError):
            return self.render(
                "error.html",
                request,
                title=language.gettext("Request refused"),
                language=language,
                identity=identity,
                status=422,
                code="invalid_form",
                message=language.gettext("The submitted form is invalid."),
                detail="",
            )
        except CmsError as exc:
            page = await self._pages.editor(document_id, identity.principal)
            return self._editor_page(
                request,
                page,
                identity,
                language,
                error=self.error_message(language, WebErrorStatus.code(exc)),
                status=WebErrorStatus.of(exc),
            )
        return self.redirect(f"/edit/{document_id}", published="1")

    async def _unpublish(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = UnpublishForm(channel=FormValues.one(values, "channel", "web"))
            await self._pages.unpublish(
                document_id,
                identity.principal,
                channel=form.channel,
            )
        except (ValidationError, ValueError):
            return self.render(
                "error.html",
                request,
                title=language.gettext("Request refused"),
                language=language,
                identity=identity,
                status=422,
                code="invalid_form",
                message=language.gettext("The submitted form is invalid."),
                detail="",
            )
        except CmsError as exc:
            page = await self._pages.editor(document_id, identity.principal)
            return self._editor_page(
                request,
                page,
                identity,
                language,
                error=self.error_message(language, WebErrorStatus.code(exc)),
                status=WebErrorStatus.of(exc),
            )
        return self.redirect(f"/edit/{document_id}", unpublished="1")

    # --- review, sharing and preview ---------------------------------------

    async def _versions(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        try:
            page = await self._pages.versions(document_id, identity.principal)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.render(
            "versions.html",
            request,
            title=language.gettext("Versions of %(title)s") % {"title": page.document.title},
            language=language,
            identity=identity,
            page=page,
            notice=self.notice(language, request),
        )

    async def _version_diff(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        try:
            selection = DiffSelection(
                from_version=request.query_params.get("from_version", ""),
                to_version=request.query_params.get("to_version", ""),
            )
            page = await self._pages.version_diff(
                document_id,
                identity.principal,
                from_version=selection.from_version,
                to_version=selection.to_version,
            )
        except (ValidationError, ValueError):
            return self.invalid_form_page(request, language, identity)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.render(
            "version_diff.html",
            request,
            title=language.gettext("Version difference"),
            language=language,
            identity=identity,
            page=page,
        )

    async def _restore(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = RestoreForm.from_values(values)
            await self._pages.restore(document_id, identity.principal, form)
        except (ValidationError, ValueError):
            return self.invalid_form_page(request, language, identity)
        except CmsError as exc:
            try:
                page = await self._pages.versions(document_id, identity.principal)
            except CmsError:
                return self.error_page(request, exc, language=language, identity=identity)
            return self.render(
                "versions.html",
                request,
                title=language.gettext("Versions of %(title)s") % {"title": page.document.title},
                language=language,
                identity=identity,
                status=WebErrorStatus.of(exc),
                page=page,
                error=self.error_message(language, WebErrorStatus.code(exc)),
            )
        return self.redirect(f"/edit/{document_id}", restored="1")

    async def _suggestions(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        try:
            page = await self._pages.suggestions(document_id, identity.principal)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.render(
            "suggestions.html",
            request,
            title=language.gettext("Suggestions of %(title)s") % {"title": page.document.title},
            language=language,
            identity=identity,
            page=page,
            notice=self.notice(language, request),
        )

    async def _suggestion_refusal(
        self,
        request: Request,
        document_id: UUID,
        identity: BrowserIdentity,
        language: i18n.WebLanguage,
        exc: CmsError,
    ) -> HTMLResponse:
        """Re-render the review page after a refused decision."""
        try:
            page = await self._pages.suggestions(document_id, identity.principal)
        except CmsError:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.render(
            "suggestions.html",
            request,
            title=language.gettext("Suggestions of %(title)s") % {"title": page.document.title},
            language=language,
            identity=identity,
            status=WebErrorStatus.of(exc),
            page=page,
            error=self.error_message(language, WebErrorStatus.code(exc)),
        )

    async def _accept_suggestion(
        self,
        request: Request,
        document_id: UUID,
        suggestion_id: UUID,
    ) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = SuggestionDecisionForm.from_values(values)
            await self._pages.accept_suggestion(
                document_id,
                suggestion_id,
                identity.principal,
                form,
            )
        except (ValidationError, ValueError):
            return self.invalid_form_page(request, language, identity)
        except CmsError as exc:
            return await self._suggestion_refusal(request, document_id, identity, language, exc)
        return self.redirect(f"/edit/{document_id}/suggestions", accepted="1")

    async def _reject_suggestion(
        self,
        request: Request,
        document_id: UUID,
        suggestion_id: UUID,
    ) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            await self._pages.reject_suggestion(document_id, suggestion_id, identity.principal)
        except CmsError as exc:
            return await self._suggestion_refusal(request, document_id, identity, language, exc)
        return self.redirect(f"/edit/{document_id}/suggestions", rejected="1")

    async def _share(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        try:
            page = await self._pages.share_page(document_id, identity.principal)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.render(
            "share.html",
            request,
            title=language.gettext("Sharing of %(title)s") % {"title": page.document.title},
            language=language,
            identity=identity,
            page=page,
            notice=self.notice(language, request),
        )

    async def _share_save(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        submitted: ShareForm | None = None
        try:
            submitted = ShareForm.from_values(values)
            await self._pages.share(document_id, identity.principal, submitted)
        except (ValidationError, ValueError) as exc:
            problems = ShareForm.problems(exc)
            try:
                page = await self._pages.share_page(
                    document_id,
                    identity.principal,
                    form=submitted,
                    errors=problems,
                )
            except CmsError as cms_exc:
                return self.error_page(request, cms_exc, language=language, identity=identity)
            return self.render(
                "share.html",
                request,
                title=language.gettext("Sharing of %(title)s") % {"title": page.document.title},
                language=language,
                identity=identity,
                status=422,
                page=page,
            )
        except CmsError as exc:
            try:
                page = await self._pages.share_page(document_id, identity.principal)
            except CmsError:
                return self.error_page(request, exc, language=language, identity=identity)
            return self.render(
                "share.html",
                request,
                title=language.gettext("Sharing of %(title)s") % {"title": page.document.title},
                language=language,
                identity=identity,
                status=WebErrorStatus.of(exc),
                page=page,
                error=self.error_message(language, WebErrorStatus.code(exc)),
            )
        return self.redirect(f"/edit/{document_id}/share", shared="1")

    async def _preview(self, request: Request, document_id: UUID) -> Response:
        """The draft as a reader sees it: signed-in only, never public."""
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            # Preview is an editorial page: even a public document's preview
            # is not readable anonymously.
            return self.login_redirect(request)
        try:
            page = await self._pages.preview(document_id, identity.principal)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity, status=404)
        response = self.render(
            "preview.html",
            request,
            title=language.gettext("Preview of %(title)s") % {"title": page.title},
            language=language,
            identity=identity,
            page=page,
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Robots-Tag"] = "noindex"
        return response
