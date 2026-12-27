# src/rhosocial/cms/controllers/web.py
"""Page flows of the CMS Web surface.

The Web adapter is a dumb translator: it parses a form, calls one method here
and renders the answer. These methods call the same application services as the
REST and MCP actions, so a business rule (audience, autosave-not-a-version,
publication pointer) exists once. Controller-level code may read the
persistence ports through those services; the adapter never does.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, timedelta
from enum import StrEnum
from typing import Any, ClassVar
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)
from rhosocial.agentplane.assist import (
    ErrorRaised,
    PartCreated,
    TextPart,
    TurnEvent,
    TurnRecord,
    TurnState,
    UsageReport,
)

from ..adapters.feed import (
    FeedChannel,
    FeedEntry,
    FeedFormat,
    FeedMediaMode,
    FeedMode,
    FeedRenderer,
)
from ..adapters.identity.base import Principal
from ..adapters.web.forms import (
    CHANNEL,
    AssistForm,
    AutosaveForm,
    BlockEditorForm,
    BlockRow,
    BlockRowTree,
    FormValues,
    MediaUploadForm,
    RestoreForm,
    ShareForm,
    SuggestionDecisionForm,
    TagAdminForm,
    TagsForm,
)
from ..container import Services
from ..copilot import (
    AsyncCopilotService,
    ContextBudgetSource,
    ContextMeter,
    ContextSource,
    CopilotContext,
    CopilotPrompt,
    CopilotTurnService,
    ToolAuthorizationError,
    TurnFeed,
)
from ..domain import (
    AccessibilityGate,
    Actor,
    Audience,
    AudioBlock,
    Block,
    BlockKind,
    BlockList,
    BlockStyle,
    CardBlock,
    ChemistryBlock,
    CodeBlock,
    Collection,
    CollectionMember,
    CollectionRole,
    CommandBatch,
    CompilationManifest,
    CopilotReference,
    CopilotSession,
    DividerBlock,
    Document,
    DocumentBlock,
    DocumentStatus,
    DocumentVersion,
    Draft,
    EditingSession,
    EmbedBlock,
    FileBlock,
    Finding,
    HeadingBlock,
    ImageBlock,
    IssuedSession,
    LatexBlock,
    ListBlock,
    ListingBlock,
    Locale,
    MarkdownBlock,
    MermaidBlock,
    NarrationPlan,
    ParagraphBlock,
    Publication,
    QuoteBlock,
    ReplaceBlocks,
    RevisionConflictError,
    RoutePurpose,
    SearchCursor,
    SearchFilters,
    SearchMode,
    SearchPlanner,
    SearchSort,
    SessionClient,
    SessionStatus,
    SetDocumentMeta,
    SiteRoute,
    TableBlock,
    Tag,
    TagRules,
    VideoBlock,
    Viewer,
    Visibility,
)
from ..domain.blocks import (
    CaptionTrack,
    ChemistryKind,
    GroupBlock,
    StructureNotation,
)
from ..domain.copilot import CopilotSessionNotFoundError
from ..domain.copilot_events import (
    AssistantReply,
    CopilotError,
    CopilotEvent,
    CopilotEventCodec,
    MessageDelta,
)
from ..domain.copilot_references import ReferenceResolution
from ..domain.inline import TextNode
from ..domain.numbering import NumberingPlan, NumberLabels
from ..domain.rendering import NumberingScope
from ..domain.table_text import TableText
from ..errors import (
    AutosaveConflictError,
    CmsError,
    CollectionNotFoundError,
    DocumentNotFoundError,
    EditingSessionNotFoundError,
    EditingSessionSupersededError,
    TagNotFoundError,
    TurnNotFoundError,
    VersionNotFoundError,
)
from ..inputs import (
    AcknowledgementInput,
    CollectionListInput,
    CommandBatchInput,
    DocumentDiffInput,
    DocumentGetInput,
    DocumentListInput,
    DocumentRestoreInput,
    DocumentSaveInput,
    DocumentShareInput,
    DocumentTagsInput,
    DocumentVersionListInput,
    DraftAutosaveInput,
    PublishInput,
    SearchQueryInput,
    SuggestionAcceptInput,
    SuggestionListInput,
    SuggestionRejectInput,
    TagListInput,
    TagMergeInput,
    TagRenameInput,
    TagUpdateInput,
    UnpublishInput,
)
from ..media import BlockMedia, MediaRegistry, MediaUnavailableError
from ..services import MemberAddition
from ..site import SiteConfig, SitemapEntry, SitemapUrlset
from ..views import (
    CommandResultView,
    DocumentDetailView,
    DocumentListView,
    DocumentTagsView,
    DocumentView,
    DraftView,
    EditingSessionStateView,
    NarrationView,
    PublicationView,
    SearchResultListView,
    SuggestionDecisionView,
    SuggestionListView,
    SuggestionView,
    TagListView,
    TagView,
    VersionDiffView,
    VersionTimelineView,
    VersionView,
)

__all__ = [
    "AssistOutcome",
    "BlockEditor",
    "CollectionManifestEntry",
    "CollectionMemberPage",
    "FeedQuery",
    "MemberAdditionForm",
    "MemberExclusionForm",
    "MemberMoveForm",
    "MemberPinForm",
    "MemberRoleForm",
    "MoveDirection",
    "SearchPageQuery",
    "VersionChoice",
    "WebAssistPage",
    "WebCollectionPage",
    "WebCollectionSummary",
    "WebCollectionsPage",
    "WebDocumentPage",
    "WebDocumentsPage",
    "WebEditorPage",
    "WebManifestPage",
    "WebPagesController",
    "WebSearchPage",
    "WebTagPage",
    "WebTagsPage",
    "WebTagSummary",
    "WebWorkingCopyPage",
]


class WebDocumentPage(BaseModel):
    """One reading page: the version shown and why it was chosen."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    document: DocumentView
    version: VersionView
    publication: PublicationView | None = None
    public: bool = False
    media_urls: dict[str, str] = Field(default_factory=dict)
    tags: tuple[TagView, ...] = ()


class WebEditorPage(BaseModel):
    """Everything the editor form needs, read in one pass."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    document: Document
    head: DocumentVersion | None
    versions: tuple[DocumentVersion, ...]
    draft: Draft | None
    publication: Publication | None
    blocks: BlockList
    title: str
    media_urls: dict[str, str] = Field(default_factory=dict)
    tags: tuple[Tag, ...] = ()
    primary_tag: str | None = None
    tag_suggestions: tuple[TagView, ...] = ()
    findings: tuple[Finding, ...] = ()
    a11y_gate: AccessibilityGate = AccessibilityGate.WARN
    session: EditingSession | None = None
    sessions: tuple[EditingSession, ...] = ()


class WebWorkingCopyPage(BaseModel):
    """The autosaved working copy of one session, for a read-only preview."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    document: Document
    session: EditingSession
    draft: Draft
    blocks: BlockList
    media_urls: dict[str, str] = Field(default_factory=dict)


class WebTagSummary(BaseModel):
    """One row of the tag index: its name and the viewer-admitted count."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    id: UUID
    name: str
    slug: str = ""
    count: int = Field(ge=0)


class WebTagsPage(BaseModel):
    """The tag index: every admitted entry, in folded-name order."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    items: tuple[WebTagSummary, ...]
    truncated: bool = False


class WebAdminTagsPage(BaseModel):
    """The vocabulary management page: every live tag, editable in place."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    items: tuple[TagView, ...]


class WebTagPage(BaseModel):
    """One tag page: admitted documents, newest first, with paging facts."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    tag: TagView
    documents: tuple[DocumentView, ...]
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    limit: int = Field(ge=1)
    has_next: bool = False
    has_previous: bool = False


class WebDocumentsPage(BaseModel):
    """The documents list, optionally narrowed by one tag name."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    page: DocumentListView
    tag: TagView | None = None
    filter_name: str | None = None


class SearchPageQuery(BaseModel):
    """Typed query parameters of the Web search console.

    The browser sends strings; this model is the one place they are
    interpreted. Every value is a domain type (a locale, a status, a block
    kind, a UUID, a cursor), so an out-of-vocabulary value is a validation
    error the route renders as a readable page, never a 500. An empty ``q`` is
    the form page without a search; a non-empty one is collapsed and bounded
    exactly like ``search.query``'s input.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    DEFAULT_LIMIT: ClassVar[int] = 10
    MAX_LIMIT: ClassVar[int] = 50
    LIMITS: ClassVar[tuple[int, ...]] = (10, 20, 50)

    q: str = ""
    mode: SearchMode = SearchMode.LEXICAL
    locale: Locale | None = None
    status: DocumentStatus | None = None
    tag: str | None = Field(default=None, max_length=TagRules.MAX_LENGTH)
    collection: UUID | None = None
    block_type: BlockKind | None = None
    sort: SearchSort = SearchSort.RELEVANCE
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)
    cursor: SearchCursor | None = None
    answer: bool = False

    @field_validator("q")
    @classmethod
    def collapse(cls, value: str) -> str:
        """Whitespace collapses; a non-empty query keeps the action's bounds."""
        collapsed = " ".join(value.split())
        if collapsed and len(collapsed) < SearchQueryInput.MIN_TEXT:
            raise ValueError(f"a query needs at least {SearchQueryInput.MIN_TEXT} characters")
        if len(collapsed) > SearchQueryInput.MAX_TEXT:
            raise ValueError(f"a query is at most {SearchQueryInput.MAX_TEXT} characters")
        return collapsed

    @field_validator("tag")
    @classmethod
    def strip_tag(cls, value: str | None) -> str | None:
        """A blank tag field means no tag filter, not an empty name."""
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("mode")
    @classmethod
    def offered_mode(cls, value: SearchMode) -> SearchMode:
        """The console offers lexical, hybrid and the natural-language form."""
        if value is SearchMode.VECTOR:
            raise ValueError("vector mode is not offered by the console")
        return value

    @field_validator("cursor", mode="before")
    @classmethod
    def read_cursor(cls, value: Any) -> SearchCursor | None:
        """A cursor arrives as its token; a broken one is a readable error."""
        if value is None or value == "":
            return None
        if isinstance(value, SearchCursor):
            return value
        return SearchCursor.parse(str(value))

    @model_validator(mode="after")
    def enforce_question(self) -> SearchPageQuery:
        """The natural-language mode exists only for a question."""
        if self.mode is SearchMode.NATURAL and not self.q:
            raise ValueError("mode=natural requires a question")
        return self

    @model_validator(mode="after")
    def enforce_answer(self) -> SearchPageQuery:
        """The answer half exists only for a natural-language question."""
        if self.answer and self.mode is not SearchMode.NATURAL:
            raise ValueError("answer requires mode=natural")
        return self

    @classmethod
    def from_query(cls, query: Mapping[str, str]) -> SearchPageQuery:
        """Interpret the raw query mapping of one request."""
        return cls.model_validate(
            {name: query[name] for name in cls.model_fields if query.get(name)}
        )

    @property
    def wants_results(self) -> bool:
        """Whether the text is long enough for a search."""
        return bool(self.q)


class WebSearchPage(BaseModel):
    """One console search: the typed request, its envelope and the page links.

    ``error`` is a message key (never prose), so the route translates it in the
    request's language; ``next_cursor`` / ``previous_cursor`` are the opaque
    tokens of the neighbouring pages, present only when one exists.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    TAG_UNKNOWN: ClassVar[str] = "web.search.tag_unknown"

    query: SearchPageQuery
    result: SearchResultListView | None = None
    natural_enabled: bool = False
    error: str | None = None
    next_cursor: str | None = None
    previous_cursor: str | None = None

    def parameters(self, cursor: str | None = None) -> dict[str, str]:
        """The non-empty query values as a URL mapping, at ``cursor``."""
        query = self.query
        chosen = (
            cursor
            if cursor is not None
            else (query.cursor.encode() if query.cursor is not None else "")
        )
        values = {
            "q": query.q,
            "mode": query.mode.value,
            "locale": str(query.locale) if query.locale is not None else "",
            "status": query.status.value if query.status is not None else "",
            "tag": query.tag or "",
            "collection": str(query.collection) if query.collection is not None else "",
            "block_type": query.block_type.value if query.block_type is not None else "",
            "sort": query.sort.value,
            "limit": str(query.limit),
            "cursor": chosen,
            "answer": "true" if query.answer else "",
        }
        return {key: value for key, value in values.items() if value}


class WebSharePage(BaseModel):
    """The sharing form: the current policy or the refused submission."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    document: DocumentView
    audience: Audience
    subjects_text: str
    expires_value: str
    errors: tuple[str, ...] = ()

    @property
    def audiences(self) -> tuple[str, ...]:
        """Every selectable audience, in the domain's declared order."""
        return tuple(member.value for member in Audience)


class WebPreviewPage(BaseModel):
    """A reader's rendering of the working copy (or the head), never public."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    document: DocumentView
    title: str
    blocks: BlockList
    is_draft: bool
    version_no: int | None
    draft_revision: int | None


class MoveDirection(StrEnum):
    """Which way one member moves in the reading order."""

    UP = "up"
    DOWN = "down"


class FeedQuery(BaseModel):
    """Typed query parameters of one feed address.

    The browser sends strings; this model is the one place they are
    interpreted: syntax (``format``), depth (``mode``), media delivery, the
    publication channel, an optional BCP 47 language filter and a bounded
    entry count. Unknown parameters are ignored (a feed URL may carry
    campaign parameters), but a value outside its vocabulary is refused
    instead of silently falling back.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    DEFAULT_LIMIT: ClassVar[int] = 20
    MAX_LIMIT: ClassVar[int] = FeedChannel.MAX_ENTRIES

    mode: FeedMode = FeedMode.FULL
    media: FeedMediaMode = FeedMediaMode.LINKED
    format: FeedFormat = FeedFormat.RSS
    channel: str = Field(default="web", pattern=CHANNEL, max_length=50)
    language: Locale | None = None
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)

    @classmethod
    def from_query(cls, query: Mapping[str, str]) -> FeedQuery:
        """Interpret the raw query mapping of one request."""
        return cls.model_validate(
            {
                "mode": query.get("mode") or FeedMode.FULL.value,
                "media": query.get("media") or FeedMediaMode.LINKED.value,
                "format": query.get("format") or FeedFormat.RSS.value,
                "channel": query.get("channel") or "web",
                "language": query.get("language") or None,
                "limit": query.get("limit") or cls.DEFAULT_LIMIT,
            }
        )

    @property
    def content_type(self) -> str:
        """The HTTP content type of this feed's syntax."""
        if self.format is FeedFormat.ATOM:
            return FeedRenderer.ATOM_CONTENT_TYPE
        return FeedRenderer.RSS_CONTENT_TYPE

    def matches(self, language: str) -> bool:
        """Whether a document language passes the optional language filter.

        Matching is by primary subtag, so ``fr`` selects ``fr-CA`` too; a
        document in another language is simply not part of this feed.
        """
        if self.language is None:
            return True
        wanted = str(self.language).split("-")[0].casefold()
        return language.split("-")[0].casefold() == wanted

    def as_query(self) -> dict[str, str]:
        """The parameters repeated in the feed's self link (defaults omitted)."""
        params: dict[str, str] = {}
        if self.mode is not FeedMode.FULL:
            params["mode"] = self.mode.value
        if self.media is not FeedMediaMode.LINKED:
            params["media"] = self.media.value
        if self.format is not FeedFormat.RSS:
            params["format"] = self.format.value
        if self.channel != "web":
            params["channel"] = self.channel
        if self.language is not None:
            params["language"] = str(self.language)
        if self.limit != self.DEFAULT_LIMIT:
            params["limit"] = str(self.limit)
        return params


class VersionChoice(BaseModel):
    """One immutable version a member pin can select."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    version_no: int
    title: str

    @classmethod
    def from_version(cls, version: DocumentVersion) -> VersionChoice:
        """Project one version as a select option."""
        return cls(id=version.id, version_no=version.version_no, title=version.title)


class CollectionMemberPage(BaseModel):
    """One member as the collection page renders it.

    ``readable`` is false when the caller's document audience hides the
    member: its id is shown, but no title or version is leaked.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    title: str
    slug: str | None
    position: int
    role: CollectionRole
    pinned_version_id: UUID | None
    pinned_version_no: int | None
    excluded: bool
    readable: bool
    versions: tuple[VersionChoice, ...] = ()


class CollectionManifestEntry(BaseModel):
    """One compiled entry with the display data the page shows."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    position: int
    document_id: UUID
    document_title: str
    version_id: UUID
    version_no: int | None
    role: CollectionRole


class WebManifestPage(BaseModel):
    """A compiled manifest together with its readable entries."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest: CompilationManifest
    entries: tuple[CollectionManifestEntry, ...]


class WebCollectionSummary(BaseModel):
    """One row of the collection index."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    title: str
    slug: str
    member_count: int
    numbering_scope: NumberingScope


class WebCollectionsPage(BaseModel):
    """The bounded collection index."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[WebCollectionSummary, ...]


class WebCollectionPage(BaseModel):
    """One collection: its members, the roles and the compilation state.

    ``manifest`` is set exactly when every included member is pinned;
    ``refusal`` names the documents that block a compilation instead.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    collection: Collection
    members: tuple[CollectionMemberPage, ...]
    roles: tuple[CollectionRole, ...]
    landing: WebDocumentPage | None = None
    manifest: WebManifestPage | None = None
    refusal: tuple[str, ...] = ()


class MemberAdditionForm(BaseModel):
    """The add-member POST: a document reference and the joining role."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: str = Field(min_length=1, max_length=200)
    role: CollectionRole = CollectionRole.CHAPTER

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> MemberAdditionForm:
        """Parse the form, refusing any field the model does not declare."""
        rest = {key: value for key, value in values.items() if key != "csrf_token"}
        return cls.model_validate({**rest, "document": FormValues.one(values, "document").strip()})


class MemberMoveForm(BaseModel):
    """The move POST: which neighbour the member trades places with."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    direction: MoveDirection

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> MemberMoveForm:
        """Parse the form, refusing any field the model does not declare."""
        rest = {key: value for key, value in values.items() if key != "csrf_token"}
        return cls.model_validate(rest)


class MemberRoleForm(BaseModel):
    """The role POST: the member's new role."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role: CollectionRole

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> MemberRoleForm:
        """Parse the form, refusing any field the model does not declare."""
        rest = {key: value for key, value in values.items() if key != "csrf_token"}
        return cls.model_validate(rest)


class MemberPinForm(BaseModel):
    """The pin POST: one version of the member's own document, or unpin."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version_id: UUID | None = None

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> MemberPinForm:
        """Parse the form; an empty selection unpins the member."""
        rest = {key: value for key, value in values.items() if key != "csrf_token"}
        raw = FormValues.one(values, "version_id").strip()
        return cls.model_validate({**rest, "version_id": UUID(raw) if raw else None})


class MemberExclusionForm(BaseModel):
    """The exclusion POST: whether the member joins the compilation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    excluded: bool = False

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> MemberExclusionForm:
        """Parse the form's select value into the flag."""
        rest = {key: value for key, value in values.items() if key != "csrf_token"}
        return cls.model_validate(
            {**rest, "excluded": FormValues.flag(FormValues.one(values, "excluded"))}
        )


class AssistOutcome(StrEnum):
    """How one copilot turn ended; the page maps it to one message.

    ``PENDING`` is only the streaming handoff: the turn was started and the
    page will follow its events. A rendered page is never pending.
    """

    PENDING = "pending"
    ANSWERED = "answered"
    UNAVAILABLE = "unavailable"
    UNKNOWN_REFERENCE = "unknown_reference"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @classmethod
    def of(cls, state: TurnState, events: Sequence[CopilotEvent]) -> AssistOutcome:
        """The outcome of a finished turn: its state plus its typed events."""
        if state is TurnState.CANCELLED:
            return cls.CANCELLED
        codes = tuple(event.code for event in events if isinstance(event, ErrorRaised))
        if "unknown_reference" in codes:
            return cls.UNKNOWN_REFERENCE
        if "copilot_unavailable" in codes:
            return cls.UNAVAILABLE
        if codes or state in (TurnState.FAILED, TurnState.INTERRUPTED):
            return cls.FAILED
        return cls.ANSWERED


class WebAssistPage(BaseModel):
    """One copilot turn as the editor rail renders it."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    editor: WebEditorPage
    message: str
    references: tuple[str, ...] = ()
    answer: str | None = None
    warnings: tuple[str, ...] = ()
    outcome: AssistOutcome = AssistOutcome.ANSWERED
    events: tuple[CopilotEvent, ...] = ()
    meter: ContextMeter | None = None
    turn_id: UUID | None = None

    @property
    def reply(self) -> AssistantReply:
        """The typed reply the events accumulate into, in order.

        The page keeps the raw provider text beside it for the no-JS path, but
        the event sequence is the rendering contract: an adapter renders each
        event by type and never trusts the text as markup.
        """
        return AssistantReply.fold(self.events)


class BlockEditor:
    """Turn the editor form's rows into a validated :class:`BlockList`."""

    BLOCK_TYPES: dict[str, type[Block]] = {
        "paragraph": ParagraphBlock,
        "heading": HeadingBlock,
        "list": ListBlock,
        "table": TableBlock,
        "quote": QuoteBlock,
        "code": CodeBlock,
        "markdown": MarkdownBlock,
        "latex": LatexBlock,
        "mermaid": MermaidBlock,
        "image": ImageBlock,
        "audio": AudioBlock,
        "video": VideoBlock,
        "file": FileBlock,
        "document": DocumentBlock,
        "chemistry": ChemistryBlock,
        "card": CardBlock,
        "listing": ListingBlock,
        "divider": DividerBlock,
        "embed": EmbedBlock,
        "group": GroupBlock,
    }

    #: Kinds whose block references one media asset by id.
    MEDIA_TYPES: tuple[str, ...] = ("image", "audio", "video", "file", "document", "card")

    #: The default text of a new block of a kind that requires one.
    DEFAULT_TEXT = "…"

    @classmethod
    def apply(cls, form: BlockEditorForm) -> BlockList:
        """Rebuild the tree from the rows, then apply the pressed operation."""
        tree = form.operated(cls.fresh_id, cls.DEFAULT_TEXT)
        return BlockList(root=cls.assemble(tree, tree.roots()))

    @classmethod
    def assemble(cls, tree: BlockRowTree, rows: tuple[BlockRow, ...]) -> tuple[Block, ...]:
        """Rows as typed blocks; a group is rebuilt from its own children."""
        built: list[Block] = []
        for row in rows:
            block = cls.build(row)
            if isinstance(block, GroupBlock):
                block = block.model_copy(
                    update={"blocks": cls.assemble(tree, tree.children(row.id))}
                )
            built.append(block)
        return tuple(built)

    @classmethod
    def fresh_id(cls) -> str:
        """A new unique block id, generated by the server."""
        return f"b{uuid4().hex[:12]}"

    @classmethod
    def build(cls, row: BlockRow) -> Block:
        """One row as its typed block, preserving every non-text field."""
        block_class = cls.BLOCK_TYPES.get(row.type)
        if block_class is None:
            raise ValueError(f"unsupported block type {row.type!r}")
        payload: dict[str, object] = {"id": row.id, "type": row.type, **row.extra}
        if row.type == "listing" and "spec" not in payload:
            payload["spec"] = {"source": "articles", "limit": 10}
        cls._place(payload, row)
        cls._style(payload, row)
        if row.type in BlockEditorForm.TEXT_TYPES:
            # The JavaScript editor round-trips the AST; the plain textarea is
            # the no-JS fallback. The block accepts content or legacy text,
            # never both, so exactly one of them is set here.
            if row.content is not None:
                payload["content"] = row.content
            else:
                payload["text"] = row.text
        if row.type == "heading" and row.level is not None:
            payload["level"] = row.level
        if row.type == "code":
            payload["language"] = row.language
        if row.type == "latex":
            payload["display"] = row.display
        if row.type == "list":
            payload["ordered"] = row.ordered
            if row.items:
                payload["items"] = list(row.items)
        if row.type == "table":
            cls._table(payload, row)
        if row.type == "quote":
            payload["attribution"] = row.attribution
        if row.type == "group":
            payload["layout"] = row.layout
        if row.type == "image":
            if row.media_id is not None:
                payload["media_id"] = str(row.media_id)
            else:
                payload.pop("media_id", None)
            payload["alt"] = row.alt
            payload["caption"] = row.caption
            payload["decorative"] = row.decorative
        if row.type in {"audio", "video", "file", "document", "card"}:
            cls._media(payload, row)
        if row.type == "chemistry":
            cls._chemistry(payload, row)
        if row.type == "embed":
            if row.url:
                payload["url"] = row.url
            if row.embed_title is not None:
                payload["title"] = row.embed_title
        return block_class.model_validate(payload)

    @classmethod
    def _place(cls, payload: dict[str, object], row: BlockRow) -> None:
        """Put the layout hints on the payload, dropping one that was cleared."""
        if row.width is None:
            payload.pop("width", None)
        else:
            payload["width"] = row.width
        if row.align is None:
            payload.pop("align", None)
        else:
            payload["align"] = row.align

    @classmethod
    def _style(cls, payload: dict[str, object], row: BlockRow) -> None:
        """Put the typed style on the payload, dropping one that was cleared.

        The visible style fields are the authority even though ``block_extra``
        still carries the stored payload: an all-empty set removes the style,
        so clearing every control really resets the block. Which role
        combinations are legal is decided by :class:`BlockStyle`, never here.
        """
        properties: dict[str, object] = {}
        for key, value in (
            ("foreground", row.style_foreground),
            ("background", row.style_background),
            ("border_color", row.style_border_color),
            ("border_weight", row.style_border_weight),
            ("radius", row.style_radius),
            ("text_align", row.style_align),
        ):
            if value is not None:
                properties[key] = value
        gradient = {
            key: value
            for key, value in (
                ("direction", row.style_gradient_direction),
                ("start", row.style_gradient_start),
                ("end", row.style_gradient_end),
            )
            if value is not None
        }
        if gradient:
            properties["gradient"] = gradient
        if not properties:
            payload.pop("style", None)
            return
        payload["style"] = BlockStyle.model_validate(properties)

    @classmethod
    def _table(cls, payload: dict[str, object], row: BlockRow) -> None:
        """The table payload: shape, alignment and emphasis rows.

        The authored source is delimited text, so the rows are parsed from it
        rather than posted as cells. A row that carries only the older cell
        fields (an API client, an old form) is still accepted unchanged.
        """
        if row.table_source.strip():
            header, rows = TableText(
                text=row.table_source,
                format=row.table_format,
                has_header=row.table_has_header,
            ).split()
            payload["header"] = list(header)
            payload["rows"] = [list(cells) for cells in rows]
            payload["source_format"] = row.table_format.value
        elif row.table_rows:
            payload["header"] = list(row.header)
            payload["rows"] = [list(cells) for cells in row.table_rows]
            payload.pop("source_format", None)
        if row.table_column_align:
            payload["column_align"] = [str(align) for align in row.table_column_align]
        else:
            payload.pop("column_align", None)
        if row.table_emphasis_rows:
            payload["emphasis_rows"] = list(row.table_emphasis_rows)
        else:
            payload.pop("emphasis_rows", None)

    @classmethod
    def _media(cls, payload: dict[str, object], row: BlockRow) -> None:
        """The media id and the type-specific display fields of one media block."""
        id_key = "image_media_id" if row.type == "card" else "media_id"
        if row.media_id is not None:
            payload[id_key] = str(row.media_id)
        else:
            payload.pop(id_key, None)
            payload.pop("media_id", None)
        if row.type == "audio":
            payload["title"] = row.title
            payload["transcript"] = row.transcript or None
            payload["duration"] = row.duration
        elif row.type == "video":
            payload["title"] = row.title
            payload["poster_media_id"] = (
                str(row.poster_media_id) if row.poster_media_id is not None else None
            )
            payload["captions"] = (
                CaptionTrack(
                    language=row.captions_language,
                    label=row.captions_label,
                    media_id=row.captions_media_id,
                ).model_dump(mode="json")
                if row.captions_language and row.captions_label
                else None
            )
            payload["duration"] = row.duration
        elif row.type == "file":
            payload["display_name"] = row.display_name
            payload["mime_type"] = row.mime_type or None
            payload["byte_size"] = row.byte_size
            payload["description"] = row.description or None
        elif row.type == "document":
            payload["display_name"] = row.display_name
            payload["page_count"] = row.page_count
            payload["description"] = row.description or None
        elif row.type == "card":
            payload["eyebrow"] = row.eyebrow or None
            payload["title"] = (
                row.content if row.content is not None else (TextNode(text=row.title),)
            )
            payload["body"] = row.content if row.content is not None else (TextNode(text=row.text),)
            if row.media_id is not None:
                payload["image_alt"] = row.alt
            else:
                payload.pop("image_alt", None)
            if row.link_url and row.link_label:
                payload["link_url"] = row.link_url
                payload["link_label"] = row.link_label
            else:
                payload.pop("link_url", None)
                payload.pop("link_label", None)

    @classmethod
    def _chemistry(cls, payload: dict[str, object], row: BlockRow) -> None:
        """The chemistry payload: kind, source and the fields that kind allows."""
        kind = ChemistryKind(row.chem_kind or ChemistryKind.REACTION.value)
        payload["kind"] = kind.value
        payload["source"] = row.source or cls.DEFAULT_TEXT
        if kind is ChemistryKind.STRUCTURE:
            payload["notation"] = row.notation or StructureNotation.SMILES.value
            payload["alt"] = row.alt
            payload["compound_name"] = row.compound_name or None
            payload.pop("conditions", None)
        else:
            payload.pop("notation", None)
            payload.pop("alt", None)
            payload.pop("compound_name", None)
            payload["conditions"] = row.conditions or None
        payload["caption"] = row.caption or None

    @classmethod
    def new_block(cls, form: BlockEditorForm) -> Block:
        """A fresh block of the palette's kind with a server-generated id."""
        return cls.build(form.new_row(cls.fresh_id(), cls.DEFAULT_TEXT))


class WebPagesController:
    """The page-level use cases behind the Web routes."""

    CHANNEL = "web"

    #: The viewer an anonymous tag page is counted through. It admits only
    #: public audiences, so a private article's tag never appears in a count.
    PUBLIC_READER = "public-reader"

    #: How many admitted documents one tag page shows.
    TAG_PAGE_SIZE = 20

    #: The budget the context panel assumes when no model reports its own.
    DEFAULT_CONTEXT_WINDOW: ClassVar[int] = 32_000

    def __init__(
        self,
        services: Services,
        site: SiteConfig,
        media: MediaRegistry,
        copilot: AsyncCopilotService | None = None,
        planner: SearchPlanner | None = None,
        *,
        turns: CopilotTurnService | None = None,
        context_window: int = DEFAULT_CONTEXT_WINDOW,
    ) -> None:
        self._services = services
        self._site = site
        self._media = media
        self._copilot = copilot
        self._turns = turns
        self._planner = planner if planner is not None else services.search.planner
        self._context_window = context_window

    @property
    def site(self) -> SiteConfig:
        """The public-site address book shared with the other surfaces."""
        return self._site

    @staticmethod
    def viewer(principal: Principal) -> Viewer:
        """The audience reader a browser principal represents."""
        return Viewer.from_claims(principal.subject, {"groups": sorted(principal.groups)})

    async def media_urls(self, blocks: BlockList) -> dict[str, str]:
        """Resolve every media reference (image, player, file, PDF, card) once."""
        urls: dict[str, str] = {}

        async def remember(media_id: UUID | None) -> None:
            if media_id is None or str(media_id) in urls:
                return
            url = await BlockMedia.url(self._media, media_id)
            if url is not None:
                urls[str(media_id)] = url

        for block in blocks.walk():
            if isinstance(block, ImageBlock):
                await remember(block.media_id)
            elif isinstance(block, (AudioBlock, VideoBlock, FileBlock, DocumentBlock)):
                await remember(block.media_id)
                if isinstance(block, VideoBlock):
                    await remember(block.poster_media_id)
            elif isinstance(block, CardBlock):
                await remember(block.image_media_id)
        return urls

    async def list_documents(self, principal: Principal) -> DocumentListView:
        """One bounded page of the documents this caller may see."""
        return await self._services.documents.list_items(
            DocumentListInput(limit=100),
            viewer=self.viewer(principal),
        )

    async def documents_page(
        self,
        principal: Principal,
        *,
        tag: str | None = None,
    ) -> WebDocumentsPage:
        """The documents list, narrowed by a tag name when one is given."""
        if not tag:
            return WebDocumentsPage(page=await self.list_documents(principal))
        tag_row, items = await self._services.tags.documents_named(
            tag,
            viewer=self.viewer(principal),
            limit=100,
        )
        return WebDocumentsPage(
            page=DocumentListView(items=items, truncated=len(items) == 100),
            tag=TagView.from_tag(tag_row) if tag_row is not None else None,
            filter_name=tag,
        )

    async def search_page(
        self,
        principal: Principal,
        query: SearchPageQuery,
    ) -> WebSearchPage:
        """Run one console search as the signed-in reader.

        The viewer is the browser principal, so the audience predicate is the
        server's, exactly as on the MCP surface: nothing a query names can
        widen what the caller may read. A natural-language request without a
        planner is not run at all -- the page says the capability is absent
        instead of quietly answering a different question.
        """
        natural = self._planner is not None
        if not query.wants_results:
            return WebSearchPage(query=query, natural_enabled=natural)
        if query.mode is SearchMode.NATURAL and not natural:
            return WebSearchPage(query=query, natural_enabled=False)
        filters = await self.search_filters(query)
        if filters is None:
            return WebSearchPage(
                query=query,
                natural_enabled=natural,
                error=WebSearchPage.TAG_UNKNOWN,
            )
        offset = query.cursor.offset if query.cursor is not None else 0
        result = await self._services.search.query(
            SearchQueryInput(
                q=query.q,
                mode=query.mode,
                filters=filters,
                limit=query.limit,
                cursor=query.cursor.encode() if query.cursor is not None else None,
                answer=query.answer,
            ),
            viewer=self.viewer(principal),
        )
        return WebSearchPage(
            query=query,
            result=result,
            natural_enabled=natural,
            next_cursor=(
                SearchCursor(offset=offset + query.limit).encode() if result.truncated else None
            ),
            previous_cursor=(
                SearchCursor(offset=max(offset - query.limit, 0)).encode() if offset > 0 else None
            ),
        )

    async def search_filters(self, query: SearchPageQuery) -> SearchFilters | None:
        """The domain filters of one console query, or ``None`` for an unknown tag."""
        tag_ids: tuple[UUID, ...] = ()
        if query.tag:
            tag = await self._services.tags.resolve_name(query.tag)
            if tag is None:
                return None
            tag_ids = (tag.id,)
        return SearchFilters(
            locales=(query.locale,) if query.locale is not None else (),
            collection_ids=(query.collection,) if query.collection is not None else (),
            tag_ids=tag_ids,
            block_types=(query.block_type,) if query.block_type is not None else (),
            status=(query.status,) if query.status is not None else (),
            sort=query.sort,
        )

    async def home_route(self, locale: str) -> SiteRoute | None:
        """The page bound to the site root in one locale, or ``None``."""
        return await self._services.site_routes.route_for(RoutePurpose.HOME, locale)

    async def read(self, document_id: UUID, principal: Principal | None) -> WebDocumentPage:
        """The published version for a public reader, the head for a caller.

        An anonymous reader only ever sees the active publication of a
        document whose audience is public; anything else is answered as absent.
        An authenticated caller sees the head version their audience admits.
        """
        if principal is None:
            article = await self._services.publications.public_article(document_id, self.CHANNEL)
            if article is None:
                raise DocumentNotFoundError(document_id)
            return WebDocumentPage(
                document=DocumentView.from_document(article.document),
                version=VersionView.from_version(article.version),
                publication=PublicationView.from_publication(article.publication),
                public=True,
                media_urls=await self.media_urls(article.version.blocks),
                tags=tuple(
                    TagView.from_tag(tag)
                    for tag in await self._services.tags.tags_for(article.document.id)
                ),
            )
        detail = await self._services.documents.get(
            DocumentGetInput(document_id=document_id),
            viewer=self.viewer(principal),
        )
        if detail.head is None:
            raise VersionNotFoundError(document_id, "head")
        publication = await self._services.publications.active(document_id, self.CHANNEL)
        return WebDocumentPage(
            document=detail.document,
            version=detail.head,
            publication=(
                PublicationView.from_publication(publication) if publication is not None else None
            ),
            media_urls=await self.media_urls(detail.head.blocks),
            tags=tuple(
                TagView.from_tag(tag)
                for tag in await self._services.tags.tags_for(detail.document.id)
            ),
        )

    async def editor(
        self,
        document_id: UUID,
        principal: Principal,
        *,
        session_id: UUID | None = None,
    ) -> WebEditorPage:
        """The editor's working state: this session's draft if any, else the head.

        Without a session id the page is the picker: the document's sessions are
        listed and no draft is exposed. With one, the draft is exposed only when
        that session is open and owns it; a stale or foreign session is a
        read-only view of its metadata, never a writable form.
        """
        editor = await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        sessions = await self._services.editing_sessions.for_document(document_id)
        session = next((item for item in sessions if item.id == session_id), None)
        stored = await self._services.drafts.current(document_id)
        draft = (
            stored
            if session is not None
            and session.is_open
            and stored is not None
            and stored.session_id == session.id
            else None
        )
        publication = await self._services.publications.active(document_id, self.CHANNEL)
        head = editor.history.latest()
        blocks = (
            draft.blocks
            if draft is not None
            else (head.blocks if head is not None else BlockList.empty())
        )
        viewer = self.viewer(principal)
        suggestions = await self._services.tags.list(
            TagListInput(limit=20, include_empty=True),
            viewer=viewer,
        )
        return WebEditorPage(
            document=editor.document,
            head=head,
            versions=editor.history.versions,
            draft=draft,
            publication=publication,
            blocks=blocks,
            title=draft.title if draft is not None else editor.document.title,
            media_urls=await self.media_urls(blocks),
            tags=await self._services.tags.tags_for(document_id),
            primary_tag=await self._services.tags.primary_name(document_id),
            tag_suggestions=suggestions.items,
            findings=self._services.publications.report(
                head.blocks if head is not None else blocks
            ).findings,
            a11y_gate=self._services.publications.gate,
            session=session,
            sessions=sessions,
        )

    async def working_copy(
        self,
        document_id: UUID,
        principal: Principal,
        session_id: UUID,
    ) -> WebWorkingCopyPage | None:
        """The autosaved copy of an open or stale session, for a read-only preview."""
        editor = await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        sessions = await self._services.editing_sessions.for_document(document_id)
        session = next((item for item in sessions if item.id == session_id), None)
        if session is None or session.status not in (SessionStatus.OPEN, SessionStatus.STALE):
            return None
        stored = await self._services.drafts.current(document_id)
        if stored is None or stored.session_id != session.id:
            return None
        blocks = stored.blocks
        return WebWorkingCopyPage(
            document=editor.document,
            session=session,
            draft=stored,
            blocks=blocks,
            media_urls=await self.media_urls(blocks),
        )

    async def begin_editing(
        self,
        document_id: UUID,
        principal: Principal,
        *,
        base_version_id: UUID | None,
        client: SessionClient,
    ) -> IssuedSession:
        """Open the document's editing session for this browser."""
        await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        return await self._services.editing_sessions.begin(
            document_id,
            principal.subject,
            base_version_id=base_version_id,
            client=client,
        )

    async def take_over_editing(
        self,
        session_id: UUID,
        principal: Principal,
        *,
        client: SessionClient,
    ) -> IssuedSession:
        """Take an open session over; the previous holder loses the write right."""
        session = await self._services.editing_sessions.get(session_id)
        if session is None:
            raise EditingSessionNotFoundError(session_id)
        await self._services.documents.editor(session.document_id, viewer=self.viewer(principal))
        return await self._services.editing_sessions.resume(
            session_id, principal.subject, client=client
        )

    async def discard_editing(
        self,
        session_id: UUID,
        principal: Principal,
        *,
        client: SessionClient,
    ) -> EditingSession:
        """Abandon the working copy of an open session."""
        session = await self._services.editing_sessions.get(session_id)
        if session is None:
            raise EditingSessionNotFoundError(session_id)
        await self._services.documents.editor(session.document_id, viewer=self.viewer(principal))
        return await self._services.editing_sessions.discard(
            session_id, principal.subject, client=client
        )

    async def verify_editing(self, session_id: UUID, secret: str) -> EditingSession:
        """The open session this browser's holder secret still controls."""
        return await self._services.editing_sessions.verify(session_id, secret)

    def session_now(self) -> AwareDatetime:
        """The editing clock, for a page that only makes display decisions."""
        return self._services.editing_sessions.clock_now()

    def session_idle_after(self) -> timedelta:
        """The deployment's idle display threshold."""
        return self._services.editing_sessions.idle_after

    async def editing_state(self, session_id: UUID, secret: str | None) -> EditingSessionStateView:
        """Whether this browser still holds the session, for the focus check."""
        session = await self._services.editing_sessions.get(session_id)
        if session is None:
            return EditingSessionStateView(
                session_id=session_id,
                status="missing",
                is_holder=False,
                holder_label=None,
                client_description=None,
                masked_ip=None,
                last_seen_at=self._services.editing_sessions.clock_now(),
            )
        is_holder = False
        if secret and session.is_open:
            try:
                await self._services.editing_sessions.verify(session_id, secret)
                is_holder = True
            except EditingSessionSupersededError:
                is_holder = False
        client = session.holder.client
        return EditingSessionStateView(
            session_id=session.id,
            status=session.status.value,
            is_holder=is_holder,
            holder_label=client.label,
            client_description=client.short_name(client.user_agent),
            masked_ip=client.masked_ip,
            last_seen_at=session.holder.seen_at,
        )

    async def assign_tags(
        self,
        document_id: UUID,
        principal: Principal,
        form: TagsForm,
    ) -> DocumentTagsView:
        """Replace one document's tags from the editor; no version is produced."""
        return await self._services.tags.assign(
            DocumentTagsInput(
                document_id=document_id,
                tags=form.tags,
                primary=form.primary,
            ),
            viewer=self.viewer(principal),
            actor=principal.subject,
        )

    async def tags_page(self, principal: Principal | None) -> WebTagsPage:
        """The tag index, counted over the documents this viewer admits."""
        viewer = (
            self.viewer(principal) if principal is not None else Viewer(subject=self.PUBLIC_READER)
        )
        listing = await self._services.tags.list(
            TagListInput(limit=100, include_empty=False),
            viewer=viewer,
        )
        return WebTagsPage(
            items=tuple(
                WebTagSummary(
                    id=item.id,
                    name=item.name,
                    slug=item.slug,
                    count=item.count or 0,
                )
                for item in listing.items
                if not item.is_internal
            ),
            truncated=listing.truncated,
        )

    async def tag_page(
        self,
        tag_id: UUID,
        principal: Principal | None,
        *,
        page: int = 1,
    ) -> WebTagPage:
        """One tag's admitted documents, newest first, paginated."""
        viewer = (
            self.viewer(principal) if principal is not None else Viewer(subject=self.PUBLIC_READER)
        )
        data = await self._services.tags.page(
            tag_id,
            viewer=viewer,
            page=page,
            limit=self.TAG_PAGE_SIZE,
        )
        return WebTagPage(
            tag=TagView.from_tag(data.tag, count=data.total),
            documents=tuple(DocumentView.from_document(document) for document in data.documents),
            total=data.total,
            page=data.page,
            limit=data.limit,
            has_next=data.has_next,
            has_previous=data.has_previous,
        )

    async def tag_by_slug(
        self,
        slug: str,
        principal: Principal | None,
        *,
        page: int = 1,
    ) -> WebTagPage:
        """One tag addressed by its archive slug, with the same fields."""
        tag = await self._services.tags.resolve_slug(slug)
        if tag is None:
            raise TagNotFoundError(slug)
        return await self.tag_page(tag.id, principal, page=page)

    async def tag_page_by_ref(
        self,
        reference: str,
        principal: Principal | None,
        *,
        page: int = 1,
    ) -> WebTagPage:
        """One tag addressed by its id or its archive slug."""
        try:
            tag_id = UUID(reference)
        except ValueError:
            return await self.tag_by_slug(reference, principal, page=page)
        return await self.tag_page(tag_id, principal, page=page)

    async def admin_tags(self, principal: Principal | None) -> WebAdminTagsPage:
        """Every live tag, with the viewer-admitted count, for management."""
        viewer = (
            self.viewer(principal) if principal is not None else Viewer(subject=self.PUBLIC_READER)
        )
        listing = await self._services.tags.list(
            TagListInput(limit=100, include_empty=True),
            viewer=viewer,
        )
        return WebAdminTagsPage(items=listing.items)

    async def apply_tag_admin(self, form: TagAdminForm, principal: Principal | None) -> int | None:
        """Run one vocabulary management operation the page submitted.

        Returns the number of tags a cleanup removed (or would remove), and
        ``None`` for the operations that do not report a count.
        """
        if principal is None:
            raise ValueError("managing the vocabulary needs a signed-in user")
        actor = principal.subject
        if form.operation == "update":
            if form.tag_id is None:
                raise ValueError("the update operation needs a tag id")
            await self._services.tags.update(
                TagUpdateInput(
                    tag_id=form.tag_id,
                    slug=form.slug,
                    description=form.description,
                    cover_media_id=form.cover_media_id,
                    seo_title=form.seo_title,
                    seo_description=form.seo_description,
                    noindex=form.noindex,
                    is_internal=form.is_internal,
                ),
                actor=actor,
            )
            return None
        if form.operation == "rename":
            if form.tag_id is None or form.name is None:
                raise ValueError("the rename operation needs a tag id and a name")
            await self._services.tags.rename(
                TagRenameInput(tag_id=form.tag_id, name=form.name),
                actor=actor,
            )
            return None
        if form.operation == "merge":
            if form.tag_id is None or form.target_id is None:
                raise ValueError("the merge operation needs a source and a target")
            await self._services.tags.merge(
                TagMergeInput(source_tag_id=form.tag_id, target_tag_id=form.target_id),
                actor=actor,
            )
            return None
        return await self._services.tags.cleanup(dry_run=form.dry_run)

    async def autocomplete(
        self,
        query: str,
        principal: Principal | None,
        *,
        limit: int = 10,
    ) -> TagListView:
        """A bounded prefix page for the editor's tag autocomplete."""
        viewer = (
            self.viewer(principal) if principal is not None else Viewer(subject=self.PUBLIC_READER)
        )
        return await self._services.tags.autocomplete(query, viewer=viewer, limit=limit)

    async def autosave(
        self,
        document_id: UUID,
        principal: Principal,
        form: AutosaveForm,
        *,
        session_id: UUID | None = None,
        holder_secret: str | None = None,
    ) -> DraftView:
        """Store the edited working copy; this never creates a version."""
        await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        current = await self._services.drafts.current(document_id)
        base_revision = form.draft_revision
        if base_revision is None:
            base_revision = current.revision if current is not None else 0
        batch = CommandBatch(
            base_revision=base_revision,
            idempotency_key=f"form:{uuid4()}",
            actor=Actor(kind="human", principal=principal.subject),
            commands=(
                SetDocumentMeta(title=form.title),
                ReplaceBlocks(blocks=BlockEditor.apply(form.editor)),
            ),
        )
        try:
            outcome = await self._services.drafts.apply_commands(
                document_id,
                batch,
                actor=principal.subject,
                session_id=session_id,
                holder=holder_secret,
            )
        except RevisionConflictError as exc:
            # The form path has always reported a stale autosave revision as
            # this domain error; keep that contract while the write itself
            # goes through the command bus.
            raise AutosaveConflictError(document_id, exc.base_revision, exc.revision) from exc
        return DraftView.from_draft(outcome.draft)

    async def narration(self, document_id: UUID, principal: Principal) -> NarrationView:
        """The spoken plan of the working copy, block by block.

        Two reads are enough -- the document and its draft (or head) -- so the
        plan does not pay for the editor page's tag, publication and finding
        queries. An invisible document is already answered as absent by
        ``DocumentService.get``. The segmentation is the domain's own, so an
        editor rendition and a published one say the same thing.
        """
        viewer = self.viewer(principal)
        detail = await self._services.documents.get(
            DocumentGetInput(document_id=document_id), viewer=viewer
        )
        draft = await self._services.drafts.current(document_id)
        if draft is not None:
            blocks = draft.blocks
        elif detail.head is not None:
            blocks = detail.head.blocks
        else:
            blocks = BlockList.empty()
        plan = NarrationPlan.build(
            blocks,
            NumberingPlan.build(blocks),
            NumberLabels(detail.document.language),
            language=detail.document.locale,
        )
        version_id = (
            detail.head.id
            if detail.head is not None
            else (detail.document.head_version_id or document_id)
        )
        return NarrationView.from_plan(version_id, plan)

    async def apply_commands(
        self,
        document_id: UUID,
        principal: Principal,
        payload: CommandBatchInput,
        *,
        session_id: UUID | None = None,
        holder_secret: str | None = None,
    ) -> CommandResultView:
        """Apply the editor's command batch; this never creates a version."""
        await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        outcome = await self._services.drafts.apply_commands(
            document_id,
            payload.to_batch(principal.subject),
            actor=principal.subject,
            session_id=session_id,
            holder=holder_secret,
        )
        return CommandResultView.from_result(outcome.result)

    async def attach_media(
        self,
        document_id: UUID,
        principal: Principal,
        form: MediaUploadForm,
        *,
        data: bytes,
        content_type: str | None,
    ) -> DraftView:
        """Store one uploaded file and insert its block into the working copy.

        An image becomes an :class:`ImageBlock`; any other media (a PDF, for
        example) becomes an :class:`EmbedBlock` placeholder that links to the
        delivery URL -- nothing is framed into the page. The media id is
        derived from the bytes, so the same upload always addresses the same
        object; the storage key is generated here from the id, never from the
        uploaded file name (project rule 6). The result is an autosave, not a
        version.
        """
        editor = await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        draft = await self._services.drafts.current(document_id)
        head = editor.history.latest()
        blocks = list(
            draft.blocks.root if draft is not None else (head.blocks.root if head else ())
        )
        media_id = await BlockMedia.store(self._media, data, content_type=content_type)
        block: Block
        if content_type is not None and content_type.startswith("image/"):
            block = ImageBlock(
                id=BlockEditor.fresh_id(),
                media_id=media_id,
                alt=form.alt,
                caption=form.caption,
            )
        else:
            relative = await BlockMedia.url(self._media, media_id)
            if relative is None:
                raise MediaUnavailableError(
                    f"media {media_id} has no delivery URL",
                    provider=BlockMedia.PROVIDER,
                )
            block = EmbedBlock(
                id=BlockEditor.fresh_id(),
                url=HttpUrl(self.absolute_url(relative)),
                title=form.alt,
            )
        position = min(form.position, len(blocks))
        blocks.insert(position, block)
        request = DraftAutosaveInput(
            document_id=document_id,
            base_version_id=form.base_version_id,
            title=draft.title if draft is not None else editor.document.title,
            blocks=BlockList(root=tuple(blocks)),
            expected_revision=form.draft_revision,
        )
        return await self._services.drafts.autosave(request, actor=principal.subject)

    def absolute_url(self, relative: str) -> str:
        """Make a delivery path absolute against the site's origin.

        The path is kept exactly as the media provider produced it; only the
        scheme and host of the configured public URL are prepended.
        """
        if "://" in relative:
            return relative
        parts = urlsplit(self._site.base_url)
        return f"{parts.scheme}://{parts.netloc}{relative}"

    async def save(
        self,
        document_id: UUID,
        principal: Principal,
        *,
        expected_revision: int | None,
        note: str | None,
        session_id: UUID | None = None,
        holder_secret: str | None = None,
        expected_draft_revision: int | None = None,
    ) -> DocumentDetailView:
        """Promote the working copy into one immutable version."""
        await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        return await self._services.drafts.commit(
            DocumentSaveInput(
                document_id=document_id,
                expected_revision=expected_revision,
                note=note,
                session_id=session_id,
                holder=holder_secret,
                expected_draft_revision=expected_draft_revision,
            ),
            actor=principal.subject,
        )

    async def publish(
        self,
        document_id: UUID,
        principal: Principal,
        *,
        version_id: UUID,
        channel: str = "web",
        acknowledgements: tuple[AcknowledgementInput, ...] = (),
    ) -> PublicationView:
        """Point a channel at one immutable version, through the gate."""
        await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        return await self._services.publications.publish(
            PublishInput(
                document_id=document_id,
                version_id=version_id,
                channel=channel,
                acknowledgements=acknowledgements,
            ),
            actor=principal.subject,
        )

    async def unpublish(
        self,
        document_id: UUID,
        principal: Principal,
        *,
        channel: str = "web",
    ) -> PublicationView:
        """Stop a channel's active pointer without deleting a version."""
        await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        return await self._services.publications.unpublish(
            UnpublishInput(document_id=document_id, channel=channel),
            actor=principal.subject,
        )

    async def versions(self, document_id: UUID, principal: Principal) -> VersionTimelineView:
        """The immutable history of one document, newest first."""
        return await self._services.documents.timeline(
            DocumentVersionListInput(document_id=document_id),
            viewer=self.viewer(principal),
        )

    async def version_diff(
        self,
        document_id: UUID,
        principal: Principal,
        *,
        from_version: str,
        to_version: str,
    ) -> VersionDiffView:
        """Block-level difference between any two versions."""
        return await self._services.documents.diff(
            DocumentDiffInput(
                document_id=document_id,
                from_version=from_version,
                to_version=to_version,
            ),
            viewer=self.viewer(principal),
        )

    async def restore(
        self,
        document_id: UUID,
        principal: Principal,
        form: RestoreForm,
    ) -> DocumentDetailView:
        """Append an old version as a new head version."""
        return await self._services.documents.restore(
            DocumentRestoreInput(
                document_id=document_id,
                version_id=form.version_id,
                expected_revision=form.expected_revision,
                note=form.note,
            ),
            viewer=self.viewer(principal),
            actor=principal.subject,
        )

    async def suggestions(self, document_id: UUID, principal: Principal) -> SuggestionListView:
        """The pending proposals of one document with their diffs."""
        return await self._services.suggestions.pending(
            SuggestionListInput(document_id=document_id),
            viewer=self.viewer(principal),
        )

    async def accept_suggestion(
        self,
        document_id: UUID,
        suggestion_id: UUID,
        principal: Principal,
        form: SuggestionDecisionForm,
    ) -> SuggestionDecisionView:
        """Accept one proposal as a new version."""
        return await self._services.suggestions.accept(
            SuggestionAcceptInput(
                document_id=document_id,
                suggestion_id=suggestion_id,
                expected_revision=form.expected_revision,
            ),
            viewer=self.viewer(principal),
            actor=principal.subject,
        )

    async def reject_suggestion(
        self,
        document_id: UUID,
        suggestion_id: UUID,
        principal: Principal,
    ) -> SuggestionView:
        """Reject one proposal without touching the document."""
        return await self._services.suggestions.reject(
            SuggestionRejectInput(
                document_id=document_id,
                suggestion_id=suggestion_id,
            ),
            viewer=self.viewer(principal),
            actor=principal.subject,
        )

    async def share_page(
        self,
        document_id: UUID,
        principal: Principal,
        *,
        form: ShareForm | None = None,
        errors: tuple[str, ...] = (),
    ) -> WebSharePage:
        """The sharing form, showing the stored policy or a refused submission."""
        detail = await self._services.documents.get(
            DocumentGetInput(document_id=document_id),
            viewer=self.viewer(principal),
        )
        visibility: Visibility = detail.document.visibility
        audience = visibility.audience
        subjects = visibility.subjects
        expires = visibility.expires_at
        if form is not None:
            audience = form.audience
            subjects = form.subjects
            expires = form.expires_at
        return WebSharePage(
            document=detail.document,
            audience=audience,
            subjects_text="\n".join(subjects),
            expires_value=(expires.astimezone(UTC).strftime("%Y-%m-%dT%H:%M") if expires else ""),
            errors=errors,
        )

    async def share(
        self,
        document_id: UUID,
        principal: Principal,
        form: ShareForm,
    ) -> DocumentDetailView:
        """Replace the visibility policy of one document."""
        return await self._services.documents.share(
            DocumentShareInput(
                document_id=document_id,
                visibility=form.visibility(),
                expected_revision=None,
            ),
            viewer=self.viewer(principal),
            actor=principal.subject,
        )

    async def preview(self, document_id: UUID, principal: Principal) -> WebPreviewPage:
        """Render the working copy as a reader would see it.

        The audience check is the ordinary document read: a caller who may
        not see the document gets the same answer as for a missing one. The
        publication pointer is irrelevant here -- a preview shows the draft,
        never the published version.
        """
        editor = await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        draft = await self._services.drafts.current(document_id)
        head = editor.history.latest()
        if draft is not None:
            return WebPreviewPage(
                document=DocumentView.from_document(editor.document),
                title=draft.title,
                blocks=draft.blocks,
                is_draft=True,
                version_no=head.version_no if head is not None else None,
                draft_revision=draft.revision,
            )
        if head is None:
            raise VersionNotFoundError(document_id, "head")
        return WebPreviewPage(
            document=DocumentView.from_document(editor.document),
            title=head.title,
            blocks=head.blocks,
            is_draft=False,
            version_no=head.version_no,
            draft_revision=None,
        )

    async def assist(
        self,
        document_id: UUID,
        principal: Principal,
        form: AssistForm,
        *,
        wait: bool = True,
    ) -> WebAssistPage:
        """One copilot turn grounded on the document the editor is editing.

        The editor read is the access check and the only read: the document
        context is projected from that page's assembled blocks, so the turn
        costs no extra query. A reference must name a block of this document;
        an unconfigured completion client is an explicit capability answer, and
        a failing one leaves the document untouched.

        With a turn store the completion runs as a detached task: ``wait=True``
        (the no-JavaScript form) waits for it and projects its stored events,
        ``wait=False`` (the editor's streaming path) answers with the turn id
        the page follows over SSE. A disconnected request only cancels the
        wait, never the turn.

        Every outcome carries the context meter: the parts of the turn are
        known even when the client is missing or fails, and the cache line is
        filled only from the client's own usage report.
        """
        page = await self.editor(document_id, principal)
        references = form.references
        known = page.blocks.ids()
        unknown = any(reference not in known for reference in references)
        resolution = ReferenceResolution()
        if not unknown:
            head_id = page.head.id if page.head is not None else None
            resolution = ReferenceResolution.resolve(
                tuple(
                    CopilotReference(block_id=reference, base_version_id=head_id)
                    for reference in references
                ),
                page.blocks,
                version_id=head_id,
                language=page.document.language,
            )
        prompt = CopilotPrompt(
            question=form.message,
            context=CopilotContext.of(
                page.document,
                page.blocks,
                title=page.title,
            ),
            references=resolution.text,
        )
        parts = prompt.parts()
        if unknown:
            return WebAssistPage(
                editor=page,
                message=form.message,
                references=references,
                outcome=AssistOutcome.UNKNOWN_REFERENCE,
                events=(CopilotError(code="unknown_reference"),),
                meter=self.context_meter(parts, form, usage=None),
            )
        if self._copilot is None:
            return WebAssistPage(
                editor=page,
                message=form.message,
                references=references,
                outcome=AssistOutcome.UNAVAILABLE,
                events=(CopilotError(code="copilot_unavailable"),),
                meter=self.context_meter(parts, form, usage=None),
            )
        if self._turns is None:
            return await self.direct_answer(page, form, references, parts, prompt)
        session = await self.copilot_session(document_id, principal, page)
        turn = await self._turns.open(session.id, principal.subject)
        self._turns.start(turn.turn_id, prompt)
        if not wait:
            return WebAssistPage(
                editor=page,
                message=form.message,
                references=references,
                outcome=AssistOutcome.PENDING,
                turn_id=turn.turn_id,
                meter=self.context_meter(parts, form, usage=None),
            )
        return await self.await_turn(page, form, references, parts, turn.turn_id)

    async def direct_answer(
        self,
        page: WebEditorPage,
        form: AssistForm,
        references: tuple[str, ...],
        parts: Sequence[tuple[ContextSource, str]],
        prompt: CopilotPrompt,
    ) -> WebAssistPage:
        """Answer inside the request when no turn store is configured."""
        if self._copilot is None:  # pragma: no cover - the caller checked
            raise RuntimeError("no completion client")
        try:
            answer = await self._copilot.answer(prompt)
        except ToolAuthorizationError:
            raise
        except Exception:  # noqa: BLE001 - a failed turn must not break the editor
            return WebAssistPage(
                editor=page,
                message=form.message,
                references=references,
                outcome=AssistOutcome.FAILED,
                events=(CopilotError(code="copilot_failed"),),
                meter=self.context_meter(parts, form, usage=None),
            )
        return WebAssistPage(
            editor=page,
            message=form.message,
            references=references,
            answer=answer.answer,
            warnings=answer.warnings,
            events=(MessageDelta(text=answer.answer),),
            meter=self.context_meter(parts, form, usage=answer.usage),
        )

    async def await_turn(
        self,
        page: WebEditorPage,
        form: AssistForm,
        references: tuple[str, ...],
        parts: Sequence[tuple[ContextSource, str]],
        turn_id: UUID,
    ) -> WebAssistPage:
        """Wait for one turn and project its stored events as the page."""
        if self._turns is None:  # pragma: no cover - the caller checked
            raise RuntimeError("no turn store")
        result = await self._turns.wait(turn_id)
        collection = self.turn_events(await self._turns.events(turn_id))
        if any(isinstance(event, ErrorRaised) and event.code == "refused" for event in collection):
            raise ToolAuthorizationError("copilot", "the copilot turn was refused")
        answer = next(
            (
                event.part.text
                for event in collection
                if isinstance(event, PartCreated) and isinstance(event.part, TextPart)
            ),
            None,
        )
        return WebAssistPage(
            editor=page,
            message=form.message,
            references=references,
            answer=answer or None,
            warnings=result.answer.warnings if result.answer is not None else (),
            outcome=AssistOutcome.of(result.state, collection),
            events=collection,
            meter=self.context_meter(
                parts,
                form,
                usage=result.answer.usage if result.answer is not None else None,
            ),
            turn_id=turn_id,
        )

    @staticmethod
    def turn_events(stored: Sequence[TurnEvent]) -> tuple[CopilotEvent, ...]:
        """Stored event JSON decoded into the typed assistant event union."""
        return tuple(CopilotEventCodec.decode(event.event) for event in stored)

    async def copilot_session(
        self,
        document_id: UUID,
        principal: Principal,
        page: WebEditorPage,
    ) -> CopilotSession:
        """The caller's conversation for this document, created on first use."""
        sessions = await self._services.copilot_sessions.list(principal.subject)
        for session in sessions:
            if session.document_id == document_id:
                return session
        return await self._services.copilot_sessions.create(
            owner=principal.subject,
            document_id=document_id,
            title=page.document.title,
        )

    async def owned_turn(
        self,
        document_id: UUID,
        principal: Principal,
        turn_id: UUID,
    ) -> TurnRecord:
        """One turn of this caller's conversation, or the ordinary 404.

        The document read is the audience check; the session's owner and
        document binding are what make another user's turn indistinguishable
        from a missing one.
        """
        await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        if self._turns is None:
            raise TurnNotFoundError(turn_id)
        record = await self._turns.record(turn_id)
        if record is None:
            raise TurnNotFoundError(turn_id)
        try:
            session = await self._services.copilot_sessions.get(record.session_id)
        except CopilotSessionNotFoundError:
            raise TurnNotFoundError(turn_id) from None
        if session.created_by != principal.subject or session.document_id != document_id:
            raise TurnNotFoundError(turn_id)
        return record

    async def turn_feed(
        self,
        document_id: UUID,
        principal: Principal,
        turn_id: UUID,
        *,
        after_seq: int = 0,
    ) -> TurnFeed:
        """A resumable event feed of one owned turn, from ``after_seq``."""
        record = await self.owned_turn(document_id, principal, turn_id)
        if self._turns is None:  # pragma: no cover - owned_turn checked
            raise TurnNotFoundError(turn_id)
        return self._turns.feed(record.turn_id, after_seq=after_seq)

    async def cancel_turn(
        self,
        document_id: UUID,
        principal: Principal,
        turn_id: UUID,
    ) -> TurnRecord | None:
        """Stop one owned turn; its stored events stay readable."""
        record = await self.owned_turn(document_id, principal, turn_id)
        if self._turns is None:  # pragma: no cover - owned_turn checked
            raise TurnNotFoundError(turn_id)
        return await self._turns.cancel(record.turn_id)

    def context_meter(
        self,
        parts: Sequence[tuple[ContextSource, str]],
        form: AssistForm,
        *,
        usage: UsageReport | None,
    ) -> ContextMeter:
        """The turn's accounting against the model's window or the deployment one.

        The model's window wins only when the completion client reports a
        positive one; otherwise the deployment default is used and the panel
        says so. The cache figure is the client's report, never a guess.
        """
        window = self._copilot.context_window if self._copilot is not None else None
        return ContextMeter.measure(
            parts=parts,
            budget=window if window is not None else self._context_window,
            budget_source=(
                ContextBudgetSource.MODEL if window is not None else ContextBudgetSource.DEPLOYMENT
            ),
            usage=usage,
            previous_total=form.previous_total,
        )

    # --- feeds ------------------------------------------------------------

    #: The viewer an anonymous feed request is listed through. The listing page
    #: only narrows candidates; the publication projection decides what is
    #: actually public, so this subject never widens anything.
    FEED_READER = "feed-reader"

    #: How many documents one site feed scans (the feed's own entry bound).
    FEED_SCAN_LIMIT = FeedChannel.MAX_ENTRIES

    #: How many documents a slug lookup scans; the list port is bounded.
    COLLECTION_SCAN_LIMIT = DocumentListInput.model_fields["limit"].default

    def public_url(self, path: str) -> str:
        """Absolute public URL of one CMS path, keeping the deployment prefix."""
        if "://" in path:
            return path
        return self._site.url(path.lstrip("/"))

    def feed_url(self, path: str, query: FeedQuery) -> str:
        """Absolute address of one feed document, query included."""
        address = self.public_url(path)
        params = query.as_query()
        if not params:
            return address
        return f"{address}?{urlencode(params)}"

    @staticmethod
    def channel_language(query: FeedQuery, fallback: str | None) -> Locale | None:
        """The channel language: the requested filter, else the content's."""
        candidate = str(query.language) if query.language is not None else fallback
        if not candidate:
            return None
        try:
            return Locale(candidate)
        except ValueError:
            return None

    async def feed_entry(
        self,
        document: Document,
        version: DocumentVersion,
        publication: Publication,
        query: FeedQuery,
    ) -> FeedEntry:
        """Project one published version as a syndication entry.

        The entry's identity is document plus version (a version is
        immutable); the author is the version's ``created_by`` string, and
        every link is absolute against the public site. Media is only resolved
        when the feed carries it -- inline in the HTML or as enclosures.
        """
        media: dict[str, HttpUrl] = {}
        if query.media is not FeedMediaMode.OMIT:
            for key, url in (await self.media_urls(version.blocks)).items():
                media[key] = HttpUrl(self.public_url(url))
        title = (version.title or document.title).strip() or str(document.id)
        author = version.created_by.strip() or str(document.id)
        summary = version.summary or document.summary or ""
        return FeedEntry(
            document_id=document.id,
            version_id=version.id,
            title=title[: FeedEntry.MAX_TITLE_LENGTH],
            link=HttpUrl(self.public_url(f"documents/{document.id}")),
            summary=summary[: FeedEntry.MAX_SUMMARY_LENGTH],
            author=author[: FeedEntry.MAX_AUTHOR_LENGTH],
            published=publication.published_at,
            updated=max(publication.published_at, version.created_at),
            blocks=version.blocks,
            media_urls=media,
            tags=document.tags,
        )

    def channel(
        self,
        *,
        title: str,
        description: str,
        link: str,
        feed_path: str,
        query: FeedQuery,
        entries: list[FeedEntry],
        language: str | None,
    ) -> FeedChannel:
        """One typed channel with its entries bounded by the query."""
        return FeedChannel(
            title=title[: FeedChannel.MAX_TITLE_LENGTH],
            description=description[: FeedChannel.MAX_DESCRIPTION_LENGTH],
            link=HttpUrl(link),
            feed_url=HttpUrl(self.feed_url(feed_path, query)),
            language=self.channel_language(query, language),
            entries=tuple(entries[: query.limit]),
        )

    async def published_entry(
        self,
        document_id: UUID,
        query: FeedQuery,
    ) -> FeedEntry | None:
        """The public entry of one document, or ``None`` when it is not public."""
        article = await self._services.publications.public_article(document_id, query.channel)
        if article is None or not query.matches(article.document.language):
            return None
        return await self.feed_entry(article.document, article.version, article.publication, query)

    async def feed_site(
        self,
        principal: Principal | None,
        query: FeedQuery,
    ) -> FeedChannel:
        """The site channel: published public articles, newest first, bounded."""
        viewer = (
            self.viewer(principal) if principal is not None else Viewer(subject=self.FEED_READER)
        )
        listing = await self._services.documents.list_items(
            DocumentListInput(limit=self.FEED_SCAN_LIMIT),
            viewer=viewer,
        )
        entries: list[FeedEntry] = []
        for item in listing.items:
            entry = await self.published_entry(item.id, query)
            if entry is not None:
                entries.append(entry)
        return self.channel(
            title=self._site.title,
            description=self._site.description,
            link=self._site.url(),
            feed_path="feed",
            query=query,
            entries=entries,
            language=self._site.language,
        )

    async def sitemap(self, principal: Principal | None) -> bytes:
        """The public URL set: published articles and public tag archives."""
        viewer = (
            self.viewer(principal) if principal is not None else Viewer(subject=self.FEED_READER)
        )
        listing = await self._services.documents.list_items(
            DocumentListInput(limit=self.FEED_SCAN_LIMIT),
            viewer=viewer,
        )
        entries: list[SitemapEntry] = []
        for item in listing.items:
            article = await self._services.publications.public_article(item.id, self.CHANNEL)
            if article is None:
                continue
            entries.append(
                SitemapEntry(
                    loc=self._site.url(f"documents/{article.document.id}"),
                    lastmod=article.document.updated_at,
                )
            )
        tags = await self._services.tags.list(
            TagListInput(limit=100, include_empty=False),
            viewer=viewer,
        )
        for tag in tags.items:
            if tag.is_internal:
                continue
            entries.append(SitemapEntry(loc=self._site.url(f"tags/{tag.slug}")))
        return SitemapUrlset(entries=tuple(entries)).render()

    async def feed_document(
        self,
        document_id: UUID,
        principal: Principal | None,
        query: FeedQuery,
    ) -> FeedChannel:
        """One document's channel; the head is never followed.

        An anonymous caller only sees a public, actively published document,
        answered as absent otherwise (the reading page's rule). A signed-in
        caller who may see the document gets the version the requested
        channel publishes; without an active pointer the channel is empty.
        """
        entries: list[FeedEntry] = []
        if principal is None:
            article = await self._services.publications.public_article(document_id, query.channel)
            if article is None:
                raise DocumentNotFoundError(document_id)
            document = article.document
            if query.matches(document.language):
                entries.append(
                    await self.feed_entry(document, article.version, article.publication, query)
                )
        else:
            editor = await self._services.documents.editor(
                document_id,
                viewer=self.viewer(principal),
            )
            document = editor.document
            publication = await self._services.publications.active(document_id, query.channel)
            if publication is not None and query.matches(document.language):
                version = editor.history.get(publication.version_id)
                entries.append(await self.feed_entry(document, version, publication, query))
        return self.channel(
            title=document.title,
            description=document.summary or "",
            link=self.public_url(f"documents/{document.id}"),
            feed_path=f"documents/{document.id}/feed",
            query=query,
            entries=entries,
            language=document.language,
        )

    async def feed_collection(
        self,
        collection_id: UUID,
        principal: Principal | None,
        query: FeedQuery,
    ) -> FeedChannel:
        """A collection's channel: its pinned members, as published.

        A member enters only when it is included, pinned, and the pinned
        version is the one actively published on the channel -- a feed never
        follows the head and never exposes an unpublished version. The
        collection itself follows its own visibility policy.
        """
        aggregate = await self._services.collection_composition.get(collection_id)
        collection = aggregate.collection
        if not self.collection_visible(collection, principal):
            raise CollectionNotFoundError(collection_id)
        entries: list[FeedEntry] = []
        for member in aggregate.included():
            if member.pinned_version_id is None:
                continue
            entry = await self.member_entry(member, principal, query)
            if entry is not None:
                entries.append(entry)
        return self.channel(
            title=collection.title,
            description=collection.description or "",
            link=self.public_url(f"collections/{collection.id}"),
            feed_path=f"collections/{collection.id}/feed",
            query=query,
            entries=entries,
            language=None,
        )

    def collection_visible(
        self,
        collection: Collection,
        principal: Principal | None,
    ) -> bool:
        """Whether the audience policy of a collection admits the caller."""
        if principal is None:
            return collection.visibility.is_public_at()
        return collection.visibility.grants(
            self.viewer(principal),
            owner=collection.created_by,
        )

    async def member_entry(
        self,
        member: CollectionMember,
        principal: Principal | None,
        query: FeedQuery,
    ) -> FeedEntry | None:
        """One pinned member as an entry, or ``None`` when it cannot be shown."""
        document_id = member.document_id
        if principal is None:
            article = await self._services.publications.public_article(document_id, query.channel)
            if (
                article is None
                or article.version.id != member.pinned_version_id
                or not query.matches(article.document.language)
            ):
                return None
            return await self.feed_entry(
                article.document, article.version, article.publication, query
            )
        try:
            editor = await self._services.documents.editor(
                document_id,
                viewer=self.viewer(principal),
            )
        except DocumentNotFoundError:
            return None
        publication = await self._services.publications.active(document_id, query.channel)
        if (
            publication is None
            or publication.version_id != member.pinned_version_id
            or not query.matches(editor.document.language)
        ):
            return None
        version = editor.history.get(publication.version_id)
        return await self.feed_entry(editor.document, version, publication, query)

    # --- collections --------------------------------------------------------

    async def collections_page(self, principal: Principal) -> WebCollectionsPage:
        """Every collection the viewer's audience admits, with a member count."""
        viewer = self.viewer(principal)
        listing = await self._services.collections.list_items(
            CollectionListInput(limit=self.COLLECTION_SCAN_LIMIT),
            viewer=viewer,
        )
        summaries = []
        for item in listing.items:
            aggregate = await self._services.collection_composition.get(item.id)
            summaries.append(
                WebCollectionSummary(
                    id=item.id,
                    title=item.name,
                    slug=item.slug,
                    member_count=len(aggregate.members),
                    numbering_scope=aggregate.collection.numbering_scope,
                )
            )
        return WebCollectionsPage(items=tuple(summaries))

    async def collection_page(
        self,
        collection_id: UUID,
        principal: Principal,
    ) -> WebCollectionPage:
        """One collection with its members, version choices and manifest."""
        aggregate = await self._services.collection_composition.get(collection_id)
        members = []
        titles: dict[UUID, str] = {}
        numbers: dict[UUID, int] = {}
        for member in aggregate.ordered():
            page = await self.member_page(member, principal)
            members.append(page)
            titles[member.document_id] = page.title
            for choice in page.versions:
                numbers[choice.id] = choice.version_no
        manifest: WebManifestPage | None = None
        refusal = tuple(
            titles.get(member.document_id, str(member.document_id))
            for member in aggregate.included()
            if member.pinned_version_id is None
        )
        if not refusal:
            compiled = aggregate.compilation()
            manifest = WebManifestPage(
                manifest=compiled,
                entries=tuple(
                    CollectionManifestEntry(
                        position=entry.position,
                        document_id=entry.document_id,
                        document_title=titles.get(entry.document_id, str(entry.document_id)),
                        version_id=entry.version_id,
                        version_no=numbers.get(entry.version_id),
                        role=entry.role,
                    )
                    for entry in compiled.entries
                ),
            )
        landing: WebDocumentPage | None = None
        if aggregate.collection.landing_document_id is not None:
            try:
                landing = await self.read(aggregate.collection.landing_document_id, principal)
            except CmsError:
                landing = None
        return WebCollectionPage(
            collection=aggregate.collection,
            members=tuple(members),
            roles=tuple(CollectionRole),
            landing=landing,
            manifest=manifest,
            refusal=refusal,
        )

    async def member_page(
        self,
        member: CollectionMember,
        principal: Principal,
    ) -> CollectionMemberPage:
        """One member's document projection, versions and pin state."""
        try:
            editor = await self._services.documents.editor(
                member.document_id,
                viewer=self.viewer(principal),
            )
        except DocumentNotFoundError:
            return CollectionMemberPage(
                document_id=member.document_id,
                title=str(member.document_id),
                slug=None,
                position=member.position,
                role=member.role,
                pinned_version_id=member.pinned_version_id,
                pinned_version_no=None,
                excluded=member.excluded,
                readable=False,
            )
        pinned_no: int | None = None
        if member.pinned_version_id is not None:
            try:
                pinned_no = editor.history.get(member.pinned_version_id).version_no
            except VersionNotFoundError:
                pinned_no = None
        return CollectionMemberPage(
            document_id=member.document_id,
            title=editor.document.title,
            slug=editor.document.slug,
            position=member.position,
            role=member.role,
            pinned_version_id=member.pinned_version_id,
            pinned_version_no=pinned_no,
            excluded=member.excluded,
            readable=True,
            versions=tuple(
                VersionChoice.from_version(version) for version in reversed(editor.history.versions)
            ),
        )

    async def resolve_document(
        self,
        reference: str,
        principal: Principal,
    ) -> UUID | None:
        """A document id or slug as its UUID, among documents the caller may see."""
        text = reference.strip()
        try:
            document_id = UUID(text)
        except ValueError:
            listing = await self._services.documents.list_items(
                DocumentListInput(limit=self.COLLECTION_SCAN_LIMIT),
                viewer=self.viewer(principal),
            )
            for item in listing.items:
                if item.slug == text:
                    return item.id
            return None
        try:
            await self._services.documents.get(
                DocumentGetInput(document_id=document_id),
                viewer=self.viewer(principal),
            )
        except DocumentNotFoundError:
            return None
        return document_id

    async def add_collection_member(
        self,
        collection_id: UUID,
        principal: Principal,
        form: MemberAdditionForm,
    ) -> CollectionMember | None:
        """Add one document (by id or slug) at the end with its role."""
        document_id = await self.resolve_document(form.document, principal)
        if document_id is None:
            return None
        return await self._services.collection_composition.add_member(
            collection_id,
            MemberAddition(document_id=document_id, role=form.role),
        )

    async def remove_collection_member(self, collection_id: UUID, document_id: UUID) -> None:
        """Remove one member and close the position gap."""
        await self._services.collection_composition.remove_member(collection_id, document_id)

    async def move_collection_member(
        self,
        collection_id: UUID,
        document_id: UUID,
        direction: MoveDirection,
    ) -> None:
        """Swap one member with its neighbour; the ends stay put."""
        aggregate = await self._services.collection_composition.get(collection_id)
        aggregate.find(document_id)
        order = [member.document_id for member in aggregate.ordered()]
        index = order.index(document_id)
        target = index + (-1 if direction is MoveDirection.UP else 1)
        if not 0 <= target < len(order):
            return
        order[index], order[target] = order[target], order[index]
        await self._services.collection_composition.reorder(collection_id, order)

    async def set_collection_role(
        self,
        collection_id: UUID,
        document_id: UUID,
        role: CollectionRole,
    ) -> CollectionMember:
        """Change one member's role (singleton roles are enforced)."""
        return await self._services.collection_composition.set_role(
            collection_id, document_id, role
        )

    async def pin_collection_member(
        self,
        collection_id: UUID,
        document_id: UUID,
        version_id: UUID | None,
    ) -> CollectionMember:
        """Pin one member to a version of its own document, or unpin it."""
        return await self._services.collection_composition.set_pinned_version(
            collection_id, document_id, version_id
        )

    async def exclude_collection_member(
        self,
        collection_id: UUID,
        document_id: UUID,
        excluded: bool,
    ) -> CollectionMember:
        """Include or exclude one member without losing its place or pin."""
        return await self._services.collection_composition.set_excluded(
            collection_id, document_id, excluded
        )
