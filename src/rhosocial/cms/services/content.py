# src/rhosocial/cms/services/content.py
"""Application services behind the first action slice.

Each service owns one aggregate's use cases: it loads through a repository
port, applies the domain transition and persists the result. Actions stay thin
(parse typed input, call one service method, return its V) and no service knows
which protocol invoked it.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar
from uuid import UUID, uuid4

from ..clock import Clock, FixedClock
from ..domain import (
    AccessibilityGate,
    AccessibilityReport,
    BlockDiff,
    CollaborationPolicy,
    Collection,
    CollectionSchema,
    CommandBatch,
    CommandResult,
    Document,
    DocumentEditor,
    DocumentSession,
    DocumentVersion,
    Draft,
    DraftChange,
    EditingSession,
    NarrationPlan,
    PublicArticle,
    Publication,
    ReplaceBlocks,
    Suggestion,
    SuggestionStatus,
    Tag,
    VersionSource,
    Viewer,
)
from ..domain.numbering import NumberingPlan, NumberLabels
from ..errors import (
    AccessibilityAcknowledgementError,
    AccessibilityGateError,
    AutosaveConflictError,
    CollectionNotFoundError,
    DocumentNotFoundError,
    DraftNotFoundError,
    EditingSessionClosedError,
    MetadataError,
    StaleVersionError,
    SuggestionNotFoundError,
    VersionNotFoundError,
)
from ..inputs import (
    CollectionCreateInput,
    CollectionListInput,
    DocumentCreateInput,
    DocumentDiffInput,
    DocumentGetInput,
    DocumentListInput,
    DocumentNarrationInput,
    DocumentRestoreInput,
    DocumentSaveInput,
    DocumentSectionInput,
    DocumentShareInput,
    DocumentVersionGetInput,
    DocumentVersionListInput,
    DraftAutosaveInput,
    PublishInput,
    SuggestionAcceptInput,
    SuggestionCreateInput,
    SuggestionListInput,
    SuggestionRejectInput,
    UnpublishInput,
)
from ..repositories import (
    AccessibilityAckRepository,
    CollectionRepository,
    DocumentRepository,
    DraftChangeRepository,
    DraftRepository,
    InMemoryAccessibilityAckRepository,
    PublicationRepository,
    SuggestionRepository,
)
from ..views import (
    AccessibilityView,
    CollectionListView,
    CollectionView,
    CommandOutcome,
    DocumentDetailView,
    DocumentListView,
    DocumentView,
    DraftView,
    NarrationView,
    PublicationView,
    SectionView,
    SuggestionDecisionView,
    SuggestionListView,
    SuggestionReviewView,
    SuggestionView,
    VersionDiffView,
    VersionTimelineView,
    VersionView,
)
from .sessions import EditingSessionService

if TYPE_CHECKING:
    from ..domain import BlockList
    from .tags import TagService

__all__ = [
    "Clock",
    "CollectionService",
    "DocumentService",
    "DraftService",
    "FixedClock",
    "PublicationService",
    "SuggestionService",
]


class CollectionService:
    """Create and list the collection tree."""

    def __init__(self, collections: CollectionRepository, clock: Clock) -> None:
        self._collections = collections
        self._clock = clock

    async def create(self, request: CollectionCreateInput, *, actor: str) -> CollectionView:
        """Create one collection, refusing a parent that does not exist."""
        if request.parent_id is not None:
            parent = await self._collections.get(request.parent_id)
            if parent is None:
                raise CollectionNotFoundError(request.parent_id)
        now = self._clock.now()
        collection = Collection(
            id=uuid4(),
            parent_id=request.parent_id,
            slug=request.slug,
            name=request.name,
            description=request.description,
            landing_document_id=request.landing_document_id,
            metadata_schema=CollectionSchema(
                definition=request.metadata_schema,
                version=request.schema_version,
            ),
            visibility=request.visibility,
            created_by=actor,
            updated_by=actor,
            created_at=now,
            updated_at=now,
        )
        stored = await self._collections.add(collection)
        return CollectionView.from_collection(stored)

    async def list_items(
        self, request: CollectionListInput, *, viewer: Viewer
    ) -> CollectionListView:
        """List the collections under one parent the viewer's audience admits."""
        collections = await self._collections.list_all()
        if request.parent_id is not None:
            collections = tuple(item for item in collections if item.parent_id == request.parent_id)
        collections = tuple(
            item for item in collections if item.visibility.grants(viewer, owner=item.created_by)
        )
        ordered = tuple(sorted(collections, key=lambda item: (item.slug, item.id)))
        page = ordered[: request.limit]
        return CollectionListView(
            items=tuple(CollectionView.from_collection(item) for item in page),
            total=len(ordered),
            truncated=len(page) < len(ordered),
        )


class DocumentService:
    """Create, read and list documents."""

    def __init__(
        self,
        documents: DocumentRepository,
        collections: CollectionRepository,
        clock: Clock,
        tags: TagService | None = None,
    ) -> None:
        self._documents = documents
        self._collections = collections
        self._clock = clock
        self._tags = tags

    async def get(self, request: DocumentGetInput, *, viewer: Viewer) -> DocumentDetailView:
        """Read one document together with its head version.

        A document whose audience does not admit the caller is answered as
        absent: the reader is told nothing about content it may not see.
        """
        detail = await self._documents.get(request.document_id)
        if detail is None or not detail.document.is_visible_to(viewer):
            raise DocumentNotFoundError(request.document_id)
        return DocumentDetailView.from_parts(detail.document, detail.head)

    async def narration(
        self,
        request: DocumentNarrationInput,
        *,
        viewer: Viewer,
    ) -> NarrationView:
        """Project one version (the head by default) to its spoken plan.

        The plan is the deterministic half of narration: what to say, in which
        order, for which block, with the display numbers the article's own
        language gives them. Audio is a separate, cached materialisation and is
        absent here until a deployment produces it.
        """
        detail = await self._documents.get(request.document_id)
        if detail is None or not detail.document.is_visible_to(viewer):
            raise DocumentNotFoundError(request.document_id)
        if request.version_id is None:
            version = detail.head
            if version is None:
                raise VersionNotFoundError(request.document_id, "head")
        else:
            editor = await self._documents.editor(request.document_id)
            if editor is None:
                raise DocumentNotFoundError(request.document_id)
            version = editor.history.get(request.version_id)
        plan = NarrationPlan.build(
            version.blocks,
            NumberingPlan.build(version.blocks),
            NumberLabels(detail.document.language),
            language=detail.document.locale,
        )
        return NarrationView.from_plan(version.id, plan)

    async def create(self, request: DocumentCreateInput, *, actor: str) -> DocumentDetailView:
        """Create a document and its first immutable version.

        When the document names a collection, the collection's metadata schema
        validates the metadata and the document records the schema version it
        was written against. ``metadata=None`` (absent) and ``metadata={}``
        (explicitly empty) are kept distinct at the input boundary but both are
        validated: an empty mapping must still satisfy the required fields.
        Metadata without a collection is refused rather than stored
        uninterpreted.
        """
        now = self._clock.now()
        metadata: dict[str, Any] = request.metadata if request.metadata is not None else {}
        metadata_schema_version: int | None = None
        if request.collection_id is not None:
            collection = await self._collections.get(request.collection_id)
            if collection is None:
                raise CollectionNotFoundError(request.collection_id)
            metadata = collection.metadata_schema.validate_metadata(metadata)
            metadata_schema_version = collection.metadata_schema.version
        elif request.metadata:
            raise MetadataError("$", "metadata requires the collection that defines its schema")

        tag_rows: tuple[Tag, ...] = ()
        if request.tags:
            if self._tags is not None:
                tag_rows = await self._tags.ensure(request.tags, actor=actor)
            else:
                tag_rows = tuple(
                    Tag(
                        id=uuid4(),
                        name=name,
                        created_by=actor,
                        created_at=now,
                    )
                    for name in request.tags
                )

        document = Document(
            id=uuid4(),
            slug=request.slug,
            locale=request.locale,
            translation_group=request.translation_group or uuid4(),
            title=request.title,
            summary=request.summary,
            kind=request.kind,
            layout=request.layout,
            tags=tuple(
                tag.name
                for tag in sorted(
                    tag_rows,
                    key=lambda tag: (tag.normalized_name, str(tag.id)),
                )
            ),
            collection_id=request.collection_id,
            metadata=metadata,
            metadata_schema_version=metadata_schema_version,
            visibility=request.visibility,
            revision=0,
            created_by=actor,
            updated_by=actor,
            created_at=now,
            updated_at=now,
        )
        version = DocumentVersion(
            id=uuid4(),
            document_id=document.id,
            version_no=1,
            title=request.title,
            summary=request.summary,
            blocks=request.blocks,
            source=VersionSource.EDIT,
            created_by=actor,
            created_at=now,
        )
        document = document.advance_head(version.id, expected_revision=0, at=now)
        detail = await self._documents.create(document, version, tags=tag_rows)
        return DocumentDetailView.from_parts(detail.document, detail.head)

    async def list_items(self, request: DocumentListInput, *, viewer: Viewer) -> DocumentListView:
        """List live documents, newest first, bounded by ``limit``.

        The repository page is filtered by the caller's audience before it is
        returned; ``truncated`` still reflects the unfiltered page, because a
        full page means more rows may exist even when all of them are hidden.
        """
        documents = await self._documents.list_documents(
            collection_id=request.collection_id,
            limit=request.limit,
        )
        return DocumentListView(
            items=tuple(
                DocumentView.from_document(item)
                for item in documents
                if not item.is_page and item.is_visible_to(viewer)
            ),
            truncated=len(documents) == request.limit,
        )

    @staticmethod
    async def readable_editor(
        documents: DocumentRepository,
        document_id: UUID,
        viewer: Viewer,
    ) -> DocumentEditor:
        """The document with its history, if the caller may see it.

        One rule, one place: every service that reads a document for a caller
        answers an invisible document as absent instead of revealing that it
        exists. Audience is not authorization -- the credential's scope is
        checked by the surface before the action runs.
        """
        editor = await documents.editor(document_id)
        if editor is None or not editor.document.is_visible_to(viewer):
            raise DocumentNotFoundError(document_id)
        return editor

    async def get_version(
        self,
        request: DocumentVersionGetInput,
        *,
        viewer: Viewer,
    ) -> VersionView:
        """Read one immutable version by number or id, if the caller may see it."""
        editor = await self.readable_editor(self._documents, request.document_id, viewer)
        return VersionView.from_version(editor.history.find(request.version))

    async def editor(self, document_id: UUID, *, viewer: Viewer) -> DocumentEditor:
        """The document with its history, if the caller may see it."""
        return await self.readable_editor(self._documents, document_id, viewer)

    async def timeline(
        self,
        request: DocumentVersionListInput,
        *,
        viewer: Viewer,
    ) -> VersionTimelineView:
        """The immutable history of one document, newest first."""
        editor = await self.editor(request.document_id, viewer=viewer)
        return VersionTimelineView.from_history(editor.document, editor.history.versions)

    async def diff(
        self,
        request: DocumentDiffInput,
        *,
        viewer: Viewer,
    ) -> VersionDiffView:
        """Compare any two versions of one document at block level."""
        editor = await self.editor(request.document_id, viewer=viewer)
        before = editor.history.find(request.from_version)
        after = editor.history.find(request.to_version)
        return VersionDiffView.from_versions(before, after)

    async def restore(
        self,
        request: DocumentRestoreInput,
        *,
        viewer: Viewer,
        actor: str,
    ) -> DocumentDetailView:
        """Append an old version's content as a new head version.

        Nothing is rewritten: the old snapshot stays exactly as it was and the
        restore is a new row whose base is the restored version. The document
        revision is the optimistic lock, so a stale caller is a 409.
        """
        editor = await self.editor(request.document_id, viewer=viewer)
        result = editor.rollback(
            target_version_id=request.version_id,
            expected_revision=request.expected_revision,
            actor=actor,
            at=self._clock.now(),
            note=request.note,
        )
        detail = await self._documents.commit(result)
        return DocumentDetailView.from_parts(detail.document, detail.head)

    async def share(
        self,
        request: DocumentShareInput,
        *,
        viewer: Viewer,
        actor: str,
    ) -> DocumentDetailView:
        """Replace the visibility policy of a document the caller may see.

        A share is not a version: the head and revision stay put and only the
        metadata row changes. An optional expected revision is checked first
        so a caller that acted on an old read is refused.
        """
        editor = await self.readable_editor(self._documents, request.document_id, viewer)
        if request.expected_revision is not None:
            editor.document.check_revision(request.expected_revision)
        updated = editor.document.with_visibility(
            request.visibility,
            self._clock.now(),
            actor=actor,
        )
        stored = await self._documents.update_document(updated)
        return DocumentDetailView.from_parts(stored, editor.history.latest())

    async def read_section(
        self,
        request: DocumentSectionInput,
        *,
        viewer: Viewer,
    ) -> SectionView:
        """Read one bounded section of one version (the head when unnamed)."""
        editor = await self._documents.editor(request.document_id)
        if editor is None or not editor.document.is_visible_to(viewer):
            raise DocumentNotFoundError(request.document_id)
        if request.version is None:
            version = editor.history.latest()
            if version is None:
                raise VersionNotFoundError(editor.document.id, "head")
        else:
            version = editor.history.find(request.version)
        section = version.blocks.section(request.anchor)
        return SectionView.from_section(
            version,
            anchor=request.anchor,
            section=section,
            max_chars=request.max_chars,
        )


class DraftService:
    """The mutable working copy of one editing session, and its promotion.

    A document has one live editing session (the partial unique index makes it
    a database fact). The draft belongs to that session; every autosave and
    command batch is appended to the session's bounded change log. A save
    commits the current copy as a version and closes the session. Nothing here
    creates a version except :meth:`commit`.
    """

    #: How many working-copy changes one session retains. Rows are never
    #: removed by age; the current draft is the authority, the log is history.
    HISTORY_LIMIT: ClassVar[int] = 200

    def __init__(
        self,
        documents: DocumentRepository,
        drafts: DraftRepository,
        changes: DraftChangeRepository,
        sessions: EditingSessionService,
        clock: Clock,
    ) -> None:
        self._documents = documents
        self._drafts = drafts
        self._changes = changes
        self._sessions = sessions
        self._clock = clock
        self._policy = CollaborationPolicy()

    async def autosave(self, request: DraftAutosaveInput, *, actor: str) -> DraftView:
        """Store the working copy, enforcing the autosave revision."""
        detail = await self._documents.get(request.document_id)
        if detail is None:
            raise DocumentNotFoundError(request.document_id)
        session = await self._session(
            request.document_id,
            actor,
            base_version_id=request.base_version_id,
            session_id=request.session_id,
            holder=request.holder,
        )
        draft = await self._drafts.get(request.document_id)
        if draft is None:
            # A session's draft is created with it; a missing row means the
            # session was opened before this draft table's write landed.
            raise DraftNotFoundError(request.document_id)
        now = self._clock.now()
        successor = draft.next_save(
            blocks=request.blocks,
            title=request.title,
            summary=request.summary,
            actor=actor,
            at=now,
            expected_revision=request.expected_revision,
        )
        stored = await self._drafts.upsert(successor)
        await self._changes.append(
            DraftChange(
                session_id=session.id,
                revision=stored.revision,
                idempotency_key=f"autosave:{uuid4()}",
                actor=actor,
                at=now,
                commands=(ReplaceBlocks(blocks=stored.blocks),),
            )
        )
        await self._changes.trim(session.id, self.HISTORY_LIMIT)
        await self._sessions.touch(session, client=None, at=now)
        return DraftView.from_draft(stored)

    async def apply_commands(
        self,
        document_id: UUID,
        batch: CommandBatch,
        *,
        actor: str,
        session_id: UUID | None = None,
        holder: str | None = None,
    ) -> CommandOutcome:
        """Apply one command batch to the working copy.

        This is the single write path: the form fallback sends one
        ``ReplaceBlocks`` command, the JSON editor and the copilot send
        granular ones. The session enforces the base revision; the change log
        makes a retried batch a no-op even across requests.
        """
        detail = await self._documents.get(document_id)
        if detail is None:
            raise DocumentNotFoundError(document_id)
        session = await self._session(
            document_id,
            actor,
            session_id=session_id,
            holder=holder,
        )
        draft = await self._drafts.get(document_id)
        if draft is None:
            raise DraftNotFoundError(document_id)
        if draft.session_id != session.id:
            raise DraftNotFoundError(document_id)
        remembered = await self._changes.find_key(session.id, batch.idempotency_key)
        if remembered is not None:
            return CommandOutcome(
                result=CommandResult(
                    revision=remembered.revision,
                    applied=(),
                    deduplicated=True,
                ),
                draft=draft,
            )
        working = DocumentSession(
            draft.blocks,
            revision=draft.revision,
            title=draft.title,
            summary=draft.summary,
        )
        result = working.apply(batch, self._policy)
        now = self._clock.now()
        successor = draft.next_save(
            blocks=working.snapshot,
            title=working.title or draft.title,
            summary=working.summary,
            actor=actor,
            at=now,
            expected_revision=draft.revision,
        )
        stored = await self._drafts.upsert(successor)
        await self._changes.append(
            DraftChange(
                session_id=session.id,
                revision=stored.revision,
                idempotency_key=batch.idempotency_key,
                actor=actor,
                at=now,
                commands=batch.commands,
            )
        )
        await self._changes.trim(session.id, self.HISTORY_LIMIT)
        await self._sessions.touch(session, client=None, at=now)
        return CommandOutcome(result=result, draft=stored)

    async def current(self, document_id: UUID) -> Draft | None:
        """The stored working copy of a document, without changing it."""
        return await self._drafts.get(document_id)

    async def commit(self, request: DocumentSaveInput, *, actor: str) -> DocumentDetailView:
        """Promote the current autosave into a new immutable version.

        Checks run before anything is written: the draft's base must still be
        the head, the document revision (when supplied) must match, and the
        draft revision the caller saw must be the one being committed. Any
        mismatch is a conflict (409), never a silent overwrite.
        """
        editor = await self._documents.editor(request.document_id)
        if editor is None:
            raise DocumentNotFoundError(request.document_id)
        draft = await self._drafts.get(request.document_id)
        if draft is None:
            raise DraftNotFoundError(request.document_id)
        session = await self._session_for_draft(draft, actor, request.session_id, request.holder)
        if (
            request.expected_draft_revision is not None
            and request.expected_draft_revision != draft.revision
        ):
            raise AutosaveConflictError(
                request.document_id,
                request.expected_draft_revision,
                draft.revision,
            )
        head = editor.document.head_version_id
        if draft.base_version_id is not None and draft.base_version_id != head:
            raise StaleVersionError(request.document_id, draft.base_version_id, head)
        expected = (
            request.expected_revision
            if request.expected_revision is not None
            else editor.document.revision
        )
        result = editor.save(
            expected_revision=expected,
            blocks=draft.blocks,
            title=draft.title,
            summary=draft.summary,
            note=request.note,
            actor=actor,
            at=self._clock.now(),
        )
        detail = await self._documents.commit(result)
        await self._sessions.mark_committed(session, result.version.id, actor, at=self._clock.now())
        # The working copy is now the version; the next editing session starts
        # from it.
        await self._drafts.delete(request.document_id)
        return DocumentDetailView.from_parts(detail.document, detail.head)

    async def _session(
        self,
        document_id: UUID,
        actor: str,
        *,
        base_version_id: UUID | None = None,
        session_id: UUID | None = None,
        holder: str | None = None,
    ) -> EditingSession:
        """This writer's session: named and verified, or the document's open one.

        A named session must be open; when a holder secret is presented it must
        still be the current one, so a browser that was taken over cannot write.
        Without either (the compatibility path of a form that carries no
        session), the document's open session is used, and one is opened when it
        has none. A session opened here may name an older base version, which
        makes it stale by definition.
        """
        if session_id is not None:
            if holder:
                return await self._sessions.verify(session_id, holder)
            return await self._sessions.require(session_id)
        open_session = await self._sessions.open(document_id)
        if open_session is not None:
            if holder:
                return await self._sessions.verify(open_session.id, holder)
            return open_session
        started = await self._sessions.begin(document_id, actor, base_version_id=base_version_id)
        return started.session

    async def _session_for_draft(
        self,
        draft: Draft,
        actor: str,
        session_id: UUID | None,
        holder: str | None,
    ) -> EditingSession:
        """Resolve and, when a secret is supplied, verify the draft's session."""
        if session_id is not None and session_id != draft.session_id:
            raise EditingSessionClosedError(session_id, "another session owns this working copy")
        if session_id is not None and holder:
            return await self._sessions.verify(session_id, holder)
        return await self._sessions.require(draft.session_id)


class PublicationService:
    """Move and stop the publication pointer of a document."""

    def __init__(
        self,
        documents: DocumentRepository,
        publications: PublicationRepository,
        clock: Clock,
        *,
        acks: AccessibilityAckRepository | None = None,
        gate: AccessibilityGate = AccessibilityGate.WARN,
    ) -> None:
        self._documents = documents
        self._publications = publications
        self._clock = clock
        self._acks = acks or InMemoryAccessibilityAckRepository()
        self._gate = gate

    @property
    def gate(self) -> AccessibilityGate:
        """What this deployment does with findings when publishing."""
        return self._gate

    def report(self, blocks: BlockList) -> AccessibilityReport:
        """The findings of one block tree, as the gate will read them."""
        return AccessibilityReport.evaluate(blocks)

    async def publish(self, request: PublishInput, *, actor: str) -> PublicationView:
        """Bind the chosen immutable version to a channel, through the gate.

        The findings are computed for the exact version being published, never
        for the head: publishing an older snapshot reports what that snapshot
        carries. The gate then decides whether they stop the publish; a
        ``warn`` deployment reports and proceeds, a ``block`` one needs every
        warning code acknowledged for that version first.
        """
        editor = await self._documents.editor(request.document_id)
        if editor is None:
            raise DocumentNotFoundError(request.document_id)
        version = editor.history.get(request.version_id)
        report = AccessibilityReport.evaluate(version.blocks)
        current = report.codes()
        now = self._clock.now()
        unknown = tuple(
            acknowledgement.code.value
            for acknowledgement in request.acknowledgements
            if acknowledgement.code not in current
        )
        if unknown:
            raise AccessibilityAcknowledgementError(request.version_id, unknown)
        recordings = tuple(
            report.acknowledge(
                acknowledgement.code,
                document_id=request.document_id,
                version_id=request.version_id,
                actor=actor,
                reason=acknowledgement.reason,
                at=now,
            )
            for acknowledgement in request.acknowledgements
        )
        if recordings:
            recorded = await self._acks.record(recordings)
        else:
            recorded = await self._acks.recorded(request.document_id, request.version_id)
        accepted = frozenset(acknowledgement.code for acknowledgement in recorded)
        if report.refuses(self._gate, accepted):
            raise AccessibilityGateError(
                request.document_id,
                request.version_id,
                tuple(finding.code.value for finding in report.unacknowledged(accepted)),
            )
        publication: Publication = Publication.publish(
            editor,
            request.version_id,
            channel=request.channel,
            actor=actor,
            at=now,
        )
        stored = await self._publications.publish(publication)
        accessibility = AccessibilityView.from_report(
            report,
            gate=self._gate,
            acknowledged=tuple(sorted(accepted, key=lambda code: code.value)),
        )
        return PublicationView.from_publication(stored, accessibility=accessibility)

    async def unpublish(self, request: UnpublishInput, *, actor: str) -> PublicationView:
        """Deactivate the active pointer, keeping every version."""
        stored = await self._publications.unpublish(
            request.document_id,
            request.channel,
            actor=actor,
            at=self._clock.now(),
        )
        return PublicationView.from_publication(stored)

    async def active(self, document_id: UUID, channel: str = "web") -> Publication | None:
        """The active pointer of one channel, or ``None``."""
        return await self._publications.get_active(document_id, channel)

    async def public_article(
        self,
        document_id: UUID,
        channel: str = "web",
        at: datetime | None = None,
    ) -> PublicArticle | None:
        """The published version, only when it is public and the pointer active."""
        return await self._publications.public_article(document_id, channel, at)


class SuggestionService:
    """Record proposed changes; deciding them is the editor's job."""

    def __init__(
        self,
        suggestions: SuggestionRepository,
        documents: DocumentRepository,
        clock: Clock,
    ) -> None:
        self._suggestions = suggestions
        self._documents = documents
        self._clock = clock

    async def create(self, request: SuggestionCreateInput, *, actor: str) -> SuggestionView:
        """Store one proposal anchored to an existing version.

        The base version must exist in the document's history; it does not
        have to be the head. A proposal against an older version is kept and
        later reads as stale, which is exactly what the domain models.
        """
        editor = await self._documents.editor(request.document_id)
        if editor is None:
            raise DocumentNotFoundError(request.document_id)
        base = editor.history.get(request.base_version_id)
        suggestion = Suggestion(
            id=uuid4(),
            document_id=editor.document.id,
            base_version_id=base.id,
            action=request.action,
            origin=request.origin,
            origin_model=request.origin_model,
            proposed_blocks=request.proposed_blocks,
            proposed_title=request.proposed_title,
            note=request.note,
            created_by=actor,
            created_at=self._clock.now(),
        )
        stored = await self._suggestions.add(suggestion)
        return SuggestionView.from_suggestion(stored)

    async def pending(
        self,
        request: SuggestionListInput,
        *,
        viewer: Viewer,
    ) -> SuggestionListView:
        """The undecided proposals of one document with their diffs.

        A proposal whose base is no longer the head is still listed, marked
        stale: it may be rejected, but it is never applied silently.
        """
        editor = await DocumentService.readable_editor(
            self._documents,
            request.document_id,
            viewer,
        )
        head_id = editor.document.head_version_id
        stored = await self._suggestions.list_for_document(
            request.document_id,
            statuses=frozenset({SuggestionStatus.OPEN, SuggestionStatus.STALE}),
        )
        items = []
        for suggestion in stored:
            base = editor.history.get(suggestion.base_version_id)
            effective = suggestion.effective_status(head_id)
            items.append(
                SuggestionReviewView(
                    suggestion=SuggestionView.from_suggestion(suggestion),
                    base_version_no=base.version_no,
                    effective_status=effective,
                    stale=effective is SuggestionStatus.STALE,
                    diff=BlockDiff.between(base.blocks, suggestion.proposed_blocks),
                )
            )
        head = editor.history.latest()
        return SuggestionListView(
            document=DocumentView.from_document(editor.document),
            head_version_id=head_id,
            head_version_no=head.version_no if head is not None else None,
            items=tuple(items),
        )

    async def accept(
        self,
        request: SuggestionAcceptInput,
        *,
        viewer: Viewer,
        actor: str,
    ) -> SuggestionDecisionView:
        """Accept one proposal as a new version in one atomic decision.

        The proposal must be based on the current head; otherwise it is stale
        and refused (409) -- the only other path is an explicit rebase. The
        document revision is validated as well, so a caller that read an older
        head cannot overwrite a newer one.
        """
        editor = await DocumentService.readable_editor(
            self._documents,
            request.document_id,
            viewer,
        )
        suggestion = await self._suggestions.get(request.suggestion_id)
        if suggestion is None:
            raise SuggestionNotFoundError(request.suggestion_id)
        acceptance = editor.accept_suggestion(
            suggestion,
            expected_revision=request.expected_revision,
            actor=actor,
            at=self._clock.now(),
        )
        await self._documents.accept_suggestion(acceptance)
        return SuggestionDecisionView.from_acceptance(acceptance)

    async def reject(
        self,
        request: SuggestionRejectInput,
        *,
        viewer: Viewer,
        actor: str,
    ) -> SuggestionView:
        """Reject one proposal: only its state changes, never the document."""
        editor = await DocumentService.readable_editor(
            self._documents,
            request.document_id,
            viewer,
        )
        suggestion = await self._suggestions.get(request.suggestion_id)
        if suggestion is None:
            raise SuggestionNotFoundError(request.suggestion_id)
        rejected = editor.reject_suggestion(
            suggestion,
            actor=actor,
            at=self._clock.now(),
        )
        stored = await self._suggestions.save(rejected)
        return SuggestionView.from_suggestion(stored)
