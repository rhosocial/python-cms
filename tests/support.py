# tests/support.py
"""Deterministic builders shared by the domain tests.

Every value is fixed (UUIDs, timestamps) so a failing assertion is
reproducible across machines. Helpers are grouped in classes to keep the
project's fully object-oriented rule.
"""

from datetime import UTC, datetime
from uuid import UUID

from rhosocial.cms.domain import (
    BaseBlock,
    BlockList,
    CodeBlock,
    Document,
    DocumentEditor,
    DocumentVersion,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    Locale,
    MarkdownBlock,
    MermaidBlock,
    ParagraphBlock,
    QuoteBlock,
    Suggestion,
    SuggestionAction,
    SuggestionOrigin,
    TableBlock,
    VersionHistory,
    VersionSource,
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


class Times:
    """Stable aware timestamps in increasing order."""

    START = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    EDIT = datetime(2026, 12, 20, 9, 5, tzinfo=UTC)
    EDIT_2 = datetime(2026, 12, 20, 9, 10, tzinfo=UTC)
    EDIT_3 = datetime(2026, 12, 20, 9, 15, tzinfo=UTC)


class Blocks:
    """Block and block-list builders."""

    @staticmethod
    def paragraph(
        text: str = "Hello, reader.",
        block_id: str = "b1",
    ) -> ParagraphBlock:
        return ParagraphBlock(id=block_id, text=text)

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
            ParagraphBlock(id="b1", text="Prose."),
            HeadingBlock(id="b2", level=2, text="Heading"),
            ListBlock(id="b3", items=("one", "two")),
            TableBlock(
                id="b4",
                header=("Name", "Role"),
                rows=(("Ada", "Author"), ("Grace", "Reviewer")),
            ),
            QuoteBlock(id="b5", text="Quoted.", attribution="RhoSocial"),
            CodeBlock(id="b6", language="python", text="print('hi')"),
            MarkdownBlock(id="b7", text="**bold**"),
            LatexBlock(id="b8", text="E = mc^2", display=True),
            MermaidBlock(id="b9", text="graph TD; A-->B;"),
            ImageBlock(id="b10", media_id=Identifiers.MEDIA, alt="A diagram"),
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
