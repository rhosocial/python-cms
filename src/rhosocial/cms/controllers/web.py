# src/rhosocial/cms/controllers/web.py
"""Page flows of the CMS Web surface.

The Web adapter is a dumb translator: it parses a form, calls one method here
and renders the answer. These methods call the same application services as the
REST and MCP actions, so a business rule (audience, autosave-not-a-version,
publication pointer) exists once. Controller-level code may read the
persistence ports through those services; the adapter never does.
"""

from __future__ import annotations

from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from ..adapters.identity.base import Principal
from ..adapters.web.forms import AutosaveForm, BlockEditorForm, BlockRow
from ..container import Services
from ..domain import (
    Block,
    BlockList,
    CodeBlock,
    Document,
    DocumentVersion,
    Draft,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    MarkdownBlock,
    MermaidBlock,
    ParagraphBlock,
    Publication,
    QuoteBlock,
    TableBlock,
    Viewer,
)
from ..errors import DocumentNotFoundError, VersionNotFoundError
from ..inputs import (
    DocumentGetInput,
    DocumentListInput,
    DocumentSaveInput,
    DraftAutosaveInput,
    PublishInput,
    UnpublishInput,
)
from ..site import SiteConfig
from ..views import (
    DocumentDetailView,
    DocumentListView,
    DocumentView,
    DraftView,
    PublicationView,
    VersionView,
)

__all__ = ["BlockEditor", "WebDocumentPage", "WebEditorPage", "WebPagesController"]


class WebDocumentPage(BaseModel):
    """One reading page: the version shown and why it was chosen."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    document: DocumentView
    version: VersionView
    publication: PublicationView | None = None
    public: bool = False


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
    }

    #: Fields a new block of each editable kind starts with.
    NEW_DEFAULTS: dict[str, dict[str, object]] = {
        "heading": {"level": 2},
    }

    @classmethod
    def apply(cls, form: BlockEditorForm) -> BlockList:
        """Rebuild the list, then apply the pressed operation."""
        blocks = [cls.build(row) for row in form.rows]
        if form.operation == "add":
            blocks.append(cls.new_block(form.new_type, form.new_text))
        elif form.operation == "remove" and form.target is not None:
            del blocks[form.target]
        elif form.operation in ("move-up", "move-down") and form.target is not None:
            neighbour = form.target - 1 if form.operation == "move-up" else form.target + 1
            if 0 <= neighbour < len(blocks):
                blocks[form.target], blocks[neighbour] = (
                    blocks[neighbour],
                    blocks[form.target],
                )
        return BlockList(root=tuple(blocks))

    @classmethod
    def build(cls, row: BlockRow) -> Block:
        """One row as its typed block, preserving every non-text field."""
        block_class = cls.BLOCK_TYPES.get(row.type)
        if block_class is None:
            raise ValueError(f"unsupported block type {row.type!r}")
        payload: dict[str, object] = {"id": row.id, "type": row.type, **row.extra}
        if row.type in BlockEditorForm.TEXT_TYPES:
            payload["text"] = row.text
        return block_class.model_validate(payload)

    @classmethod
    def new_block(cls, block_type: str, text: str) -> Block:
        """A fresh text block with a server-generated id."""
        block_class = cls.BLOCK_TYPES[block_type]
        payload: dict[str, object] = {
            "id": f"b{uuid4().hex[:12]}",
            "type": block_type,
            "text": text,
            **cls.NEW_DEFAULTS.get(block_type, {}),
        }
        return block_class.model_validate(payload)


class WebPagesController:
    """The page-level use cases behind the Web routes."""

    CHANNEL = "web"

    def __init__(self, services: Services, site: SiteConfig) -> None:
        self._services = services
        self._site = site

    @property
    def site(self) -> SiteConfig:
        """The public-site address book shared with the other surfaces."""
        return self._site

    @staticmethod
    def viewer(principal: Principal) -> Viewer:
        """The audience reader a browser principal represents."""
        return Viewer.from_claims(principal.subject, {"groups": sorted(principal.groups)})

    async def list_documents(self, principal: Principal) -> DocumentListView:
        """One bounded page of the documents this caller may see."""
        return await self._services.documents.list_items(
            DocumentListInput(limit=100),
            viewer=self.viewer(principal),
        )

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
        )

    async def editor(self, document_id: UUID, principal: Principal) -> WebEditorPage:
        """The editor's working state: draft if any, else the head."""
        editor = await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        draft = await self._services.drafts.current(document_id)
        publication = await self._services.publications.active(document_id, self.CHANNEL)
        head = editor.history.latest()
        blocks = draft.blocks if draft is not None else (head.blocks if head else BlockList.empty())
        return WebEditorPage(
            document=editor.document,
            head=head,
            versions=editor.history.versions,
            draft=draft,
            publication=publication,
            blocks=blocks,
            title=draft.title if draft is not None else editor.document.title,
        )

    async def autosave(
        self,
        document_id: UUID,
        principal: Principal,
        form: AutosaveForm,
    ) -> DraftView:
        """Store the edited working copy; this never creates a version."""
        await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        request = DraftAutosaveInput(
            document_id=document_id,
            base_version_id=form.base_version_id,
            title=form.title,
            blocks=BlockEditor.apply(form.editor),
            expected_revision=form.draft_revision,
        )
        return await self._services.drafts.autosave(request, actor=principal.subject)

    async def save(
        self,
        document_id: UUID,
        principal: Principal,
        *,
        expected_revision: int | None,
        note: str | None,
    ) -> DocumentDetailView:
        """Promote the working copy into one immutable version."""
        await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        return await self._services.drafts.commit(
            DocumentSaveInput(
                document_id=document_id,
                expected_revision=expected_revision,
                note=note,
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
    ) -> PublicationView:
        """Point a channel at one immutable version."""
        await self._services.documents.editor(document_id, viewer=self.viewer(principal))
        return await self._services.publications.publish(
            PublishInput(document_id=document_id, version_id=version_id, channel=channel),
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
