# src/rhosocial/cms/domain/narration.py
"""The spoken projection of one immutable document version.

Narration is a content projection with semantics -- what to speak, about which
block, with which display number -- exactly like :class:`NumberingPlan`, so it
belongs to the domain and is computed the same way for the reading page, the
REST projection and server-side speech synthesis. Nothing here knows about a
player, a voice or a protocol: blocks go in, a frozen plan of segments comes
out. ``docs/design/accessibility.md`` §5.2-§5.3 is the design this module
implements.

Invariants of :class:`NarrationPlan` (enforced by its validators):

- ``text()`` is the segments joined by :attr:`NarrationPlan.SEPARATOR`, and
  every segment satisfies ``text()[segment.start:segment.end] == segment.text``;
- offsets are contiguous: a segment starts right after the previous one plus
  the separator;
- every segment carries the id of a block that was in the input;
- one block yields zero (a group, a decorative image), one or many (every list
  item, an announcement followed by its transcript) segments;
- a plan never exceeds the caller's character budget; when it stops early it
  says so with ``truncated``.

Generated wording (row and column counts, "Code block", "Diagram") announces
structure only and stays English; display numbers ("Figure 3", "第1.1节") come
from :class:`NumberLabels` and therefore follow the article language.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .blocks import (
    AudioBlock,
    Block,
    BlockId,
    BlockList,
    CardBlock,
    ChemistryBlock,
    ChemistryKind,
    CodeBlock,
    DividerBlock,
    DocumentBlock,
    EmbedBlock,
    FileBlock,
    GroupBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    MarkdownBlock,
    MermaidBlock,
    ParagraphBlock,
    QuoteBlock,
    TableBlock,
    VideoBlock,
)
from .documents import Locale
from .inline import FootnoteRefNode, InlineNode, MathNode, ReferenceNode
from .numbering import NumberedEntry, NumberingPlan, NumberKind, NumberLabels

__all__ = [
    "NarrationPlan",
    "SegmentSource",
    "SpeechKind",
    "SpeechPause",
    "SpeechSegment",
]


class SpeechKind(StrEnum):
    """What one spoken run is about, for a player and for tests."""

    HEADING = "heading"
    PROSE = "prose"
    QUOTE = "quote"
    LIST_ITEM = "list_item"
    TABLE = "table"
    FORMULA = "formula"
    CHEMISTRY = "chemistry"
    FIGURE = "figure"
    MEDIA = "media"
    CODE = "code"
    DIAGRAM = "diagram"
    EMBED = "embed"
    CARD = "card"
    BREAK = "break"


class SpeechPause(StrEnum):
    """The silence a player leaves after a segment."""

    NONE = "none"
    SHORT = "short"
    LONG = "long"


class SegmentSource(StrEnum):
    """Where a segment's wording came from.

    ``NUMBERED`` means a display number leads it, ``AUTHORED`` that the author
    wrote the spoken text (a ``speech``/``alt`` field, a markdown override),
    ``GENERATED`` that it is a structural default the plan synthesised.
    """

    NUMBERED = "numbered"
    AUTHORED = "authored"
    GENERATED = "generated"


class SpeechText:
    """Pure text helpers of the spoken projection.

    The inline walker is the important one: a text block's stored
    ``plain_text`` is not speakable as is -- it prints the LaTeX source of an
    inline formula and the raw target of a footnote marker. The walker drops
    the maths (surrounding prose carries it until ``MathNode.speech`` exists),
    numbers a footnote marker from the plan and resolves a reference to its
    display number.
    """

    UNITS: ClassVar[tuple[str, ...]] = ("B", "kB", "MB", "GB", "TB")

    @classmethod
    def of_nodes(
        cls,
        nodes: Iterable[InlineNode],
        numbering: NumberingPlan,
        labels: NumberLabels,
    ) -> str:
        """The speakable text of one inline sequence."""
        return "".join(cls.of_node(node, numbering, labels) for node in nodes)

    @classmethod
    def of_node(
        cls,
        node: InlineNode,
        numbering: NumberingPlan,
        labels: NumberLabels,
    ) -> str:
        """The speakable text of one inline node, recursing into containers."""
        if isinstance(node, MathNode):
            # Phase 2 adds MathNode.speech; until then the surrounding prose
            # carries the meaning and the source is never read aloud.
            return ""
        if isinstance(node, FootnoteRefNode):
            entry = numbering.number_of(node.target)
            if entry is not None and entry.kind is NumberKind.FOOTNOTE:
                return labels.display(NumberKind.FOOTNOTE, entry.number)
            return f"footnote {node.target}"
        if isinstance(node, ReferenceNode):
            entry = numbering.number_of(node.target)
            if entry is not None:
                return entry.displayed(labels)
            return f"reference {node.target}"
        children = node.child_nodes()
        if children:
            return cls.of_nodes(children, numbering, labels)
        return node.plain_text()

    @classmethod
    def count(cls, value: int, singular: str) -> str:
        """``1 row`` / ``2 rows``: a count with its English unit word."""
        word = singular if value == 1 else f"{singular}s"
        return f"{value} {word}"

    @classmethod
    def size(cls, value: int) -> str:
        """A byte count as a short spoken size, e.g. ``2.1 MB``."""
        if value < 0:
            raise ValueError("a byte size is not negative")
        scale = 1
        index = 0
        while value // scale >= 1_000 and index < len(cls.UNITS) - 1:
            scale *= 1_000
            index += 1
        whole, remainder = divmod(value, scale)
        tenth = (remainder * 10 + scale // 2) // scale
        if tenth == 10:
            whole += 1
            tenth = 0
        unit = cls.UNITS[index]
        if index == 0 or tenth == 0:
            return f"{whole} {unit}"
        return f"{whole}.{tenth} {unit}"

    @classmethod
    def join(cls, parts: Iterable[str | None]) -> str:
        """Join non-empty fragments into sentences, adding missing stops."""
        kept = [part.strip() for part in parts if part is not None and part.strip()]
        if not kept:
            return ""
        result = kept[0]
        for part in kept[1:]:
            if result[-1] not in ".!?…;:":
                result += "."
            result += " " + part
        return result

    @classmethod
    def clean(cls, text: str) -> str:
        """Collapse whitespace runs: a stored newline is layout, not a pause.

        The stored plain text of a block keeps the author's line breaks and
        indentation; a voice reads them as stutters, so the spoken projection
        normalises them to single spaces while keeping the words and
        punctuation intact.
        """
        return " ".join(text.split())

    @classmethod
    def clip(cls, text: str, limit: int) -> str:
        """Shorten ``text`` to ``limit`` characters at a word boundary.

        A segment is one utterance, so it is bounded like one: an over-long
        paragraph is cut with an ellipsis instead of failing the whole plan.
        """
        if len(text) <= limit:
            return text
        window = text[: max(limit - 1, 0)]
        boundary = max(window.rfind(" "), window.rfind("\n"))
        if boundary > 0:
            window = window[:boundary]
        return window.rstrip() + "…"


class SpeechSegment(BaseModel):
    """One utterance of the plan: its text, its block and its span in text().

    ``start``/``end`` are character offsets into :meth:`NarrationPlan.text`,
    end-exclusive, and ``end - start == len(text)`` by construction. ``kind``
    tells a player what it is speaking, ``level`` is a heading level and
    ``ordinal`` the display wording ("Figure 3") when the segment carries one.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    MAX_TEXT: ClassVar[int] = 2_000
    MAX_ORDINAL: ClassVar[int] = 80

    block_id: BlockId
    kind: SpeechKind
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    pause_after: SpeechPause = SpeechPause.SHORT
    level: int | None = Field(default=None, ge=1, le=6)
    ordinal: str | None = Field(default=None, max_length=MAX_ORDINAL)
    source: SegmentSource = SegmentSource.GENERATED

    @model_validator(mode="after")
    def enforce_span(self) -> Self:
        """A segment spans exactly its own text."""
        if self.end - self.start != len(self.text):
            raise ValueError("a segment spans exactly its text")
        return self


class SpeechPart(BaseModel):
    """One spoken run of one block, before the plan assigns its offsets.

    It is the per-block projection's value object: the text is final, the
    offset is not yet known. :class:`NarrationPlan` turns parts into
    :class:`SpeechSegment` values while it measures the character budget.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: SpeechKind
    text: str = Field(min_length=1, max_length=SpeechSegment.MAX_TEXT)
    pause_after: SpeechPause = SpeechPause.SHORT
    level: int | None = Field(default=None, ge=1, le=6)
    ordinal: str | None = Field(default=None, max_length=SpeechSegment.MAX_ORDINAL)
    source: SegmentSource = SegmentSource.GENERATED

    @classmethod
    def spoken(
        cls,
        kind: SpeechKind,
        text: str,
        *,
        pause_after: SpeechPause = SpeechPause.SHORT,
        level: int | None = None,
        ordinal: str | None = None,
        source: SegmentSource = SegmentSource.GENERATED,
    ) -> SpeechPart | None:
        """One bounded part, or ``None`` when there is nothing to speak."""
        cleaned = SpeechText.clean(text)
        if not cleaned:
            return None
        return cls(
            kind=kind,
            text=SpeechText.clip(cleaned, SpeechSegment.MAX_TEXT),
            pause_after=pause_after,
            level=level,
            ordinal=ordinal,
            source=source,
        )

    @classmethod
    def kept(cls, *parts: SpeechPart | None) -> tuple[SpeechPart, ...]:
        """The parts that carry speech, in order."""
        return tuple(part for part in parts if part is not None)


class NarrationPlan(BaseModel):
    """The whole spoken projection of one version, in reading order.

    ``language`` is the article language a player sets on each utterance;
    ``segments`` are the utterances with their spans; ``total_chars`` is the
    sum of their text lengths (the number the character budget bounds) and
    ``truncated`` says the budget stopped the plan before the content ended.

    The character budget counts spoken characters only, never the separators
    of :meth:`text`. Whole segments are kept: a segment that would cross the
    budget is dropped rather than cut mid-sentence, so a plan can be empty and
    truncated at the same time when the budget is smaller than the first
    segment.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: What separates two segments in :meth:`text`: a paragraph break.
    SEPARATOR: ClassVar[str] = "\n\n"
    #: Default budget, mirroring the deployment setting of §5.6.
    MAX_CHARS: ClassVar[int] = 12_000
    MAX_LIMIT: ClassVar[int] = 1_000_000
    MAX_SEGMENTS: ClassVar[int] = 10_000

    language: Locale
    segments: tuple[SpeechSegment, ...] = Field(default=(), max_length=MAX_SEGMENTS)
    total_chars: int = Field(ge=0)
    truncated: bool = False

    @model_validator(mode="after")
    def enforce_plan(self) -> Self:
        """Spans are contiguous and ``total_chars`` is the spoken length."""
        cursor = 0
        total = 0
        for index, segment in enumerate(self.segments):
            if segment.start != cursor:
                raise ValueError(f"segment {index} starts at {segment.start}, expected {cursor}")
            cursor = segment.end + len(self.SEPARATOR)
            total += len(segment.text)
        if total != self.total_chars:
            raise ValueError("total_chars is the sum of the segment text lengths")
        return self

    @classmethod
    def build(
        cls,
        blocks: Iterable[Block] | BlockList,
        numbering: NumberingPlan,
        labels: NumberLabels,
        *,
        language: Locale | str,
        overrides: Mapping[str, str] | None = None,
        limit: int = MAX_CHARS,
    ) -> Self:
        """Project a block sequence to the spoken plan.

        ``numbering`` is the plan the rendering would use (it supplies every
        display number) and ``labels`` the article-language wording of those
        numbers. ``overrides`` maps a Markdown block id to the plain text the
        adapter rendered from its source -- the domain does not import an
        adapter to interpret Markdown. ``limit`` is the character budget.
        """
        if not 1 <= limit <= cls.MAX_LIMIT:
            raise ValueError(f"the character budget is between 1 and {cls.MAX_LIMIT}")
        locale = language if isinstance(language, Locale) else Locale.model_validate(language)
        sequence = cls.block_sequence(blocks)
        spoken_overrides = cls.checked_overrides(sequence, overrides)
        segments: list[SpeechSegment] = []
        total = 0
        cursor = 0
        truncated = False
        for block in sequence:
            entry = numbering.number_of(block.id)
            parts = cls.footnoted(
                cls.spoken_parts(block, entry, numbering, labels, spoken_overrides),
                entry,
                labels,
            )
            for part in parts:
                if len(segments) >= cls.MAX_SEGMENTS or total + len(part.text) > limit:
                    truncated = True
                    break
                segments.append(
                    SpeechSegment(
                        block_id=block.id,
                        kind=part.kind,
                        text=part.text,
                        start=cursor,
                        end=cursor + len(part.text),
                        pause_after=part.pause_after,
                        level=part.level,
                        ordinal=part.ordinal,
                        source=part.source,
                    )
                )
                total += len(part.text)
                cursor += len(part.text) + len(cls.SEPARATOR)
            if truncated:
                break
        return cls(
            language=locale,
            segments=tuple(segments),
            total_chars=total,
            truncated=truncated,
        )

    @classmethod
    def block_sequence(cls, blocks: Iterable[Block] | BlockList) -> tuple[Block, ...]:
        """The input as one depth-first sequence, each block exactly once.

        A ``BlockList`` is walked through its groups. A flat iterable is
        accepted too (the numbering plan is often built over one), and a
        group that also appears with its children does not duplicate them.
        """
        source = blocks.root if isinstance(blocks, BlockList) else tuple(blocks)
        ordered: dict[str, Block] = {}
        stack = list(reversed(source))
        while stack:
            block = stack.pop()
            if block.id in ordered:
                continue
            ordered[block.id] = block
            if isinstance(block, GroupBlock):
                stack.extend(reversed(block.blocks))
        return tuple(ordered.values())

    @classmethod
    def checked_overrides(
        cls,
        blocks: Iterable[Block],
        overrides: Mapping[str, str] | None,
    ) -> dict[str, str]:
        """The overrides, verified to target Markdown blocks of this input."""
        if not overrides:
            return {}
        markdown = {block.id for block in blocks if isinstance(block, MarkdownBlock)}
        checked: dict[str, str] = {}
        for block_id, text in overrides.items():
            if block_id not in markdown:
                raise ValueError(f"override {block_id!r} is not a Markdown block of this version")
            if not text.strip():
                raise ValueError(f"override for {block_id!r} is empty")
            checked[block_id] = text
        return checked

    @classmethod
    def footnoted(
        cls,
        parts: tuple[SpeechPart, ...],
        entry: NumberedEntry | None,
        labels: NumberLabels,
    ) -> tuple[SpeechPart, ...]:
        """Prefix the first part when the block is a footnote's target."""
        if not parts or entry is None or entry.kind is not NumberKind.FOOTNOTE:
            return parts
        first = parts[0]
        prefix = labels.display(NumberKind.FOOTNOTE, entry.number)
        head = f"{prefix}: "
        text = head + SpeechText.clip(first.text, max(SpeechSegment.MAX_TEXT - len(head), 1))
        return (first.model_copy(update={"text": text, "ordinal": prefix}),) + parts[1:]

    @classmethod
    def spoken_parts(
        cls,
        block: Block,
        entry: NumberedEntry | None,
        numbering: NumberingPlan,
        labels: NumberLabels,
        overrides: Mapping[str, str],
    ) -> tuple[SpeechPart, ...]:
        """Project one block to the runs a reader would hear.

        A group contributes nothing itself: its children are already in the
        flattened sequence and are narrated in document order. Everything
        else is one segment, except a list (one per item) and audio/video (the
        announcement, then the transcript that is their text alternative).
        """
        match block:
            case GroupBlock():
                return ()
            case HeadingBlock():
                title = SpeechText.of_nodes(block.content, numbering, labels)
                section = (
                    entry.displayed(labels)
                    if entry is not None and entry.kind is NumberKind.SECTION
                    else None
                )
                if block.level == 1:
                    section = None
                text = f"{section}: {title}" if section and title else (section or title)
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.HEADING,
                        text,
                        pause_after=SpeechPause.LONG,
                        level=block.level,
                        ordinal=section,
                        source=(SegmentSource.NUMBERED if section else SegmentSource.AUTHORED),
                    )
                )
            case ParagraphBlock():
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.PROSE,
                        SpeechText.of_nodes(block.content, numbering, labels),
                        source=SegmentSource.AUTHORED,
                    )
                )
            case QuoteBlock():
                body = SpeechText.of_nodes(block.content, numbering, labels)
                if block.attribution:
                    body = f"{body} — {block.attribution}" if body else f"— {block.attribution}"
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.QUOTE,
                        body,
                        pause_after=SpeechPause.LONG,
                        source=SegmentSource.AUTHORED,
                    )
                )
            case ListBlock():
                items: list[SpeechPart | None] = []
                for index, item in enumerate(block.items, start=1):
                    text = f"Item {index}: {item}" if block.ordered else item
                    items.append(
                        SpeechPart.spoken(
                            SpeechKind.LIST_ITEM,
                            text,
                            source=SegmentSource.AUTHORED,
                        )
                    )
                return SpeechPart.kept(*items)
            case TableBlock():
                ordinal = (
                    labels.display(NumberKind.TABLE, entry.number)
                    if entry is not None and entry.kind is NumberKind.TABLE
                    else labels.word(NumberKind.TABLE)
                )
                head = (
                    f"{ordinal}, {SpeechText.count(len(block.rows), 'row')}, "
                    f"{SpeechText.count(block.column_count, 'column')}."
                )
                detail = block.speech
                if detail is None and block.header and block.column_count <= 4:
                    detail = "Columns: " + ", ".join(block.header)
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.TABLE,
                        SpeechText.join((head, detail)),
                        pause_after=SpeechPause.LONG,
                        ordinal=ordinal,
                        source=(SegmentSource.AUTHORED if detail else SegmentSource.NUMBERED),
                    )
                )
            case LatexBlock():
                formula_ordinal = (
                    labels.display(NumberKind.FORMULA, entry.number)
                    if entry is not None and entry.kind is NumberKind.FORMULA
                    else None
                )
                formula_head = f"{formula_ordinal}." if formula_ordinal else None
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.FORMULA,
                        SpeechText.join((formula_head, block.speech)),
                        pause_after=SpeechPause.LONG,
                        ordinal=formula_ordinal,
                        source=(SegmentSource.AUTHORED if block.speech else SegmentSource.NUMBERED),
                    )
                )
            case MermaidBlock():
                detail = block.speech or block.description
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.DIAGRAM,
                        SpeechText.join(("Diagram", detail)),
                        pause_after=SpeechPause.LONG,
                        source=(SegmentSource.AUTHORED if detail else SegmentSource.GENERATED),
                    )
                )
            case ImageBlock():
                if block.decorative:
                    return ()
                ordinal = (
                    labels.display(NumberKind.FIGURE, entry.number)
                    if entry is not None and entry.kind is NumberKind.FIGURE
                    else labels.word(NumberKind.FIGURE)
                )
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.FIGURE,
                        SpeechText.join((f"{ordinal}: {block.alt}", block.caption)),
                        ordinal=ordinal,
                        source=SegmentSource.NUMBERED,
                    )
                )
            case DividerBlock():
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.BREAK,
                        "…",
                        pause_after=SpeechPause.LONG,
                    )
                )
            case EmbedBlock():
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.EMBED,
                        block.title or "Embed",
                        source=(SegmentSource.AUTHORED if block.title else SegmentSource.GENERATED),
                    )
                )
            case AudioBlock():
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.MEDIA,
                        f"Audio: {block.title}",
                        pause_after=SpeechPause.LONG,
                    ),
                    SpeechPart.spoken(
                        SpeechKind.PROSE,
                        block.transcript or "",
                        pause_after=SpeechPause.LONG,
                        source=SegmentSource.AUTHORED,
                    ),
                )
            case VideoBlock():
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.MEDIA,
                        f"Video: {block.title}",
                        pause_after=SpeechPause.LONG,
                    ),
                    SpeechPart.spoken(
                        SpeechKind.PROSE,
                        block.transcript or "",
                        pause_after=SpeechPause.LONG,
                        source=SegmentSource.AUTHORED,
                    ),
                )
            case FileBlock():
                head = f"File: {block.display_name}"
                if block.byte_size is not None:
                    head = f"{head}, {SpeechText.size(block.byte_size)}"
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.MEDIA,
                        SpeechText.join((head, block.description)),
                        source=(
                            SegmentSource.AUTHORED if block.description else SegmentSource.GENERATED
                        ),
                    )
                )
            case DocumentBlock():
                head = f"PDF: {block.display_name}"
                if block.page_count is not None:
                    head = f"{head}, {SpeechText.count(block.page_count, 'page')}"
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.MEDIA,
                        SpeechText.join((head, block.description)),
                        source=(
                            SegmentSource.AUTHORED if block.description else SegmentSource.GENERATED
                        ),
                    )
                )
            case CodeBlock():
                lines = len(block.plain_text.splitlines())
                language = f", {block.language}" if block.language else ""
                head = f"Code block{language}, {SpeechText.count(lines, 'line')}"
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.CODE,
                        SpeechText.join((head, block.speech)),
                        source=(
                            SegmentSource.AUTHORED if block.speech else SegmentSource.GENERATED
                        ),
                    )
                )
            case MarkdownBlock():
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.PROSE,
                        overrides.get(block.id) or block.plain_text,
                        source=SegmentSource.AUTHORED,
                    )
                )
            case CardBlock():
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.CARD,
                        SpeechText.join(
                            (
                                block.eyebrow,
                                block.title_text,
                                block.body_text,
                                block.link_label,
                            )
                        ),
                        source=SegmentSource.AUTHORED,
                    )
                )
            case ChemistryBlock():
                if block.kind is ChemistryKind.STRUCTURE:
                    text = block.speech or block.alt or ""
                    source = SegmentSource.AUTHORED
                else:
                    if block.kind is ChemistryKind.REACTION:
                        base = "Chemical reaction"
                        conditions = block.conditions
                    else:
                        base = "Chemical formula"
                        conditions = None
                    text = SpeechText.join((block.speech or base, conditions))
                    source = SegmentSource.AUTHORED if block.speech else SegmentSource.GENERATED
                return SpeechPart.kept(
                    SpeechPart.spoken(
                        SpeechKind.CHEMISTRY,
                        text,
                        pause_after=SpeechPause.LONG,
                        source=source,
                    )
                )
            case _:
                raise TypeError(f"unknown block type {type(block).__name__}")

    def text(self) -> str:
        """The whole spoken text: the segments joined by :attr:`SEPARATOR`."""
        return self.SEPARATOR.join(segment.text for segment in self.segments)
