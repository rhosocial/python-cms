# src/rhosocial/cms/domain/blocks.py
"""Typed, render-independent block payloads for CMS documents.

A block is a flat payload: a ``type`` discriminator plus the fields of that
type (open decision O6). The union below is the closed vocabulary that may be
persisted. A renderer may still degrade an unknown legacy type to plain text
when reading an old snapshot, but nothing unknown can be saved through these
models.

Nothing here knows about HTML, Jinja or any protocol: sanitisation and
whitelist rendering belong to the adapters (project rule 5).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from typing import Annotated, ClassVar, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    JsonValue,
    RootModel,
    model_validator,
)

from ..errors import BlockNotFoundError


class TextRules:
    """Render-independent rules shared by every free-text block field."""

    MAX_LENGTH: ClassVar[int] = 20_000
    ALLOWED_CONTROL: ClassVar[frozenset[str]] = frozenset({"\n", "\t"})

    @classmethod
    def normalize(cls, value: str) -> str:
        """Canonicalise line endings to LF and reject control characters."""
        normalized = value.replace("\r\n", "\n").replace("\r", "\n")
        for character in normalized:
            if character in cls.ALLOWED_CONTROL:
                continue
            if unicodedata.category(character) == "Cc":
                raise ValueError(
                    "text contains a disallowed control character " f"U+{ord(character):04X}"
                )
        return normalized

    @classmethod
    def require_visible(cls, value: str) -> str:
        """Reject text that is empty or only whitespace."""
        if not value.strip():
            raise ValueError("text must contain at least one non-whitespace character")
        return value


class BlockSchema:
    """Version of the persisted block payload shape.

    Old version rows keep their own number; the domain upgrades or the reader
    falls back when shapes drift (risk R3 in the initiation plan).
    """

    VERSION: ClassVar[int] = 1


type BlockText = Annotated[
    str,
    Field(max_length=TextRules.MAX_LENGTH),
    AfterValidator(TextRules.normalize),
]
type RequiredBlockText = Annotated[
    BlockText,
    AfterValidator(TextRules.require_visible),
]
type BlockId = Annotated[
    str,
    Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$"),
]


class BlockMetaRules:
    """Rules of the namespaced domain metadata a block carries.

    The CMS validates the container only: every namespace starts with
    ``x-`` (for example ``x-legal``) and every value is a JSON object. What a
    namespace means belongs to the domain application that defines it, and
    the CMS preserves it verbatim across every save.
    """

    NAMESPACE = re.compile(r"^x-[a-z][a-z0-9-]*$")
    MAX_NAMESPACES: ClassVar[int] = 20

    @classmethod
    def validate(cls, meta: dict[str, dict[str, JsonValue]]) -> dict[str, dict[str, JsonValue]]:
        """Reject a namespace the CMS would not be able to preserve."""
        if len(meta) > cls.MAX_NAMESPACES:
            raise ValueError(f"a block carries at most {cls.MAX_NAMESPACES} metadata namespaces")
        for namespace in meta:
            if not cls.NAMESPACE.fullmatch(namespace):
                raise ValueError(f"metadata namespace {namespace!r} must look like 'x-<name>'")
        return meta


type BlockMeta = Annotated[dict[str, dict[str, JsonValue]], AfterValidator(BlockMetaRules.validate)]


class BaseBlock(BaseModel):
    """Common shape of every block: a stable id plus the typed payload.

    ``meta`` is the namespaced extension point: the CMS round-trips it and a
    domain application interprets it (never the other way round).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: BlockId
    meta: BlockMeta = Field(default_factory=dict)


class ParagraphBlock(BaseBlock):
    """A run of plain prose."""

    type: Literal["paragraph"] = "paragraph"
    text: RequiredBlockText


class HeadingBlock(BaseBlock):
    """A section heading with an explicit level."""

    type: Literal["heading"] = "heading"
    level: int = Field(ge=1, le=6)
    text: RequiredBlockText


class ListBlock(BaseBlock):
    """An ordered or unordered list of text items."""

    MAX_ITEMS: ClassVar[int] = 1_000

    type: Literal["list"] = "list"
    ordered: bool = False
    items: tuple[RequiredBlockText, ...] = Field(min_length=1, max_length=MAX_ITEMS)


class TableBlock(BaseBlock):
    """A rectangular table with an optional header row."""

    MAX_ROWS: ClassVar[int] = 200
    MAX_COLUMNS: ClassVar[int] = 50

    type: Literal["table"] = "table"
    header: tuple[BlockText, ...] = ()
    rows: tuple[tuple[BlockText, ...], ...] = Field(min_length=1, max_length=MAX_ROWS)

    @model_validator(mode="after")
    def enforce_shape(self) -> Self:
        """Every row has the table width; the width comes from the header."""
        width = len(self.header) if self.header else len(self.rows[0])
        if width == 0:
            raise ValueError("a table needs at least one column")
        if width > self.MAX_COLUMNS:
            raise ValueError(f"a table holds at most {self.MAX_COLUMNS} columns")
        for index, row in enumerate(self.rows):
            if len(row) != width:
                raise ValueError(f"table row {index} has {len(row)} cells, expected {width}")
        return self


class QuoteBlock(BaseBlock):
    """A quotation with an optional attribution."""

    type: Literal["quote"] = "quote"
    text: RequiredBlockText
    attribution: BlockText | None = None


class CodeBlock(BaseBlock):
    """Literal source code with an optional language token."""

    type: Literal["code"] = "code"
    language: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_+#.-]*$",
    )
    text: RequiredBlockText


class MarkdownBlock(BaseBlock):
    """Raw Markdown that only a whitelist renderer may turn into HTML."""

    type: Literal["markdown"] = "markdown"
    text: RequiredBlockText


class LatexBlock(BaseBlock):
    """A LaTeX formula, inline by default or rendered as a display block."""

    type: Literal["latex"] = "latex"
    text: RequiredBlockText
    display: bool = False


class MermaidBlock(BaseBlock):
    """Mermaid diagram source; rendering is the adapter's job."""

    type: Literal["mermaid"] = "mermaid"
    text: RequiredBlockText


class ImageBlock(BaseBlock):
    """A media reference by id, never a path or URL (project rule 6)."""

    type: Literal["image"] = "image"
    media_id: UUID
    alt: BlockText = ""
    caption: BlockText | None = None
    decorative: bool = False

    @model_validator(mode="after")
    def enforce_alt_text(self) -> Self:
        """Non-decorative images need alt text; decorative ones must not have it."""
        if self.decorative:
            if self.alt.strip():
                raise ValueError("a decorative image must not carry alt text")
        elif not self.alt.strip():
            raise ValueError("a non-decorative image requires alt text")
        return self


class DividerBlock(BaseBlock):
    """A thematic break between sections."""

    type: Literal["divider"] = "divider"


class EmbedBlock(BaseBlock):
    """A placeholder for content embedded from elsewhere.

    The reading page never frames the URL: it renders a placeholder card
    that links to the source, so an embed cannot run third-party code inside
    the page (project rule 5).
    """

    type: Literal["embed"] = "embed"
    url: HttpUrl
    title: BlockText = ""


type Block = Annotated[
    ParagraphBlock
    | HeadingBlock
    | ListBlock
    | TableBlock
    | QuoteBlock
    | CodeBlock
    | MarkdownBlock
    | LatexBlock
    | MermaidBlock
    | ImageBlock
    | DividerBlock
    | EmbedBlock,
    Field(discriminator="type"),
]


class BlockList(RootModel[tuple[Block, ...]]):
    """An ordered block sequence as stored in one version snapshot.

    Invariants: at most ``MAX_BLOCKS`` entries and unique block ids. Order is
    meaningful and preserved; lookups are by id.
    """

    model_config = ConfigDict(frozen=True)

    MAX_BLOCKS: ClassVar[int] = 500

    @classmethod
    def empty(cls) -> BlockList:
        """An empty sequence, for a document whose first version is blank."""
        return cls(root=())

    @model_validator(mode="after")
    def enforce_limits(self) -> Self:
        if len(self.root) > self.MAX_BLOCKS:
            raise ValueError(f"a version holds at most {self.MAX_BLOCKS} blocks")
        seen: set[str] = set()
        for block in self.root:
            if block.id in seen:
                raise ValueError(f"duplicate block id {block.id!r}")
            seen.add(block.id)
        return self

    def __len__(self) -> int:
        return len(self.root)

    def blocks(self) -> Iterator[Block]:
        """Iterate over the blocks in document order."""
        return iter(self.root)

    def ids(self) -> tuple[str, ...]:
        """Return the block ids in document order."""
        return tuple(block.id for block in self.root)

    def by_id(self, block_id: str) -> Block:
        """Return the block with ``block_id`` or raise ``BlockNotFoundError``."""
        for block in self.root:
            if block.id == block_id:
                return block
        raise BlockNotFoundError(block_id)

    def section(self, anchor: str) -> BlockList:
        """The anchor block and the section it opens.

        A heading opens a section that runs until the next heading of the same
        or a higher level; any other block is a one-block section. Anchors are
        block ids, which are stable within one immutable version.
        """
        blocks = self.root
        start = next((index for index, block in enumerate(blocks) if block.id == anchor), None)
        if start is None:
            raise BlockNotFoundError(anchor)
        opening = blocks[start]
        if not isinstance(opening, HeadingBlock):
            return BlockList(root=(opening,))
        end = len(blocks)
        for index in range(start + 1, len(blocks)):
            candidate = blocks[index]
            if isinstance(candidate, HeadingBlock) and candidate.level <= opening.level:
                end = index
                break
        return BlockList(root=blocks[start:end])
