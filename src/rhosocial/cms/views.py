# src/rhosocial/cms/views.py
"""Protocol-neutral result envelopes (the V layer).

A V is plain data: no HTTP types, no rendering, no template names. Adapters
turn one into JSON, HTML or an MCP result; the action that builds it never
knows which. Projections here are read-only snapshots of domain values, so a
domain change cannot silently mutate an already-returned envelope.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .domain import (
    AccessibilityGate,
    AccessibilityReport,
    BlockDiff,
    BlockList,
    Collection,
    CommandResult,
    Document,
    DocumentVersion,
    Draft,
    EditingSession,
    FilterIssue,
    Finding,
    FindingCode,
    FindingSeverity,
    HeadingBlock,
    NarrationPlan,
    PublicArticle,
    Publication,
    SearchAnswer,
    SearchCandidate,
    SearchFilters,
    SearchMode,
    SearchPlan,
    SearchSuggestion,
    SearchSuggestionKind,
    SegmentSource,
    SessionStatus,
    SiteRoute,
    SpeechKind,
    SpeechPause,
    SpeechSegment,
    Suggestion,
    SuggestionAcceptance,
    SuggestionStatus,
    Tag,
    Visibility,
)
from .domain.anchor import AnchorSelector, ContentAnchor
from .domain.blocks import BaseBlock


class DocumentView(BaseModel):
    """Projection of one document's metadata and head state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    slug: str
    locale: str
    language: str
    translation_group: UUID
    title: str
    summary: str | None
    kind: str = "article"
    layout: str = "article"
    status: str
    tags: tuple[str, ...]
    collection_id: UUID | None
    metadata: dict[str, Any]
    metadata_schema_version: int | None
    visibility: Visibility
    head_version_id: UUID | None
    revision: int
    created_by: str
    updated_by: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_document(cls, document: Document) -> DocumentView:
        """Project a domain document."""
        return cls(
            id=document.id,
            slug=document.slug,
            locale=document.locale.root,
            language=document.language,
            translation_group=document.translation_group,
            title=document.title,
            summary=document.summary,
            kind=document.kind.value,
            layout=document.layout.value,
            status=document.status.value,
            tags=document.tags,
            collection_id=document.collection_id,
            metadata=document.metadata,
            metadata_schema_version=document.metadata_schema_version,
            visibility=document.visibility,
            head_version_id=document.head_version_id,
            revision=document.revision,
            created_by=document.created_by,
            updated_by=document.updated_by,
            created_at=document.created_at,
            updated_at=document.updated_at,
        )


class VersionView(BaseModel):
    """Projection of one immutable version snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    document_id: UUID
    version_no: int
    title: str
    summary: str | None
    blocks: BlockList
    block_schema_version: int
    note: str | None
    source: str
    base_version_id: UUID | None
    suggestion_id: UUID | None
    created_by: str
    created_at: datetime

    @classmethod
    def from_version(cls, version: DocumentVersion) -> VersionView:
        """Project a domain version."""
        return cls(
            id=version.id,
            document_id=version.document_id,
            version_no=version.version_no,
            title=version.title,
            summary=version.summary,
            blocks=version.blocks,
            block_schema_version=version.block_schema_version,
            note=version.note,
            source=version.source.value,
            base_version_id=version.base_version_id,
            suggestion_id=version.suggestion_id,
            created_by=version.created_by,
            created_at=version.created_at,
        )


class DocumentDetailView(BaseModel):
    """V envelope of ``document.get``: a document and its head version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: DocumentView
    head: VersionView | None = None

    @classmethod
    def from_parts(
        cls,
        document: Document,
        head: DocumentVersion | None,
    ) -> DocumentDetailView:
        """Assemble the envelope from the two domain values."""
        return cls(
            document=DocumentView.from_document(document),
            head=VersionView.from_version(head) if head is not None else None,
        )

    def as_dict(self) -> dict[str, Any]:
        """Plain JSON data for any protocol adapter."""
        return self.model_dump(mode="json")


class CollectionView(BaseModel):
    """Projection of one collection and its schema version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    parent_id: UUID | None
    slug: str
    name: str
    description: str | None
    landing_document_id: UUID | None = None
    metadata_schema: dict[str, Any]
    schema_version: int
    visibility: Visibility
    created_by: str
    updated_by: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_collection(cls, collection: Collection) -> CollectionView:
        """Project a domain collection."""
        return cls(
            id=collection.id,
            parent_id=collection.parent_id,
            slug=collection.slug,
            name=collection.name,
            description=collection.description,
            landing_document_id=collection.landing_document_id,
            metadata_schema=collection.metadata_schema.definition,
            schema_version=collection.metadata_schema.version,
            visibility=collection.visibility,
            created_by=collection.created_by,
            updated_by=collection.updated_by,
            created_at=collection.created_at,
            updated_at=collection.updated_at,
        )


class CollectionListView(BaseModel):
    """Bounded list of collections: the V envelope of ``collection.list``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[CollectionView, ...]
    total: int
    truncated: bool


class DocumentListView(BaseModel):
    """Bounded list of document metadata: the V envelope of ``document.list``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[DocumentView, ...]
    truncated: bool


class CommandOutcome(BaseModel):
    """The applied batch plus the working copy it produced."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    result: CommandResult
    draft: Draft


class CommandResultView(BaseModel):
    """Projection of one applied command batch: the new revision, nothing else."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: int
    applied: tuple[str, ...]
    deduplicated: bool = False

    @classmethod
    def from_result(cls, result: CommandResult) -> CommandResultView:
        return cls(
            revision=result.revision,
            applied=result.applied,
            deduplicated=result.deduplicated,
        )

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class DraftView(BaseModel):
    """Projection of the mutable autosave row (never a version)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: UUID
    document_id: UUID
    base_version_id: UUID | None
    title: str
    summary: str | None
    blocks: BlockList
    block_schema_version: int
    revision: int
    updated_by: str
    updated_at: datetime

    @classmethod
    def from_draft(cls, draft: Draft) -> DraftView:
        """Project a domain autosave."""
        return cls(
            session_id=draft.session_id,
            document_id=draft.document_id,
            base_version_id=draft.base_version_id,
            title=draft.title,
            summary=draft.summary,
            blocks=draft.blocks,
            block_schema_version=draft.block_schema_version,
            revision=draft.revision,
            updated_by=draft.updated_by,
            updated_at=draft.updated_at,
        )


class EditingSessionView(BaseModel):
    """Projection of one editing session (never the holder's secret)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: UUID
    document_id: UUID
    base_version_id: UUID | None
    status: SessionStatus
    created_by: str
    created_at: datetime
    updated_at: datetime
    last_seen_at: datetime
    client_label: str | None
    client_description: str | None
    masked_ip: str | None
    committed_version_id: UUID | None

    @classmethod
    def from_session(cls, session: EditingSession) -> EditingSessionView:
        """Project a session; the client is recognisable, the secret is not."""
        client = session.holder.client
        return cls(
            session_id=session.id,
            document_id=session.document_id,
            base_version_id=session.base_version_id,
            status=session.status,
            created_by=session.created_by,
            created_at=session.created_at,
            updated_at=session.updated_at,
            last_seen_at=session.holder.seen_at,
            client_label=client.label,
            client_description=client.short_name(client.user_agent),
            masked_ip=client.masked_ip,
            committed_version_id=session.committed_version_id,
        )


class EditingSessionStateView(BaseModel):
    """Whether this browser still holds the session, for the editor's focus check."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: UUID
    status: str
    is_holder: bool
    holder_label: str | None
    client_description: str | None
    masked_ip: str | None
    last_seen_at: datetime


class EditingSessionListView(BaseModel):
    """The document's editing sessions, newest activity first."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    sessions: tuple[EditingSessionView, ...]


class IssuedSessionView(BaseModel):
    """A session and the holder's one-time raw secret.

    The secret is returned exactly once, to the client that began or took the
    session over; no read action ever exposes it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    session: EditingSessionView
    holder_secret: str


class FindingView(BaseModel):
    """One accessibility finding as a projection: a code and its data."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: FindingCode
    block_id: str
    severity: FindingSeverity
    params: dict[str, str]

    @classmethod
    def from_finding(cls, finding: Finding) -> FindingView:
        """Project a domain finding without inventing a sentence."""
        return cls(
            code=finding.code,
            block_id=finding.block_id,
            severity=finding.severity,
            params=dict(finding.params),
        )


class AccessibilityView(BaseModel):
    """What the gate saw when a version was published."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    gate: AccessibilityGate
    findings: tuple[FindingView, ...]
    acknowledged: tuple[FindingCode, ...]

    @classmethod
    def from_report(
        cls,
        report: AccessibilityReport,
        *,
        gate: AccessibilityGate,
        acknowledged: tuple[FindingCode, ...],
    ) -> AccessibilityView:
        """Project the report and the codes that were accepted."""
        return cls(
            gate=gate,
            findings=tuple(FindingView.from_finding(finding) for finding in report.findings),
            acknowledged=tuple(sorted(acknowledged, key=lambda code: code.value)),
        )


class NarrationSegmentView(BaseModel):
    """One spoken segment: what to say, where it sits and which block it is."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    block_id: str
    kind: SpeechKind
    text: str
    start: int
    end: int
    pause_after: SpeechPause
    level: int | None = None
    ordinal: str | None = None
    source: SegmentSource

    @classmethod
    def from_segment(cls, segment: SpeechSegment) -> NarrationSegmentView:
        """Project one domain segment without recomputing anything."""
        return cls(
            block_id=segment.block_id,
            kind=segment.kind,
            text=segment.text,
            start=segment.start,
            end=segment.end,
            pause_after=segment.pause_after,
            level=segment.level,
            ordinal=segment.ordinal,
            source=segment.source,
        )


class NarrationPlanView(BaseModel):
    """The spoken plan of one version: its segments and its budget facts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    segments: tuple[NarrationSegmentView, ...]
    total_chars: int
    truncated: bool

    @classmethod
    def from_plan(cls, plan: NarrationPlan) -> NarrationPlanView:
        return cls(
            segments=tuple(NarrationSegmentView.from_segment(segment) for segment in plan.segments),
            total_chars=plan.total_chars,
            truncated=plan.truncated,
        )


class NarrationAudioView(BaseModel):
    """Server-generated audio of one plan, when a deployment produced it.

    ``status`` is the lifecycle of the cached artefact; only ``ready`` carries a
    playable URL. The voice is part of the cache identity, not an input.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    media_id: UUID
    url: str
    content_type: str
    duration_seconds: float | None = None
    status: Literal["pending", "ready", "failed"]
    voice: str
    generated_at: datetime | None = None


class NarrationView(BaseModel):
    """The narration projection of one version: what to speak, and any audio."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version_id: UUID
    language: str
    plan: NarrationPlanView
    audio: NarrationAudioView | None = None

    @classmethod
    def from_plan(
        cls,
        version_id: UUID,
        plan: NarrationPlan,
        audio: NarrationAudioView | None = None,
    ) -> NarrationView:
        return cls(
            version_id=version_id,
            language=plan.language.root,
            plan=NarrationPlanView.from_plan(plan),
            audio=audio,
        )


class PublicationView(BaseModel):
    """Projection of one publication pointer row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    document_id: UUID
    version_id: UUID
    channel: str
    published_at: datetime
    published_by: str
    active: bool
    deactivated_at: datetime | None
    deactivated_by: str | None
    accessibility: AccessibilityView | None = None

    @classmethod
    def from_publication(
        cls,
        publication: Publication,
        accessibility: AccessibilityView | None = None,
    ) -> PublicationView:
        """Project a domain pointer, with the gate's verdict when publishing."""
        return cls(
            id=publication.id,
            document_id=publication.document_id,
            version_id=publication.version_id,
            channel=publication.channel,
            published_at=publication.published_at,
            published_by=publication.published_by,
            active=publication.active,
            deactivated_at=publication.deactivated_at,
            deactivated_by=publication.deactivated_by,
            accessibility=accessibility,
        )


class PublicArticleView(BaseModel):
    """The public projection: only public visibility plus an active pointer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: DocumentView
    version: VersionView
    publication: PublicationView

    @classmethod
    def from_public_article(cls, article: PublicArticle) -> PublicArticleView:
        """Project an already-checked public article."""
        return cls(
            document=DocumentView.from_document(article.document),
            version=VersionView.from_version(article.version),
            publication=PublicationView.from_publication(article.publication),
        )


class SuggestionView(BaseModel):
    """Projection of one stored suggestion; never a version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    document_id: UUID
    base_version_id: UUID
    action: str
    origin: str
    origin_model: str | None
    proposed_blocks: BlockList
    proposed_title: str | None
    note: str | None
    status: str
    created_by: str
    created_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    applied_version_id: UUID | None

    @classmethod
    def from_suggestion(cls, suggestion: Suggestion) -> SuggestionView:
        """Project a domain suggestion."""
        return cls(
            id=suggestion.id,
            document_id=suggestion.document_id,
            base_version_id=suggestion.base_version_id,
            action=suggestion.action.value,
            origin=suggestion.origin.value,
            origin_model=suggestion.origin_model,
            proposed_blocks=suggestion.proposed_blocks,
            proposed_title=suggestion.proposed_title,
            note=suggestion.note,
            status=suggestion.status.value,
            created_by=suggestion.created_by,
            created_at=suggestion.created_at,
            decided_by=suggestion.decided_by,
            decided_at=suggestion.decided_at,
            applied_version_id=suggestion.applied_version_id,
        )


class SectionView(BaseModel):
    """One section of one immutable version, bounded to ``max_chars``.

    The text is a plain projection (the block kind in brackets, then its
    readable payload), not HTML: an adapter that renders markup does so
    separately, and nothing here can exceed the requested budget.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    version_id: UUID
    version_no: int
    anchor: str
    title: str | None
    text: str
    truncated: bool

    @classmethod
    def from_section(
        cls,
        version: DocumentVersion,
        *,
        anchor: str,
        section: BlockList,
        max_chars: int,
    ) -> SectionView:
        """Project ``section`` of ``version``, cutting it at ``max_chars``."""
        full = "\n\n".join(cls.line_of(block) for block in section.blocks())
        opening = section.root[0] if section.root else None
        return cls(
            document_id=version.document_id,
            version_id=version.id,
            version_no=version.version_no,
            anchor=anchor,
            title=opening.plain_text if isinstance(opening, HeadingBlock) else None,
            text=full[:max_chars],
            truncated=len(full) > max_chars,
        )

    @staticmethod
    def line_of(block: BaseBlock) -> str:
        """One block as a readable line: its kind, text and remaining payload."""
        payload = block.model_dump(mode="json")
        kind = str(payload.pop("type", "block"))
        payload.pop("id", None)
        payload.pop("content", None)
        text: str | None = block.plain_text
        if text is None:
            legacy = payload.pop("text", None)
            text = legacy if isinstance(legacy, str) else None
        if isinstance(text, str):
            rest = f" {json.dumps(payload, ensure_ascii=False)}" if payload else ""
            return f"[{kind}] {text}{rest}"
        return f"[{kind}] {json.dumps(payload, ensure_ascii=False)}"


class VersionTimelineView(BaseModel):
    """The immutable history of one document, newest first."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: DocumentView
    head_version_id: UUID | None
    versions: tuple[VersionView, ...]

    @classmethod
    def from_history(
        cls,
        document: Document,
        versions: tuple[DocumentVersion, ...],
    ) -> VersionTimelineView:
        """Project a full history, ordered by descending version number."""
        ordered = sorted(versions, key=lambda item: item.version_no, reverse=True)
        return cls(
            document=DocumentView.from_document(document),
            head_version_id=document.head_version_id,
            versions=tuple(VersionView.from_version(item) for item in ordered),
        )


class VersionDiffView(BaseModel):
    """A block-level comparison of two immutable versions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    from_version: VersionView
    to_version: VersionView
    diff: BlockDiff

    @classmethod
    def from_versions(
        cls,
        before: DocumentVersion,
        after: DocumentVersion,
    ) -> VersionDiffView:
        """Compare two snapshots of the same document."""
        return cls(
            document_id=before.document_id,
            from_version=VersionView.from_version(before),
            to_version=VersionView.from_version(after),
            diff=BlockDiff.between(before.blocks, after.blocks),
        )


class SuggestionReviewView(BaseModel):
    """One pending suggestion with its diff against the version it targets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    suggestion: SuggestionView
    base_version_no: int
    effective_status: SuggestionStatus
    stale: bool
    diff: BlockDiff


class SuggestionListView(BaseModel):
    """The pending suggestions of one document, oldest first."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: DocumentView
    head_version_id: UUID | None
    head_version_no: int | None = None
    items: tuple[SuggestionReviewView, ...]

    @property
    def total(self) -> int:
        """How many pending suggestions the page carries."""
        return len(self.items)


class SuggestionDecisionView(BaseModel):
    """The outcome of accepting one suggestion: decided proposal and new head."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    suggestion: SuggestionView
    document: DocumentView
    head: VersionView

    @classmethod
    def from_acceptance(cls, acceptance: SuggestionAcceptance) -> SuggestionDecisionView:
        """Project the atomic acceptance the editor produced."""
        return cls(
            suggestion=SuggestionView.from_suggestion(acceptance.suggestion),
            document=DocumentView.from_document(acceptance.document),
            head=VersionView.from_version(acceptance.version),
        )


class DraftCreatedView(BaseModel):
    """The MCP draft-creation envelope: ids plus the links a client opens."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    article_id: UUID
    version: int
    url: str
    edit_url: str


class TagView(BaseModel):
    """One vocabulary entry, with its usage count when a listing projects it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    name: str
    slug: str = ""
    description: str | None = None
    cover_media_id: UUID | None = None
    seo_title: str | None = None
    seo_description: str | None = None
    noindex: bool = False
    is_internal: bool = False
    count: int | None = None

    @classmethod
    def from_tag(cls, tag: Tag, *, count: int | None = None) -> TagView:
        """Project a domain tag, optionally carrying an admitted count."""
        return cls(
            id=tag.id,
            name=tag.name,
            slug=tag.slug,
            description=tag.description,
            cover_media_id=tag.cover_media_id,
            seo_title=tag.seo_title,
            seo_description=tag.seo_description,
            noindex=tag.noindex,
            is_internal=tag.is_internal,
            count=count,
        )


class TagListView(BaseModel):
    """Bounded vocabulary listing: the V envelope of ``tag.list``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[TagView, ...]
    truncated: bool


class TagCleanupView(BaseModel):
    """How many tags a cleanup removed (or would remove)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    removed: int = Field(ge=0)
    dry_run: bool = False


class SiteRouteView(BaseModel):
    """One site slot bound to one page document."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    purpose: str
    locale: str
    route: str | None = None
    document_id: UUID
    path: str

    @classmethod
    def from_route(cls, route: SiteRoute) -> SiteRouteView:
        return cls(
            id=route.id,
            purpose=route.purpose.value,
            locale=route.locale.root,
            route=route.route,
            document_id=route.document_id,
            path=route.path,
        )


class SiteRouteListView(BaseModel):
    """Bounded listing of the site route bindings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[SiteRouteView, ...]


class DocumentTagsView(BaseModel):
    """The document with the tag set its mapping now holds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: DocumentView
    tags: tuple[TagView, ...]

    @classmethod
    def from_parts(cls, document: Document, tags: tuple[Tag, ...]) -> DocumentTagsView:
        """Project the hydrated document and its vocabulary rows."""
        return cls(
            document=DocumentView.from_document(document),
            tags=tuple(TagView.from_tag(tag) for tag in tags),
        )


class SearchSignals(BaseModel):
    """The raw ranking signals of one hit, kept for tuning and debugging.

    ``lexical`` is always present; ``vector`` is the bounded cosine similarity
    of a hit that was part of the nearest-neighbour list and ``None`` otherwise;
    ``trigram`` stays ``None`` until completion scores travel with a hit.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    lexical: float
    vector: float | None = None
    trigram: float | None = None


class SearchHitView(BaseModel):
    """One ranked search hit: identity, snippet, score and freshness."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    version_id: UUID
    block_id: str | None = None
    slug: str
    locale: str
    status: str = ""
    title: str
    headline: str
    score: float
    signals: SearchSignals
    updated_at: datetime
    age_seconds: int
    collection_id: UUID | None
    tags: tuple[str, ...]
    anchor: str

    @classmethod
    def from_candidate(
        cls,
        candidate: SearchCandidate,
        *,
        now: datetime,
        selector: AnchorSelector,
    ) -> SearchHitView:
        """Project one candidate, resolving its content anchor."""
        document = candidate.document
        age = int((now - document.updated_at).total_seconds())
        return cls(
            document_id=document.document_id,
            version_id=document.version_id,
            slug=document.slug,
            locale=document.locale,
            status=document.status.value if document.status is not None else "",
            title=document.title,
            headline=candidate.headline,
            score=candidate.score,
            signals=SearchSignals(lexical=candidate.lexical, vector=candidate.vector),
            updated_at=document.updated_at,
            age_seconds=max(0, age),
            collection_id=document.collection_id,
            tags=document.tags,
            anchor=ContentAnchor.for_document(
                document.document_id,
                selector=selector,
            ).to_uri(),
        )


class CitationView(BaseModel):
    """One grounded citation of an answer: a marker and an immutable target."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    marker: int
    document_id: UUID
    version_id: UUID
    block_id: str | None = None
    title: str
    snippet: str
    anchor: str


class SearchAnswerView(BaseModel):
    """The synthesized answer half of the envelope.

    ``refused`` with a typed ``refusal`` is a normal outcome, never an error:
    ``unavailable`` means no completion client is wired, ``failed`` a
    synthesis that could not be trusted. The text and its citations are
    present exactly when the answer was not refused.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str
    citations: tuple[CitationView, ...] = ()
    refused: bool = False
    refusal: Literal[
        "none",
        "no_results",
        "low_confidence",
        "budget",
        "unavailable",
        "failed",
    ] = "none"
    assumed: tuple[str, ...] = ()

    @classmethod
    def from_answer(
        cls,
        answer: SearchAnswer,
        hits: tuple[SearchHitView, ...],
    ) -> SearchAnswerView:
        """Project a domain answer, resolving every citation against the hits.

        The hit supplies what the answer does not carry: the headline as the
        citation's snippet and the content anchor of this page's scope. A rank
        outside the page cannot resolve and is dropped -- the synthesizer
        already refuses such an answer, so this only keeps the projection
        total.
        """
        by_rank = dict(enumerate(hits, start=1))
        citations: list[CitationView] = []
        for citation in answer.citations:
            hit = by_rank.get(citation.rank)
            if hit is None:
                continue
            citations.append(
                CitationView(
                    marker=citation.rank,
                    document_id=hit.document_id,
                    version_id=hit.version_id,
                    block_id=citation.block_id,
                    title=citation.title,
                    snippet=hit.headline,
                    anchor=hit.anchor,
                )
            )
        return cls(
            text=answer.text,
            citations=tuple(citations),
            refused=answer.refused,
            refusal=answer.refusal.value,
            assumed=answer.assumptions,
        )


class SearchPlanView(BaseModel):
    """The plan a natural-language search ran under, as a surface shows it.

    ``filters`` is the compiled narrowing (ids already resolved by the
    planner's bounded lookup); the label tuples are what the model named, so a
    page can show a tag by name even when it did not resolve. ``issues`` carry
    candidate labels only -- never ids -- and ``assumptions`` are the message
    keys of the defaults that were filled in.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    question: str = Field(min_length=1, max_length=500)
    text: str = Field(min_length=1, max_length=500)
    filters: SearchFilters | None = None
    locale_labels: tuple[str, ...] = ()
    collection_labels: tuple[str, ...] = ()
    tag_labels: tuple[str, ...] = ()
    issues: tuple[FilterIssue, ...] = ()
    assumptions: tuple[str, ...] = ()
    degraded: bool = False
    failure: str = ""

    @classmethod
    def from_plan(cls, question: str, plan: SearchPlan) -> SearchPlanView:
        """Project one planner result without adding or dropping meaning."""
        intent = plan.intent
        return cls(
            question=question,
            text=plan.text,
            filters=plan.filters,
            locale_labels=intent.locale_labels if intent is not None else (),
            collection_labels=intent.collection_labels if intent is not None else (),
            tag_labels=intent.tag_labels if intent is not None else (),
            issues=plan.issues,
            assumptions=plan.assumptions,
            degraded=not plan.planned,
            failure=plan.failure,
        )


class SearchResultListView(BaseModel):
    """The V envelope of a search: bounded hits plus what actually ran."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[SearchHitView, ...]
    mode: SearchMode
    mode_effective: SearchMode
    degraded: bool
    reranked: bool = False
    answer: SearchAnswerView | None = None
    plan: SearchPlanView | None = None
    truncated: bool
    took_ms: int


class SearchSuggestionView(BaseModel):
    """One completion row: what it names, how it reads and how well it scored."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    label: str
    kind: SearchSuggestionKind
    score: float

    @classmethod
    def from_suggestion(cls, suggestion: SearchSuggestion) -> SearchSuggestionView:
        """Project one domain suggestion without changing its meaning."""
        return cls(
            id=suggestion.id,
            label=suggestion.label,
            kind=suggestion.kind,
            score=suggestion.score,
        )


class SearchSuggestionListView(BaseModel):
    """A bounded completion page: vocabulary, never document content."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[SearchSuggestionView, ...]
    truncated: bool
