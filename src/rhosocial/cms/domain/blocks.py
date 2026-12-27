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
from enum import StrEnum
from typing import Annotated, ClassVar, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    HttpUrl,
    JsonValue,
    RootModel,
    field_validator,
    model_validator,
)

from ..errors import BlockNotFoundError
from .block_style import BlockStyle, StyleRules
from .inline import BlockContent, TextNode
from .listings import ListingSpec
from .naming import Name, NameRules
from .table_text import TableFormat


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


class SpeechRules:
    """Bounds of the authored spoken text of one block.

    Speech is a sentence or two a reader hears instead of seeing the block
    ("the sum from i equals one to n of lambda i v i equals zero"), so it is
    much shorter than a long description: a long speech is a description.
    """

    MAX_LENGTH: ClassVar[int] = 2_000


class BlockSchema:
    """Version of the persisted block payload shape.

    Version 1 is the legacy text payload (a plain ``text`` string on a
    text-bearing block); version 2 is the inline AST stored under ``content``.
    Old rows keep their own number -- readers accept both and never rewrite a
    snapshot -- while every newly written version is stamped with
    :attr:`VERSION` (risk R3 in the initiation plan).
    """

    LEGACY_TEXT: ClassVar[int] = 1
    VERSION: ClassVar[int] = 2


type BlockText = Annotated[
    str,
    Field(max_length=TextRules.MAX_LENGTH),
    AfterValidator(TextRules.normalize),
]
type BlockDescription = BlockText
type BlockSpeech = Annotated[
    str,
    Field(max_length=SpeechRules.MAX_LENGTH),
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


class LabelRules:
    """Rules of the short, single-line labels a block shows to a reader.

    A label is a title, a display name, an eyebrow or a link label: one line
    (a line break would split whatever marker carries it), bounded, and clean
    of control characters. Labels are visible text, so an empty one is refused
    wherever a field is required.
    """

    MAX_LENGTH: ClassVar[int] = 200

    @classmethod
    def validate(cls, value: str) -> str:
        """Normalise the line endings and refuse anything but a single line."""
        text = TextRules.normalize(value)
        if "\n" in text:
            raise ValueError("a block label is a single line")
        return text


type BlockLabel = Annotated[
    str,
    Field(max_length=LabelRules.MAX_LENGTH),
    AfterValidator(LabelRules.validate),
]
type RequiredBlockLabel = Annotated[BlockLabel, AfterValidator(TextRules.require_visible)]


class LayoutRules:
    """Placement hints a block carries for the container that holds it.

    ``width`` is a relative weight among siblings, not a pixel value: a row
    splits its space by weight, so the bound keeps one child from starving
    the rest. ``align`` is the cross-axis placement. Both are hints only: a
    container interprets them, a top-level block ignores them, and neither
    changes the block's meaning or its projections.
    """

    MIN_WIDTH: ClassVar[float] = 0.01
    MAX_WIDTH: ClassVar[float] = 24.0

    @staticmethod
    def is_unset(value: float | None) -> bool:
        """Serialise an unset hint as absent, keeping ordinary payloads stable."""
        return value is None


class BlockAlign(StrEnum):
    """Cross-axis placement of one block inside its container."""

    START = "start"
    CENTER = "center"
    END = "end"
    STRETCH = "stretch"


type BlockWidth = Annotated[
    float,
    Field(ge=LayoutRules.MIN_WIDTH, le=LayoutRules.MAX_WIDTH),
]


#: The shared name rules under their historical block-facing name.
BlockNameRules = NameRules

type BlockName = Name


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


class LanguageTagRules:
    """Rules of a BCP-47-like language tag naming a block or a captions track.

    The check is deliberately narrow: a primary language subtag of two to eight
    letters followed by hyphen-separated subtags. It accepts ``en``, ``zh-CN``,
    ``pt-BR`` and ``und``, and refuses the spelling mistakes that would make a
    tag unfindable (``en_US``, ``en-``, a bare digit).
    """

    MAX_LENGTH: ClassVar[int] = 64
    PATTERN: ClassVar[re.Pattern[str]] = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")

    @classmethod
    def validate(cls, value: str) -> str:
        """Trim the tag and require a language-plus-subtags shape."""
        text = value.strip()
        if not cls.PATTERN.fullmatch(text):
            raise ValueError(f"{value!r} is not a BCP-47-like language tag")
        return text


type LanguageTag = Annotated[
    str,
    Field(min_length=2, max_length=LanguageTagRules.MAX_LENGTH),
    AfterValidator(LanguageTagRules.validate),
]


class BaseBlockRules:
    """Serialisation rules of the fields every block optionally carries."""

    @staticmethod
    def is_unset(value: object | None) -> bool:
        """Serialise an unset optional field as absent, keeping payloads stable."""
        return value is None


class BaseBlock(BaseModel):
    """Common shape of every block: a stable id plus the typed payload.

    ``name`` is an optional readable alias, unique within one document;
    ``meta`` is the namespaced extension point: the CMS round-trips it and a
    domain application interprets it (never the other way round).

    ``width`` and ``align`` are the layout hints a parent container reads
    (:class:`LayoutRules`). ``lang`` is the natural language of this block's
    prose when it differs from the article language (a mixed-language article);
    it is not a syntax token (``CodeBlock.language`` is that). ``style`` is the
    typed, role-based presentation override (:class:`BlockStyle`): it names
    palette roles, never colours or declarations. All of them are absent from
    the serialised payload when unset, so a block that carries no hint keeps
    its historical shape; they never affect a projection of the block itself.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: BlockId
    name: BlockName | None = None
    meta: BlockMeta = Field(default_factory=dict)
    width: BlockWidth | None = Field(default=None, exclude_if=LayoutRules.is_unset)
    align: BlockAlign | None = Field(default=None, exclude_if=LayoutRules.is_unset)
    lang: LanguageTag | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)
    style: BlockStyle | None = Field(default=None, exclude_if=StyleRules.is_unset)

    @property
    def plain_text(self) -> str | None:
        """The readable text projection, when this block kind carries one.

        A block without text answers ``None``; text-bearing kinds override
        this with their projection, so a reader never has to probe for it.
        """
        return None

    def markdown(self) -> str | None:
        """The Markdown projection, when this block kind carries one."""
        return None

    @property
    def readable_description(self) -> BlockDescription | None:
        """The authored long description, when this block kind declares one.

        The tuple below is the declaration of which kinds carry the field, so
        an adapter reads one accessor instead of probing for the attribute.
        """
        if isinstance(
            self,
            (TableBlock, MermaidBlock, ImageBlock, FileBlock, DocumentBlock, ChemistryBlock),
        ):
            return self.description
        return None

    @property
    def alternative_block_id(self) -> BlockId | None:
        """The id of the block carrying this one's equivalent, when declared."""
        if isinstance(self, (TableBlock, MermaidBlock, ImageBlock, ChemistryBlock)):
            return self.alternative_id
        return None

    @property
    def spoken_summary(self) -> BlockSpeech | None:
        """The authored spoken summary, when this block kind declares one."""
        if isinstance(self, (TableBlock, CodeBlock, LatexBlock, MermaidBlock, ChemistryBlock)):
            return self.speech
        return None


class TextBlock(BaseBlock):
    """Base of every block whose payload is a run of inline nodes.

    ``content`` is the stored AST. A legacy plain string -- either as the
    value of ``content`` or under the old ``text`` key of a snapshot -- is
    upgraded to one text node, so old version rows keep loading unchanged.
    ``plain_text`` is the derived readable projection used for search,
    outlines and the no-JavaScript editor form.
    """

    content: BlockContent

    @model_validator(mode="before")
    @classmethod
    def accept_legacy_text(cls, data: object) -> object:
        """Read an old ``text`` payload as ``content`` without rewriting it."""
        if isinstance(data, dict) and "text" in data:
            values = dict(data)
            legacy = values.pop("text")
            if "content" in values:
                raise ValueError("a block carries content or legacy text, not both")
            values["content"] = legacy
            return values
        return data

    @field_validator("content", mode="before")
    @classmethod
    def coerce_content(cls, value: object) -> object:
        """A bare string (or a list mixing strings) becomes text nodes."""
        if isinstance(value, str):
            return (TextNode(text=value),)
        if isinstance(value, (list, tuple)):
            return tuple(TextNode(text=item) if isinstance(item, str) else item for item in value)
        return value

    @property
    def plain_text(self) -> str:
        """The readable text of the whole inline payload."""
        return "".join(node.plain_text() for node in self.content)

    @property
    def text(self) -> str:
        """Legacy read-only projection: the same value as ``plain_text``."""
        return self.plain_text

    def markdown(self) -> str:
        """The Markdown projection of the inline payload."""
        return "".join(node.markdown() for node in self.content)

    def html(self) -> str:
        """The escaped HTML projection of the inline payload."""
        return "".join(node.html() for node in self.content)


class ParagraphBlock(TextBlock):
    """A run of prose."""

    type: Literal["paragraph"] = "paragraph"


class HeadingBlock(TextBlock):
    """A section heading with an explicit level."""

    type: Literal["heading"] = "heading"
    level: int = Field(ge=1, le=6)


class ListBlock(BaseBlock):
    """An ordered or unordered list of text items."""

    MAX_ITEMS: ClassVar[int] = 1_000

    type: Literal["list"] = "list"
    ordered: bool = False
    items: tuple[RequiredBlockText, ...] = Field(min_length=1, max_length=MAX_ITEMS)


class TableColumnAlign(StrEnum):
    """Horizontal alignment of one table column."""

    START = "start"
    CENTER = "center"
    END = "end"


class TableRules:
    """Serialisation of a table's presentational extras."""

    @staticmethod
    def is_unset(value: tuple[object, ...]) -> bool:
        """An empty presentation list is absent, keeping ordinary tables stable."""
        return not value

    @staticmethod
    def is_default_format(value: TableFormat) -> bool:
        """The default CSV source is absent, so existing tables keep their payload."""
        return value is TableFormat.CSV


class TableBlock(BaseBlock):
    """A rectangular table with an optional header row.

    ``caption`` is the authored table name (a visible caption, not an
    announcement); it is absent from the payload when unset, so an old table
    keeps its shape. ``emphasis_rows`` marks the data rows a reader should
    notice (a total, a highlighted option); it is presentational, so no
    projection changes its text. ``column_align`` gives one alignment per
    column of the table's effective width -- the header when there is one,
    otherwise the first row. ``source_format`` remembers the delimiter the
    author wrote the source in; the rows are the projection it parses to.
    """

    MAX_ROWS: ClassVar[int] = 200
    MAX_COLUMNS: ClassVar[int] = 50

    type: Literal["table"] = "table"
    header: tuple[BlockText, ...] = ()
    rows: tuple[tuple[BlockText, ...], ...] = Field(min_length=1, max_length=MAX_ROWS)
    caption: BlockText | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)
    emphasis_rows: tuple[int, ...] = Field(
        default=(), max_length=MAX_ROWS, exclude_if=TableRules.is_unset
    )
    column_align: tuple[TableColumnAlign, ...] = Field(
        default=(), max_length=MAX_COLUMNS, exclude_if=TableRules.is_unset
    )
    source_format: TableFormat = Field(
        default=TableFormat.CSV, exclude_if=TableRules.is_default_format
    )
    speech: BlockSpeech | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)
    description: BlockDescription | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)
    alternative_id: BlockId | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)

    @property
    def column_count(self) -> int:
        """The table's effective width: its header, or the first data row."""
        return len(self.header) if self.header else len(self.rows[0])

    @model_validator(mode="after")
    def enforce_shape(self) -> Self:
        """Every row has the table width; alignment and emphasis fit it."""
        width = self.column_count
        if width == 0:
            raise ValueError("a table needs at least one column")
        if width > self.MAX_COLUMNS:
            raise ValueError(f"a table holds at most {self.MAX_COLUMNS} columns")
        for index, row in enumerate(self.rows):
            if len(row) != width:
                raise ValueError(f"table row {index} has {len(row)} cells, expected {width}")
        if self.column_align and len(self.column_align) != width:
            raise ValueError(
                f"a table carries one alignment per column: {len(self.column_align)} given, "
                f"{width} expected"
            )
        seen: set[int] = set()
        for index in self.emphasis_rows:
            if not 0 <= index < len(self.rows):
                raise ValueError(f"emphasis row {index} is outside the {len(self.rows)} data rows")
            if index in seen:
                raise ValueError(f"emphasis row {index} is repeated")
            seen.add(index)
        return self


class QuoteBlock(TextBlock):
    """A quotation with an optional attribution."""

    type: Literal["quote"] = "quote"
    attribution: BlockText | None = None


class CodeBlock(TextBlock):
    """Literal source code with an optional language token."""

    type: Literal["code"] = "code"
    language: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_+#.-]*$",
    )
    speech: BlockSpeech | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)


class MarkdownBlock(TextBlock):
    """Raw Markdown that only a whitelist renderer may turn into HTML."""

    type: Literal["markdown"] = "markdown"


class LatexBlock(TextBlock):
    """A LaTeX formula, inline by default or rendered as a display block."""

    type: Literal["latex"] = "latex"
    display: bool = False
    speech: BlockSpeech | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)


class MermaidBlock(TextBlock):
    """Mermaid diagram source; rendering is the adapter's job."""

    type: Literal["mermaid"] = "mermaid"
    speech: BlockSpeech | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)
    description: BlockDescription | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)
    alternative_id: BlockId | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)


class ImageBlock(BaseBlock):
    """A media reference by id, never a path or URL (project rule 6)."""

    type: Literal["image"] = "image"
    media_id: UUID
    alt: BlockText = ""
    caption: BlockText | None = None
    decorative: bool = False
    description: BlockDescription | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)
    alternative_id: BlockId | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)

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

    @model_validator(mode="after")
    def enforce_style_scope(self) -> Self:
        """A divider carries no text, so it cannot carry a text alignment."""
        if self.style is not None and self.style.text_align is not None:
            raise ValueError("a divider block carries no text to align")
        return self


class EmbedBlock(BaseBlock):
    """A placeholder for content embedded from elsewhere.

    The reading page never frames the URL: it renders a placeholder card
    that links to the source, so an embed cannot run third-party code inside
    the page (project rule 5).
    """

    type: Literal["embed"] = "embed"
    url: HttpUrl
    title: BlockText = ""


class MediaRules:
    """Bounds and value rules shared by the blocks that reference media.

    Media is always referenced by id (project rule 6), never by a path or a
    URL: a block stores the id and the adapter resolves it. The remaining
    fields are display metadata, so each is bounded and none is required.
    """

    MAX_DESCRIPTION: ClassVar[int] = 2_000
    MAX_ALT: ClassVar[int] = 1_000
    MAX_DURATION: ClassVar[int] = 86_400
    MAX_BYTES: ClassVar[int] = 1_000_000_000_000
    MAX_PAGES: ClassVar[int] = 10_000
    MAX_MIME: ClassVar[int] = 255

    #: A registered media type: ``type/subtype``, lowercase, no parameters.
    MIME: ClassVar[str] = r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$"

    @classmethod
    def mime(cls, value: str) -> str:
        """Fold case and trim, so ``Image/PNG`` is the declaration ``image/png``."""
        return value.strip().lower()


type MediaMimeType = Annotated[
    str,
    BeforeValidator(MediaRules.mime),
    Field(min_length=3, max_length=MediaRules.MAX_MIME, pattern=MediaRules.MIME),
]
type MediaDescription = Annotated[
    str,
    Field(max_length=MediaRules.MAX_DESCRIPTION),
    AfterValidator(TextRules.normalize),
    AfterValidator(TextRules.require_visible),
]
type BlockAltText = Annotated[
    str,
    Field(max_length=MediaRules.MAX_ALT),
    AfterValidator(TextRules.normalize),
]
type MediaDuration = Annotated[int, Field(gt=0, le=MediaRules.MAX_DURATION)]
type MediaBytes = Annotated[int, Field(ge=0, le=MediaRules.MAX_BYTES)]
type MediaPages = Annotated[int, Field(ge=1, le=MediaRules.MAX_PAGES)]


class CaptionTrack(BaseModel):
    """A captions file attached to a video: its language, its label and its file.

    ``media_id`` is the stored captions file, resolved by the adapter like any
    other media reference (never a path). It stays optional because versions
    written before the field existed carry a label without a file; the gate
    warns about those instead of making old snapshots unreadable.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    language: LanguageTag
    label: RequiredBlockLabel
    media_id: UUID | None = None


class MediaBlock(BaseBlock):
    """Common shape of the blocks that reference one media asset by id.

    The four concrete blocks differ only in their metadata and in which field
    names the visible label (``title`` for audio and video, ``display_name``
    for a file or a PDF). Each one projects to a readable line carrying that
    label plus the stable media reference, and the prose it carries -- a
    transcript, a description -- follows as readable lines. Metadata that only
    describes the asset (a media type, a byte size, a page count, a duration,
    a captions label) is presentation for the HTML card: it is not linearised
    into text, which stays a link plus the content a reader needs.
    """

    MEDIA_LABEL: ClassVar[str] = "Media"
    TITLE_FIELD: ClassVar[str] = "title"

    media_id: UUID

    @property
    def media_title(self) -> str:
        """The visible label of the asset, under this block's own field name."""
        return str(getattr(self, self.TITLE_FIELD))

    @property
    def media_prose(self) -> str:
        """The readable prose this block carries (a transcript or description)."""
        return ""

    @property
    def plain_text(self) -> str:
        """The label, the link-ish media reference and any prose."""
        head = f"{self.MEDIA_LABEL}: {self.media_title} (media: {self.media_id})"
        return "\n".join(part for part in (head, self.media_prose) if part)


class AudioBlock(MediaBlock):
    """An audio asset by id, with an optional transcript and duration."""

    MEDIA_LABEL: ClassVar[str] = "Audio"
    TITLE_FIELD: ClassVar[str] = "title"

    type: Literal["audio"] = "audio"
    title: RequiredBlockLabel
    transcript: RequiredBlockText | None = None
    duration: MediaDuration | None = None

    @property
    def media_prose(self) -> str:
        """The transcript is the searchable content of an audio block."""
        return self.transcript or ""


class VideoBlock(MediaBlock):
    """A video asset by id, with an optional poster, captions and transcript."""

    MEDIA_LABEL: ClassVar[str] = "Video"
    TITLE_FIELD: ClassVar[str] = "title"

    type: Literal["video"] = "video"
    title: RequiredBlockLabel
    poster_media_id: UUID | None = None
    captions: CaptionTrack | None = None
    transcript: RequiredBlockText | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)
    duration: MediaDuration | None = None

    @property
    def media_prose(self) -> str:
        """The transcript is the text alternative of a video block."""
        return self.transcript or ""


class FileBlock(MediaBlock):
    """A downloadable file by id, with an optional media type and size."""

    MEDIA_LABEL: ClassVar[str] = "File"
    TITLE_FIELD: ClassVar[str] = "display_name"

    type: Literal["file"] = "file"
    display_name: RequiredBlockLabel
    mime_type: MediaMimeType | None = None
    byte_size: MediaBytes | None = None
    description: MediaDescription | None = None

    @property
    def media_prose(self) -> str:
        """The description is the readable content of a file block."""
        return self.description or ""


class DocumentBlock(MediaBlock):
    """A paginated document (a PDF) by id, with an optional page count.

    The block type is ``document`` -- the payload is a media reference to a
    fixed-layout file, not to be confused with a CMS :class:`Document`, which
    is the article a version belongs to.
    """

    MEDIA_LABEL: ClassVar[str] = "PDF"
    TITLE_FIELD: ClassVar[str] = "display_name"

    type: Literal["document"] = "document"
    display_name: RequiredBlockLabel
    page_count: MediaPages | None = None
    description: MediaDescription | None = None

    @property
    def media_prose(self) -> str:
        """The description is the readable content of a PDF block."""
        return self.description or ""


class ChemistryKind(StrEnum):
    """What one chemistry block states."""

    REACTION = "reaction"
    FORMULA = "formula"
    STRUCTURE = "structure"


class StructureNotation(StrEnum):
    """The source notation a molecular structure is written in."""

    SMILES = "smiles"
    INCHI = "inchi"
    MOLFILE = "molfile"


class ChemistryBlock(BaseBlock):
    """Chemical content as source, not as an image.

    A reaction or a formula is one line of mhchem source; a molecular structure
    is written in one of three notations and always carries alt text, because
    a structure carries information (the opposite of a decorative image). The
    cross-field rules are enforced here: a structure needs its notation and its
    alt, the other kinds forbid both, and only a reaction carries conditions.
    A structure is never drawn in a text projection -- the name, the notation
    and the source are what a reader without chemistry rendering gets.

    ``compound_name`` is the IUPAC or common name of the substance. It is
    deliberately not ``name``: that field is the document-wide reference alias
    every block carries, and a chemical name ("Acetic acid") is free text that
    would break the alias alphabet and its uniqueness rule.
    """

    type: Literal["chemistry"] = "chemistry"
    kind: ChemistryKind
    source: RequiredBlockText
    notation: StructureNotation | None = None
    alt: BlockAltText | None = None
    compound_name: RequiredBlockLabel | None = None
    caption: BlockText | None = None
    conditions: BlockText | None = None
    speech: BlockSpeech | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)
    description: BlockDescription | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)
    alternative_id: BlockId | None = Field(default=None, exclude_if=BaseBlockRules.is_unset)

    @model_validator(mode="after")
    def enforce_kind(self) -> Self:
        """Each kind carries exactly the fields it can express."""
        if self.kind is ChemistryKind.STRUCTURE:
            if self.notation is None:
                raise ValueError("a structure block requires its source notation")
            if not (self.alt or "").strip():
                raise ValueError("a structure block requires alt text")
        else:
            if "\n" in self.source:
                raise ValueError("a reaction or formula source is a single line")
            if self.notation is not None:
                raise ValueError(
                    f"only a structure block carries a notation, not {self.kind.value}"
                )
            if self.alt is not None:
                raise ValueError(f"only a structure block carries alt text, not {self.kind.value}")
        if self.conditions is not None and self.kind is not ChemistryKind.REACTION:
            raise ValueError("only a reaction block carries conditions")
        return self

    @property
    def written_source(self) -> str:
        """The source as a reader sees it, prefixed by a structure's notation."""
        if self.notation is None:
            return self.source
        return f"{self.notation.value}: {self.source}"

    @property
    def plain_text(self) -> str:
        """The name, the source, the notes and the alt text, readable."""
        parts: list[str] = [self.written_source]
        if self.compound_name:
            parts.insert(0, self.compound_name)
        if self.conditions:
            parts.append(self.conditions)
        if self.caption:
            parts.append(self.caption)
        if self.alt:
            parts.append(self.alt)
        return "\n".join(parts)


class CardBlock(BaseBlock):
    """A compact tile: an eyebrow, a title, a body, an image and one link.

    A card is a normal block, so it may sit inside a group: a row of cards is
    a pricing or feature comparison, one card per option. Title and body are
    inline ASTs like any text-bearing payload. The image is again a media
    reference by id and needs its alt text, and the link is exactly one
    address plus its label -- a half pair is meaningless.
    """

    type: Literal["card"] = "card"
    eyebrow: BlockLabel | None = None
    title: BlockContent
    body: BlockContent
    image_media_id: UUID | None = None
    image_alt: BlockAltText | None = None
    link_url: HttpUrl | None = None
    link_label: BlockLabel | None = None

    @model_validator(mode="after")
    def enforce_shape(self) -> Self:
        """The image pair and the link pair are all-or-nothing."""
        if self.image_media_id is None:
            if self.image_alt is not None:
                raise ValueError("a card without an image carries no image alt text")
        elif not (self.image_alt or "").strip():
            raise ValueError("a card image requires alt text")
        if (self.link_url is None) != (self.link_label is None):
            raise ValueError("a card link carries both an address and a label")
        return self

    @property
    def title_text(self) -> str:
        """The readable text of the title AST."""
        return "".join(node.plain_text() for node in self.title)

    @property
    def body_text(self) -> str:
        """The readable text of the body AST."""
        return "".join(node.plain_text() for node in self.body)

    @property
    def plain_text(self) -> str:
        """Eyebrow, title, body and link label, one readable run per line."""
        parts = (self.eyebrow, self.title_text, self.body_text, self.link_label)
        return "\n".join(part for part in parts if part)


class ContainerRules:
    """Limits of the one recursive block.

    ``MAX_DEPTH`` counts nested container levels: a top-level group is level
    one, a group directly inside it is level two. ``MAX_BLOCKS`` is the size of
    a whole document tree, the same bound a flat :class:`BlockList` always had.
    Both are enforced on the tree, never on one level alone, so a hostile
    payload cannot recurse or fan out without a limit.
    """

    MAX_DEPTH: ClassVar[int] = 4
    MAX_BLOCKS: ClassVar[int] = 500


class GroupLayout(StrEnum):
    """How a group arranges its children: stacked, in a row, or as a grid."""

    STACK = "stack"
    ROW = "row"
    GRID = "grid"


class GroupBlock(BaseBlock):
    """A generic container: child blocks under one layout.

    This is the only recursive block. It changes presentation, not meaning:
    children stay ordinary blocks, every projection of the document walks
    them depth-first, and Markdown/text linearisation is just the children's
    own projection concatenated. A group validates its own subtree against
    :class:`ContainerRules`; :class:`BlockList` validates the whole document.
    """

    type: Literal["group"] = "group"
    layout: GroupLayout = GroupLayout.STACK
    blocks: tuple[Block, ...] = Field(default=(), max_length=ContainerRules.MAX_BLOCKS)

    @model_validator(mode="after")
    def enforce_container(self) -> Self:
        """The subtree stays within the depth and total-size budget."""
        total = 1
        stack: list[tuple[Block, int]] = [(child, 2) for child in self.blocks]
        while stack:
            block, level = stack.pop()
            total += 1
            if total > ContainerRules.MAX_BLOCKS:
                raise ValueError(f"a block tree holds at most {ContainerRules.MAX_BLOCKS} blocks")
            if isinstance(block, GroupBlock):
                if level > ContainerRules.MAX_DEPTH:
                    raise ValueError(
                        f"a group nests at most {ContainerRules.MAX_DEPTH} levels deep"
                    )
                stack.extend((child, level + 1) for child in block.blocks)
        return self

    @property
    def plain_text(self) -> str:
        """The readable text of the children, concatenated in order."""
        return self.linearize("text")

    def markdown(self) -> str:
        """The Markdown projection of the children, concatenated in order."""
        return self.linearize("markdown")

    def linearize(self, projection: str) -> str:
        """Concatenate one child projection, depth-first.

        ``projection`` is ``"markdown"`` or ``"text"``. A child that has no
        projection of that kind contributes its readable text instead, so a
        container never silently drops content.
        """
        parts: list[str] = []
        for block in self.blocks:
            if projection == "markdown":
                rendered = block.markdown()
                if rendered is not None:
                    parts.append(rendered)
                    continue
            text = block.plain_text
            if text is not None:
                parts.append(text)
            elif isinstance(block, ListBlock):
                parts.append("\n".join(block.items))
            elif isinstance(block, TableBlock):
                parts.append("\n".join(" | ".join(row) for row in block.rows))
            elif isinstance(block, ImageBlock):
                parts.append(block.alt)
        return "\n\n".join(part for part in parts if part)


class ListingBlock(BaseBlock):
    """A typed listing: articles, collections or tags, resolved at render time.

    Only the spec is stored. The page resolves the rows with the reader's
    audience, so an old version never freezes a set of titles that were
    visible when it was written.
    """

    type: Literal["listing"] = "listing"
    spec: ListingSpec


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
    | EmbedBlock
    | AudioBlock
    | VideoBlock
    | FileBlock
    | DocumentBlock
    | ChemistryBlock
    | CardBlock
    | ListingBlock
    | GroupBlock,
    Field(discriminator="type"),
]

# The recursive member refers back to the union, so the union is only complete
# after this explicit rebuild.
GroupBlock.model_rebuild()


class BlockList(RootModel[tuple[Block, ...]]):
    """An ordered block forest as stored in one version snapshot.

    The entries are the top-level blocks; a group carries its own children.
    Invariants apply to the whole tree: at most ``MAX_BLOCKS`` blocks in
    total, unique block ids and unique block names (compared
    case-insensitively, since names are slugs). Order is meaningful and
    preserved, depth-first; lookups are by id anywhere in the tree.
    """

    model_config = ConfigDict(frozen=True)

    MAX_BLOCKS: ClassVar[int] = ContainerRules.MAX_BLOCKS

    @classmethod
    def empty(cls) -> BlockList:
        """An empty sequence, for a document whose first version is blank."""
        return cls(root=())

    @model_validator(mode="after")
    def enforce_limits(self) -> Self:
        count = 0
        seen: set[str] = set()
        named: set[str] = set()
        for block in self.walk():
            count += 1
            if count > self.MAX_BLOCKS:
                raise ValueError(f"a version holds at most {self.MAX_BLOCKS} blocks")
            if block.id in seen:
                raise ValueError(f"duplicate block id {block.id!r}")
            seen.add(block.id)
            if block.name is not None:
                folded = NameRules.uniqueness_key(block.name)
                if folded in named:
                    raise ValueError(f"duplicate block name {block.name!r}")
                named.add(folded)
        return self

    def __len__(self) -> int:
        return len(self.root)

    def blocks(self) -> Iterator[Block]:
        """Iterate over the top-level blocks in document order."""
        return iter(self.root)

    def walk(self) -> Iterator[Block]:
        """Every block of the tree, depth-first, a container before its children."""
        stack = list(reversed(self.root))
        while stack:
            block = stack.pop()
            yield block
            if isinstance(block, GroupBlock):
                stack.extend(reversed(block.blocks))

    def ids(self) -> tuple[str, ...]:
        """Return every block id of the tree in depth-first document order."""
        return tuple(block.id for block in self.walk())

    def by_id(self, block_id: str) -> Block:
        """Return the block with ``block_id`` anywhere in the tree or raise."""
        for block in self.walk():
            if block.id == block_id:
                return block
        raise BlockNotFoundError(block_id)

    def range(self, start: int, end: int) -> BlockList:
        """A depth-first block range as a valid forest.

        ``start`` and ``end`` index :meth:`walk` order -- the same positions a
        section tree built over the flat view uses. A range that begins or
        ends inside a container keeps the container's in-range descendants:
        when the container itself is in range it is rebuilt with only them,
        and when it is outside they are promoted to the top level. The result
        always has unique ids.
        """
        total = len(self.ids())
        if not 0 <= start <= end <= total:
            raise ValueError(f"block range {start}:{end} is outside 0:{total}")
        kept, _ = self._sliced(self.root, 0, start, end)
        return BlockList(root=kept)

    @classmethod
    def _sliced(
        cls,
        blocks: tuple[Block, ...],
        index: int,
        start: int,
        end: int,
    ) -> tuple[tuple[Block, ...], int]:
        """Keep the ``[start, end)`` flat slice of ``blocks`` and its position."""
        kept: list[Block] = []
        for block in blocks:
            current = index
            index += 1
            children: tuple[Block, ...] = ()
            if isinstance(block, GroupBlock):
                children, index = cls._sliced(block.blocks, index, start, end)
            if start <= current < end:
                if isinstance(block, GroupBlock):
                    block = block.model_copy(update={"blocks": children})
                kept.append(block)
            else:
                kept.extend(children)
        return tuple(kept), index

    def section(self, anchor: str) -> BlockList:
        """The anchor block and the section it opens.

        A heading opens a section that runs until the next heading of the same
        or a higher level; any other block is a one-block section. The
        document is read depth-first, so an anchor inside a container works;
        the returned forest keeps the container pruned to the section range.
        Anchors are block ids, which are stable within one immutable version.
        """
        flat = tuple(self.walk())
        start = next((index for index, block in enumerate(flat) if block.id == anchor), None)
        if start is None:
            raise BlockNotFoundError(anchor)
        opening = flat[start]
        if not isinstance(opening, HeadingBlock):
            return self.range(start, start + 1)
        end = len(flat)
        for index in range(start + 1, len(flat)):
            candidate = flat[index]
            if isinstance(candidate, HeadingBlock) and candidate.level <= opening.level:
                end = index
                break
        return self.range(start, end)
