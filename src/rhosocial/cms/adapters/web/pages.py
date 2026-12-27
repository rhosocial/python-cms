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

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from math import ceil
from pathlib import Path
from typing import Any, ClassVar
from uuid import UUID

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from rhosocial.agentplane.assist import UIPart
from rhosocial.webui.assets import WebUIAssets
from starlette.datastructures import UploadFile

from ... import i18n
from ...container import Container
from ...controllers.collections import COLLECTIONS_WRITE
from ...controllers.web import (
    AssistOutcome,
    BlockEditor,
    FeedQuery,
    MemberAdditionForm,
    MemberExclusionForm,
    MemberMoveForm,
    MemberPinForm,
    MemberRoleForm,
    SearchPageQuery,
    WebAssistPage,
    WebCollectionPage,
    WebDocumentPage,
    WebEditorPage,
    WebPagesController,
    WebSearchPage,
)
from ...copilot import (
    CopilotContext,
    CopilotUILabels,
    CopilotUIParts,
    ToolAuthorizationError,
    TurnFeed,
    TurnFeedKind,
)
from ...domain import (
    Audience,
    AudioBlock,
    Block,
    BlockKind,
    BlockList,
    CardBlock,
    ChemistryBlock,
    CollectionRole,
    DocumentBlock,
    DocumentStatus,
    EmbedBlock,
    FileBlock,
    ImageBlock,
    InlineMarkupCodec,
    InlineMarkupError,
    InlineNode,
    ListBlock,
    ListingBlock,
    ListingEntry,
    ListingSort,
    ListingSource,
    PolicyDeniedError,
    SearchMode,
    SearchSort,
    SessionClient,
    TableBlock,
    TextBlock,
    UnknownBlockError,
    UnsupportedCommandError,
    VideoBlock,
    Viewer,
)
from ...domain.blocks import GroupBlock
from ...domain.diff import BlockChange
from ...domain.inline_diff import InlineDiff
from ...domain.numbering import NumberingPlan, NumberLabels, ReferenceResolution
from ...domain.rendering import NumberingScope
from ...domain.structured_diff import (
    BlockComparison,
    ChangeCategory,
    ComparisonView,
    DiffLimits,
    TableSlice,
)
from ...domain.table_text import TableFormat, TableText
from ...errors import (
    AccessibilityAcknowledgementError,
    AccessibilityGateError,
    AutosaveConflictError,
    CmsError,
    CollectionMemberLimitError,
    CollectionMemberNotFoundError,
    CollectionNotFoundError,
    CollectionPositionError,
    CollectionRoleConflictError,
    CollectionSlugConflictError,
    DocumentNotFoundError,
    DraftNotFoundError,
    DuplicateCollectionMemberError,
    EditingSessionClosedError,
    EditingSessionConflictError,
    EditingSessionNotFoundError,
    EditingSessionSupersededError,
    MetadataError,
    NestedCollectionError,
    PublicationConflictError,
    PublicationNotFoundError,
    PublicationStateError,
    RevisionConflictError,
    StaleSuggestionError,
    StaleVersionError,
    SuggestionNotFoundError,
    SuggestionStateError,
    TurnNotFoundError,
    UnpinnedCollectionMemberError,
    VersionNotFoundError,
)
from ...inputs import (
    CollectionListInput,
    CommandBatchInput,
    DocumentListInput,
    TagListInput,
)
from ...media import (
    MediaError,
    MediaNotFoundError,
    MediaRejectedError,
    MediaTooLargeError,
    MediaUnavailableError,
)
from ...services import CollectionChanges, CollectionMembership
from ...settings import ArticleMetaField
from ...views import SearchAnswerView, SearchHitView, SuggestionReviewView
from ..feed import FeedChannel, FeedRenderer
from ..identity.base import Principal
from .base import BrowserIdentity, CsrfGuard, LoginRedirect, WebLinks
from .filters import HeadlineMarkup, InlineDiffFilter
from .forms import (
    AssistForm,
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
    TagAdminForm,
    TagsForm,
    UnpublishForm,
)
from .permissions import PermissionsCatalogue
from .render import BlockRenderer
from .session import EditorSessionsCookie

__all__ = ["CmsWebSurface"]

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"

#: The host shell the library's login page extends. It is deliberately a
#: minimal shell: an anonymous visitor has no content navigation to see.
LOGIN_BASE_TEMPLATE = "login_base.html"


@dataclass(frozen=True)
class WebAssets:
    """The stylesheet and script URLs of one deployment."""

    webui: str
    cms: str
    editor: str


class TurnStreamCursor(BaseModel):
    """Where one SSE subscription resumes: ``Last-Event-ID``, else the query.

    The header is what a reconnecting ``EventSource`` sends by itself; the
    query parameter exists for a client that had to recreate the source. An
    absent or unparsable value means "from the beginning" -- a resume hint is
    never an error, because the stored stream is idempotent to replay.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    after_seq: int = Field(default=0, ge=0)

    @classmethod
    def of(cls, request: Request) -> TurnStreamCursor:
        raw = (
            request.headers.get("last-event-id") or request.query_params.get("last_event_id") or ""
        ).strip()
        if not raw:
            return cls()
        try:
            return cls(after_seq=max(int(raw), 0))
        except ValueError:
            return cls()


class AssistStream(BaseModel):
    """The JSON handoff of a started copilot turn, or of its immediate refusal.

    ``turn_id`` is absent when no turn exists (an unknown reference, an
    unconfigured client): ``outcome`` and ``events`` then say why, exactly like
    the no-JavaScript page. The URLs are built by the adapter, which owns the
    deployment prefix.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    turn_id: UUID | None = None
    outcome: AssistOutcome
    answer: str | None = None
    events: tuple[dict[str, Any], ...] = ()
    events_url: str | None = None
    cancel_url: str | None = None

    @classmethod
    def of(cls, assist: WebAssistPage, links: WebLinks) -> AssistStream:
        """Project one assist page onto the streaming handoff."""
        turn = assist.turn_id
        document_id = assist.editor.document.id
        return cls(
            turn_id=turn,
            outcome=assist.outcome,
            answer=assist.answer,
            events=tuple(event.to_json() for event in assist.events),
            events_url=(links.url(f"/edit/{document_id}/turns/{turn}/events") if turn else None),
            cancel_url=(links.url(f"/edit/{document_id}/turns/{turn}/cancel") if turn else None),
        )


class CopilotContextView(BaseModel):
    """What the copilot panel says about the document it is grounded on.

    Built from the same projection the next turn sends, so the panel can never
    describe a context the copilot did not receive. ``body_chars`` and
    ``body_limit`` make the bound visible; ``truncated`` says it was hit.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str
    locale: str
    tags: tuple[str, ...] = ()
    body_chars: int = 0
    body_limit: int = 0
    truncated: bool = False

    @classmethod
    def of(cls, context: CopilotContext) -> CopilotContextView | None:
        """Project the document context, or ``None`` when it carries none."""
        document = context.document
        if document is None:
            return None
        return cls(
            title=document.title,
            locale=document.locale,
            tags=document.tags,
            body_chars=len(document.body),
            body_limit=document.body_limit,
            truncated=document.truncated,
        )


class TurnCancelView(BaseModel):
    """The JSON answer of the stop button: the turn and its terminal state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    turn_id: UUID
    state: str

    @classmethod
    def of(cls, turn_id: UUID, state: str | None) -> TurnCancelView:
        """Project a cancelled turn; a raced-away row reads as interrupted."""
        return cls(turn_id=turn_id, state=state or "interrupted")


@dataclass(frozen=True)
class OutlineEntry:
    """One heading of the document, as the left outline lists it."""

    id: str
    level: int
    text: str

    @classmethod
    def entries(cls, rows: tuple[EditorRow, ...]) -> tuple[OutlineEntry, ...]:
        """Every non-empty heading row, in document order."""
        return tuple(
            cls(id=row.id, level=row.level or 2, text=row.text.strip())
            for row in rows
            if row.type == "heading" and row.text.strip()
        )


class OutlineView(BaseModel):
    """One outline entry as the live refresh hands it to the browser."""

    id: str
    level: int
    text: str


class BlockViewsReply(BaseModel):
    """The rendered projection after one working-copy save.

    The browser edits fields; this reply carries the same rendering and
    numbering the reading surface produces, so a control's effect is visible
    without reloading the page. A heading change renumbers, so the outline
    travels with it.
    """

    draft_revision: int | None
    base_version_id: str
    views: dict[str, str]
    reference_targets: dict[str, str]
    outline: tuple[OutlineView, ...]


@dataclass(frozen=True)
class EditorStats:
    """The size signals of the doc head."""

    words: int

    @classmethod
    def of(cls, rows: tuple[EditorRow, ...]) -> EditorStats:
        """Count words in prose, list items and table cells."""
        total = 0
        for row in rows:
            total += len(row.text.split())
            total += sum(len(line.split()) for line in row.items_text.splitlines())
            total += len(row.header_text.split())
            total += sum(len(line.split()) for line in row.rows_text.splitlines())
        return cls(words=total)


@dataclass(frozen=True)
class CollectionChip:
    """One collection this article belongs to, as the header strip lists it."""

    id: UUID
    title: str
    slug: str
    role: CollectionRole
    position: int

    @classmethod
    def of(cls, membership: CollectionMembership) -> CollectionChip:
        """Project one service membership into the strip's row."""
        return cls(
            id=membership.collection_id,
            title=membership.title,
            slug=membership.slug,
            role=membership.role,
            position=membership.position,
        )


@dataclass(frozen=True)
class ArticleMeta:
    """The reading page's metadata row and the reader's control over it.

    The word count and the reading time are a server-side projection: the count
    comes from the blocks actually on screen and the time from it at
    :attr:`WORDS_PER_MINUTE`, so the browser never computes either. The author
    is a display name only; an opaque subject id is never printed.
    """

    WORDS_PER_MINUTE: ClassVar[int] = 200

    updated_at: datetime | None
    words: int
    version_no: int | None
    author: str | None
    defaults: tuple[ArticleMetaField, ...] = ()

    @classmethod
    def word_count(cls, blocks: BlockList) -> int:
        """Words in prose, list items and table cells, headings included."""
        total = 0
        for block in blocks.walk():
            if isinstance(block, TextBlock):
                total += len(block.plain_text.split())
            elif isinstance(block, ListBlock):
                total += sum(len(item.split()) for item in block.items)
            elif isinstance(block, TableBlock):
                total += sum(len(cell.split()) for cell in block.header)
                total += sum(len(cell.split()) for row in block.rows for cell in row)
        return total

    @classmethod
    def of(
        cls,
        *,
        blocks: BlockList,
        updated_at: datetime | None,
        version_no: int | None,
        author: str | None,
        defaults: tuple[ArticleMetaField, ...] = (),
    ) -> ArticleMeta:
        """Project one article's metadata; the defaults come from the deployment."""
        return cls(
            updated_at=updated_at,
            words=cls.word_count(blocks),
            version_no=version_no,
            author=(author or "").strip() or None,
            defaults=tuple(ArticleMetaField.parse_list(defaults)),
        )

    @property
    def reading_minutes(self) -> int:
        """The estimate a reader sees: whole minutes, and one once there is prose."""
        if self.words <= 0:
            return 0
        return max(1, ceil(self.words / self.WORDS_PER_MINUTE))

    @property
    def words_per_minute(self) -> int:
        """The documented rate the estimate is based on."""
        return self.WORDS_PER_MINUTE

    @property
    def available(self) -> tuple[ArticleMetaField, ...]:
        """Every field this article can offer, in the canonical order."""
        fields: list[ArticleMetaField] = []
        if self.updated_at is not None:
            fields.append(ArticleMetaField.UPDATED)
        fields.append(ArticleMetaField.WORDS)
        fields.append(ArticleMetaField.READING_TIME)
        if self.version_no is not None:
            fields.append(ArticleMetaField.VERSION)
        if self.author:
            fields.append(ArticleMetaField.AUTHOR)
        return tuple(fields)

    def offered(self, field: ArticleMetaField | str) -> bool:
        """Whether this article has a value for ``field``."""
        return field in self.available

    def checked(self, field: ArticleMetaField | str) -> bool:
        """Whether ``field`` is visible before the reader chooses anything."""
        return self.offered(field) and field in self.defaults


class WebErrorStatus:
    """Map a CMS error to the HTTP status of the page that reports it."""

    NOT_FOUND: tuple[type[Exception], ...] = (
        DocumentNotFoundError,
        VersionNotFoundError,
        DraftNotFoundError,
        PublicationNotFoundError,
        SuggestionNotFoundError,
        MediaNotFoundError,
        CollectionNotFoundError,
        CollectionMemberNotFoundError,
        TurnNotFoundError,
        EditingSessionNotFoundError,
    )
    CONFLICT: tuple[type[Exception], ...] = (
        StaleVersionError,
        RevisionConflictError,
        AutosaveConflictError,
        EditingSessionClosedError,
        EditingSessionSupersededError,
        EditingSessionConflictError,
        PublicationStateError,
        PublicationConflictError,
        StaleSuggestionError,
        SuggestionStateError,
        CollectionSlugConflictError,
        DuplicateCollectionMemberError,
        CollectionRoleConflictError,
        CollectionPositionError,
        UnpinnedCollectionMemberError,
    )
    UNPROCESSABLE: tuple[type[Exception], ...] = (
        AccessibilityGateError,
        AccessibilityAcknowledgementError,
        MetadataError,
        MediaTooLargeError,
        MediaRejectedError,
        NestedCollectionError,
        CollectionMemberLimitError,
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
    namespaced domain metadata) as a preserved JSON payload. Nested blocks are
    flattened depth-first into the same row sequence: ``parent`` is the
    containing group's id (empty at the top level) and ``depth`` is the number
    of containers above the block, used for indentation.

    For a text-bearing block ``content`` is the stored inline AST (empty for
    the other kinds), ``content_json`` is that AST as the JSON the browser's
    editor serialises back into ``block_content``, and ``inline_types`` lists
    the distinct node kinds in document order -- the stable markers the
    editor script reads. ``text`` stays the plain-text projection, the
    no-JavaScript fallback of the same content.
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
    table_caption: str
    lang: str
    media_id: str
    media_url: str | None
    alt: str
    caption: str
    decorative: bool
    attribution: str
    url: str
    embed_title: str
    title: str = ""
    display_name: str = ""
    transcript: str = ""
    description: str = ""
    mime_type: str = ""
    byte_size: str = ""
    page_count: str = ""
    poster_media_id: str = ""
    duration: str = ""
    captions_language: str = ""
    captions_label: str = ""
    captions_media_id: str = ""
    speech: str = ""
    alternative_id: str = ""
    chem_kind: str = ""
    source: str = ""
    notation: str = ""
    compound_name: str = ""
    conditions: str = ""
    eyebrow: str = ""
    link_url: str = ""
    link_label: str = ""
    width: str = ""
    align: str = ""
    table_column_align: str = ""
    table_emphasis_rows: str = ""
    table_source: str = ""
    table_format: str = TableFormat.CSV.value
    table_has_header: bool = False
    style_foreground: str = ""
    style_background: str = ""
    style_gradient_direction: str = ""
    style_gradient_start: str = ""
    style_gradient_end: str = ""
    style_border_color: str = ""
    style_border_weight: str = ""
    style_radius: str = ""
    style_align: str = ""
    parent: str = ""
    depth: int = 0
    layout: str = "stack"
    content: tuple[InlineNode, ...] = ()
    content_json: str = ""
    inline_types: tuple[str, ...] = ()
    markup: str = ""

    #: Text blocks whose rendered prose is edited in place on the canvas.
    INLINE_TYPES: ClassVar[tuple[str, ...]] = ("paragraph", "heading", "quote")

    @classmethod
    def inline_types_of(cls, nodes: Sequence[InlineNode]) -> tuple[str, ...]:
        """The distinct node kinds of one AST, document order, containers first."""
        found: list[str] = []
        stack = list(reversed(nodes))
        while stack:
            node = stack.pop()
            if node.kind not in found:
                found.append(node.kind)
            stack.extend(reversed(node.child_nodes()))
        return tuple(found)

    @property
    def styled(self) -> bool:
        """Whether this block carries any presentational override."""
        return any(
            (
                self.style_foreground,
                self.style_background,
                self.style_gradient_direction,
                self.style_gradient_start,
                self.style_gradient_end,
                self.style_border_color,
                self.style_border_weight,
                self.style_radius,
                self.style_align,
            )
        )

    @property
    def edit_mode(self) -> str:
        """How the canvas edits this row: prose in place, source, or fields.

        ``inline`` blocks edit their rendered prose as contenteditable;
        ``source`` blocks (code, markdown, LaTeX, Mermaid) keep their textarea
        because the rendered view is a projection, not the source; every other
        block -- a container included -- edits through its typed form controls.
        """
        if self.type in self.INLINE_TYPES:
            return "inline"
        return "source" if self.editable else "fields"

    @classmethod
    def rows(
        cls,
        blocks: BlockList,
        media_urls: dict[str, str] | None = None,
    ) -> tuple[EditorRow, ...]:
        """Project the whole block tree into one depth-first row sequence."""
        resolved = media_urls or {}
        rows: list[EditorRow] = []
        stack: list[tuple[Block, str, int]] = [(block, "", 0) for block in reversed(blocks.root)]
        while stack:
            block, parent, depth = stack.pop()
            rows.append(cls.from_block(len(rows), block, resolved, parent=parent, depth=depth))
            if isinstance(block, GroupBlock):
                stack.extend((child, block.id, depth + 1) for child in reversed(block.blocks))
        return tuple(rows)

    @classmethod
    def from_block(
        cls,
        index: int,
        block: Block,
        media_urls: dict[str, str],
        *,
        parent: str = "",
        depth: int = 0,
    ) -> EditorRow:
        """One block's editable projection.

        Text-bearing blocks expose their plain-text projection in the
        textarea (the no-JavaScript form posts one text node back); the AST
        itself is not round-tripped through the form, so it is not repeated in
        ``extra``. A container's children are their own rows, so ``blocks`` is
        not repeated in its ``extra`` either.
        """
        payload = block.model_dump(mode="json")
        meta = payload.get("meta", {})
        excluded = {"id", "type", "text", "content"}
        if isinstance(block, GroupBlock):
            excluded |= {"blocks", "layout"}
        extra = {key: value for key, value in payload.items() if key not in excluded}
        media_id = str(payload.get("media_id", ""))
        content = block.content if isinstance(block, TextBlock) else ()
        body: CardBlock | None = block if isinstance(block, CardBlock) else None
        size = payload.get("byte_size")
        pages = payload.get("page_count")
        duration = payload.get("duration")
        width = payload.get("width")
        align = payload.get("align")
        column_align = payload.get("column_align") or []
        table_source = ""
        table_format = TableFormat.CSV.value
        table_has_header = False
        if isinstance(block, TableBlock):
            table_format = block.source_format.value
            table_has_header = bool(block.header)
            table_source = TableText.compose(block.header, block.rows, block.source_format)
        emphasis = payload.get("emphasis_rows") or []
        style = payload.get("style") or {}
        gradient = style.get("gradient") or {}
        captions = payload.get("captions") or {}
        text = (
            block.plain_text
            if isinstance(block, TextBlock)
            else (body.body_text if body is not None else "")
        )
        return cls(
            index=index,
            id=block.id,
            type=block.type,
            text=text,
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
            table_caption=(str(block.caption or "") if isinstance(block, TableBlock) else ""),
            lang=str(block.lang or ""),
            table_column_align=", ".join(str(value) for value in column_align),
            table_emphasis_rows=", ".join(str(value) for value in emphasis),
            table_source=table_source,
            table_format=table_format,
            table_has_header=table_has_header,
            media_id=media_id,
            media_url=(
                media_urls.get(media_id)
                if isinstance(
                    block, (ImageBlock, AudioBlock, VideoBlock, FileBlock, DocumentBlock, CardBlock)
                )
                else None
            ),
            alt=(
                str(payload.get("image_alt") or "")
                if body is not None
                else str(payload.get("alt", ""))
            ),
            caption=str(payload.get("caption") or ""),
            decorative=bool(payload.get("decorative", False)),
            attribution=str(payload.get("attribution") or ""),
            url=str(payload.get("url") or ""),
            embed_title=(str(payload.get("title") or "") if isinstance(block, EmbedBlock) else ""),
            title=(
                str(block.title)
                if isinstance(block, (AudioBlock, VideoBlock))
                else (body.title_text if body is not None else "")
            ),
            display_name=(
                str(block.display_name) if isinstance(block, (FileBlock, DocumentBlock)) else ""
            ),
            transcript=(
                str(block.transcript or "") if isinstance(block, (AudioBlock, VideoBlock)) else ""
            ),
            description=str(block.readable_description or ""),
            mime_type=(str(block.mime_type or "") if isinstance(block, FileBlock) else ""),
            byte_size="" if size is None else str(size),
            page_count="" if pages is None else str(pages),
            poster_media_id=(
                str(block.poster_media_id)
                if isinstance(block, VideoBlock) and block.poster_media_id
                else ""
            ),
            duration="" if duration is None else str(duration),
            captions_language=(
                str(captions.get("language", "")) if isinstance(block, VideoBlock) else ""
            ),
            captions_label=(
                str(captions.get("label", "")) if isinstance(block, VideoBlock) else ""
            ),
            captions_media_id=(
                str(captions.get("media_id") or "") if isinstance(block, VideoBlock) else ""
            ),
            speech=str(payload.get("speech") or ""),
            alternative_id=str(payload.get("alternative_id") or ""),
            chem_kind=(str(payload.get("kind", "")) if isinstance(block, ChemistryBlock) else ""),
            source=str(block.source) if isinstance(block, ChemistryBlock) else "",
            notation=(
                str(payload.get("notation") or "") if isinstance(block, ChemistryBlock) else ""
            ),
            compound_name=(
                str(block.compound_name or "") if isinstance(block, ChemistryBlock) else ""
            ),
            conditions=(str(block.conditions or "") if isinstance(block, ChemistryBlock) else ""),
            eyebrow=(str(body.eyebrow or "") if body is not None else ""),
            link_url=(str(body.link_url) if body is not None and body.link_url is not None else ""),
            link_label=(str(body.link_label or "") if body is not None else ""),
            width="" if width is None else f"{width:g}",
            align=str(align) if align is not None else "",
            style_foreground=str(style.get("foreground") or ""),
            style_background=str(style.get("background") or ""),
            style_gradient_direction=str(gradient.get("direction") or ""),
            style_gradient_start=str(gradient.get("start") or ""),
            style_gradient_end=str(gradient.get("end") or ""),
            style_border_color=str(style.get("border_color") or ""),
            style_border_weight=str(style.get("border_weight") or ""),
            style_radius=str(style.get("radius") or ""),
            style_align=str(style.get("text_align") or ""),
            parent=parent,
            depth=depth,
            layout=str(payload.get("layout") or "stack"),
            content=content,
            content_json=(
                json.dumps(
                    [node.model_dump(mode="json") for node in content],
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                if content
                else ""
            ),
            inline_types=cls.inline_types_of(content),
            markup=cls.markup_of(content, text),
        )

    @classmethod
    def markup_of(cls, nodes: Sequence[InlineNode], fallback: str) -> str:
        """The authored source markup of one AST, the value the panel edits.

        Nodes outside the markup vocabulary (a reference, a footnote marker)
        have no textual form; the plain projection is then the honest value,
        so the panel shows something instead of raising on a document this
        editor did not author.
        """
        if not nodes:
            return ""
        try:
            return InlineMarkupCodec.encode(tuple(nodes))
        except InlineMarkupError:
            return fallback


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
            table_caption="",
            table_has_header=kind == "table",
            lang="",
            media_id="",
            media_url=None,
            alt="",
            caption="",
            decorative=False,
            attribution="",
            url="",
            embed_title="",
        )


@dataclass(frozen=True)
class DiffChangeView:
    """One diff row as the page reads it: typed summary plus rendered sides.

    ``before_html`` and ``after_html`` are the authoritative
    :class:`BlockRenderer` fragments of the two blocks (each side rendered
    from its own version's numbering plan), sanitised once. ``source_html`` is
    the folded inline difference of the rendered-before text; ``comparison``
    is the typed structure summary, or ``None`` for a prose block whose
    comparison stays the word-level line.
    """

    change: BlockChange
    before_html: Markup
    after_html: Markup
    source_html: Markup
    comparison: BlockComparison | None
    category: ChangeCategory


@dataclass(frozen=True)
class DiffPageView:
    """The changed rows of one comparison, with the three category counts.

    ``gap_html`` holds the authoritative rendering of every unchanged block
    the target version still has. Context gaps show those blocks when a reader
    expands one, so a gap never falls back to the reduced template projection.
    """

    changes: tuple[DiffChangeView, ...]
    text_changes: int
    structure_changes: int
    media_changes: int
    gap_html: Mapping[str, Markup]

    @classmethod
    def of(
        cls,
        changes: tuple[DiffChangeView, ...],
        gap_html: Mapping[str, Markup],
    ) -> DiffPageView:
        """Count each change by the category its comparison declared."""
        return cls(
            changes=changes,
            text_changes=sum(1 for view in changes if view.category is ChangeCategory.TEXT),
            structure_changes=sum(
                1 for view in changes if view.category is ChangeCategory.STRUCTURE
            ),
            media_changes=sum(1 for view in changes if view.category is ChangeCategory.MEDIA),
            gap_html=gap_html,
        )


@dataclass(frozen=True)
class SuggestionChangeView:
    """One suggestion diff row with both sides already rendered.

    The review page never assembles a block from a second renderer: ``before``
    and ``after`` are the authoritative :class:`BlockRenderer` fragments, so
    headings keep their level, tables their scope and caption, and a block's
    own language reaches the page.
    """

    change: BlockChange
    before_html: Markup
    after_html: Markup


@dataclass(frozen=True)
class SuggestionItemView:
    """One pending suggestion with its rendered diff rows."""

    item: SuggestionReviewView
    changes: tuple[SuggestionChangeView, ...]


@dataclass(frozen=True)
class AnswerCitation:
    """One numbered citation of the answer card, linked when the page shows it.

    The hit is found by the immutable (document, version) pair, never by the
    marker alone: a citation whose target is not among this page's hits keeps
    its title but no link, so a number never points at a different document.
    A linked citation opens the reading page of the hit and, when the answer
    named a block, the block anchor inside it.
    """

    marker: int
    title: str
    href: str | None

    @classmethod
    def rows(
        cls,
        answer: SearchAnswerView,
        hits: Sequence[SearchHitView],
        links: WebLinks,
    ) -> tuple[AnswerCitation, ...]:
        """Project every citation, resolving its target against the hits."""
        by_target = {(hit.document_id, hit.version_id): hit for hit in hits}
        rows: list[AnswerCitation] = []
        for citation in answer.citations:
            hit = by_target.get((citation.document_id, citation.version_id))
            href: str | None = None
            if hit is not None:
                href = links.url(f"/documents/{hit.document_id}")
                if citation.block_id:
                    href = f"{href}#block-{citation.block_id}"
            rows.append(cls(marker=citation.marker, title=citation.title, href=href))
        return tuple(rows)


@dataclass(frozen=True)
class SearchAnswerBlock:
    """The answer card of the console: prose or refusal, citations, assumptions.

    A refusal carries its translated explanation and no text, so the page
    never shows an empty answer paragraph. The prose stays plain text: the
    ``[n]`` markers are part of it and the template escapes the whole string.
    """

    text: str
    refused: bool
    message: str | None
    citations: tuple[AnswerCitation, ...]
    assumed: tuple[str, ...]

    @classmethod
    def of(
        cls,
        answer: SearchAnswerView,
        hits: Sequence[SearchHitView],
        links: WebLinks,
        language: i18n.WebLanguage,
    ) -> SearchAnswerBlock:
        """Project one envelope answer; only a grounded answer lists citations."""
        return cls(
            text=answer.text,
            refused=answer.refused,
            message=cls.message_of(language, answer.refusal) if answer.refused else None,
            citations=() if answer.refused else AnswerCitation.rows(answer, hits, links),
            assumed=answer.assumed,
        )

    @staticmethod
    def message_of(language: i18n.WebLanguage, refusal: str) -> str:
        """The readable text of one refusal reason, never the raw code."""
        if refusal == "no_results":
            return language.gettext("web.search.answer_refused_no_results")
        if refusal == "low_confidence":
            return language.gettext("web.search.answer_refused_low_confidence")
        if refusal == "budget":
            return language.gettext("web.search.answer_refused_budget")
        if refusal == "unavailable":
            return language.gettext("web.search.answer_refused_unavailable")
        return language.gettext("web.search.answer_refused_failed")


class CmsWebSurface:
    """The Web application of one CMS deployment."""

    def __init__(self, container: Container, *, specs: Sequence[Any] = ()) -> None:
        self._container = container
        #: The actions the deployment mounts. The permission declaration reads
        #: its enforcement from these very specs, so the page cannot drift from
        #: the routes and tools it describes.
        self._catalogue = PermissionsCatalogue.from_specs(specs)
        self._pages = WebPagesController(
            container.services,
            container.site,
            container.media,
            container.copilot,
            container.services.search.planner,
            turns=container.turns,
            context_window=container.settings.copilot_context_window,
        )
        self._links = WebLinks(container.settings.base_path)
        self._login = LoginRedirect(container.settings.web_login_url)
        self._csrf = CsrfGuard(cookie_name=container.settings.web_csrf_cookie)
        self._article_meta = container.settings.article_meta
        self._assets = WebAssets(
            webui=self._links.url("static/webui"),
            cms=self._links.url("web-assets/cms.css"),
            editor=self._links.url("web-assets/editor.js"),
        )
        self._templates = Environment(
            loader=FileSystemLoader([str(TEMPLATES_DIR), str(WebUIAssets.macros_directory())]),
            autoescape=select_autoescape(["html"]),
            extensions=["jinja2.ext.i18n"],
        )
        # `gettext` and `ngettext` arrive per render from the request language,
        # so the shared environment is never mutated by a request.
        self._templates.filters["inline_diff"] = InlineDiffFilter()
        self._templates.globals["inline_diff"] = InlineDiffFilter()
        self._templates.filters["headline"] = HeadlineMarkup()
        self._router = APIRouter()
        self._register()

    @property
    def router(self) -> APIRouter:
        """The mounted routes, for inspection and tests."""
        return self._router

    def mount(self, app: FastAPI, *, prefix: str = "") -> None:
        """Mount the pages and their asset trees below ``prefix``."""
        app.mount(
            f"{prefix}/static/webui",
            StaticFiles(directory=WebUIAssets.static_directory()),
            name="cms-webui-assets",
        )
        app.mount(
            f"{prefix}/web-assets",
            StaticFiles(directory=STATIC_DIR),
            name="cms-web-assets",
        )
        media = self._container.settings.media
        if "local" in media.all_providers and media.local_url_base.startswith("/"):
            # The intrinsic local provider writes below one root and hands out
            # ``<url_base>/<key>`` URLs; serving that root here is what makes
            # an uploaded block image reachable at the URL the renderer emits.
            app.mount(
                f"{prefix}{media.local_url_base.rstrip('/')}",
                StaticFiles(directory=media.local_root, check_dir=False),
                name="cms-media",
            )
        app.include_router(self._router, prefix=prefix)
        if self._container.sign_in is not None:
            # The standalone sign-in is the library's mountable surface, served
            # on this same origin at ``CMS_WEB_LOGIN_URL`` (the path the
            # anonymous redirect already uses) with a host-only cookie.
            self._container.sign_in.mount(
                app,
                templates=TEMPLATES_DIR,
                base_template=LOGIN_BASE_TEMPLATE,
            )

    # --- language ---------------------------------------------------------

    def language(self, request: Request) -> i18n.WebLanguage:
        """The request's language: cookie, then header, then English."""
        cookie_name = self._container.settings.locale_cookie
        return i18n.language(
            cookie=request.cookies.get(cookie_name),
            accept_language=request.headers.get("accept-language"),
        )

    @staticmethod
    def request_path(request: Request) -> str:
        """The current path and query, for the language switcher's ``next``."""
        query = request.url.query
        return f"{request.url.path}?{query}" if query else request.url.path

    # --- rendering ---------------------------------------------------------

    def csrf_token(self, identity: BrowserIdentity | None) -> tuple[str, bool]:
        """The token a page echoes, and whether this page must set its cookie.

        The identity app usually provides the double-submit cookie. When it
        does not, and the identity system keeps no server-side digest, the CMS
        issues its own token and sets it on the response: a page must never
        render forms it knows will be refused. With a session-bound digest and
        no cookie there is no token the session would accept, so the page keeps
        the honest warning instead of inventing one.
        """
        if identity is None:
            return "", False
        if identity.csrf_token:
            return identity.csrf_token, False
        if identity.csrf_digest is not None:
            return "", False
        return self._csrf.issue(), True

    def render(
        self,
        template: str,
        request: Request,
        *,
        title: str,
        language: i18n.WebLanguage,
        identity: BrowserIdentity | None = None,
        status: int = 200,
        csrf: tuple[str, bool] | None = None,
        **context: Any,
    ) -> HTMLResponse:
        """Render one template with the deployment- and language-wide context.

        ``csrf`` is the token decision when the caller already made it -- the
        editor builds copilot parts that submit it -- and is made here
        otherwise, so a page always echoes the token its cookie carries.
        """
        formatter = i18n.LocaleFormat(language.locale)
        csrf_token, issued = csrf if csrf is not None else self.csrf_token(identity)
        body = self._templates.get_template(template).render(
            site=self._container.site,
            links=self._links,
            assets=self._assets,
            title=title,
            identity=identity,
            csrf_token=csrf_token,
            language=language,
            gettext=language.gettext,
            ngettext=language.ngettext,
            language_choices=i18n.switcher(),
            request_path=self.request_path(request),
            format_datetime=formatter.stamp,
            format_number=formatter.number,
            **context,
        )
        response = HTMLResponse(body, status_code=status)
        if issued:
            response.set_cookie(
                self._csrf.cookie_name,
                csrf_token,
                path=self._links.base_path or "/",
                samesite="lax",
                secure=self._container.settings.public_url.startswith("https://"),
            )
        return response

    def redirect(self, path: str, **query: str) -> RedirectResponse:
        """A post/redirect/get answer that keeps the deployment prefix."""
        return RedirectResponse(
            self._links.url(path, query=query or None),
            status_code=303,
        )

    # --- article affordances -----------------------------------------------

    async def collections_for(self, document_id: UUID) -> tuple[CollectionChip, ...]:
        """The collections this document is a member of, for the header strip.

        One membership read through the service (indexed by document) and one
        collection read for the rows it names; the adapter never walks the
        collection tree itself.
        """
        memberships = await self._container.services.collection_composition.memberships_for(
            document_id
        )
        return tuple(CollectionChip.of(membership) for membership in memberships)

    def meta_of(
        self,
        *,
        blocks: BlockList,
        updated_at: datetime | None,
        version_no: int | None,
        subject: str,
        identity: BrowserIdentity | None,
    ) -> ArticleMeta:
        """The metadata row of one reading page under this deployment's defaults."""
        return ArticleMeta.of(
            blocks=blocks,
            updated_at=updated_at,
            version_no=version_no,
            author=self.author_name(subject, identity),
            defaults=self._article_meta,
        )

    @staticmethod
    def author_name(subject: str, identity: BrowserIdentity | None) -> str | None:
        """A display name from the identity projection, or nothing at all.

        Only the identity projection can name a subject here; there is no
        corporate directory in this process. A caller whose projection names
        the article's author sees that name; every other reader -- anonymous
        included -- gets no author field rather than an opaque subject id.
        """
        if identity is None:
            return None
        principal = identity.principal
        if principal.subject != subject:
            return None
        return (principal.display_name or "").strip() or None

    def login_redirect(self, request: Request) -> RedirectResponse:
        """Send an anonymous browser to the identity app, remembering the page."""
        return RedirectResponse(
            self._login.location(
                self.request_path(request),
                origin=str(request.base_url),
            ),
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
            title=language.gettext("web.errors.refused"),
            language=language,
            identity=identity,
            status=status or WebErrorStatus.of(exc),
            code=code,
            message=self.error_message(language, code),
            detail=str(exc),
        )

    @staticmethod
    def error_message(language: i18n.WebLanguage, code: str) -> str:
        """The human text of a stable error code (never the code itself).

        Error text belongs to the component that defines the code: domain
        errors read the ``domain`` catalogue, CSRF and the fallback read
        ``web``.
        """
        domain = i18n.translations("domain", language.locale)
        if code == "csrf_invalid":
            return language.gettext("web.errors.csrf_invalid")
        if code == "document_not_found":
            return domain.gettext("domain.document.not_found")
        if code == "version_not_found":
            return domain.gettext("domain.version.not_found")
        if code == "draft_not_found":
            return domain.gettext("domain.draft.not_found")
        if code == "publication_not_found":
            return domain.gettext("domain.publication.not_found")
        if code == "stale_version":
            return domain.gettext("domain.draft.stale_base")
        if code == "revision_conflict":
            return domain.gettext("domain.document.revision_conflict")
        if code == "autosave_conflict":
            return domain.gettext("domain.draft.autosave_conflict")
        if code == "publication_state":
            return domain.gettext("domain.publication.state")
        if code == "publication_conflict":
            return domain.gettext("domain.publication.conflict")
        if code == "metadata_invalid":
            return domain.gettext("domain.metadata.invalid")
        if code == "suggestion_not_found":
            return domain.gettext("domain.suggestion.not_found")
        if code == "stale_suggestion":
            return domain.gettext("domain.suggestion.stale")
        if code == "suggestion_state":
            return domain.gettext("domain.suggestion.state")
        if code == "media_rejected":
            return domain.gettext("domain.media.rejected")
        if code == "media_too_large":
            return domain.gettext("domain.media.too_large")
        if code == "media_unavailable":
            return domain.gettext("domain.media.unavailable")
        if code == "media_not_found":
            return domain.gettext("domain.media.not_found")
        if code == "collection_not_found":
            return domain.gettext("domain.collection.not_found")
        if code == "collection_member_not_found":
            return domain.gettext("domain.collection.member_not_found")
        if code == "collection_slug_conflict":
            return domain.gettext("domain.collection.slug_conflict")
        if code == "duplicate_collection_member":
            return domain.gettext("domain.collection.duplicate_member")
        if code == "collection_role_conflict":
            return domain.gettext("domain.collection.role_conflict")
        if code == "collection_position":
            return domain.gettext("domain.collection.position")
        if code == "nested_collection":
            return domain.gettext("domain.collection.nested")
        if code == "unpinned_collection_member":
            return domain.gettext("domain.collection.unpinned_member")
        if code == "collection_member_limit":
            return domain.gettext("domain.collection.member_limit")
        if code == "collection_member":
            return domain.gettext("domain.collection.member")
        if code == "tag_not_found":
            return domain.gettext("domain.tag.not_found")
        if code == "tag_name_conflict":
            return domain.gettext("domain.tag.name_conflict")
        if code == "tag_state":
            return domain.gettext("domain.tag.state")
        if code == "tag_limit":
            return domain.gettext("domain.tag.limit")
        if code == "accessibility_gate":
            return domain.gettext("domain.accessibility.gate")
        if code == "accessibility_acknowledgement":
            return domain.gettext("domain.accessibility.acknowledgement")
        if code == "editing_session_not_found":
            return language.gettext("web.editor.session_gone")
        if code == "editing_session_closed":
            return language.gettext("web.editor.session_held")
        if code == "editing_session_superseded":
            return language.gettext("web.editor.session_held")
        if code == "editing_session_conflict":
            return language.gettext("web.editor.session_conflict")
        return language.gettext("web.errors.unexpected")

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
            title=language.gettext("web.errors.forbidden"),
            language=language,
            identity=identity,
            status=403,
            code="csrf_invalid",
            message=language.gettext("web.errors.csrf_invalid"),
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
        form = await request.form(max_fields=20_000)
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
        add(
            "/admin/permissions",
            self._permission_declaration,
            methods=["GET"],
            name="cms_web_permissions",
        )
        add(
            "/admin/tags",
            self._admin_tags,
            methods=["GET"],
            name="cms_web_admin_tags",
        )
        add(
            "/admin/tags",
            self._admin_tags_post,
            methods=["POST"],
            name="cms_web_admin_tags_post",
        )
        add(
            PermissionsCatalogue.MANIFEST_PATH,
            self._app_manifest,
            methods=["GET"],
            name="cms_web_manifest",
        )
        add("/documents", self._document_list, methods=["GET"], name="cms_web_documents")
        add("/sitemap.xml", self._sitemap, methods=["GET"], name="cms_web_sitemap")
        add("/search", self._search, methods=["GET"], name="cms_web_search")
        add(
            "/documents/{document_id}",
            self._document_read,
            methods=["GET"],
            name="cms_web_document",
        )
        add("/tags", self._tag_index, methods=["GET"], name="cms_web_tags")
        add(
            "/tags/autocomplete",
            self._tag_autocomplete,
            methods=["GET"],
            name="cms_web_tag_autocomplete",
        )
        add("/tags/{tag_ref}", self._tag_detail, methods=["GET"], name="cms_web_tag")
        add("/edit/{document_id}", self._editor, methods=["GET"], name="cms_web_editor")
        add(
            "/edit/{document_id}/session/begin",
            self._session_begin,
            methods=["POST"],
            name="cms_web_session_begin",
        )
        add(
            "/edit/{document_id}/session/{session_id}/takeover",
            self._session_takeover,
            methods=["POST"],
            name="cms_web_session_takeover",
        )
        add(
            "/edit/{document_id}/session/{session_id}/discard",
            self._session_discard,
            methods=["POST"],
            name="cms_web_session_discard",
        )
        add(
            "/edit/{document_id}/session/{session_id}/preview",
            self._session_preview,
            methods=["GET"],
            name="cms_web_session_preview",
        )
        add(
            "/edit/{document_id}/session-state",
            self._session_state,
            methods=["GET"],
            name="cms_web_session_state",
        )
        add(
            "/edit/{document_id}/assist",
            self._assist,
            methods=["POST"],
            name="cms_web_assist",
        )
        add(
            "/edit/{document_id}/turns/{turn_id}/events",
            self._turn_events,
            methods=["GET"],
            name="cms_web_turn_events",
        )
        add(
            "/edit/{document_id}/turns/{turn_id}/cancel",
            self._turn_cancel,
            methods=["POST"],
            name="cms_web_turn_cancel",
        )
        add(
            "/api/documents/{document_id}/narration",
            self._narration,
            methods=["GET"],
            name="cms_web_narration",
        )
        add(
            "/documents/{document_id}/print",
            self._print,
            methods=["GET"],
            name="cms_web_print",
        )
        add(
            "/api/documents/{document_id}/commands",
            self._commands,
            methods=["POST"],
            name="cms_web_commands",
        )
        add(
            "/edit/{document_id}/autosave",
            self._autosave,
            methods=["POST"],
            name="cms_web_autosave",
        )
        add("/edit/{document_id}/save", self._save, methods=["POST"], name="cms_web_save")
        add(
            "/edit/{document_id}/tags",
            self._edit_tags,
            methods=["POST"],
            name="cms_web_edit_tags",
        )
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
        add(
            "/documents/{document_id}/feed",
            self._document_feed,
            methods=["GET"],
            name="cms_web_document_feed",
        )
        add("/feed", self._site_feed, methods=["GET"], name="cms_web_feed")
        add(
            "/collections/{collection_id}/feed",
            self._collection_feed,
            methods=["GET"],
            name="cms_web_collection_feed",
        )
        add("/collections", self._collection_list, methods=["GET"], name="cms_web_collections")
        add(
            "/collections/{collection_id}",
            self._collection_detail,
            methods=["GET"],
            name="cms_web_collection",
        )
        add(
            "/collections/{collection_id}/compilation",
            self._compilation,
            methods=["GET"],
            name="cms_web_compilation",
        )
        add(
            "/collections/{collection_id}/visibility",
            self._collection_visibility,
            methods=["POST"],
            name="cms_web_collection_visibility",
        )
        add(
            "/collections/{collection_id}/members",
            self._add_member,
            methods=["POST"],
            name="cms_web_collection_member_add",
        )
        add(
            "/collections/{collection_id}/members/{document_id}/remove",
            self._remove_member,
            methods=["POST"],
            name="cms_web_collection_member_remove",
        )
        add(
            "/collections/{collection_id}/members/{document_id}/move",
            self._move_member,
            methods=["POST"],
            name="cms_web_collection_member_move",
        )
        add(
            "/collections/{collection_id}/members/{document_id}/role",
            self._set_member_role,
            methods=["POST"],
            name="cms_web_collection_member_role",
        )
        add(
            "/collections/{collection_id}/members/{document_id}/pin",
            self._pin_member,
            methods=["POST"],
            name="cms_web_collection_member_pin",
        )
        add(
            "/collections/{collection_id}/members/{document_id}/exclude",
            self._exclude_member,
            methods=["POST"],
            name="cms_web_collection_member_exclude",
        )

    async def _root(self, request: Request) -> Response:
        """The site root: a bound home page, else the document list."""
        language = self.language(request)
        identity = await self.identity(request)
        principal = identity.principal if identity is not None else None
        try:
            route = await self._pages.home_route(language.locale)
        except ValueError:
            route = None
        if route is None:
            if identity is None:
                return self.login_redirect(request)
            return self.redirect("/documents")
        try:
            page = await self._pages.read(route.document_id, principal)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity, status=404)
        listings = await self.listings_for(page.version.blocks, principal)
        canonical = self._container.site.url(f"documents/{page.document.id}")
        blocks_html = self.numbered_renderer(
            page.version.blocks,
            page.media_urls,
            page.document.language,
            listings=listings,
            transcript_label=language.gettext("web.blocks.transcript"),
        ).render_blocks(page.version.blocks)
        if page.document.kind == "page":
            return self.render(
                "page.html",
                request,
                title=page.document.title,
                language=language,
                identity=identity,
                page=page,
                canonical=canonical,
                blocks_html=blocks_html,
            )
        return self.render(
            "document.html",
            request,
            title=page.document.title,
            language=language,
            identity=identity,
            page=page,
            canonical=canonical,
            structured_data=self.structured_data(page, canonical),
            article_direction=i18n.text_direction(page.document.language),
            collections=await self.collections_for(page.document.id),
            article_meta=self.meta_of(
                blocks=page.version.blocks,
                updated_at=page.version.created_at,
                version_no=page.version.version_no,
                subject=page.version.created_by,
                identity=identity,
            ),
            blocks_html=blocks_html,
        )

    async def _sitemap(self, request: Request) -> Response:
        """The public sitemap: published articles and public tag archives."""
        identity = await self.identity(request)
        body = await self._pages.sitemap(identity.principal if identity is not None else None)
        return Response(content=body, media_type="application/xml")

    async def _locale(self, request: Request) -> Response:
        """Remember the chosen language and return to a safe local page."""
        requested = request.query_params.get("lang")
        target = request.query_params.get("next") or "/documents"
        policy = i18n.Locales.policy()
        matched = policy.match(requested)
        response = RedirectResponse(self.safe_next(target), status_code=303)
        if matched is not None:
            response.set_cookie(
                self._container.settings.locale_cookie,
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
            documents = await self._pages.documents_page(
                identity.principal,
                tag=request.query_params.get("tag") or None,
            )
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.render(
            "documents.html",
            request,
            title=language.gettext("web.nav.documents"),
            language=language,
            identity=identity,
            page=documents.page,
            tag_filter=documents.tag,
            filter_name=documents.filter_name,
        )

    async def _search(self, request: Request) -> Response:
        """The search console: a typed query in, the same service as MCP out.

        Every parameter is read by :class:`SearchPageQuery`; a value outside
        its vocabulary is answered with the readable 422 page. The search runs
        as the signed-in reader, so the audience predicate stays the server's.
        """
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        try:
            query = SearchPageQuery.from_query(dict(request.query_params))
        except (ValidationError, ValueError):
            return self.invalid_search_page(request, language, identity)
        try:
            page = await self._pages.search_page(identity.principal, query)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.render(
            "search.html",
            request,
            title=language.gettext("web.search.title"),
            language=language,
            identity=identity,
            page=page,
            answer=self.answer_block(page, language),
            error=self.search_error(language, page),
            modes=(SearchMode.LEXICAL, SearchMode.HYBRID),
            statuses=tuple(DocumentStatus),
            block_types=tuple(BlockKind),
            sorts=tuple(SearchSort),
            limits=SearchPageQuery.LIMITS,
        )

    def answer_block(
        self,
        page: WebSearchPage,
        language: i18n.WebLanguage,
    ) -> SearchAnswerBlock | None:
        """The answer card of one console page, when the envelope carries one."""
        result = page.result
        if result is None or result.answer is None:
            return None
        return SearchAnswerBlock.of(result.answer, result.items, self._links, language)

    @staticmethod
    def search_error(language: i18n.WebLanguage, page: WebSearchPage) -> str | None:
        """The readable text of the page's message key, if it carries one.

        The key-to-text mapping is explicit here, not a dynamic lookup: every
        message the console can show is a literal catalogued gettext call.
        """
        if page.error == WebSearchPage.TAG_UNKNOWN:
            return language.gettext("web.search.tag_unknown") % {"name": page.query.tag or ""}
        return None

    async def _tag_index(self, request: Request) -> Response:
        """The tag index: every entry the viewer's audience can count."""
        language = self.language(request)
        identity = await self.identity(request)
        try:
            tags = await self._pages.tags_page(identity.principal if identity is not None else None)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.render(
            "tags.html",
            request,
            title=language.gettext("web.tags.index_title"),
            language=language,
            identity=identity,
            tags=tags,
        )

    async def _tag_detail(self, request: Request, tag_ref: str) -> Response:
        """One tag page: admitted documents, newest first, paginated."""
        language = self.language(request)
        identity = await self.identity(request)
        page_number = self.page_number(request)
        try:
            page = await self._pages.tag_page_by_ref(
                tag_ref,
                identity.principal if identity is not None else None,
                page=page_number,
            )
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity, status=404)
        return self.render(
            "tag.html",
            request,
            title=page.tag.name,
            language=language,
            identity=identity,
            page=page,
            canonical=self._container.site.url(f"tags/{page.tag.slug}"),
        )

    async def _tag_autocomplete(self, request: Request) -> Response:
        """The editor's prefix suggestions: one small, bounded JSON list."""
        language = self.language(request)
        identity = await self.identity(request)
        query = (request.query_params.get("q") or "").strip()
        try:
            listing = await self._pages.autocomplete(
                query,
                identity.principal if identity is not None else None,
            )
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return JSONResponse(
            {"items": [{"id": str(item.id), "name": item.name} for item in listing.items]}
        )

    @staticmethod
    def page_number(request: Request) -> int:
        """The 1-based page of a listing address, refusing a non-positive one."""
        raw = request.query_params.get("page") or "1"
        try:
            number = int(raw)
        except ValueError:
            return 1
        return number if number >= 1 else 1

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
        listings = await self.listings_for(
            page.version.blocks,
            identity.principal if identity is not None else None,
        )
        canonical = self._container.site.url(f"documents/{page.document.id}")
        blocks_html = self.numbered_renderer(
            page.version.blocks,
            page.media_urls,
            page.document.language,
            listings=listings,
            transcript_label=language.gettext("web.blocks.transcript"),
        ).render_blocks(page.version.blocks)
        if page.document.kind == "page":
            return self.render(
                "page.html",
                request,
                title=page.document.title,
                language=language,
                identity=identity,
                page=page,
                canonical=canonical,
                blocks_html=blocks_html,
            )
        return self.render(
            "document.html",
            request,
            title=page.document.title,
            language=language,
            identity=identity,
            page=page,
            canonical=canonical,
            structured_data=self.structured_data(page, canonical),
            article_direction=i18n.text_direction(page.document.language),
            collections=await self.collections_for(page.document.id),
            article_meta=self.meta_of(
                blocks=page.version.blocks,
                updated_at=page.version.created_at,
                version_no=page.version.version_no,
                subject=page.version.created_by,
                identity=identity,
            ),
            blocks_html=blocks_html,
        )

    async def listings_for(
        self,
        blocks: BlockList,
        principal: Principal | None,
    ) -> dict[str, Sequence[ListingEntry]]:
        """Resolve every listing block of one version for the caller's audience."""
        viewer = (
            self._pages.viewer(principal)
            if principal is not None
            else Viewer(subject=WebPagesController.PUBLIC_READER)
        )
        resolved: dict[str, Sequence[ListingEntry]] = {}
        for block in blocks.walk():
            if not isinstance(block, ListingBlock):
                continue
            try:
                resolved[str(block.id)] = await self.resolve_listing(block, viewer, principal)
            except CmsError:
                resolved[str(block.id)] = ()
        return resolved

    async def resolve_listing(
        self,
        block: ListingBlock,
        viewer: Viewer,
        principal: Principal | None,
    ) -> tuple[ListingEntry, ...]:
        """The admitted rows of one listing, newest or by title."""
        spec = block.spec
        entries: list[ListingEntry] = []
        if spec.source is ListingSource.ARTICLES:
            if spec.tag_id is not None:
                page = await self._container.services.tags.page(
                    spec.tag_id, viewer=viewer, page=1, limit=spec.limit
                )
                entries = [
                    ListingEntry(
                        title=document.title,
                        url=self._links.url(f"/documents/{document.id}"),
                        summary=document.summary,
                    )
                    for document in page.documents
                ]
            else:
                listing = await self._container.services.documents.list_items(
                    DocumentListInput(collection_id=spec.collection_id, limit=spec.limit),
                    viewer=viewer,
                )
                entries = [
                    ListingEntry(
                        title=item.title,
                        url=self._links.url(f"/documents/{item.id}"),
                        summary=item.summary,
                    )
                    for item in listing.items
                ]
        elif spec.source is ListingSource.COLLECTIONS:
            listing = await self._container.services.collections.list_items(
                CollectionListInput(limit=spec.limit),
                viewer=viewer,
            )
            entries = [
                ListingEntry(
                    title=item.name,
                    url=self._links.url(f"/collections/{item.id}"),
                    summary=item.description,
                )
                for item in listing.items
            ]
        else:
            listing = await self._container.services.tags.list(
                TagListInput(limit=spec.limit, include_empty=False),
                viewer=viewer,
            )
            entries = [
                ListingEntry(
                    title=item.name,
                    url=self._links.url(f"/tags/{item.slug}"),
                )
                for item in listing.items
                if not item.is_internal
            ]
        if spec.sort is ListingSort.TITLE:
            entries.sort(key=lambda entry: entry.title.casefold())
        return tuple(entries)

    @classmethod
    def landing_html(
        cls,
        page: WebDocumentPage,
        language: i18n.WebLanguage,
        listings: Mapping[str, Sequence[ListingEntry]] | None = None,
    ) -> str:
        """Render a collection landing document's chosen version as blocks."""
        return cls.numbered_renderer(
            page.version.blocks,
            page.media_urls,
            page.document.language,
            listings=listings,
            transcript_label=language.gettext("web.blocks.transcript"),
        ).render_blocks(page.version.blocks)

    @staticmethod
    def numbering(blocks: BlockList) -> tuple[NumberingPlan, ReferenceResolution]:
        """The two-pass numbering plan of a document and its reference map.

        Numbers are a display-time projection: stored blocks carry only names,
        so the same content can number locally or across a collection. Both
        passes read the depth-first flat view of the tree, so a heading or a
        figure inside a container is numbered in document order exactly like a
        top-level one.
        """
        sequence = tuple(blocks.walk())
        plan = NumberingPlan.build(sequence, scope=NumberingScope.DOCUMENT)
        return plan, ReferenceResolution.resolve(sequence, plan)

    @classmethod
    def numbered_renderer(
        cls,
        blocks: BlockList,
        media_urls: Mapping[str, str],
        language: str | None = None,
        *,
        listings: Mapping[str, Sequence[ListingEntry]] | None = None,
        transcript_label: str = "Transcript",
    ) -> BlockRenderer:
        """The HTML renderer with this document's numbering, references and wording.

        ``language`` is the *article* language, not the interface catalogue:
        a Chinese article says "图 3" while its page shell may be English. It
        also decides which per-block ``lang`` attributes are redundant.
        """
        plan, references = cls.numbering(blocks)
        return BlockRenderer(
            media_urls,
            listings=listings,
            numbering=plan,
            references=references,
            labels=NumberLabels(language),
            article_language=language,
            transcript_label=transcript_label,
        )

    @staticmethod
    def structured_data(page: Any, canonical: str) -> dict[str, Any]:
        """The schema.org Article projection of a public reading page."""
        published = page.publication.published_at if page.publication else page.version.created_at
        data: dict[str, Any] = {
            "@context": "https://schema.org",
            "@type": "Article",
            "headline": page.document.title,
            "datePublished": published.isoformat(),
            "dateModified": page.version.created_at.isoformat(),
            "inLanguage": page.document.language,
            "url": canonical,
            "author": {"@type": "Person", "name": page.version.created_by},
        }
        tags = tuple(getattr(page, "tags", ()))
        if tags:
            data["keywords"] = [tag.name for tag in tags]
        return data

    async def _editor(self, request: Request, document_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        raw_session = request.query_params.get("session") or ""
        try:
            session_id = UUID(raw_session) if raw_session else None
        except ValueError:
            return await self._editor_session_page(
                request,
                await self._pages.editor(document_id, identity.principal),
                identity,
                language,
                notice=language.gettext("web.editor.session_gone"),
            )
        try:
            page = await self._pages.editor(document_id, identity.principal, session_id=session_id)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        notice = self.notice(language, request)
        if session_id is None:
            open_sessions = [item for item in page.sessions if item.is_open]
            stale_sessions = [item for item in page.sessions if item.status.value == "stale"]
            if not open_sessions and not stale_sessions:
                # The first browser on a document starts its session here. The
                # page is rendered directly (a GET must not redirect a client
                # that does not follow redirects), and the cookie carries the
                # holder secret for every later write.
                issued = await self._pages.begin_editing(
                    document_id,
                    identity.principal,
                    base_version_id=None,
                    client=self._editor_client(request),
                )
                entries = EditorSessionsCookie.with_secret(
                    self._session_cookie(request), issued.session.id, issued.secret
                )
                page = await self._pages.editor(
                    document_id, identity.principal, session_id=issued.session.id
                )
                response = await self._editor_page(
                    request,
                    page,
                    identity,
                    language,
                    notice=notice,
                    tab=request.query_params.get("tab", "chat"),
                    selected_id=request.query_params.get("block") or None,
                )
                return self._set_session_cookie(response, entries, request)
            if not open_sessions:
                # A stale copy is still worth showing: it can be previewed and
                # discarded, and the page offers a new session from the new head.
                return await self._editor_session_page(
                    request,
                    page,
                    identity,
                    language,
                    notice=language.gettext("web.editor.session_stale_hint"),
                )
            open_session = open_sessions[0]
            secret = EditorSessionsCookie.secret(self._session_cookie(request), open_session.id)
            if secret:
                try:
                    await self._pages.verify_editing(open_session.id, secret)
                except CmsError:
                    secret = None
            if not secret:
                return await self._editor_session_page(
                    request,
                    page,
                    identity,
                    language,
                    notice=language.gettext("web.editor.session_held"),
                )
            page = await self._pages.editor(
                document_id, identity.principal, session_id=open_session.id
            )
            return await self._editor_page(
                request,
                page,
                identity,
                language,
                notice=notice,
                tab=request.query_params.get("tab", "chat"),
                selected_id=request.query_params.get("block") or None,
            )
        session = page.session
        if session is None:
            return await self._editor_session_page(
                request,
                page,
                identity,
                language,
                notice=language.gettext("web.editor.session_gone"),
            )
        if not session.is_open:
            return await self._editor_session_page(
                request,
                page,
                identity,
                language,
                notice=self._session_status_notice(language, session),
            )
        secret = EditorSessionsCookie.secret(self._session_cookie(request), session.id)
        if not secret:
            return await self._editor_session_page(
                request,
                page,
                identity,
                language,
                notice=language.gettext("web.editor.session_held"),
            )
        try:
            await self._pages.verify_editing(session.id, secret)
        except CmsError:
            return await self._editor_session_page(
                request,
                page,
                identity,
                language,
                notice=language.gettext("web.editor.session_held"),
            )
        return await self._editor_page(
            request,
            page,
            identity,
            language,
            notice=notice,
            tab=request.query_params.get("tab", "chat"),
            selected_id=request.query_params.get("block") or None,
        )

    EDITOR_TABS: tuple[str, ...] = ("chat", "inspector", "meta", "a11y", "history")

    #: Sessions the picker lists before collapsing the rest into history.
    SESSION_HISTORY_LIMIT = 10

    @staticmethod
    def _session_status_notice(language: i18n.WebLanguage, session: object) -> str:
        """The notice a closed session earns on the picker."""
        status = getattr(getattr(session, "status", None), "value", "")
        if status == "stale":
            return language.gettext("web.editor.session_stale_hint")
        return language.gettext("web.editor.session_gone")

    @staticmethod
    def _creator_label(session: Any, identity: BrowserIdentity, language: i18n.WebLanguage) -> str:
        """The creator as this page may name them: never a raw subject id."""
        principal = identity.principal
        if principal.subject == session.created_by:
            return (principal.display_name or "").strip() or language.gettext(
                "web.editor.session_creator_you"
            )
        return language.gettext("web.editor.session_creator_other")

    @staticmethod
    def _idle_label(
        session: Any,
        now: Any,
        language: i18n.WebLanguage,
        idle_after: Any,
    ) -> str | None:
        """The idle badge for an open session, or nothing below the threshold."""
        idle = session.idle_for(now, idle_after)
        if idle is None:
            return None
        hours = max(1, int(idle.total_seconds() // 3600))
        return language.gettext("web.editor.session_idle") % {"hours": hours}

    def _session_cookie(self, request: Request) -> str | None:
        return request.cookies.get(EditorSessionsCookie.NAME)

    def _set_session_cookie(
        self,
        response: Response,
        entries: dict[str, str],
        request: Request,
    ) -> Response:
        """Persist the per-browser holder secrets; never readable by scripts."""
        response.set_cookie(
            EditorSessionsCookie.NAME,
            EditorSessionsCookie.render(entries),
            max_age=30 * 24 * 60 * 60,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
            path=self._links.base_path or "/",
        )
        return response

    @staticmethod
    def _editor_client(request: Request, label: str | None = None) -> SessionClient:
        """The client metadata a session records: recognition, never identity."""
        user_agent = request.headers.get("user-agent")
        forwarded = request.headers.get("x-forwarded-for", "")
        address = (
            forwarded.split(",")[0].strip()
            if forwarded
            else (request.client.host if request.client else None)
        )
        return SessionClient(
            label=label or SessionClient.short_name(user_agent),
            user_agent=user_agent,
            ip=address,
        )

    async def _session_preview(
        self, request: Request, document_id: UUID, session_id: UUID
    ) -> Response:
        """A read-only view of another session's autosaved working copy."""
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        try:
            copy = await self._pages.working_copy(document_id, identity.principal, session_id)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        if copy is None:
            fallback = await self._pages.editor(document_id, identity.principal)
            return await self._editor_session_page(
                request,
                fallback,
                identity,
                language,
                notice=language.gettext("web.editor.session_gone"),
            )
        session = copy.session
        if session.is_open:
            secret = EditorSessionsCookie.secret(self._session_cookie(request), session.id)
            if secret:
                try:
                    await self._pages.verify_editing(session.id, secret)
                except CmsError:
                    pass
                else:
                    return self.redirect(f"/edit/{document_id}", session=str(session.id))
        listings = await self.listings_for(copy.blocks, identity.principal)
        blocks_html = self.numbered_renderer(
            copy.blocks,
            copy.media_urls,
            copy.document.language,
            listings=listings,
            transcript_label=language.gettext("web.blocks.transcript"),
        ).render_blocks(copy.blocks)
        return self.render(
            "working_copy.html",
            request,
            title=language.gettext("web.editor.session_preview_title")
            % {"title": copy.document.title},
            language=language,
            identity=identity,
            csrf=self.csrf_token(identity),
            page=copy,
            session=session,
            stale=not session.is_open,
            blocks_html=blocks_html,
            article_direction=i18n.text_direction(copy.document.language),
            creator=self._creator_label(session, identity, language),
            idle=(
                self._idle_label(
                    session,
                    self._pages.session_now(),
                    language,
                    self._pages.session_idle_after(),
                )
                if session.is_open
                else None
            ),
            back_url=self._links.url(f"/edit/{document_id}"),
        )

    async def _editor_session_page(
        self,
        request: Request,
        page: Any,
        identity: BrowserIdentity,
        language: i18n.WebLanguage,
        *,
        notice: str | None = None,
        error: str | None = None,
        status: int = 200,
    ) -> HTMLResponse:
        """The session picker: list, begin, take over or discard."""
        entries = EditorSessionsCookie.parse(self._session_cookie(request))
        held: set[UUID] = set()
        for session in page.sessions:
            if session.is_open:
                state = await self._pages.editing_state(session.id, entries.get(str(session.id)))
                if state.is_holder:
                    held.add(session.id)
        now = self._pages.session_now()
        idle_after = self._pages.session_idle_after()
        idle: dict[UUID, str] = {}
        creators: dict[UUID, str] = {}
        for session in page.sessions:
            label = self._idle_label(session, now, language, idle_after)
            if label is not None:
                idle[session.id] = label
            creators[session.id] = self._creator_label(session, identity, language)
        return self.render(
            "session.html",
            request,
            title=language.gettext("web.editor.session_title") % {"title": page.document.title},
            language=language,
            identity=identity,
            status=status,
            csrf=self.csrf_token(identity),
            page=page,
            sessions=page.sessions,
            recent_sessions=page.sessions[: self.SESSION_HISTORY_LIMIT],
            older_sessions=page.sessions[self.SESSION_HISTORY_LIMIT :],
            held_ids=held,
            idle_labels=idle,
            creators=creators,
            notice=notice,
            error=error,
        )

    async def _session_begin(self, request: Request, document_id: UUID) -> Response:
        """Open this browser's editing session and remember its secret."""
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            base = FormValues.one(values, "base_version_id")
            issued = await self._pages.begin_editing(
                document_id,
                identity.principal,
                base_version_id=UUID(base) if base else None,
                client=self._editor_client(request),
            )
        except (ValueError, CmsError) as exc:
            page = await self._pages.editor(document_id, identity.principal)
            return await self._editor_session_page(
                request,
                page,
                identity,
                language,
                error=self.error_message(
                    language,
                    WebErrorStatus.code(exc) if isinstance(exc, CmsError) else "invalid_form",
                ),
                status=WebErrorStatus.of(exc) if isinstance(exc, CmsError) else 422,
            )
        entries = EditorSessionsCookie.with_secret(
            self._session_cookie(request), issued.session.id, issued.secret
        )
        response = self.redirect(f"/edit/{document_id}", session=str(issued.session.id))
        return self._set_session_cookie(response, entries, request)

    async def _session_takeover(
        self, request: Request, document_id: UUID, session_id: UUID
    ) -> Response:
        """Take the session over; the previous holder loses the write right."""
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            issued = await self._pages.take_over_editing(
                session_id,
                identity.principal,
                client=self._editor_client(request),
            )
        except CmsError as exc:
            page = await self._pages.editor(document_id, identity.principal)
            return await self._editor_session_page(
                request,
                page,
                identity,
                language,
                error=self.error_message(language, WebErrorStatus.code(exc)),
                status=WebErrorStatus.of(exc),
            )
        entries = EditorSessionsCookie.with_secret(
            self._session_cookie(request), issued.session.id, issued.secret
        )
        response = self.redirect(f"/edit/{document_id}", session=str(issued.session.id))
        return self._set_session_cookie(response, entries, request)

    async def _session_discard(
        self, request: Request, document_id: UUID, session_id: UUID
    ) -> Response:
        """Abandon the working copy; the session row stays as history."""
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            await self._pages.discard_editing(
                session_id,
                identity.principal,
                client=self._editor_client(request),
            )
        except CmsError as exc:
            page = await self._pages.editor(document_id, identity.principal)
            return await self._editor_session_page(
                request,
                page,
                identity,
                language,
                error=self.error_message(language, WebErrorStatus.code(exc)),
                status=WebErrorStatus.of(exc),
            )
        entries = EditorSessionsCookie.without(self._session_cookie(request), session_id)
        response = self.redirect(f"/edit/{document_id}")
        return self._set_session_cookie(response, entries, request)

    async def _session_state(self, request: Request, document_id: UUID) -> Response:
        """JSON for the editor's focus check: am I still the holder?"""
        identity = await self.identity(request)
        raw = request.query_params.get("session") or ""
        try:
            session_id = UUID(raw)
        except ValueError:
            return JSONResponse({"status": "missing", "is_holder": False}, status_code=400)
        if identity is None:
            return JSONResponse({"status": "missing", "is_holder": False}, status_code=401)
        entries = EditorSessionsCookie.parse(self._session_cookie(request))
        state = await self._pages.editing_state(session_id, entries.get(str(session_id)))
        return JSONResponse(state.model_dump(mode="json"))

    @staticmethod
    def canvas_block(block: Block) -> Block:
        """One block alone for the canvas.

        A container renders only its own shell there: its children are their
        own indented rows, so including them in the view would duplicate them.
        """
        if isinstance(block, GroupBlock):
            return block.model_copy(update={"blocks": ()})
        return block

    async def _editor_page(
        self,
        request: Request,
        page: WebEditorPage,
        identity: BrowserIdentity,
        language: i18n.WebLanguage,
        *,
        notice: str | None = None,
        error: str | None = None,
        status: int = 200,
        assist: WebAssistPage | None = None,
        tab: str = "chat",
        selected_id: str | None = None,
    ) -> HTMLResponse:
        rows = EditorRow.rows(page.blocks, page.media_urls)
        selected = next((row for row in rows if row.id == selected_id), rows[0] if rows else None)
        plan, references = self.numbering(page.blocks)
        renderer = BlockRenderer(
            page.media_urls,
            numbering=plan,
            references=references,
            article_language=page.document.language,
            transcript_label=language.gettext("web.blocks.transcript"),
        )
        block_views = {
            block.id: renderer.render_blocks(BlockList(root=(self.canvas_block(block),)))
            for block in page.blocks.walk()
        }
        # The canvas may show a resolved reference's display number instead
        # of its target; this map lets the browser recover the authored
        # target from the anchor it rendered.
        reference_targets = {
            entry.block_id: target for target, entry in references.resolved.items()
        }
        csrf = self.csrf_token(identity)
        copilot_parts: tuple[UIPart, ...] = ()
        if assist is not None:
            copilot_parts = CopilotUIParts(
                labels=CopilotUILabels.from_language(language),
                base_path=self._links.base_path,
                document_id=page.document.id,
                expected_revision=page.document.revision,
                csrf_token=csrf[0],
            ).panel(assist.events)
        return self.render(
            "editor.html",
            request,
            title=language.gettext("web.editor.title") % {"title": page.document.title},
            language=language,
            identity=identity,
            status=status,
            csrf=csrf,
            conflict=error is not None and status == 409,
            page=page,
            rows=rows,
            block_views=block_views,
            reference_targets=reference_targets,
            palette=PaletteEntry.entries(),
            positions=range(len(rows) + 1),
            notice=notice,
            error=error,
            outline=OutlineEntry.entries(rows),
            stats=EditorStats.of(rows),
            selected=selected,
            active_tab=tab if tab in self.EDITOR_TABS else "chat",
            assist=assist,
            copilot_parts=copilot_parts,
            copilot_context=CopilotContextView.of(
                CopilotContext.of(page.document, page.blocks, title=page.title)
            ),
            collections=await self.collections_for(page.document.id),
        )

    async def _assist(self, request: Request, document_id: UUID) -> Response:
        """One copilot turn from the composer; the editor is re-rendered."""
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > AssistForm.MAX_BODY:
            return self.render(
                "error.html",
                request,
                title=language.gettext("web.errors.refused"),
                language=language,
                identity=identity,
                status=413,
                code="invalid_form",
                message=language.gettext("web.errors.invalid_form"),
                detail="",
            )
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = AssistForm.from_values(
                {key: value for key, value in values.items() if key != "csrf_token"}
            )
        except (ValidationError, ValueError):
            try:
                page = await self._pages.editor(document_id, identity.principal)
            except CmsError as exc:
                return self.error_page(request, exc, language=language, identity=identity)
            return await self._editor_page(
                request,
                page,
                identity,
                language,
                error=language.gettext("web.assist.invalid"),
                status=422,
            )
        try:
            assist = await self._pages.assist(
                document_id,
                identity.principal,
                form,
                wait=not self.wants_json(request),
            )
        except ToolAuthorizationError:
            try:
                page = await self._pages.editor(document_id, identity.principal)
            except CmsError as exc:
                return self.error_page(request, exc, language=language, identity=identity)
            return await self._editor_page(
                request,
                page,
                identity,
                language,
                error=language.gettext("web.assist.refused"),
                status=403,
            )
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        if self.wants_json(request):
            return JSONResponse(
                AssistStream.of(assist, self._links).model_dump(mode="json"),
                status_code=202 if assist.outcome is AssistOutcome.PENDING else 200,
            )
        return await self._editor_page(
            request,
            assist.editor,
            identity,
            language,
            assist=assist,
        )

    @staticmethod
    def wants_json(request: Request) -> bool:
        """Whether the caller asked for the streaming handoff instead of a page."""
        accept = request.headers.get("accept", "")
        return (
            "application/json" in accept
            or request.headers.get("x-requested-with") == "XMLHttpRequest"
        )

    async def _turn_events(
        self,
        request: Request,
        document_id: UUID,
        turn_id: UUID,
    ) -> Response:
        """Replay and tail one owned turn's stored events as Server-Sent Events.

        The resume point is the ``Last-Event-ID`` a reconnecting ``EventSource``
        sends by itself (or the ``last_event_id`` query for a recreated one).
        Access is decided before the stream starts, so a missing or foreign
        turn is an ordinary 404 page, not a half-open stream.
        """
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        try:
            feed = await self._pages.turn_feed(
                document_id,
                identity.principal,
                turn_id,
                after_seq=TurnStreamCursor.of(request).after_seq,
            )
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return StreamingResponse(
            self._sse(feed),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )

    async def _sse(self, feed: TurnFeed) -> AsyncIterator[str]:
        """Frame one turn feed as SSE: event ids, data, heartbeats and the end.

        Every subscriber runs its own generator over its own feed, so one slow
        or disconnected reader cannot consume another's events: the hub only
        wakes, and each reader advances its own ``Last-Event-ID``.
        """
        async for item in feed.items():
            if item.kind is TurnFeedKind.HEARTBEAT:
                yield ": keep-alive\n\n"
            elif item.kind is TurnFeedKind.EVENT and item.event is not None:
                payload = json.dumps(
                    item.event.event,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                yield f"id: {item.event.seq}\ndata: {payload}\n\n"
            else:
                state = item.state.value if item.state is not None else "interrupted"
                yield f"event: done\ndata: {json.dumps({'state': state})}\n\n"

    async def _turn_cancel(
        self,
        request: Request,
        document_id: UUID,
        turn_id: UUID,
    ) -> Response:
        """The stop button: cancel one owned turn, keeping its stored events."""
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            record = await self._pages.cancel_turn(document_id, identity.principal, turn_id)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        view = TurnCancelView.of(
            turn_id,
            record.state.value if record is not None else None,
        )
        return JSONResponse(view.model_dump(mode="json"))

    @staticmethod
    def notice(language: i18n.WebLanguage, request: Request) -> str | None:
        """The flash message a post/redirect/get round trip carries."""
        if request.query_params.get("autosaved"):
            return language.gettext("web.notices.working_copy_autosaved")
        if request.query_params.get("media"):
            return language.gettext("web.notices.media_inserted")
        if request.query_params.get("saved"):
            return language.gettext("web.notices.version_saved")
        if request.query_params.get("published"):
            return language.gettext("web.notices.publication_moved")
        if request.query_params.get("unpublished"):
            return language.gettext("web.notices.publication_deactivated")
        if request.query_params.get("restored"):
            return language.gettext("web.notices.version_restored")
        if request.query_params.get("accepted"):
            return language.gettext("web.notices.suggestion_accepted")
        if request.query_params.get("rejected"):
            return language.gettext("web.notices.suggestion_rejected")
        if request.query_params.get("shared"):
            return language.gettext("web.notices.sharing_updated")
        if request.query_params.get("member_added"):
            return language.gettext("web.notices.member_added")
        if request.query_params.get("member_removed"):
            return language.gettext("web.notices.member_removed")
        if request.query_params.get("member_moved"):
            return language.gettext("web.notices.member_moved")
        if request.query_params.get("role_changed"):
            return language.gettext("web.notices.role_changed")
        if request.query_params.get("version_pinned"):
            return language.gettext("web.notices.version_pinned")
        if request.query_params.get("version_unpinned"):
            return language.gettext("web.notices.version_unpinned")
        if request.query_params.get("exclusion_changed"):
            return language.gettext("web.notices.exclusion_changed")
        if request.query_params.get("tags_changed"):
            return language.gettext("web.notices.tags_changed")
        if request.query_params.get("visibility_changed"):
            return language.gettext("web.notices.collection_visibility_changed")
        return None

    async def _commands(self, request: Request, document_id: UUID) -> Response:
        identity = await self.identity(request)
        if identity is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        try:
            payload = CommandBatchInput.model_validate(
                {**(await request.json()), "document_id": document_id}
            )
        except (ValueError, ValidationError):
            return JSONResponse({"error": "invalid_batch"}, status_code=422)
        try:
            result = await self._pages.apply_commands(document_id, identity.principal, payload)
        except RevisionConflictError as exc:
            return JSONResponse(
                {"error": "stale_revision", "base": exc.base_revision, "revision": exc.revision},
                status_code=409,
            )
        except PolicyDeniedError as exc:
            return JSONResponse({"error": "policy_denied", "detail": str(exc)}, status_code=403)
        except (UnknownBlockError, UnsupportedCommandError) as exc:
            return JSONResponse({"error": "invalid_command", "detail": str(exc)}, status_code=422)
        except CmsError as exc:
            return JSONResponse({"error": "refused", "detail": str(exc)}, status_code=422)
        return JSONResponse(result.as_dict())

    async def _narration(self, request: Request, document_id: UUID) -> Response:
        """The spoken plan of the working copy, as typed JSON."""
        identity = await self.identity(request)
        if identity is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        try:
            view = await self._pages.narration(document_id, identity.principal)
        except CmsError as exc:
            return JSONResponse({"error": "refused", "detail": str(exc)}, status_code=404)
        return JSONResponse(view.model_dump(mode="json"))

    async def _print(self, request: Request, document_id: UUID) -> Response:
        """A standalone, print-styled projection of the working copy.

        The page is what a browser prints to PDF: it carries the article's own
        rendering and a page stylesheet, never the editor's chrome, so the
        export cannot drift from what a reader sees.
        """
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        try:
            page = await self._pages.editor(document_id, identity.principal)
        except CmsError as exc:
            return self.render(
                "error.html",
                request,
                title=language.gettext("web.errors.refused"),
                language=language,
                identity=identity,
                status=404,
                code="refused",
                message=language.gettext("web.errors.refused"),
                detail=str(exc),
            )
        plan, references = self.numbering(page.blocks)
        renderer = BlockRenderer(
            page.media_urls,
            numbering=plan,
            references=references,
            article_language=page.document.language,
            transcript_label=language.gettext("web.blocks.transcript"),
        )
        return self.render(
            "print.html",
            request,
            title=page.document.title,
            language=language,
            identity=identity,
            document=page.document,
            blocks=renderer.render_blocks(page.blocks),
            print_label=language.gettext("web.editor.export_pdf"),
        )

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
            holder = (
                EditorSessionsCookie.secret(self._session_cookie(request), form.session_id)
                if form.session_id is not None
                else None
            )
            await self._pages.autosave(
                document_id,
                identity.principal,
                form,
                session_id=form.session_id,
                holder_secret=holder,
            )
        except (ValidationError, ValueError):
            return self.render(
                "error.html",
                request,
                title=language.gettext("web.errors.refused"),
                language=language,
                identity=identity,
                status=422,
                code="invalid_form",
                message=language.gettext("web.errors.invalid_form"),
                detail="",
            )
        except CmsError as exc:
            raw_session = FormValues.one(values, "session_id")
            try:
                session_id = UUID(raw_session) if raw_session else None
            except ValueError:
                session_id = None
            page = await self._pages.editor(document_id, identity.principal, session_id=session_id)
            return await self._editor_page(
                request,
                page,
                identity,
                language,
                error=self.error_message(language, WebErrorStatus.code(exc)),
                status=WebErrorStatus.of(exc),
            )
        if request.headers.get("x-cms-views") == "1":
            return await self._autosave_views(
                document_id, identity.principal, language, session_id=form.session_id
            )
        return self.redirect(f"/edit/{document_id}", autosaved="1")

    async def _autosave_views(
        self,
        document_id: UUID,
        principal: Principal,
        language: i18n.WebLanguage,
        *,
        session_id: UUID | None = None,
    ) -> JSONResponse:
        """The projection of the working copy, rendered as a reader sees it.

        Every control writes a plain field; instead of teaching the browser to
        imitate each renderer, one save re-renders every block with the same
        renderer, numbering and references the article uses. The outline comes
        with it because a heading's level renumbers the sections.
        """
        page = await self._pages.editor(document_id, principal, session_id=session_id)
        if session_id is None:
            open_sessions = [item for item in page.sessions if item.is_open]
            if open_sessions:
                page = await self._pages.editor(
                    document_id, principal, session_id=open_sessions[0].id
                )
        rows = EditorRow.rows(page.blocks, page.media_urls)
        plan, references = self.numbering(page.blocks)
        renderer = BlockRenderer(
            page.media_urls,
            numbering=plan,
            references=references,
            article_language=page.document.language,
            transcript_label=language.gettext("web.blocks.transcript"),
        )
        reply = BlockViewsReply(
            draft_revision=page.draft.revision if page.draft else None,
            base_version_id=str(page.head.id) if page.head else "",
            views={
                block.id: renderer.render_blocks(BlockList(root=(self.canvas_block(block),)))
                for block in page.blocks.walk()
            },
            reference_targets={
                entry.block_id: target for target, entry in references.resolved.items()
            },
            outline=tuple(
                OutlineView(id=entry.id, level=entry.level, text=entry.text)
                for entry in OutlineEntry.entries(rows)
            ),
        )
        return JSONResponse(reply.model_dump(mode="json"))

    async def _edit_tags(self, request: Request, document_id: UUID) -> Response:
        """Replace the editor's tag set; a classification, not a new version."""
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = TagsForm.from_values(values)
        except (ValidationError, ValueError):
            page = await self._pages.editor(document_id, identity.principal)
            return await self._editor_page(
                request,
                page,
                identity,
                language,
                error=language.gettext("web.tags.error.invalid"),
                status=422,
                tab="meta",
            )
        try:
            await self._pages.assign_tags(document_id, identity.principal, form)
        except CmsError as exc:
            page = await self._pages.editor(document_id, identity.principal)
            return await self._editor_page(
                request,
                page,
                identity,
                language,
                error=self.error_message(language, WebErrorStatus.code(exc)),
                status=WebErrorStatus.of(exc),
                tab="meta",
            )
        return self.redirect(f"/edit/{document_id}", tab="meta", tags_changed="1")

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
            holder = (
                EditorSessionsCookie.secret(self._session_cookie(request), form.session_id)
                if form.session_id is not None
                else None
            )
            await self._pages.save(
                document_id,
                identity.principal,
                expected_revision=form.expected_revision,
                note=form.note,
                session_id=form.session_id,
                holder_secret=holder,
                expected_draft_revision=form.expected_draft_revision,
            )
        except (ValidationError, ValueError):
            return self.render(
                "error.html",
                request,
                title=language.gettext("web.errors.refused"),
                language=language,
                identity=identity,
                status=422,
                code="invalid_form",
                message=language.gettext("web.errors.invalid_form"),
                detail="",
            )
        except CmsError as exc:
            raw_session = FormValues.one(values, "session_id")
            try:
                session_id = UUID(raw_session) if raw_session else None
            except ValueError:
                session_id = None
            page = await self._pages.editor(document_id, identity.principal, session_id=session_id)
            return await self._editor_page(
                request,
                page,
                identity,
                language,
                error=self.error_message(language, WebErrorStatus.code(exc)),
                status=WebErrorStatus.of(exc),
            )
        response = self.redirect(f"/edit/{document_id}", saved="1")
        if form.session_id is not None:
            entries = EditorSessionsCookie.without(self._session_cookie(request), form.session_id)
            return self._set_session_cookie(response, entries, request)
        return response

    async def _media(self, request: Request, document_id: UUID) -> Response:
        """Store one uploaded file and insert its image block (an autosave)."""
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        submitted = await request.form(max_fields=20_000)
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
            return await self._editor_page(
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
            title=language.gettext("web.errors.refused"),
            language=language,
            identity=identity,
            status=422,
            code="invalid_form",
            message=language.gettext("web.errors.invalid_form"),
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
            form = PublishForm.from_values(values)
            await self._pages.publish(
                document_id,
                identity.principal,
                version_id=form.version_id,
                channel=form.channel,
                acknowledgements=form.acknowledgements,
            )
        except (ValidationError, ValueError):
            return self.render(
                "error.html",
                request,
                title=language.gettext("web.errors.refused"),
                language=language,
                identity=identity,
                status=422,
                code="invalid_form",
                message=language.gettext("web.errors.invalid_form"),
                detail="",
            )
        except CmsError as exc:
            page = await self._pages.editor(document_id, identity.principal)
            return await self._editor_page(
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
                title=language.gettext("web.errors.refused"),
                language=language,
                identity=identity,
                status=422,
                code="invalid_form",
                message=language.gettext("web.errors.invalid_form"),
                detail="",
            )
        except CmsError as exc:
            page = await self._pages.editor(document_id, identity.principal)
            return await self._editor_page(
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
            title=language.gettext("web.versions.title") % {"title": page.document.title},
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
            table_context = self.query_int(
                request,
                "table_context",
                DiffLimits.TABLE_CONTEXT_ROWS,
                minimum=0,
                maximum=self.MAX_TABLE_CONTEXT,
            )
            diff_page = await self.diff_views(page, language, table_context=table_context)
        except (ValidationError, ValueError):
            return self.invalid_form_page(request, language, identity)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.render(
            "version_diff.html",
            request,
            title=language.gettext("web.versions.difference_title"),
            language=language,
            identity=identity,
            page=page,
            diff_page=diff_page,
        )

    #: How many context rows a table gap can be asked to reveal at once.
    MAX_TABLE_CONTEXT: ClassVar[int] = 200

    @classmethod
    def query_int(
        cls,
        request: Request,
        name: str,
        default: int,
        *,
        minimum: int,
        maximum: int,
    ) -> int:
        """One bounded integer query parameter, with a default on bad input."""
        raw = request.query_params.get(name)
        if not raw:
            return default
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return default
        return min(max(value, minimum), maximum)

    @classmethod
    def version_renderer(
        cls,
        blocks: BlockList,
        media_urls: Mapping[str, str],
    ) -> BlockRenderer:
        """A page renderer with this version's own numbering and references.

        The two versions are numbered separately: a change may have shifted a
        heading or figure, so each side reads as its own document.
        """
        plan, references = cls.numbering(blocks)
        return BlockRenderer(
            media_urls,
            numbering=plan,
            references=references,
            presentation=BlockRenderer.PAGE,
        )

    async def diff_views(
        self,
        page: Any,
        language: i18n.WebLanguage,
        *,
        table_context: int,
    ) -> DiffPageView:
        """Render both sides of every change with the authoritative renderer.

        Media URLs come from the controller (the adapter never reads storage),
        numbering and references are computed per version, and every fragment
        is sanitised by :class:`BlockRenderer`. The typed comparison decides
        whether a big table is sliced, so the template never has to assemble a
        table from data attributes.
        """
        before_blocks: BlockList = page.from_version.blocks
        after_blocks: BlockList = page.to_version.blocks
        before_urls = await self._pages.media_urls(before_blocks)
        after_urls = await self._pages.media_urls(after_blocks)
        before_renderer = self.version_renderer(before_blocks, before_urls)
        after_renderer = self.version_renderer(after_blocks, after_urls)
        gap_template = language.gettext("web.diff.table_unchanged_rows")
        expand_label = language.gettext("web.diff.table_expand")
        next_context = table_context + DiffLimits.TABLE_CONTEXT_ROWS
        expand_base = (
            self._links.url(
                f"/edit/{page.document_id}/versions/diff",
                query={
                    "from_version": str(page.from_version.version_no),
                    "to_version": str(page.to_version.version_no),
                    "table_context": str(next_context),
                },
            )
            if next_context <= self.MAX_TABLE_CONTEXT
            else None
        )
        views: list[DiffChangeView] = []
        for change in page.diff.changes:
            comparison = BlockComparison.between(change.before, change.after)
            source_html = Markup("")
            if comparison is not None and comparison.view is not ComparisonView.NONE:
                source_html = Markup(
                    InlineDiff.between(
                        comparison.source.before,
                        comparison.source.after,
                    ).html()
                )
            before_html = self.render_change_side(
                change.before,
                before_renderer,
                comparison,
                side="before",
                table_context=table_context,
                gap_template=gap_template,
                expand_label=expand_label,
                expand_base=expand_base,
                change_id=change.block_id,
            )
            after_html = self.render_change_side(
                change.after,
                after_renderer,
                comparison,
                side="after",
                table_context=table_context,
                gap_template=gap_template,
                expand_label=expand_label,
                expand_base=expand_base,
                change_id=change.block_id,
            )
            views.append(
                DiffChangeView(
                    change=change,
                    before_html=before_html,
                    after_html=after_html,
                    source_html=source_html,
                    comparison=comparison,
                    category=(
                        comparison.category if comparison is not None else ChangeCategory.TEXT
                    ),
                )
            )
        changed_ids = {change.block_id for change in page.diff.changes}
        gap_html = (
            {
                block.id: after_renderer.render_blocks(BlockList(root=(block,)))
                for block in after_blocks.root
                if block.id not in changed_ids
            }
            if page.diff.changes
            else {}
        )
        return DiffPageView.of(tuple(views), gap_html)

    @classmethod
    def render_change_side(
        cls,
        block: Block | None,
        renderer: BlockRenderer,
        comparison: BlockComparison | None,
        *,
        side: str,
        table_context: int,
        gap_template: str,
        expand_label: str,
        expand_base: str | None,
        change_id: str,
    ) -> Markup:
        """One side of one change: the block itself, or its table slice.

        A table above the threshold is rendered from a typed
        :class:`TableSlice`: only changed rows and a few context rows, with a
        marker per unchanged run. A small table and every other block type is
        rendered whole, once.
        """
        if block is None:
            return Markup("")
        pair = comparison.table_pair if comparison is not None else None
        if pair is None:
            return renderer.render_blocks(BlockList(root=(block,)))
        shape = pair.before if side == "before" else pair.after
        if shape is None:
            return Markup("")
        changed: tuple[int, ...] = ()
        summary = comparison.table if comparison is not None else None
        if summary is not None:
            changed = (
                summary.before_changed_rows if side == "before" else summary.after_changed_rows
            )
        parts = (
            TableSlice.around(shape, changed, context=table_context)
            if summary is not None
            else TableSlice.whole(shape)
        )
        synthetic_id = f"{change_id[:60]}-{side}-table"
        if not parts.sliced:
            target = block if isinstance(block, TableBlock) else shape.as_block(synthetic_id)
            return renderer.render_blocks(BlockList(root=(target,)))
        target = block if isinstance(block, TableBlock) else shape.as_block(synthetic_id)
        expand_href = f"{expand_base}#change-{change_id}" if expand_base else None
        return renderer.render_table_slice(
            target,
            parts,
            gap_template=gap_template,
            expand_label=expand_label,
            expand_href=expand_href,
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
                title=language.gettext("web.versions.title") % {"title": page.document.title},
                language=language,
                identity=identity,
                status=WebErrorStatus.of(exc),
                page=page,
                error=self.error_message(language, WebErrorStatus.code(exc)),
            )
        return self.redirect(f"/edit/{document_id}", restored="1")

    async def suggestion_views(
        self,
        page: Any,
        language: i18n.WebLanguage,
    ) -> tuple[SuggestionItemView, ...]:
        """Render both sides of every suggestion diff with the one renderer.

        The page no longer has a second block renderer: each side is a
        :class:`BlockRenderer` fragment with this document's media URLs and
        article language, so heading levels, table scope/caption and a block's
        own language are the same on the review page as on the reading page.
        """
        views: list[SuggestionItemView] = []
        for item in page.items:
            before_blocks = BlockList(
                root=tuple(change.before for change in item.diff.changes if change.before)
            )
            after_blocks = BlockList(
                root=tuple(change.after for change in item.diff.changes if change.after)
            )
            media_urls: dict[str, str] = {}
            for blocks in (before_blocks, after_blocks):
                if blocks.root:
                    media_urls.update(await self._pages.media_urls(blocks))
            renderer = BlockRenderer(
                media_urls,
                presentation=BlockRenderer.PAGE,
                article_language=page.document.language,
                transcript_label=language.gettext("web.blocks.transcript"),
            )
            changes = tuple(
                SuggestionChangeView(
                    change=change,
                    before_html=(
                        renderer.render_blocks(BlockList(root=(change.before,)))
                        if change.before
                        else Markup("")
                    ),
                    after_html=(
                        renderer.render_blocks(BlockList(root=(change.after,)))
                        if change.after
                        else Markup("")
                    ),
                )
                for change in item.diff.changes
            )
            views.append(SuggestionItemView(item=item, changes=changes))
        return tuple(views)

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
            title=language.gettext("web.suggestions.title") % {"title": page.document.title},
            language=language,
            identity=identity,
            page=page,
            suggestion_items=await self.suggestion_views(page, language),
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
            title=language.gettext("web.suggestions.title") % {"title": page.document.title},
            language=language,
            identity=identity,
            status=WebErrorStatus.of(exc),
            page=page,
            suggestion_items=await self.suggestion_views(page, language),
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
            if form.decision == "cancel":
                # The confirm form's cancel button posts here too: one form,
                # one decision route, and reject stays a state-only change.
                await self._pages.reject_suggestion(document_id, suggestion_id, identity.principal)
                return self.redirect(f"/edit/{document_id}/suggestions", rejected="1")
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
            title=language.gettext("web.sharing.title") % {"title": page.document.title},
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
                title=language.gettext("web.sharing.title") % {"title": page.document.title},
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
                title=language.gettext("web.sharing.title") % {"title": page.document.title},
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
            title=language.gettext("web.preview.title") % {"title": page.title},
            language=language,
            identity=identity,
            page=page,
            collections=await self.collections_for(page.document.id),
            article_meta=self.meta_of(
                blocks=page.blocks,
                updated_at=page.document.updated_at,
                version_no=page.version_no,
                subject=page.document.created_by,
                identity=identity,
            ),
            blocks_html=self.numbered_renderer(
                page.blocks,
                {},
                page.document.language,
                transcript_label=language.gettext("web.blocks.transcript"),
            ).render_blocks(page.blocks),
            article_direction=i18n.text_direction(page.document.language),
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Robots-Tag"] = "noindex"
        return response

    # --- feeds --------------------------------------------------------------

    @staticmethod
    def parse_feed_query(request: Request) -> FeedQuery:
        """The typed feed query; a value outside its vocabulary raises."""
        return FeedQuery.from_query(dict(request.query_params))

    def invalid_query(self, request: Request) -> HTMLResponse:
        """The 422 answer for feed parameters the typed query refused."""
        language = self.language(request)
        return self.render(
            "error.html",
            request,
            title=language.gettext("web.errors.refused"),
            language=language,
            status=422,
            code="invalid_form",
            message=language.gettext("web.errors.invalid_form"),
            detail="",
        )

    def invalid_search_page(
        self,
        request: Request,
        language: i18n.WebLanguage,
        identity: BrowserIdentity,
    ) -> HTMLResponse:
        """The 422 answer for search parameters the typed query refused."""
        return self.render(
            "error.html",
            request,
            title=language.gettext("web.errors.refused"),
            language=language,
            identity=identity,
            status=422,
            code="invalid_query",
            message=language.gettext("web.search.invalid"),
            detail="",
        )

    @staticmethod
    def feed_response(channel: FeedChannel, query: FeedQuery) -> Response:
        """The XML document of one channel in the requested syntax."""
        renderer = FeedRenderer(format=query.format, mode=query.mode, media=query.media)
        return Response(renderer.render(channel), media_type=query.content_type)

    async def _site_feed(self, request: Request) -> Response:
        try:
            query = self.parse_feed_query(request)
        except (ValidationError, ValueError):
            return self.invalid_query(request)
        identity = await self.identity(request)
        try:
            channel = await self._pages.feed_site(
                identity.principal if identity is not None else None,
                query,
            )
        except CmsError as exc:
            return self.error_page(
                request,
                exc,
                language=self.language(request),
                identity=identity,
            )
        return self.feed_response(channel, query)

    async def _document_feed(self, request: Request, document_id: UUID) -> Response:
        try:
            query = self.parse_feed_query(request)
        except (ValidationError, ValueError):
            return self.invalid_query(request)
        identity = await self.identity(request)
        try:
            channel = await self._pages.feed_document(
                document_id,
                identity.principal if identity is not None else None,
                query,
            )
        except CmsError as exc:
            return self.error_page(
                request,
                exc,
                language=self.language(request),
                identity=identity,
            )
        return self.feed_response(channel, query)

    async def _collection_feed(self, request: Request, collection_id: UUID) -> Response:
        try:
            query = self.parse_feed_query(request)
        except (ValidationError, ValueError):
            return self.invalid_query(request)
        identity = await self.identity(request)
        try:
            channel = await self._pages.feed_collection(
                collection_id,
                identity.principal if identity is not None else None,
                query,
            )
        except CmsError as exc:
            return self.error_page(
                request,
                exc,
                language=self.language(request),
                identity=identity,
            )
        return self.feed_response(channel, query)

    # --- collections --------------------------------------------------------

    def scope_refusal(
        self,
        request: Request,
        language: i18n.WebLanguage,
        identity: BrowserIdentity,
        scope: str,
    ) -> HTMLResponse | None:
        """The 403 page when the session lacks *scope*, else ``None``."""
        if identity.principal.has_scope(scope):
            return None
        return self.forbidden_page(request, language, identity)

    async def collection_write_refusal(
        self,
        request: Request,
        language: i18n.WebLanguage,
        identity: BrowserIdentity,
        collection_id: UUID,
    ) -> HTMLResponse | None:
        """The 403 page unless this caller may change this collection.

        A browser session carries no scope vocabulary: the local identity's
        session cookie only names the subject (scope expansion is the
        authorization layer's job, and the identity connection binds no RBAC
        tables). So a session may manage the collections **it created**, while
        a machine caller needs the write scope. This is the same rule documents
        already follow on the Web surface: authors edit their own content.
        """
        if identity.principal.has_scope(COLLECTIONS_WRITE):
            return None
        try:
            aggregate = await self._container.services.collection_composition.get(collection_id)
        except CmsError:
            return None
        if aggregate.collection.created_by == identity.principal.subject:
            return None
        return self.forbidden_page(request, language, identity)

    def forbidden_page(
        self,
        request: Request,
        language: i18n.WebLanguage,
        identity: BrowserIdentity,
    ) -> HTMLResponse:
        """The rendered 403 answer."""
        return self.render(
            "error.html",
            request,
            title=language.gettext("web.errors.forbidden"),
            language=language,
            identity=identity,
            status=403,
            code="forbidden",
            message=language.gettext("web.errors.forbidden"),
            detail="",
        )

    async def collection_page_response(
        self,
        request: Request,
        collection_id: UUID,
        identity: BrowserIdentity,
        language: i18n.WebLanguage,
        *,
        notice: str | None = None,
        error: str | None = None,
        status: int = 200,
    ) -> Response:
        """Render the collection detail page (or its shared error page)."""
        try:
            page: WebCollectionPage = await self._pages.collection_page(
                collection_id,
                identity.principal,
            )
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        if not page.collection.is_visible_to(self._pages.viewer(identity.principal)):
            return self.error_page(
                request,
                CollectionNotFoundError(collection_id),
                language=language,
                identity=identity,
            )
        landing = page.landing
        landing_listings = (
            await self.listings_for(landing.version.blocks, identity.principal)
            if landing is not None
            else None
        )
        return self.render(
            "collection.html",
            request,
            title=language.gettext("web.collections.detail_title")
            % {"title": page.collection.title},
            language=language,
            identity=identity,
            status=status,
            page=page,
            landing_html=(
                self.landing_html(page.landing, language, landing_listings) if page.landing else ""
            ),
            audiences=tuple(member.value for member in Audience),
            public=False,
            notice=notice,
            error=error,
        )

    async def _collection_list(self, request: Request) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        try:
            page = await self._pages.collections_page(identity.principal)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.render(
            "collections.html",
            request,
            title=language.gettext("web.collections.title"),
            language=language,
            identity=identity,
            page=page,
        )

    async def _collection_detail(self, request: Request, collection_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return await self.public_collection_page(request, collection_id, language)
        return await self.collection_page_response(
            request,
            collection_id,
            identity,
            language,
            notice=self.notice(language, request),
        )

    async def public_collection_page(
        self,
        request: Request,
        collection_id: UUID,
        language: i18n.WebLanguage,
    ) -> Response:
        """The anonymous view of one collection, or the same 404 as a missing one.

        Only a public, unexpired audience is readable without a session. A
        private, organization-only or expired collection is answered exactly
        like an unknown id, so an anonymous reader cannot probe which
        collections exist. The public view carries collection-level facts
        only: members are documents with their own audiences, and the
        editorial sections need a signed-in reader.
        """
        try:
            aggregate = await self._container.services.collection_composition.get(collection_id)
        except CmsError as exc:
            return self.error_page(request, exc, language=language)
        if not aggregate.collection.is_visible_to(None):
            return self.error_page(
                request,
                CollectionNotFoundError(collection_id),
                language=language,
            )
        landing = None
        if aggregate.collection.landing_document_id is not None:
            try:
                landing = await self._pages.read(aggregate.collection.landing_document_id, None)
            except CmsError:
                landing = None
        landing_listings = (
            await self.listings_for(landing.version.blocks, None) if landing is not None else None
        )
        return self.render(
            "collection.html",
            request,
            title=language.gettext("web.collections.detail_title")
            % {"title": aggregate.collection.title},
            language=language,
            identity=None,
            page=WebCollectionPage(
                collection=aggregate.collection,
                members=(),
                roles=tuple(CollectionRole),
                landing=landing,
                manifest=None,
                refusal=(),
            ),
            landing_html=self.landing_html(landing, language, landing_listings) if landing else "",
            audiences=(),
            public=True,
            notice=None,
            error=None,
        )

    async def _compilation(self, request: Request, collection_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        try:
            page = await self._pages.collection_page(collection_id, identity.principal)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        if not page.collection.is_visible_to(self._pages.viewer(identity.principal)):
            return self.error_page(
                request,
                CollectionNotFoundError(collection_id),
                language=language,
                identity=identity,
            )
        if request.query_params.get("download") and page.manifest is not None:
            manifest = page.manifest.manifest
            return Response(
                manifest.material(),
                media_type="application/json",
                headers={
                    "Content-Disposition": (
                        f'attachment; filename="collection-{manifest.collection_slug}-'
                        f'{manifest.digest[:12]}.json"'
                    )
                },
            )
        return self.render(
            "manifest.html",
            request,
            title=language.gettext("web.collections.manifest_of")
            % {"title": page.collection.title},
            language=language,
            identity=identity,
            status=200 if page.manifest is not None else 409,
            page=page,
        )

    async def _add_member(self, request: Request, collection_id: UUID) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        refusal = await self.collection_write_refusal(request, language, identity, collection_id)
        if refusal is not None:
            return refusal
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = MemberAdditionForm.from_values(values)
            member = await self._pages.add_collection_member(
                collection_id,
                identity.principal,
                form,
            )
        except (ValidationError, ValueError):
            return self.invalid_form_page(request, language, identity)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        if member is None:
            return self.invalid_form_page(request, language, identity)
        return self.redirect(f"/collections/{collection_id}", member_added="1")

    async def _remove_member(
        self,
        request: Request,
        collection_id: UUID,
        document_id: UUID,
    ) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        refusal = await self.collection_write_refusal(request, language, identity, collection_id)
        if refusal is not None:
            return refusal
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            await self._pages.remove_collection_member(collection_id, document_id)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.redirect(f"/collections/{collection_id}", member_removed="1")

    async def _move_member(
        self,
        request: Request,
        collection_id: UUID,
        document_id: UUID,
    ) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        refusal = await self.collection_write_refusal(request, language, identity, collection_id)
        if refusal is not None:
            return refusal
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = MemberMoveForm.from_values(values)
            await self._pages.move_collection_member(
                collection_id,
                document_id,
                form.direction,
            )
        except (ValidationError, ValueError):
            return self.invalid_form_page(request, language, identity)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.redirect(f"/collections/{collection_id}", member_moved="1")

    async def _set_member_role(
        self,
        request: Request,
        collection_id: UUID,
        document_id: UUID,
    ) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        refusal = await self.collection_write_refusal(request, language, identity, collection_id)
        if refusal is not None:
            return refusal
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = MemberRoleForm.from_values(values)
            await self._pages.set_collection_role(
                collection_id,
                document_id,
                form.role,
            )
        except (ValidationError, ValueError):
            return self.invalid_form_page(request, language, identity)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.redirect(f"/collections/{collection_id}", role_changed="1")

    async def _pin_member(
        self,
        request: Request,
        collection_id: UUID,
        document_id: UUID,
    ) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        refusal = await self.collection_write_refusal(request, language, identity, collection_id)
        if refusal is not None:
            return refusal
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = MemberPinForm.from_values(values)
            await self._pages.pin_collection_member(
                collection_id,
                document_id,
                form.version_id,
            )
        except (ValidationError, ValueError):
            return self.invalid_form_page(request, language, identity)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        flag = "version_pinned" if form.version_id is not None else "version_unpinned"
        return self.redirect(f"/collections/{collection_id}", **{flag: "1"})

    async def _exclude_member(
        self,
        request: Request,
        collection_id: UUID,
        document_id: UUID,
    ) -> Response:
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        refusal = await self.collection_write_refusal(request, language, identity, collection_id)
        if refusal is not None:
            return refusal
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = MemberExclusionForm.from_values(values)
            await self._pages.exclude_collection_member(
                collection_id,
                document_id,
                form.excluded,
            )
        except (ValidationError, ValueError):
            return self.invalid_form_page(request, language, identity)
        except CmsError as exc:
            return self.error_page(request, exc, language=language, identity=identity)
        return self.redirect(f"/collections/{collection_id}", exclusion_changed="1")

    async def _collection_visibility(self, request: Request, collection_id: UUID) -> Response:
        """Replace the collection's audience policy; the write stays scope-checked.

        The audience decides who may *see* the collection (project rule 8).
        Who may change it is a separate question, answered by
        :meth:`collection_write_refusal` before the form is even parsed.
        """
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        refusal = await self.collection_write_refusal(request, language, identity, collection_id)
        if refusal is not None:
            return refusal
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = ShareForm.from_values(values)
            await self._container.services.collection_composition.update(
                collection_id,
                CollectionChanges(visibility=form.visibility()),
                actor=identity.principal.subject,
            )
        except (ValidationError, ValueError):
            return self.invalid_form_page(request, language, identity)
        except CmsError as exc:
            return await self.collection_page_response(
                request,
                collection_id,
                identity,
                language,
                error=self.error_message(language, WebErrorStatus.code(exc)),
                status=WebErrorStatus.of(exc),
            )
        return self.redirect(f"/collections/{collection_id}", visibility_changed="1")

    # --- permission declaration ---------------------------------------------

    async def _permission_declaration(self, request: Request) -> Response:
        """The human-readable declaration: what this application can be asked to do.

        Effective access rule: any signed-in user session may view the page;
        anonymous callers get a 303 login redirect. This application defines no
        administrator scope and adds no ``*.permissions:read`` scope for the
        page. The catalogue is not a secret, but a deployment's permission list
        belongs to signed-in users rather than anonymous readers. The page
        performs no lookup and renders only the declaration tables.
        """
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        settings = self._container.settings
        return self.render(
            "permissions.html",
            request,
            title=language.gettext("web.permissions.title"),
            language=language,
            identity=identity,
            rows=self._catalogue.rows(language),
            application=self._catalogue.application(language, settings),
            related=self._catalogue.related_systems(language, settings),
            other_apps=None,
        )

    async def _admin_tags(self, request: Request) -> Response:
        """The vocabulary management page: edit, rename, merge and clean up."""
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        page = await self._pages.admin_tags(identity.principal)
        cleaned = request.query_params.get("cleaned")
        return self.render(
            "admin_tags.html",
            request,
            title=language.gettext("web.tags.admin.title"),
            language=language,
            identity=identity,
            tags=page,
            saved=bool(request.query_params.get("saved")),
            cleaned=int(cleaned) if cleaned and cleaned.isdigit() else None,
            dry=bool(request.query_params.get("dry")),
        )

    async def _admin_tags_post(self, request: Request) -> Response:
        """Run one management operation: update, rename, merge or clean up."""
        language = self.language(request)
        identity = await self.identity(request)
        if identity is None:
            return self.login_redirect(request)
        values = await self.form_values(request)
        if not self.csrf_ok(request, identity, values):
            return self.csrf_page(request, language, identity)
        try:
            form = TagAdminForm.from_values(values)
            removed = await self._pages.apply_tag_admin(form, identity.principal)
        except (ValidationError, ValueError):
            page = await self._pages.admin_tags(identity.principal)
            return self.render(
                "admin_tags.html",
                request,
                title=language.gettext("web.tags.admin.title"),
                language=language,
                identity=identity,
                tags=page,
                error=language.gettext("web.tags.admin.invalid"),
                status=422,
            )
        except CmsError as exc:
            page = await self._pages.admin_tags(identity.principal)
            return self.render(
                "admin_tags.html",
                request,
                title=language.gettext("web.tags.admin.title"),
                language=language,
                identity=identity,
                tags=page,
                error=self.error_message(language, WebErrorStatus.code(exc)),
                status=WebErrorStatus.of(exc),
            )
        if removed is not None:
            return self.redirect("/admin/tags", cleaned=removed, dry=int(form.dry_run))
        return self.redirect("/admin/tags", saved="1")

    async def _app_manifest(self, request: Request) -> Response:
        """The machine-readable half: the framework's ``AppManifest`` document.

        Unauthenticated by design, like every application manifest: it names the
        audience a token must carry and the permissions a role may hold, never a
        credential. The deployment registry owns which applications a deployment
        runs, so the document names only this one.
        """
        del request  # The document is a function of the process settings.
        manifest = self._catalogue.manifest(self._container.settings)
        return JSONResponse(
            manifest.to_mapping(),
            headers={"Cache-Control": "no-store"},
        )
