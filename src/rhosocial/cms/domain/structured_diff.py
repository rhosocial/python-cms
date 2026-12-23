# src/rhosocial/cms/domain/structured_diff.py
"""Typed differences for blocks whose change is more than a run of prose.

A block that is not a paragraph cannot be read as "old words versus new
words": a table changes rows, columns and cells; an image changes its media
reference and its alt text; a group gains or loses children; a JSON, XML,
YAML or HTML code block changes nodes, not characters. This module computes
those summaries as values, so the template only lays them out and nothing in
the browser has to parse HTML backwards to recover a difference.

Everything here is pure: no block is rendered, no protocol is known, no
database is read. The adapter hands in two typed blocks (one side may be
absent for an added or removed block) and gets back a :class:`BlockComparison`
whose fields name the view a reader needs.

Hostile content is bounded at every parser -- input length, nesting depth,
node count, change count and value length. A malformed payload (a half-written
JSON document, an unterminated XML element) never throws: the comparison falls
back to the plain-text difference and records that fallback explicitly, which
the page shows as a warning line. Parsed values only ever travel as text, so a
``<script>`` in a YAML document can be displayed but can never be executed.

CSV code blocks are tables, not text: their rows and cells are parsed and
compared with the same :class:`TableSummary` a table block uses. A table can
be sliced for display (:class:`TableSlice`): only changed rows plus a few
context rows are rendered, with typed gap markers for the unchanged runs.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import StrEnum
from html.parser import HTMLParser
from typing import ClassVar, Self
from xml.etree import ElementTree

import yaml
from pydantic import BaseModel, ConfigDict

from .blocks import (
    AudioBlock,
    Block,
    CardBlock,
    ChemistryBlock,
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
    TextBlock,
    VideoBlock,
)
from .diff import DiffKind

__all__ = [
    "BlockComparison",
    "ChangeCategory",
    "ChildRef",
    "ComparisonView",
    "CsvParse",
    "CsvTable",
    "FieldChange",
    "GroupSummary",
    "MediaSummary",
    "NodeChange",
    "NodeTarget",
    "SourceKind",
    "SourceProjection",
    "StructuredComparison",
    "StructuredKind",
    "TablePair",
    "TableShape",
    "TableSlice",
    "TableSlicePart",
    "TableSlicePartKind",
    "TableSummary",
    "RowChange",
    "CellChange",
]


class DiffLimits:
    """Every bound the parsers apply, in one place.

    The limits are constants, not configuration: a page must stay bounded on
    hostile input regardless of how it was deployed. They are generous enough
    for a real document (a 100 KB structured payload, 4 000 nodes) and small
    enough that a pathological one degrades instead of hanging the request.
    """

    MAX_INPUT: ClassVar[int] = 200_000
    MAX_STRUCTURED_INPUT: ClassVar[int] = 100_000
    MAX_NODES: ClassVar[int] = 4_000
    MAX_DEPTH: ClassVar[int] = 40
    MAX_VALUE: ClassVar[int] = 300
    MAX_NODE_CHANGES: ClassVar[int] = 400
    MAX_TABLE_ROWS: ClassVar[int] = 500
    MAX_TABLE_COLUMNS: ClassVar[int] = 100
    MAX_ROW_CHANGES: ClassVar[int] = 300
    MAX_TABLE_WORK: ClassVar[int] = 40_000
    TABLE_ROW_THRESHOLD: ClassVar[int] = 50
    TABLE_COLUMN_THRESHOLD: ClassVar[int] = 50
    TABLE_SLICE_ROWS: ClassVar[int] = 60
    TABLE_CONTEXT_ROWS: ClassVar[int] = 3


class ChangeCategory(StrEnum):
    """The nature of a change, for the page's three counters."""

    TEXT = "text"
    STRUCTURE = "structure"
    MEDIA = "media"


class ComparisonView(StrEnum):
    """How one comparison is laid out in the diff row."""

    SOURCE = "source"
    TABLE = "table"
    NODE = "node"
    MEDIA = "media"
    GROUP = "group"
    FIELDS = "fields"
    NONE = "none"


class SourceKind(StrEnum):
    """What the folded source difference compares.

    The adapter labels a source kind with the block's own type for the block
    kinds (code, table, media, group) and with an explicit structured label for
    JSON, XML, YAML, HTML and CSV.
    """

    BLOCK = "block"
    CODE = "code"
    MARKDOWN = "markdown"
    LATEX = "latex"
    MERMAID = "mermaid"
    TABLE = "table"
    MEDIA = "media"
    GROUP = "group"
    CHEMISTRY = "chemistry"
    CSV = "csv"
    JSON = "json"
    XML = "xml"
    YAML = "yaml"
    HTML = "html"


class NodeTarget(StrEnum):
    """The part of an XML/HTML node a change refers to."""

    ELEMENT = "element"
    ATTRIBUTE = "attribute"
    TEXT = "text"


class FieldChange(BaseModel):
    """One field whose value differs between the two sides."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field: str
    before: str = ""
    after: str = ""

    @classmethod
    def readable(cls, value: object) -> str:
        """A scalar field value as display text, never as markup."""
        if value is None:
            return ""
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (list, tuple)):
            return ", ".join(str(item) for item in value)
        return str(value)

    @classmethod
    def between(
        cls,
        before: Mapping[str, object],
        after: Mapping[str, object],
    ) -> tuple[FieldChange, ...]:
        """Only the fields whose readable value changed, in either order."""
        changes: list[FieldChange] = []
        for name in tuple(before) + tuple(key for key in after if key not in before):
            old = cls.readable(before.get(name))
            new = cls.readable(after.get(name))
            if old != new:
                changes.append(FieldChange(field=name, before=old, after=new))
        return tuple(changes)


class ChildRef(BaseModel):
    """One child block of a group, by stable id and type."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    block_id: str
    block_type: str


class MediaSummary(BaseModel):
    """The field-level difference of a media-bearing block."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    replaced: bool = False
    fields: tuple[FieldChange, ...] = ()

    @classmethod
    def between(
        cls,
        before: Mapping[str, object],
        after: Mapping[str, object],
    ) -> Self:
        """Compare the media fields; ``replaced`` means a media id changed."""
        fields = FieldChange.between(before, after)
        replaced = any(change.field in {"media_id", "poster_media_id"} for change in fields)
        return cls(replaced=replaced, fields=fields)


class GroupSummary(BaseModel):
    """Membership difference of one group: which children came and went."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    added: tuple[ChildRef, ...] = ()
    removed: tuple[ChildRef, ...] = ()

    @classmethod
    def between(cls, before: GroupBlock | None, after: GroupBlock | None) -> Self:
        """Compare children by stable id; order is not itself a membership change."""
        old = {child.id: child for child in before.blocks} if before is not None else {}
        new = {child.id: child for child in after.blocks} if after is not None else {}
        added = tuple(
            ChildRef(block_id=child.id, block_type=child.type)
            for child_id, child in new.items()
            if child_id not in old
        )
        removed = tuple(
            ChildRef(block_id=child.id, block_type=child.type)
            for child_id, child in old.items()
            if child_id not in new
        )
        return cls(added=added, removed=removed)


# --- structured nodes ------------------------------------------------------


class NodeChange(BaseModel):
    """One added, removed or changed node of a structured document."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: DiffKind
    path: str
    target: NodeTarget | None = None
    before: str | None = None
    after: str | None = None


class NodeLocation(BaseModel):
    """One leaf of a parsed structured document, before it is compared."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    target: NodeTarget | None = None
    value: str


class ParsedNodes(BaseModel):
    """Every bounded leaf of one structured document."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    locations: tuple[NodeLocation, ...] = ()
    truncated: bool = False


class StructuredKind(StrEnum):
    """The syntaxes compared node by node."""

    JSON = "json"
    XML = "xml"
    YAML = "yaml"
    HTML = "html"
    CSV = "csv"


class StructuredComparison(BaseModel):
    """The node-level difference of two structured documents.

    ``fallback`` records a malformed or oversized payload: the change list is
    empty and the page shows the plain-text difference with a warning.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: StructuredKind
    changes: tuple[NodeChange, ...] = ()
    total: int = 0
    truncated: bool = False
    fallback: bool = False

    @classmethod
    def failed(cls, kind: StructuredKind) -> Self:
        """The explicit fallback for a payload that could not be parsed."""
        return cls(kind=kind, fallback=True)

    @classmethod
    def parse(cls, kind: StructuredKind, before: str, after: str) -> StructuredComparison:
        """Parse both sides and compare them; a failure falls back explicitly."""
        parsers: dict[StructuredKind, Callable[[str], ParsedNodes | None]] = {
            StructuredKind.JSON: JsonLeaves.parse,
            StructuredKind.XML: XmlLeaves.parse,
            StructuredKind.YAML: YamlLeaves.parse,
            StructuredKind.HTML: HtmlLeaves.parse,
        }
        parser = parsers.get(kind)
        if parser is None:
            return cls.failed(kind)
        old = parser(before)
        new = parser(after)
        if old is None or new is None:
            return cls.failed(kind)
        return NodeComparison.between(kind, old, new)


@dataclass
class NodeCollector:
    """The bounded accumulator shared by the structured parsers."""

    locations: list[NodeLocation] = field(default_factory=list)
    truncated: bool = False

    @property
    def full(self) -> bool:
        """Whether the node budget is exhausted."""
        return len(self.locations) >= DiffLimits.MAX_NODES

    def add(self, path: str, target: NodeTarget | None, value: str) -> None:
        """Record one leaf, marking the parse truncated once the budget ends."""
        if self.full:
            self.truncated = True
            return
        self.locations.append(NodeLocation(path=path, target=target, value=value))

    def add_scalar(self, path: str, target: NodeTarget | None, value: object) -> None:
        """Record one scalar, cut to the value budget."""
        text, cut = Preview.of(value)
        if cut:
            self.truncated = True
        self.add(path, target, text)

    def parsed(self) -> ParsedNodes:
        """The immutable result of this collector."""
        return ParsedNodes(locations=tuple(self.locations), truncated=self.truncated)


class Preview:
    """A compact, bounded textual preview of one parsed value."""

    @classmethod
    def of(cls, value: object) -> tuple[str, bool]:
        """The value as JSON-ish text and whether it had to be cut."""
        try:
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            text = str(value)
        if len(text) <= DiffLimits.MAX_VALUE:
            return text, False
        return text[: DiffLimits.MAX_VALUE] + "...", True


class JsonLeaves:
    """Flatten a JSON value to ``path -> scalar`` leaves."""

    IDENTIFIER: ClassVar[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

    @classmethod
    def parse(cls, text: str) -> ParsedNodes | None:
        """Parse JSON, or ``None`` when the payload is malformed or oversized."""
        if len(text) > DiffLimits.MAX_STRUCTURED_INPUT:
            return None
        try:
            value: object = json.loads(text)
        except (ValueError, RecursionError):
            return None
        collector = NodeCollector()
        cls.collect(value, "$", 0, collector)
        return collector.parsed()

    @classmethod
    def member(cls, path: str, key: str) -> str:
        """A member path: dotted for ordinary keys, bracketed for the rest."""
        if cls.IDENTIFIER.match(key):
            return f"{path}.{key}"
        return f"{path}[{json.dumps(key, ensure_ascii=False)}]"

    @classmethod
    def collect(cls, value: object, path: str, depth: int, collector: NodeCollector) -> None:
        """Walk one value depth first, recording scalar leaves."""
        if collector.full:
            collector.truncated = True
            return
        if depth > DiffLimits.MAX_DEPTH:
            collector.add_scalar(path, None, value)
            collector.truncated = True
            return
        if isinstance(value, Mapping):
            if not value:
                collector.add(path, None, "{}")
                return
            for key, item in value.items():
                cls.collect(item, cls.member(path, str(key)), depth + 1, collector)
            return
        if isinstance(value, (list, tuple)):
            if not value:
                collector.add(path, None, "[]")
                return
            for index, item in enumerate(value):
                cls.collect(item, f"{path}[{index}]", depth + 1, collector)
            return
        collector.add_scalar(path, None, value)


class YamlLeaves:
    """YAML through ``safe_load``, then the JSON path rules."""

    @classmethod
    def parse(cls, text: str) -> ParsedNodes | None:
        """Parse YAML, or ``None`` when the payload is malformed or oversized."""
        if len(text) > DiffLimits.MAX_STRUCTURED_INPUT:
            return None
        try:
            value: object = yaml.safe_load(text)
        except MemoryError:
            return None
        except Exception:
            # PyYAML raises several unrelated classes; all mean "not parseable".
            return None
        collector = NodeCollector()
        JsonLeaves.collect(value, "$", 0, collector)
        return collector.parsed()


class XmlLeaves:
    """ElementTree flattened to element paths, attributes and text nodes."""

    @classmethod
    def parse(cls, text: str) -> ParsedNodes | None:
        """Parse XML without a DTD, or ``None`` when it cannot be parsed."""
        if len(text) > DiffLimits.MAX_STRUCTURED_INPUT:
            return None
        folded = text.upper()
        if "<!DOCTYPE" in folded or "<!ENTITY" in folded:
            # A document type is never part of a content code block, and with
            # it gone an entity-expansion attack has no surface at all.
            return None
        try:
            root = ElementTree.fromstring(text)
        except (ElementTree.ParseError, ValueError, RecursionError):
            return None
        collector = NodeCollector()
        cls.walk(root, f"/{cls.tag(root)}", 0, collector)
        return collector.parsed()

    @classmethod
    def tag(cls, element: ElementTree.Element) -> str:
        """The element's local tag, hiding a namespace's URL behind ``}``."""
        tag = str(element.tag)
        return tag.split("}", 1)[-1] if "}" in tag else tag

    @classmethod
    def children(cls, element: ElementTree.Element) -> list[tuple[int, ElementTree.Element]]:
        """Children with their 1-based index among same-tag siblings."""
        counters: dict[str, int] = {}
        indexed: list[tuple[int, ElementTree.Element]] = []
        for child in list(element):
            tag = cls.tag(child)
            counters[tag] = counters.get(tag, 0) + 1
            indexed.append((counters[tag], child))
        return indexed

    @classmethod
    def walk(
        cls,
        element: ElementTree.Element,
        path: str,
        depth: int,
        collector: NodeCollector,
    ) -> None:
        """Record one element, its attributes, its text and then its children."""
        if collector.full:
            collector.truncated = True
            return
        if depth > DiffLimits.MAX_DEPTH:
            collector.truncated = True
            return
        tag = cls.tag(element)
        collector.add(path, NodeTarget.ELEMENT, tag)
        for name, value in element.attrib.items():
            local = name.split("}", 1)[-1] if "}" in name else name
            collector.add(f"{path}/@{local}", NodeTarget.ATTRIBUTE, str(value))
        text = (element.text or "").strip()
        if text:
            collector.add(f"{path}/#text", NodeTarget.TEXT, text)
        for index, child in cls.children(element):
            cls.walk(child, f"{path}/{cls.tag(child)}[{index}]", depth + 1, collector)


class HtmlElement:
    """One element of a parsed HTML fragment, built for comparison only."""

    __slots__ = ("tag", "attributes", "texts", "children")

    def __init__(self, tag: str) -> None:
        self.tag = tag
        self.attributes: dict[str, str] = {}
        self.texts: list[str] = []
        self.children: list[HtmlElement] = []


class HtmlTreeBuilder(HTMLParser):
    """Build an element tree from hostile HTML; nothing is ever re-rendered.

    The parser only feeds the comparison: tags, attributes and text are read
    as data, and an ``<script>`` stays a text node. There is no output path
    from this builder to any page.
    """

    VOID: ClassVar[frozenset[str]] = frozenset(
        {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = HtmlElement("#document")
        self.stack: list[HtmlElement] = [self.root]
        self.truncated = False
        self.open = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Open one element, bounded by depth and the node budget."""
        self.open += 1
        if self.open > DiffLimits.MAX_DEPTH:
            self.truncated = True
            self.stack.append(self.stack[-1])
            return
        element = HtmlElement(tag)
        element.attributes = {name: value or "" for name, value in attrs}
        self.stack[-1].children.append(element)
        if tag not in self.VOID:
            self.stack.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """A self-closing element: no separate end tag will arrive."""
        element = HtmlElement(tag)
        element.attributes = {name: value or "" for name, value in attrs}
        self.stack[-1].children.append(element)

    def handle_endtag(self, tag: str) -> None:
        """Close the matching element, ignoring stray end tags."""
        if self.open > 0:
            self.open -= 1
        if len(self.stack) > 1:
            self.stack.pop()

    def handle_data(self, data: str) -> None:
        """Record direct text of the current element, collapsed for reading."""
        text = " ".join(data.split())
        if text:
            self.stack[-1].texts.append(text)


class HtmlLeaves:
    """Flatten an HTML fragment to element, attribute and text paths."""

    @classmethod
    def parse(cls, text: str) -> ParsedNodes | None:
        """Parse HTML for comparison, or ``None`` when it is oversized."""
        if len(text) > DiffLimits.MAX_STRUCTURED_INPUT:
            return None
        builder = HtmlTreeBuilder()
        try:
            builder.feed(text)
            builder.close()
        except (ValueError, RecursionError):
            return None
        collector = NodeCollector()
        for index, child in cls.children(builder.root):
            cls.walk(child, f"/{child.tag}[{index}]", 0, collector)
        if builder.truncated:
            collector.truncated = True
        return collector.parsed()

    @classmethod
    def children(cls, element: HtmlElement) -> list[tuple[int, HtmlElement]]:
        """Children with their 1-based index among same-tag siblings."""
        counters: dict[str, int] = {}
        indexed: list[tuple[int, HtmlElement]] = []
        for child in element.children:
            counters[child.tag] = counters.get(child.tag, 0) + 1
            indexed.append((counters[child.tag], child))
        return indexed

    @classmethod
    def walk(
        cls,
        element: HtmlElement,
        path: str,
        depth: int,
        collector: NodeCollector,
    ) -> None:
        """Record one element, its attributes, its text and then its children."""
        if collector.full:
            collector.truncated = True
            return
        if depth > DiffLimits.MAX_DEPTH:
            collector.truncated = True
            return
        collector.add(path, NodeTarget.ELEMENT, element.tag)
        for name, value in element.attributes.items():
            collector.add(f"{path}/@{name}", NodeTarget.ATTRIBUTE, value)
        if element.texts:
            collector.add(f"{path}/#text", NodeTarget.TEXT, " ".join(element.texts))
        for index, child in cls.children(element):
            cls.walk(child, f"{path}/{child.tag}[{index}]", depth + 1, collector)


class NodeComparison:
    """Compare two flattened structured documents by their node paths."""

    @classmethod
    def between(
        cls,
        kind: StructuredKind,
        before: ParsedNodes,
        after: ParsedNodes,
    ) -> StructuredComparison:
        """Added, removed and changed leaves, bound to the change budget."""
        old = {(item.path, item.target): item for item in before.locations}
        new = {(item.path, item.target): item for item in after.locations}
        changes: list[NodeChange] = []
        for item in after.locations:
            key = (item.path, item.target)
            previous = old.get(key)
            if previous is None:
                changes.append(
                    NodeChange(
                        kind=DiffKind.ADDED, path=item.path, target=item.target, after=item.value
                    )
                )
            elif previous.value != item.value:
                changes.append(
                    NodeChange(
                        kind=DiffKind.CHANGED,
                        path=item.path,
                        target=item.target,
                        before=previous.value,
                        after=item.value,
                    )
                )
        for item in before.locations:
            if (item.path, item.target) in new:
                continue
            changes.append(
                NodeChange(
                    kind=DiffKind.REMOVED, path=item.path, target=item.target, before=item.value
                )
            )
        total = len(changes)
        truncated = before.truncated or after.truncated or total > DiffLimits.MAX_NODE_CHANGES
        return StructuredComparison(
            kind=kind,
            changes=tuple(changes[: DiffLimits.MAX_NODE_CHANGES]),
            total=total,
            truncated=truncated,
        )


# --- tables ----------------------------------------------------------------


class TableShape(BaseModel):
    """A table's header and data rows, independent of the block that holds it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    header: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()

    @property
    def columns(self) -> int:
        """The table's effective width."""
        if self.header:
            return len(self.header)
        return len(self.rows[0]) if self.rows else 0

    @classmethod
    def of_block(cls, block: TableBlock) -> Self:
        """The shape of one table block."""
        return cls(header=block.header, rows=block.rows)

    @classmethod
    def of_rows(cls, rows: Sequence[Sequence[str]]) -> Self:
        """A CSV table: the first row is a header when there is a body."""
        if not rows:
            return cls()
        width = max(len(row) for row in rows)
        padded = tuple(tuple(row) + ("",) * (width - len(row)) for row in rows)
        if len(padded) == 1:
            return cls(rows=(padded[0],))
        return cls(header=padded[0], rows=tuple(padded[1:]))

    def as_block(self, block_id: str) -> TableBlock:
        """A disposable table block for rendering a CSV-as-table."""
        if self.rows:
            return TableBlock(id=block_id, header=self.header, rows=self.rows)
        if self.header:
            return TableBlock(id=block_id, rows=(self.header,))
        return TableBlock(id=block_id, rows=(("",),))

    def text(self) -> str:
        """The table as the plain source a source difference compares."""
        lines: list[str] = []
        if self.header:
            lines.append(" | ".join(self.header))
        lines.extend(" | ".join(row) for row in self.rows)
        return "\n".join(lines)


class CellChange(BaseModel):
    """One cell added, removed or changed at a row and column."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: DiffKind
    column: int
    before: str | None = None
    after: str | None = None


class RowChange(BaseModel):
    """One data row added, removed or changed, with its changed cells."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: DiffKind
    before_index: int | None = None
    after_index: int | None = None
    cells: tuple[CellChange, ...] = ()


class TableSummary(BaseModel):
    """Cell-level difference of two tables, with the rows it touched.

    Counts cover rows, columns and cells separately; ``header_changes`` keeps
    header edits apart from body edits because a header change alters how every
    row is read. The changed row indexes let the renderer slice big tables.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    before_rows: int = 0
    after_rows: int = 0
    before_columns: int = 0
    after_columns: int = 0
    rows_added: int = 0
    rows_removed: int = 0
    rows_changed: int = 0
    rows_unchanged: int = 0
    cells_added: int = 0
    cells_removed: int = 0
    cells_changed: int = 0
    header_before: tuple[str, ...] = ()
    header_after: tuple[str, ...] = ()
    header_changes: tuple[CellChange, ...] = ()
    header_added: bool = False
    header_removed: bool = False
    rows: tuple[RowChange, ...] = ()
    total_row_changes: int = 0
    before_changed_rows: tuple[int, ...] = ()
    after_changed_rows: tuple[int, ...] = ()
    truncated: bool = False

    @classmethod
    def between(cls, before: TableShape, after: TableShape) -> Self:
        """Compare two shapes by header cells and aligned data rows."""
        width = max(before.columns, after.columns)
        counters = TableCounters()
        cls.compare_header(before.header, after.header, width, counters)
        cls.compare_rows(before.rows, after.rows, width, counters)
        rows = counters.rows
        return cls(
            before_rows=len(before.rows),
            after_rows=len(after.rows),
            before_columns=before.columns,
            after_columns=after.columns,
            rows_added=counters.rows_added,
            rows_removed=counters.rows_removed,
            rows_changed=counters.rows_changed,
            rows_unchanged=counters.rows_unchanged,
            cells_added=counters.cells_added,
            cells_removed=counters.cells_removed,
            cells_changed=counters.cells_changed,
            header_before=before.header,
            header_after=after.header,
            header_changes=tuple(counters.header_changes),
            header_added=counters.header_added,
            header_removed=counters.header_removed,
            rows=tuple(rows[: DiffLimits.MAX_ROW_CHANGES]),
            total_row_changes=len(rows),
            before_changed_rows=tuple(counters.before_changed_rows),
            after_changed_rows=tuple(counters.after_changed_rows),
            truncated=len(rows) > DiffLimits.MAX_ROW_CHANGES,
        )

    @classmethod
    def compare_header(
        cls,
        before: Sequence[str],
        after: Sequence[str],
        width: int,
        counters: TableCounters,
    ) -> None:
        """Header cells added, removed or changed, kept apart from body cells."""
        if after and not before:
            counters.header_added = True
            for column in range(width):
                value = cls.cell(after, column)
                if value is None:
                    continue
                counters.cells_added += 1
                counters.header_changes.append(
                    CellChange(kind=DiffKind.ADDED, column=column, after=value)
                )
            return
        if before and not after:
            counters.header_removed = True
            for column in range(width):
                value = cls.cell(before, column)
                if value is None:
                    continue
                counters.cells_removed += 1
                counters.header_changes.append(
                    CellChange(kind=DiffKind.REMOVED, column=column, before=value)
                )
            return
        for column in range(width):
            old = cls.cell(before, column)
            new = cls.cell(after, column)
            if old == new:
                continue
            if old is None:
                counters.cells_added += 1
                kind = DiffKind.ADDED
            elif new is None:
                counters.cells_removed += 1
                kind = DiffKind.REMOVED
            else:
                counters.cells_changed += 1
                kind = DiffKind.CHANGED
            counters.header_changes.append(
                CellChange(kind=kind, column=column, before=old, after=new)
            )

    @classmethod
    def cell(cls, row: Sequence[str], column: int) -> str | None:
        """One cell of a possibly shorter row."""
        return row[column] if column < len(row) else None

    @classmethod
    def compare_rows(
        cls,
        before: Sequence[tuple[str, ...]],
        after: Sequence[tuple[str, ...]],
        width: int,
        counters: TableCounters,
    ) -> None:
        """Align rows by content and count added, removed and changed rows."""
        if len(before) * len(after) > DiffLimits.MAX_TABLE_WORK:
            cls.align_by_index(before, after, width, counters)
            return
        matcher = SequenceMatcher(None, before, after, autojunk=False)
        for tag, old_from, old_to, new_from, new_to in matcher.get_opcodes():
            if tag == "equal":
                counters.rows_unchanged += old_to - old_from
                continue
            if tag == "insert":
                for index in range(new_from, new_to):
                    counters.added_row(index, len(after[index]))
                continue
            if tag == "delete":
                for index in range(old_from, old_to):
                    counters.removed_row(index, len(before[index]))
                continue
            paired = min(old_to - old_from, new_to - new_from)
            for offset in range(paired):
                counters.changed_row(
                    old_from + offset,
                    new_from + offset,
                    cls.changed_cells(before[old_from + offset], after[new_from + offset], width),
                )
            for index in range(old_from + paired, old_to):
                counters.removed_row(index, len(before[index]))
            for index in range(new_from + paired, new_to):
                counters.added_row(index, len(after[index]))

    @classmethod
    def align_by_index(
        cls,
        before: Sequence[tuple[str, ...]],
        after: Sequence[tuple[str, ...]],
        width: int,
        counters: TableCounters,
    ) -> None:
        """The bounded fallback: pair rows by position, then count the rest."""
        paired = min(len(before), len(after))
        for index in range(paired):
            if before[index] == after[index]:
                counters.rows_unchanged += 1
                continue
            counters.changed_row(
                index,
                index,
                cls.changed_cells(before[index], after[index], width),
            )
        for index in range(paired, len(before)):
            counters.removed_row(index, len(before[index]))
        for index in range(paired, len(after)):
            counters.added_row(index, len(after[index]))

    @classmethod
    def changed_cells(
        cls,
        before: tuple[str, ...],
        after: tuple[str, ...],
        width: int,
    ) -> tuple[CellChange, ...]:
        """The cells of one changed row that differ, bounded by the width."""
        changes: list[CellChange] = []
        for column in range(width):
            old = cls.cell(before, column)
            new = cls.cell(after, column)
            if old == new:
                continue
            if old is None:
                kind = DiffKind.ADDED
            elif new is None:
                kind = DiffKind.REMOVED
            else:
                kind = DiffKind.CHANGED
            changes.append(CellChange(kind=kind, column=column, before=old, after=new))
        return tuple(changes)


@dataclass
class TableCounters:
    """The mutable accumulator behind one :class:`TableSummary`."""

    rows: list[RowChange] = field(default_factory=list)
    header_changes: list[CellChange] = field(default_factory=list)
    before_changed_rows: list[int] = field(default_factory=list)
    after_changed_rows: list[int] = field(default_factory=list)
    rows_added: int = 0
    rows_removed: int = 0
    rows_changed: int = 0
    rows_unchanged: int = 0
    cells_added: int = 0
    cells_removed: int = 0
    cells_changed: int = 0
    header_added: bool = False
    header_removed: bool = False

    def added_row(self, index: int, cells: int) -> None:
        """Count one added data row and record it."""
        self.rows_added += 1
        self.cells_added += cells
        self.rows.append(RowChange(kind=DiffKind.ADDED, after_index=index))

    def removed_row(self, index: int, cells: int) -> None:
        """Count one removed data row and record it."""
        self.rows_removed += 1
        self.cells_removed += cells
        self.rows.append(RowChange(kind=DiffKind.REMOVED, before_index=index))

    def changed_row(
        self,
        before_index: int,
        after_index: int,
        cells: tuple[CellChange, ...],
    ) -> None:
        """Count one changed data row, its cells and both changed indexes."""
        self.rows_changed += 1
        self.before_changed_rows.append(before_index)
        self.after_changed_rows.append(after_index)
        for cell in cells:
            if cell.kind is DiffKind.ADDED:
                self.cells_added += 1
            elif cell.kind is DiffKind.REMOVED:
                self.cells_removed += 1
            else:
                self.cells_changed += 1
        self.rows.append(
            RowChange(
                kind=DiffKind.CHANGED,
                before_index=before_index,
                after_index=after_index,
                cells=cells,
            )
        )


class TableSlicePartKind(StrEnum):
    """Whether a slice part holds rows or a gap marker."""

    ROWS = "rows"
    GAP = "gap"


class TableSlicePart(BaseModel):
    """One contiguous run of rows, or one unchanged-row gap."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: TableSlicePartKind
    rows: tuple[tuple[str, ...], ...] = ()
    start: int = 0
    gap: int = 0


class TableSlice(BaseModel):
    """A server-side selection of table rows for one rendered side.

    The page never assembles a table in the browser: the renderer receives
    these parts and emits the rows and the gap markers itself. ``sliced`` is
    false for a small table, which is then rendered whole.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    parts: tuple[TableSlicePart, ...] = ()
    columns: int = 0
    sliced: bool = False

    @classmethod
    def whole(cls, shape: TableShape) -> Self:
        """Every data row of one table, without any gap."""
        rows = (TableSlicePart(kind=TableSlicePartKind.ROWS, rows=shape.rows, start=0),)
        return cls(parts=rows, columns=shape.columns, sliced=False)

    @classmethod
    def around(
        cls,
        shape: TableShape,
        changed: Iterable[int],
        *,
        context: int = DiffLimits.TABLE_CONTEXT_ROWS,
    ) -> Self:
        """Changed rows with context, gap markers for the unchanged runs.

        The table is sliced only when it crosses the row or column threshold:
        a small table stays whole because two copies of it are cheap to read.
        Adjacent and overlapping ranges merge, so a run of changed rows is one
        slice and the gap between two slices is one marker.
        """
        total = len(shape.rows)
        columns = shape.columns
        if total <= DiffLimits.TABLE_ROW_THRESHOLD and columns <= DiffLimits.TABLE_COLUMN_THRESHOLD:
            return cls.whole(shape)
        ranges = cls.ranges(total, changed, context)
        if not ranges:
            ranges = [(0, min(total, context * 2 + 1))]
        while sum(end - start for start, end in ranges) > DiffLimits.TABLE_SLICE_ROWS:
            if context == 0:
                break
            context = 0 if context <= 1 else context - 1
            ranges = cls.ranges(total, changed, context)
        parts: list[TableSlicePart] = []
        cursor = 0
        for start, end in ranges:
            if start > cursor:
                parts.append(TableSlicePart(kind=TableSlicePartKind.GAP, gap=start - cursor))
            parts.append(
                TableSlicePart(
                    kind=TableSlicePartKind.ROWS,
                    rows=shape.rows[start:end],
                    start=start,
                )
            )
            cursor = end
        if cursor < total:
            parts.append(TableSlicePart(kind=TableSlicePartKind.GAP, gap=total - cursor))
        return cls(
            parts=tuple(parts),
            columns=columns,
            sliced=any(part.kind is TableSlicePartKind.GAP for part in parts),
        )

    @classmethod
    def ranges(cls, total: int, changed: Iterable[int], context: int) -> list[tuple[int, int]]:
        """The merged half-open row ranges that surround each changed row."""
        wanted: list[tuple[int, int]] = []
        for index in sorted(set(changed)):
            if not 0 <= index < total:
                continue
            wanted.append((max(0, index - context), min(total, index + context + 1)))
        merged: list[tuple[int, int]] = []
        for start, end in wanted:
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return merged


class CsvParse(BaseModel):
    """The outcome of parsing one CSV code block as a table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    shape: TableShape | None = None
    oversized: bool = False

    @property
    def failed(self) -> bool:
        """Whether the text is not a table the page can show."""
        return self.shape is None


class CsvTable:
    """Parse a CSV code block into the same shape a table block has."""

    @classmethod
    def parse(cls, text: str) -> CsvParse:
        """Rows and cells of one CSV payload, bounded by size and shape."""
        if len(text) > DiffLimits.MAX_STRUCTURED_INPUT:
            return CsvParse(oversized=True)
        try:
            reader = csv.reader(io.StringIO(text), strict=True)
            rows = list(reader)
        except (csv.Error, UnicodeError, ValueError):
            return CsvParse()
        if not rows:
            return CsvParse(shape=TableShape())
        columns = max(len(row) for row in rows)
        if len(rows) > DiffLimits.MAX_TABLE_ROWS or columns > DiffLimits.MAX_TABLE_COLUMNS:
            return CsvParse(oversized=True)
        return CsvParse(shape=TableShape.of_rows(rows))


# --- block comparison ------------------------------------------------------


class TablePair(BaseModel):
    """The two table shapes a change renders, one side possibly absent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    before: TableShape | None = None
    after: TableShape | None = None
    csv: bool = False


class SourceProjection(BaseModel):
    """The rendered-before text of both sides, for the folded source diff."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: SourceKind
    before: str = ""
    after: str = ""


class BlockComparison(BaseModel):
    """One typed summary of a non-prose block change.

    ``view`` selects the layout, ``category`` feeds the page's counters and
    every optional member is filled only for the kinds that use it. A text
    block returns ``None`` from :meth:`between`, because its comparison is the
    existing inline word diff, not a structure summary.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    view: ComparisonView
    category: ChangeCategory
    source: SourceProjection
    fields: tuple[FieldChange, ...] = ()
    media: MediaSummary | None = None
    group: GroupSummary | None = None
    table: TableSummary | None = None
    table_pair: TablePair | None = None
    structured: StructuredComparison | None = None

    @classmethod
    def between(cls, before: Block | None, after: Block | None) -> Self | None:
        """Classify the change and compute the summary its block type needs."""
        sample = after if after is not None else before
        if sample is None:
            return None
        if isinstance(sample, (ParagraphBlock, HeadingBlock, QuoteBlock, ListBlock)):
            # A prose block's prose is compared by the inline word diff; a
            # change to its presentation (column width, alignment, and any
            # future style) would otherwise be counted as a change and stay
            # invisible, so it gets a field summary of its own.
            return cls.layout_change(before, after)
        if isinstance(sample, CodeBlock):
            return cls.code(before, after)
        if isinstance(sample, (LatexBlock, MermaidBlock, MarkdownBlock)):
            return cls.source_text(before, after)
        if isinstance(sample, TableBlock):
            return cls.table_change(before, after)
        if isinstance(sample, ChemistryBlock):
            return cls.chemistry(before, after)
        if isinstance(sample, ImageBlock):
            return cls.media_change(before, after)
        if isinstance(sample, (AudioBlock, VideoBlock, FileBlock, DocumentBlock)):
            return cls.media_change(before, after)
        if isinstance(sample, GroupBlock):
            return cls.group_change(before, after)
        if isinstance(sample, CardBlock):
            return cls.card_change(before, after)
        if isinstance(sample, EmbedBlock):
            return cls.fields_view(before, after, cls.embed_fields, ChangeCategory.STRUCTURE)
        if isinstance(sample, DividerBlock):
            return cls(
                view=ComparisonView.NONE,
                category=ChangeCategory.STRUCTURE,
                source=SourceProjection(kind=SourceKind.BLOCK),
            )
        return cls.fields_view(before, after, cls.payload_fields, ChangeCategory.STRUCTURE)

    @classmethod
    def layout_change(cls, before: Block | None, after: Block | None) -> Self | None:
        """A prose block's presentation change, or ``None`` when only words moved."""
        fields = FieldChange.between(
            cls.layout_fields(before),
            cls.layout_fields(after),
        )
        if not fields:
            return None
        return cls(
            view=ComparisonView.FIELDS,
            category=ChangeCategory.STRUCTURE,
            source=SourceProjection(kind=SourceKind.BLOCK),
            fields=fields,
        )

    @classmethod
    def layout_fields(cls, block: Block | None) -> dict[str, object]:
        """The presentation fields a prose block can carry."""
        if block is None:
            return {}
        payload = block.model_dump(mode="json")
        names = ("width", "align", "style")
        return {name: payload[name] for name in names if name in payload}

    # --- per-kind builders ------------------------------------------------

    @classmethod
    def code(cls, before: Block | None, after: Block | None) -> Self:
        """Code: structured JSON/XML/YAML/HTML, CSV-as-table, or plain source."""
        old = before if isinstance(before, CodeBlock) else None
        new = after if isinstance(after, CodeBlock) else None
        chosen = new if new is not None else old
        folded = (chosen.language or "").strip().lower() if chosen is not None else ""
        before_text = old.plain_text if old is not None else ""
        after_text = new.plain_text if new is not None else ""
        if folded == "csv":
            return cls.csv(old, new, before_text, after_text)
        structured = cls.structured_kind(folded)
        comparison = (
            StructuredComparison.parse(structured, before_text, after_text)
            if structured is not None and old is not None and new is not None
            else None
        )
        return cls(
            view=ComparisonView.NODE if structured is not None else ComparisonView.SOURCE,
            category=ChangeCategory.STRUCTURE if structured is not None else ChangeCategory.TEXT,
            source=SourceProjection(
                kind=cls.structured_source(structured), before=before_text, after=after_text
            ),
            structured=comparison,
        )

    @classmethod
    def structured_kind(cls, language: str) -> StructuredKind | None:
        """The structured syntax one code language names, if any."""
        return {
            "json": StructuredKind.JSON,
            "xml": StructuredKind.XML,
            "yaml": StructuredKind.YAML,
            "yml": StructuredKind.YAML,
            "html": StructuredKind.HTML,
            "htm": StructuredKind.HTML,
        }.get(language)

    @classmethod
    def structured_source(cls, kind: StructuredKind | None) -> SourceKind:
        """The source label of one structured syntax."""
        return {
            None: SourceKind.CODE,
            StructuredKind.JSON: SourceKind.JSON,
            StructuredKind.XML: SourceKind.XML,
            StructuredKind.YAML: SourceKind.YAML,
            StructuredKind.HTML: SourceKind.HTML,
        }[kind]

    @classmethod
    def csv(cls, old: CodeBlock | None, new: CodeBlock | None, before: str, after: str) -> Self:
        """CSV: the parsed tables, their cell summary and the raw text."""
        old_parse = CsvTable.parse(before) if old is not None else CsvParse()
        new_parse = CsvTable.parse(after) if new is not None else CsvParse()
        failed = (old is not None and old_parse.failed) or (new is not None and new_parse.failed)
        pair = (
            None if failed else TablePair(before=old_parse.shape, after=new_parse.shape, csv=True)
        )
        summary = (
            TableSummary.between(old_parse.shape, new_parse.shape)
            if not failed and old_parse.shape is not None and new_parse.shape is not None
            else None
        )
        return cls(
            view=ComparisonView.TABLE if not failed else ComparisonView.NODE,
            category=ChangeCategory.STRUCTURE,
            source=SourceProjection(kind=SourceKind.CSV, before=before, after=after),
            table=summary,
            table_pair=pair,
            structured=StructuredComparison.failed(StructuredKind.CSV) if failed else None,
        )

    @classmethod
    def table_change(cls, before: Block | None, after: Block | None) -> Self:
        """A table block: cell summary plus the two shapes for rendering."""
        old = before if isinstance(before, TableBlock) else None
        new = after if isinstance(after, TableBlock) else None
        old_shape = TableShape.of_block(old) if old is not None else None
        new_shape = TableShape.of_block(new) if new is not None else None
        summary = (
            TableSummary.between(old_shape, new_shape)
            if old_shape is not None and new_shape is not None
            else None
        )
        return cls(
            view=ComparisonView.TABLE,
            category=ChangeCategory.STRUCTURE,
            source=SourceProjection(
                kind=SourceKind.TABLE,
                before=old_shape.text() if old_shape is not None else "",
                after=new_shape.text() if new_shape is not None else "",
            ),
            table=summary,
            table_pair=TablePair(before=old_shape, after=new_shape),
        )

    @classmethod
    def media_change(cls, before: Block | None, after: Block | None) -> Self:
        """An image, player or file: media id and the fields that describe it."""
        old = cls.media_fields(before)
        new = cls.media_fields(after)
        summary = MediaSummary.between(old, new)
        return cls(
            view=ComparisonView.MEDIA,
            category=ChangeCategory.MEDIA,
            source=SourceProjection(
                kind=SourceKind.MEDIA,
                before=cls.field_lines(old),
                after=cls.field_lines(new),
            ),
            fields=summary.fields,
            media=summary,
        )

    @classmethod
    def group_change(cls, before: Block | None, after: Block | None) -> Self:
        """A container: its membership and layout, with children rendered."""
        old = before if isinstance(before, GroupBlock) else None
        new = after if isinstance(after, GroupBlock) else None
        summary = GroupSummary.between(old, new)
        fields = FieldChange.between(
            {"layout": old.layout.value} if old is not None else {},
            {"layout": new.layout.value} if new is not None else {},
        )
        return cls(
            view=ComparisonView.GROUP,
            category=ChangeCategory.STRUCTURE,
            source=SourceProjection(
                kind=SourceKind.GROUP,
                before=cls.child_lines(old),
                after=cls.child_lines(new),
            ),
            fields=fields,
            group=summary,
        )

    @classmethod
    def card_change(cls, before: Block | None, after: Block | None) -> Self:
        """A card: its own fields, including the image pair and the link pair."""
        old = cls.card_fields(before)
        new = cls.card_fields(after)
        return cls(
            view=ComparisonView.FIELDS,
            category=ChangeCategory.STRUCTURE,
            source=SourceProjection(
                kind=SourceKind.BLOCK,
                before=cls.field_lines(old),
                after=cls.field_lines(new),
            ),
            fields=FieldChange.between(old, new),
        )

    @classmethod
    def chemistry(cls, before: Block | None, after: Block | None) -> Self:
        """A chemistry block: its source captured, its notation fields compared."""
        old = cls.chemistry_fields(before)
        new = cls.chemistry_fields(after)
        return cls(
            view=ComparisonView.SOURCE,
            category=ChangeCategory.STRUCTURE,
            source=SourceProjection(
                kind=SourceKind.CHEMISTRY,
                before=cls.first_field(old, "source"),
                after=cls.first_field(new, "source"),
            ),
            fields=FieldChange.between(old, new),
        )

    @classmethod
    def source_text(cls, before: Block | None, after: Block | None) -> Self:
        """LaTeX, Mermaid or Markdown: the rendered sides plus folded source."""
        old = cls.text_of(before)
        new = cls.text_of(after)
        kind = SourceKind.MARKDOWN if isinstance(before or after, MarkdownBlock) else None
        if kind is None:
            kind = (
                SourceKind.LATEX if isinstance(before or after, LatexBlock) else SourceKind.MERMAID
            )
        return cls(
            view=ComparisonView.SOURCE,
            category=ChangeCategory.TEXT,
            source=SourceProjection(kind=kind, before=old, after=new),
        )

    @classmethod
    def fields_view(
        cls,
        before: Block | None,
        after: Block | None,
        fields_of: Callable[[Block | None], dict[str, object]],
        category: ChangeCategory,
    ) -> Self:
        """A block whose difference is a short list of typed fields."""
        old = fields_of(before)
        new = fields_of(after)
        return cls(
            view=ComparisonView.FIELDS,
            category=category,
            source=SourceProjection(
                kind=SourceKind.BLOCK,
                before=cls.field_lines(old),
                after=cls.field_lines(new),
            ),
            fields=FieldChange.between(old, new),
        )

    # --- field maps -------------------------------------------------------

    @classmethod
    def text_of(cls, block: Block | None) -> str:
        """The authored text of one side, empty when that side is absent."""
        if block is None:
            return ""
        if isinstance(block, TextBlock):
            return block.markdown() if isinstance(block, MarkdownBlock) else block.plain_text
        return ""

    @classmethod
    def media_fields(cls, block: Block | None) -> dict[str, object]:
        """The readable fields of one media-bearing block."""
        if isinstance(block, ImageBlock):
            return {
                "media_id": str(block.media_id),
                "alt": block.alt,
                "caption": block.caption,
                "decorative": block.decorative,
            }
        if isinstance(block, AudioBlock):
            return {
                "media_id": str(block.media_id),
                "title": block.title,
                "transcript": block.transcript,
                "duration": block.duration,
            }
        if isinstance(block, VideoBlock):
            return {
                "media_id": str(block.media_id),
                "poster_media_id": str(block.poster_media_id) if block.poster_media_id else None,
                "title": block.title,
                "duration": block.duration,
                "captions": cls.caption_pair(block.captions),
            }
        if isinstance(block, FileBlock):
            return {
                "media_id": str(block.media_id),
                "display_name": block.display_name,
                "mime_type": block.mime_type,
                "byte_size": block.byte_size,
                "description": block.description,
            }
        if isinstance(block, DocumentBlock):
            return {
                "media_id": str(block.media_id),
                "display_name": block.display_name,
                "page_count": block.page_count,
                "description": block.description,
            }
        return {}

    @classmethod
    def caption_pair(cls, captions: object) -> str:
        """A captions track as one readable string."""
        if captions is None:
            return ""
        return f"{getattr(captions, 'language', '')} -{getattr(captions, 'label', '')}"

    @classmethod
    def card_fields(cls, block: Block | None) -> dict[str, object]:
        """The readable fields of one card."""
        if not isinstance(block, CardBlock):
            return {}
        return {
            "eyebrow": block.eyebrow,
            "title": block.title_text,
            "body": block.body_text,
            "image_media_id": str(block.image_media_id) if block.image_media_id else None,
            "image_alt": block.image_alt,
            "link_url": str(block.link_url) if block.link_url else None,
            "link_label": block.link_label,
        }

    @classmethod
    def chemistry_fields(cls, block: Block | None) -> dict[str, object]:
        """The readable fields of one chemistry block."""
        if not isinstance(block, ChemistryBlock):
            return {}
        return {
            "kind": block.kind.value,
            "source": block.source,
            "notation": block.notation.value if block.notation else None,
            "compound_name": block.compound_name,
            "conditions": block.conditions,
            "alt": block.alt,
            "caption": block.caption,
        }

    @classmethod
    def embed_fields(cls, block: Block | None) -> dict[str, object]:
        """The readable fields of one embed."""
        if not isinstance(block, EmbedBlock):
            return {}
        return {"url": str(block.url), "title": block.title}

    @classmethod
    def payload_fields(cls, block: Block | None) -> dict[str, object]:
        """The generic fallback: the payload minus identity and prose.

        Layout and style stay in the payload: they are differences a reader
        can see, so the summary must be able to show them.
        """
        if block is None:
            return {}
        excluded = {"id", "type", "name", "meta", "content"}
        payload = block.model_dump(mode="json")
        values = {key: value for key, value in payload.items() if key not in excluded}
        if isinstance(block, TextBlock):
            values["text"] = block.plain_text
        return values

    @classmethod
    def field_lines(cls, fields: Mapping[str, object]) -> str:
        """One ``field: value`` line per field, for the source difference."""
        return "\n".join(f"{name}: {FieldChange.readable(value)}" for name, value in fields.items())

    @classmethod
    def child_lines(cls, group: GroupBlock | None) -> str:
        """The children of one group as one ``id (type)`` line each."""
        if group is None:
            return ""
        return "\n".join(f"{child.id} ({child.type})" for child in group.blocks)

    @classmethod
    def first_field(cls, fields: Mapping[str, object], name: str) -> str:
        """The readable value of one named field."""
        return FieldChange.readable(fields.get(name))
