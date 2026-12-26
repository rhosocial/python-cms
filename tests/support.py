# tests/support.py
"""Deterministic builders shared by the domain tests.

Every value is fixed (UUIDs, timestamps) so a failing assertion is
reproducible across machines. Helpers are grouped in classes to keep the
project's fully object-oriented rule.
"""

from datetime import UTC, datetime
from uuid import UUID

from rhosocial.cms.domain import (
    AudioBlock,
    BaseBlock,
    BlockList,
    CardBlock,
    ChemistryBlock,
    ChemistryKind,
    CodeBlock,
    Collection,
    CollectionSchema,
    Document,
    DocumentBlock,
    DocumentEditor,
    DocumentVersion,
    Draft,
    FileBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    Locale,
    MarkdownBlock,
    MermaidBlock,
    ParagraphBlock,
    Publication,
    QuoteBlock,
    StructureNotation,
    Suggestion,
    SuggestionAction,
    SuggestionOrigin,
    TableBlock,
    Tag,
    TagAssignment,
    TextNode,
    VersionHistory,
    VersionSource,
    VideoBlock,
    Visibility,
)


class Identifiers:
    """Stable UUIDs used across the tests."""

    DOCUMENT = UUID("018f4a1e-0000-7000-8000-000000000001")
    OTHER_DOCUMENT = UUID("018f4a1e-0000-7000-8000-000000000003")
    TRANSLATION_GROUP = UUID("018f4a1e-0000-7000-8000-000000000002")
    OTHER_GROUP = UUID("018f4a1e-0000-7000-8000-000000000004")
    VERSION_1 = UUID("018f4a1e-0000-7000-8000-000000000101")
    VERSION_2 = UUID("018f4a1e-0000-7000-8000-000000000102")
    VERSION_3 = UUID("018f4a1e-0000-7000-8000-000000000103")
    SUGGESTION = UUID("018f4a1e-0000-7000-8000-000000000201")
    MEDIA = UUID("018f4a1e-0000-7000-8000-000000000301")
    COLLECTION = UUID("018f4a1e-0000-7000-8000-000000000401")
    CHILD_COLLECTION = UUID("018f4a1e-0000-7000-8000-000000000402")
    TAG = UUID("018f4a1e-0000-7000-8000-000000000501")
    TAG_ASSIGNMENT = UUID("018f4a1e-0000-7000-8000-000000000502")
    PUBLICATION = UUID("018f4a1e-0000-7000-8000-000000000601")
    PUBLICATION_2 = UUID("018f4a1e-0000-7000-8000-000000000602")


class Times:
    """Stable aware timestamps in increasing order."""

    START = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    EDIT = datetime(2026, 12, 20, 9, 5, tzinfo=UTC)
    EDIT_2 = datetime(2026, 12, 20, 9, 10, tzinfo=UTC)
    EDIT_3 = datetime(2026, 12, 20, 9, 15, tzinfo=UTC)
    EDIT_4 = datetime(2026, 12, 20, 9, 20, tzinfo=UTC)


class Blocks:
    """Block and block-list builders."""

    @staticmethod
    def text(value: str) -> tuple[TextNode, ...]:
        """One plain run as inline content."""
        return (TextNode(text=value),)

    @staticmethod
    def paragraph(
        text: str = "Hello, reader.",
        block_id: str = "b1",
    ) -> ParagraphBlock:
        return ParagraphBlock(id=block_id, content=Blocks.text(text))

    @staticmethod
    def single(
        text: str = "Hello, reader.",
        block_id: str = "b1",
    ) -> BlockList:
        return BlockList(root=(Blocks.paragraph(text, block_id),))

    @staticmethod
    def all_types() -> tuple[BaseBlock, ...]:
        """One valid block of every supported type, in vocabulary order."""
        return (
            ParagraphBlock(id="b1", content=Blocks.text("Prose.")),
            HeadingBlock(id="b2", level=2, content=Blocks.text("Heading")),
            ListBlock(id="b3", items=("one", "two")),
            TableBlock(
                id="b4",
                header=("Name", "Role"),
                rows=(("Ada", "Author"), ("Grace", "Reviewer")),
            ),
            QuoteBlock(id="b5", content=Blocks.text("Quoted."), attribution="RhoSocial"),
            CodeBlock(id="b6", language="python", content=Blocks.text("print('hi')")),
            MarkdownBlock(id="b7", content=Blocks.text("**bold**")),
            LatexBlock(id="b8", content=Blocks.text("E = mc^2"), display=True),
            MermaidBlock(id="b9", content=Blocks.text("graph TD; A-->B;")),
            ImageBlock(id="b10", media_id=Identifiers.MEDIA, alt="A diagram"),
            AudioBlock(id="b11", media_id=Identifiers.MEDIA, title="Theme song"),
            VideoBlock(
                id="b12",
                media_id=Identifiers.MEDIA,
                title="Walkthrough",
                duration=90,
            ),
            FileBlock(
                id="b13",
                media_id=Identifiers.MEDIA,
                display_name="Release bundle",
                mime_type="application/zip",
            ),
            DocumentBlock(
                id="b14",
                media_id=Identifiers.MEDIA,
                display_name="Manual",
                page_count=12,
            ),
            ChemistryBlock(
                id="b15",
                kind=ChemistryKind.STRUCTURE,
                source="CC(=O)O",
                notation=StructureNotation.SMILES,
                alt="Acetic acid",
                compound_name="Acetic acid",
            ),
            CardBlock(
                id="b16",
                title=Blocks.text("Team plan"),
                body=Blocks.text("Everything in Basic, plus reviews."),
                link_url="https://example.com/buy",
                link_label="Choose Team",
            ),
        )


class Documents:
    """Document builders."""

    @staticmethod
    def draft(
        *,
        document_id: UUID = Identifiers.DOCUMENT,
        locale: str = "en",
        slug: str = "getting-started",
        translation_group: UUID = Identifiers.TRANSLATION_GROUP,
        title: str = "Getting started",
        tags: tuple[str, ...] = (),
        collection_id: UUID | None = None,
        visibility: Visibility | None = None,
        head_version_id: UUID | None = None,
        revision: int = 0,
        created_at: datetime = Times.START,
        updated_at: datetime = Times.START,
    ) -> Document:
        return Document(
            id=document_id,
            slug=slug,
            locale=Locale(locale),
            translation_group=translation_group,
            title=title,
            tags=tags,
            collection_id=collection_id,
            visibility=visibility if visibility is not None else Visibility(),
            head_version_id=head_version_id,
            revision=revision,
            created_by="author",
            updated_by="author",
            created_at=created_at,
            updated_at=updated_at,
        )


class Versions:
    """Version builders."""

    @staticmethod
    def first(
        *,
        document: Document,
        version_id: UUID = Identifiers.VERSION_1,
        blocks: BlockList | None = None,
        title: str | None = None,
        at: datetime = Times.EDIT,
    ) -> DocumentVersion:
        return DocumentVersion(
            id=version_id,
            document_id=document.id,
            version_no=1,
            title=title if title is not None else document.title,
            blocks=blocks if blocks is not None else Blocks.single(),
            note="Initial version.",
            created_by="author",
            created_at=at,
        )

    @staticmethod
    def next(
        *,
        document: Document,
        history: VersionHistory,
        version_id: UUID,
        blocks: BlockList | None = None,
        base_version_id: UUID | None = None,
        source: VersionSource = VersionSource.EDIT,
        suggestion_id: UUID | None = None,
        at: datetime = Times.EDIT_2,
    ) -> DocumentVersion:
        return DocumentVersion(
            id=version_id,
            document_id=document.id,
            version_no=history.next_version_no(),
            title=document.title,
            blocks=blocks if blocks is not None else Blocks.single(),
            source=source,
            base_version_id=base_version_id,
            suggestion_id=suggestion_id,
            created_by="author",
            created_at=at,
        )


class Suggestions:
    """Suggestion builders."""

    @staticmethod
    def open(
        *,
        document: Document,
        base_version_id: UUID,
        suggestion_id: UUID = Identifiers.SUGGESTION,
        proposed_blocks: BlockList | None = None,
        proposed_title: str | None = None,
        action: SuggestionAction = SuggestionAction.REWRITE,
        origin: SuggestionOrigin = SuggestionOrigin.HUMAN,
        origin_model: str | None = None,
        at: datetime = Times.EDIT_2,
    ) -> Suggestion:
        return Suggestion(
            id=suggestion_id,
            document_id=document.id,
            base_version_id=base_version_id,
            action=action,
            origin=origin,
            origin_model=origin_model,
            proposed_blocks=(
                proposed_blocks if proposed_blocks is not None else Blocks.single("Suggested text.")
            ),
            proposed_title=proposed_title,
            created_by="reviewer",
            created_at=at,
        )


class Editors:
    """Editor builders."""

    @staticmethod
    def empty(document: Document | None = None) -> DocumentEditor:
        resolved = document if document is not None else Documents.draft()
        return DocumentEditor(
            document=resolved,
            history=VersionHistory(document_id=resolved.id),
        )

    @staticmethod
    def with_versions(count: int = 2) -> DocumentEditor:
        """An editor whose history has ``count`` committed versions."""
        editor = Editors.empty()
        for position in range(count):
            result = editor.save(
                expected_revision=position,
                blocks=Blocks.single(f"Draft {position + 1}."),
                title="Getting started",
                actor="author",
                at=Times.EDIT if position == 0 else Times.EDIT_2,
            )
            editor = DocumentEditor(document=result.document, history=result.history)
        return editor


class Collections:
    """Collection builders."""

    @staticmethod
    def root(
        *,
        collection_id: UUID = Identifiers.COLLECTION,
        slug: str = "handbook",
        name: str = "Handbook",
        schema_definition: dict | None = None,
        schema_version: int = 1,
        visibility: Visibility | None = None,
    ) -> Collection:
        return Collection(
            id=collection_id,
            slug=slug,
            name=name,
            metadata_schema=CollectionSchema(
                definition=schema_definition if schema_definition is not None else {},
                version=schema_version,
            ),
            visibility=visibility if visibility is not None else Visibility(),
            created_by="author",
            updated_by="author",
            created_at=Times.START,
            updated_at=Times.START,
        )

    @staticmethod
    def child(
        parent: Collection,
        *,
        collection_id: UUID = Identifiers.CHILD_COLLECTION,
        slug: str = "child",
        name: str = "Child",
    ) -> Collection:
        return Collection(
            id=collection_id,
            parent_id=parent.id,
            slug=slug,
            name=name,
            created_by="author",
            updated_by="author",
            created_at=Times.START,
            updated_at=Times.START,
        )


class Tags:
    """Tag and membership builders."""

    @staticmethod
    def make(
        *,
        tag_id: UUID = Identifiers.TAG,
        name: str = "cms",
    ) -> Tag:
        return Tag(
            id=tag_id,
            name=name,
            created_by="author",
            created_at=Times.START,
        )

    @staticmethod
    def assignment(
        *,
        document_id: UUID = Identifiers.DOCUMENT,
        tag_id: UUID = Identifiers.TAG,
    ) -> TagAssignment:
        return TagAssignment(
            document_id=document_id,
            tag_id=tag_id,
            assigned_by="author",
            assigned_at=Times.START,
        )


class Drafts:
    """Autosave builders."""

    @staticmethod
    def from_version(
        version: DocumentVersion,
        *,
        session_id: UUID | None = None,
        at: datetime = Times.EDIT_2,
    ) -> Draft:
        from uuid import uuid4

        return Draft.from_version(
            version,
            session_id=session_id or uuid4(),
            actor="author",
            at=at,
        )


class Publications:
    """Publication-pointer builders."""

    @staticmethod
    def publish(
        editor: DocumentEditor,
        *,
        version_id: UUID | None = None,
        channel: str = "web",
        at: datetime = Times.EDIT_3,
    ) -> Publication:
        target = version_id if version_id is not None else editor.history.versions[0].id
        return Publication.publish(
            editor,
            target,
            channel=channel,
            actor="publisher",
            at=at,
        )
