# src/rhosocial/cms/adapters/web/forms.py
"""Typed Web form input.

The browser sends strings (and repeated fields as lists); these models are the
one place that shape is interpreted. Every rule -- a block id's alphabet, a
known operation, a version id being a UUID -- is declared here, so the route
handlers only move validated values.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, ClassVar, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from ...domain import (
    Audience,
    BlockContent,
    BorderWeight,
    Document,
    FindingCode,
    GradientDirection,
    InlineNode,
    LanguageTagRules,
    RadiusRole,
    StyleAlign,
    StyleBorderRole,
    StyleInk,
    StyleSurface,
    TagRules,
    Visibility,
)
from ...domain.blocks import ContainerRules, GroupLayout
from ...domain.table_text import TableFormat, TableText
from ...inputs import AcknowledgementInput, TagSlug

__all__ = [
    "AssistForm",
    "AutosaveForm",
    "BlockEditorForm",
    "BlockRow",
    "BlockRowTree",
    "DiffSelection",
    "FormValueError",
    "FormValues",
    "MediaUploadForm",
    "PublishForm",
    "RestoreForm",
    "SaveForm",
    "ShareForm",
    "SuggestionDecisionForm",
    "TagAdminForm",
    "TagsForm",
    "UnpublishForm",
]

#: A channel name follows the domain's publication rules.
CHANNEL = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"

#: A block id, the same alphabet the block rows accept.
BLOCK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class FormValueError(ValueError):
    """A submitted field could not be interpreted; ``field`` names it."""

    def __init__(self, field: str, message: str) -> None:
        self.field = field
        super().__init__(message)


class FormValues:
    """Read a repeated-field form as one mapping of strings and lists."""

    @staticmethod
    def group(items: list[tuple[str, str]]) -> dict[str, Any]:
        """Collapse ``(key, value)`` pairs, keeping repeats as a list."""
        grouped: dict[str, Any] = {}
        for key, value in items:
            if key not in grouped:
                grouped[key] = value
            elif isinstance(grouped[key], list):
                grouped[key].append(value)
            else:
                grouped[key] = [grouped[key], value]
        return grouped

    @staticmethod
    def many(values: Mapping[str, Any], key: str) -> list[str]:
        """One field's values, whether it appeared once, repeatedly or not at all."""
        raw = values.get(key)
        if raw is None:
            return []
        if isinstance(raw, list):
            return [str(item) for item in raw]
        return [str(raw)]

    @staticmethod
    def one(values: Mapping[str, Any], key: str, default: str = "") -> str:
        """One field's first value."""
        found = FormValues.many(values, key)
        return found[0] if found else default

    @staticmethod
    def lines(values: Mapping[str, Any], key: str) -> list[str]:
        """A textarea of one entry per line (commas also separate)."""
        entries = []
        for line in FormValues.one(values, key).replace(",", "\n").splitlines():
            entry = line.strip()
            if entry:
                entries.append(entry)
        return entries

    @staticmethod
    def moment(values: Mapping[str, Any], key: str) -> datetime | None:
        """A ``datetime-local`` value, interpreted as UTC when it has no offset."""
        raw = FormValues.one(values, key).strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise FormValueError(key, f"{key} is not a date and time") from exc
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)

    @staticmethod
    def at(values: Mapping[str, Any], key: str, index: int, default: str = "") -> str:
        """The ``index``-th value of a repeated field, or ``default``."""
        found = FormValues.many(values, key)
        return found[index] if index < len(found) else default

    @staticmethod
    def flag(raw: str) -> bool:
        """A checkbox or select value as a boolean (absent means false)."""
        return raw.strip().lower() in {"1", "true", "on", "yes"}


class BlockRow(BaseModel):
    """One editable block row: its identity, kind, text and typed fields.

    The repeated form fields are parallel arrays (one value per row); a field
    a row's type does not use is simply empty. ``extra`` is the JSON carrier
    for everything the visible inputs do not cover, so an unknown field is
    preserved instead of dropped. ``content`` is the inline AST the JavaScript
    editor serialises back from its contenteditable DOM: it is validated by the
    same domain models as stored content, and the plain ``text`` stays the
    no-JavaScript fallback. ``parent`` is the id of the containing group row
    (empty at the top level); rows are rendered depth-first, so a parent always
    precedes its children.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: The largest block_content payload one row may carry. The AST itself is
    #: bounded by InlineRules; this bound stops an oversized JSON string before
    #: it is parsed at all.
    MAX_CONTENT_JSON: ClassVar[int] = 256 * 1024

    id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    type: str = Field(min_length=1, max_length=40)
    text: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)
    level: int | None = Field(default=None, ge=1, le=6)
    language: str | None = None
    lang: str | None = Field(default=None, max_length=64, pattern=LanguageTagRules.PATTERN.pattern)
    display: bool = False
    ordered: bool = False
    items: tuple[str, ...] = ()
    header: tuple[str, ...] = ()
    table_source: str = Field(default="", max_length=TableText.MAX_CHARS)
    table_format: TableFormat = TableFormat.CSV
    table_has_header: bool = False
    table_rows: tuple[tuple[str, ...], ...] = ()
    table_caption: str | None = Field(default=None, max_length=20_000)
    table_column_align: tuple[str, ...] = ()
    table_emphasis_rows: tuple[int, ...] = ()
    media_id: UUID | None = None
    alt: str = ""
    caption: str | None = None
    decorative: bool = False
    attribution: str | None = None
    url: str | None = None
    embed_title: str | None = None
    title: str = ""
    display_name: str = ""
    transcript: str | None = None
    description: str | None = None
    mime_type: str | None = None
    byte_size: int | None = None
    page_count: int | None = None
    poster_media_id: UUID | None = None
    duration: int | None = None
    captions_language: str | None = None
    captions_label: str | None = None
    captions_media_id: UUID | None = None
    speech: str | None = None
    alternative_id: str | None = Field(default=None, max_length=80)
    chem_kind: str | None = None
    source: str | None = None
    notation: str | None = None
    compound_name: str | None = None
    conditions: str | None = None
    eyebrow: str | None = None
    link_url: str | None = None
    link_label: str | None = None
    width: float | None = Field(default=None, ge=0.01, le=24)
    align: str | None = None
    style_foreground: StyleInk | None = None
    style_background: StyleSurface | None = None
    style_gradient_direction: GradientDirection | None = None
    style_gradient_start: StyleSurface | None = None
    style_gradient_end: StyleSurface | None = None
    style_border_color: StyleBorderRole | None = None
    style_border_weight: BorderWeight | None = None
    style_radius: RadiusRole | None = None
    style_align: StyleAlign | None = None
    parent: str = Field(default="", max_length=80)
    layout: GroupLayout = GroupLayout.STACK
    content: BlockContent | None = None

    @field_validator("table_column_align")
    @classmethod
    def known_alignments(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """Only the table's own alignment vocabulary is accepted."""
        allowed = {"start", "center", "end"}
        for value in values:
            if value not in allowed:
                raise ValueError(f"unknown column alignment {value!r}")
        return values


class BlockRowTree:
    """The editor rows as the forest their ``block_parent`` fields describe.

    The rows arrive depth-first, exactly as the template renders them. This
    value object owns the structural operations of the editor buttons -- add,
    insert, duplicate, remove and move -- always addressed by block id, so an
    operation inside a container never escapes into a sibling level. Every
    operation returns a new tree; nothing is mutated in place.
    """

    def __init__(
        self,
        roots: tuple[BlockRow, ...],
        children: Mapping[str, tuple[BlockRow, ...]],
    ) -> None:
        self._roots = roots
        self._children: dict[str, tuple[BlockRow, ...]] = dict(children)

    @classmethod
    def of(cls, rows: Sequence[BlockRow]) -> BlockRowTree:
        """Build and validate the forest one flat row sequence describes.

        Every parent id must name a group row, ids must be unique, a row can
        never contain itself, and no block sits below the depth limit.
        """
        by_id: dict[str, BlockRow] = {}
        for row in rows:
            if row.id in by_id:
                raise ValueError(f"duplicate block row id {row.id!r}")
            by_id[row.id] = row
        grouped: dict[str, list[BlockRow]] = {row.id: [] for row in rows}
        roots: list[BlockRow] = []
        for row in rows:
            if not row.parent:
                roots.append(row)
                continue
            parent = by_id.get(row.parent)
            if parent is None:
                raise ValueError(f"block {row.id!r} names unknown parent {row.parent!r}")
            if parent.type != "group":
                raise ValueError(f"block {row.id!r} sits inside non-container {row.parent!r}")
            grouped[row.parent].append(row)
        for row in rows:
            seen: set[str] = set()
            current = row
            ancestors = 0
            while current.parent:
                if current.id in seen:
                    raise ValueError(f"block {row.id!r} is inside itself")
                seen.add(current.id)
                ancestors += 1
                current = by_id[current.parent]
            if ancestors > ContainerRules.MAX_DEPTH:
                raise ValueError(
                    f"a block nests at most {ContainerRules.MAX_DEPTH} containers deep"
                )
            if row.type == "group" and ancestors + 1 > ContainerRules.MAX_DEPTH:
                raise ValueError(f"a group nests at most {ContainerRules.MAX_DEPTH} levels deep")
        return cls(tuple(roots), {key: tuple(value) for key, value in grouped.items()})

    def roots(self) -> tuple[BlockRow, ...]:
        """The top-level rows, in order."""
        return self._roots

    def children(self, block_id: str) -> tuple[BlockRow, ...]:
        """The direct children of one container row."""
        return self._children.get(block_id, ())

    def order(self) -> tuple[BlockRow, ...]:
        """Every row, depth-first, a container before its children."""
        rows: list[BlockRow] = []
        stack = list(reversed(self._roots))
        while stack:
            row = stack.pop()
            rows.append(row)
            stack.extend(reversed(self._children.get(row.id, ())))
        return tuple(rows)

    def find(self, block_id: str) -> BlockRow | None:
        """The row with ``block_id`` anywhere in the tree, or ``None``."""
        return next((row for row in self.order() if row.id == block_id), None)

    def descendants(self, block_id: str) -> tuple[BlockRow, ...]:
        """Every row below ``block_id``, depth-first."""
        found: list[BlockRow] = []
        stack = list(reversed(self.children(block_id)))
        while stack:
            row = stack.pop()
            found.append(row)
            stack.extend(reversed(self.children(row.id)))
        return tuple(found)

    def append(self, row: BlockRow) -> BlockRowTree:
        """Add one row at the end of the top level."""
        placed = row.model_copy(update={"parent": ""})
        return BlockRowTree(
            (*self._roots, placed),
            {**self._children, placed.id: ()},
        )

    def insert(self, position: int, row: BlockRow) -> BlockRowTree:
        """Insert one row at a flat position, as a sibling of the anchor row."""
        order = self.order()
        if not 0 <= position <= len(order):
            raise ValueError("insert position is outside the block list")
        if position == len(order):
            return self.append(row)
        anchor = order[position]
        parent = anchor.parent
        siblings = self._roots if not parent else self._children[parent]
        index = next(i for i, item in enumerate(siblings) if item.id == anchor.id)
        placed = row.model_copy(update={"parent": parent})
        updated = (*siblings[:index], placed, *siblings[index:])
        children = {**self._children, placed.id: ()}
        if parent:
            children[parent] = updated
            return BlockRowTree(self._roots, children)
        return BlockRowTree(updated, children)

    def duplicate(self, block_id: str, fresh_id: Callable[[], str]) -> BlockRowTree:
        """Copy a row and its subtree after itself, with fresh ids and no names.

        A name is a document-wide reference key, so a copy never inherits it:
        two blocks must not answer to the same name.
        """
        source = self.find(block_id)
        if source is None:
            raise ValueError(f"no block row {block_id!r}")
        subtree = (source, *self.descendants(block_id))
        mapping = {row.id: fresh_id() for row in subtree}
        copies = tuple(
            row.model_copy(
                update={
                    "id": mapping[row.id],
                    "parent": mapping.get(row.parent, row.parent),
                    "extra": {key: value for key, value in row.extra.items() if key != "name"},
                }
            )
            for row in subtree
        )
        siblings = self._roots if not source.parent else self._children[source.parent]
        index = next(i for i, item in enumerate(siblings) if item.id == block_id)
        root_copy = copies[0]
        updated = (*siblings[: index + 1], root_copy, *siblings[index + 1 :])
        children = dict(self._children)
        for copy in copies:
            children[copy.id] = ()
        for copy in copies[1:]:
            children[copy.parent] = (*children[copy.parent], copy)
        if source.parent:
            children[source.parent] = updated
            return BlockRowTree(self._roots, children)
        return BlockRowTree(updated, children)

    def remove(self, block_id: str) -> BlockRowTree:
        """Drop one row and everything it contains."""
        row = self.find(block_id)
        if row is None:
            raise ValueError(f"no block row {block_id!r}")
        gone = {block_id, *(descendant.id for descendant in self.descendants(block_id))}
        roots = tuple(item for item in self._roots if item.id not in gone)
        children = {
            key: tuple(item for item in value if item.id not in gone)
            for key, value in self._children.items()
            if key not in gone
        }
        return BlockRowTree(roots, children)

    def move(self, block_id: str, offset: int) -> BlockRowTree:
        """Move one row among its own siblings; a container moves with its subtree."""
        row = self.find(block_id)
        if row is None:
            raise ValueError(f"no block row {block_id!r}")
        siblings = self._roots if not row.parent else self._children[row.parent]
        index = next(i for i, item in enumerate(siblings) if item.id == block_id)
        neighbour = index + offset
        if not 0 <= neighbour < len(siblings):
            return self
        updated = list(siblings)
        updated[index], updated[neighbour] = updated[neighbour], updated[index]
        if not row.parent:
            return BlockRowTree(tuple(updated), self._children)
        return BlockRowTree(self._roots, {**self._children, row.parent: tuple(updated)})


class BlockEditorForm(BaseModel):
    """The block list of the editor form plus the button that was pressed.

    Rows are parallel repeated fields (``block_id`` / ``block_type`` /
    ``block_text`` / ``block_extra`` / ``block_parent`` and the type-specific
    fields); the operation is the submit button's value, ``add`` or
    ``<operation>:<target>`` where the target is a block id (or, for older
    forms, a row index). The rows are the depth-first flattening of the block
    tree; ``block_parent`` says which group row contains each row.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    OPERATIONS: ClassVar[tuple[str, ...]] = (
        "add",
        "insert",
        "move-up",
        "move-down",
        "duplicate",
        "remove",
    )
    TEXT_TYPES: ClassVar[tuple[str, ...]] = (
        "paragraph",
        "heading",
        "quote",
        "code",
        "markdown",
        "latex",
        "mermaid",
    )
    TARGETED: ClassVar[tuple[str, ...]] = ("move-up", "move-down", "duplicate", "remove")

    rows: tuple[BlockRow, ...] = ()
    operation: str = ""
    target: str | None = None
    insert_position: int | None = None
    new_type: str = "paragraph"
    new_text: str = ""
    new_level: int | None = None
    new_language: str | None = None
    new_lang: str | None = Field(
        default=None, max_length=64, pattern=LanguageTagRules.PATTERN.pattern
    )
    new_display: bool = False
    new_ordered: bool = False
    new_items: tuple[str, ...] = ()
    new_header: tuple[str, ...] = ()
    new_table_source: str = Field(default="", max_length=TableText.MAX_CHARS)
    new_table_format: TableFormat = TableFormat.CSV
    new_table_has_header: bool = True
    new_table_rows: tuple[tuple[str, ...], ...] = ()
    new_table_caption: str | None = Field(default=None, max_length=20_000)
    new_media_id: UUID | None = None
    new_alt: str = ""
    new_caption: str | None = None
    new_attribution: str | None = None
    new_url: str | None = None
    new_embed_title: str | None = None
    new_layout: GroupLayout = GroupLayout.STACK
    new_listing_source: str = "articles"
    new_listing_sort: str = "newest"
    new_listing_limit: int = 10
    new_listing_layout: str = "list"
    new_title: str = ""
    new_display_name: str = ""
    new_transcript: str | None = None
    new_description: str | None = None
    new_mime_type: str | None = None
    new_byte_size: int | None = None
    new_page_count: int | None = None
    new_poster_media_id: UUID | None = None
    new_duration: int | None = None
    new_captions_language: str | None = None
    new_captions_label: str | None = None
    new_captions_media_id: UUID | None = None
    new_speech: str | None = None
    new_alternative_id: str | None = None
    new_chem_kind: str | None = None
    new_source: str | None = None
    new_notation: str | None = None
    new_compound_name: str | None = None
    new_conditions: str | None = None
    new_eyebrow: str | None = None
    new_link_url: str | None = None
    new_link_label: str | None = None
    new_table_column_align: tuple[str, ...] = ()
    new_table_emphasis_rows: tuple[int, ...] = ()
    new_style_foreground: StyleInk | None = None
    new_style_background: StyleSurface | None = None
    new_style_gradient_direction: GradientDirection | None = None
    new_style_gradient_start: StyleSurface | None = None
    new_style_gradient_end: StyleSurface | None = None
    new_style_border_color: StyleBorderRole | None = None
    new_style_border_weight: BorderWeight | None = None
    new_style_radius: RadiusRole | None = None
    new_style_align: StyleAlign | None = None

    @model_validator(mode="after")
    def enforce_operation(self) -> BlockEditorForm:
        if self.rows:
            BlockRowTree.of(self.rows)
        if not self.operation:
            return self
        if self.operation not in self.OPERATIONS:
            raise ValueError(f"unknown block operation {self.operation!r}")
        if self.operation == "insert":
            position = self.insert_position if self.insert_position is not None else len(self.rows)
            if not 0 <= position <= len(self.rows):
                raise ValueError("insert position is outside the block list")
            return self
        if self.operation == "add":
            return self
        if self.target is None or not self.target:
            raise ValueError(f"operation {self.operation!r} names no existing block")
        if self.target_id is None:
            raise ValueError(f"operation {self.operation!r} names no existing block")
        return self

    @property
    def resolve(self) -> int | None:
        """The row index the operation targets, by block id or legacy index."""
        target = self.target_id
        if target is None:
            return None
        return next(index for index, row in enumerate(self.rows) if row.id == target)

    @property
    def target_id(self) -> str | None:
        """The block id the operation targets, accepting a legacy row index."""
        if self.target is None:
            return None
        for row in self.rows:
            if row.id == self.target:
                return row.id
        if self.target.isdigit():
            index = int(self.target)
            if 0 <= index < len(self.rows):
                return self.rows[index].id
        return None

    def operated(self, fresh_id: Callable[[], str], default_text: str) -> BlockRowTree:
        """The rows as a tree after the pressed operation, still unbuilt."""
        tree = BlockRowTree.of(self.rows)
        if self.operation == "add":
            return tree.append(self.new_row(fresh_id(), default_text))
        if self.operation == "insert":
            position = self.insert_position if self.insert_position is not None else len(self.rows)
            return tree.insert(position, self.new_row(fresh_id(), default_text))
        target = self.target_id
        if target is None:
            return tree
        if self.operation == "duplicate":
            return tree.duplicate(target, fresh_id)
        if self.operation == "remove":
            return tree.remove(target)
        if self.operation == "move-up":
            return tree.move(target, -1)
        if self.operation == "move-down":
            return tree.move(target, 1)
        return tree

    def new_row(self, block_id: str, default_text: str) -> BlockRow:
        """The palette's new block as one row, before it is placed in the tree."""
        if self.new_type in {"image", "audio", "video", "file", "document"}:
            if self.new_media_id is None:
                raise ValueError(f"a {self.new_type} block needs a media id")
        level = self.new_level
        if level is None and self.new_type == "heading":
            level = 2
        extra = self.carry_extra(
            {},
            row_type=self.new_type,
            lang=self.new_lang,
            table_caption=self.new_table_caption,
            transcript=self.new_transcript,
            speech=self.new_speech,
            description=self.new_description,
            alternative_id=self.new_alternative_id,
        )
        if self.new_type == "listing":
            extra["spec"] = {
                "source": self.new_listing_source,
                "sort": self.new_listing_sort,
                "limit": self.new_listing_limit,
                "layout": self.new_listing_layout,
            }
        return BlockRow(
            id=block_id,
            type=self.new_type,
            text=(
                (self.new_text or default_text)
                if self.new_type in (*self.TEXT_TYPES, "card")
                else ""
            ),
            extra=extra,
            level=level,
            language=self.new_language,
            lang=self.new_lang,
            display=self.new_display,
            ordered=self.new_ordered,
            items=self.new_items or ((default_text,) if self.new_type == "list" else ()),
            header=self.new_header,
            table_source=self.new_table_source,
            table_format=self.new_table_format,
            table_has_header=self.new_table_has_header,
            table_rows=(
                self.new_table_rows or (((default_text,),) if self.new_type == "table" else ())
            ),
            table_caption=self.new_table_caption,
            table_column_align=self.new_table_column_align,
            table_emphasis_rows=self.new_table_emphasis_rows,
            media_id=self.new_media_id,
            alt=self.new_alt,
            caption=self.new_caption,
            attribution=self.new_attribution,
            url=self.new_url,
            embed_title=self.new_embed_title,
            layout=self.new_layout,
            title=self.new_title
            or (default_text if self.new_type in {"audio", "video", "card"} else ""),
            display_name=self.new_display_name
            or (default_text if self.new_type in {"file", "document"} else ""),
            transcript=self.new_transcript,
            description=self.new_description,
            mime_type=self.new_mime_type,
            byte_size=self.new_byte_size,
            page_count=self.new_page_count,
            poster_media_id=self.new_poster_media_id,
            duration=self.new_duration,
            captions_language=self.new_captions_language,
            captions_label=self.new_captions_label,
            captions_media_id=self.new_captions_media_id,
            chem_kind=self.new_chem_kind,
            source=self.new_source,
            notation=self.new_notation,
            compound_name=self.new_compound_name,
            conditions=self.new_conditions,
            eyebrow=self.new_eyebrow,
            link_url=self.new_link_url,
            link_label=self.new_link_label,
            style_foreground=self.new_style_foreground,
            style_background=self.new_style_background,
            style_gradient_direction=self.new_style_gradient_direction,
            style_gradient_start=self.new_style_gradient_start,
            style_gradient_end=self.new_style_gradient_end,
            style_border_color=self.new_style_border_color,
            style_border_weight=self.new_style_border_weight,
            style_radius=self.new_style_radius,
            style_align=self.new_style_align,
        )

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> BlockEditorForm:
        """Parse the repeated block fields and the pressed button."""
        ids = FormValues.many(values, "block_id")
        rows = tuple(
            BlockRow(
                id=block_id,
                type=FormValues.at(values, "block_type", index),
                text=FormValues.at(values, "block_text", index),
                extra=cls.carry_extra(
                    cls.parse_extra(FormValues.at(values, "block_extra", index)),
                    row_type=FormValues.at(values, "block_type", index),
                    lang=cls.parse_optional(FormValues.at(values, "block_lang", index)),
                    table_caption=cls.parse_optional(
                        FormValues.at(values, "block_table_caption", index)
                    ),
                    transcript=cls.parse_optional(FormValues.at(values, "block_transcript", index)),
                    speech=cls.parse_optional(FormValues.at(values, "block_speech", index)),
                    description=cls.parse_optional(
                        FormValues.at(values, "block_description", index)
                    ),
                    alternative_id=cls.parse_optional(
                        FormValues.at(values, "block_alternative_id", index)
                    ),
                ),
                level=cls.parse_level(FormValues.at(values, "block_level", index)),
                language=cls.parse_optional(FormValues.at(values, "block_language", index)),
                lang=cls.parse_optional(FormValues.at(values, "block_lang", index)),
                display=FormValues.flag(FormValues.at(values, "block_display", index)),
                ordered=FormValues.flag(FormValues.at(values, "block_ordered", index)),
                items=cls.parse_lines(FormValues.at(values, "block_items", index)),
                header=cls.parse_cells(FormValues.at(values, "block_table_header", index)),
                table_source=FormValues.at(values, "block_table_source", index),
                table_format=cls.parse_format(FormValues.at(values, "block_table_format", index)),
                table_has_header=FormValues.flag(
                    FormValues.at(values, "block_table_has_header", index)
                ),
                table_rows=cls.parse_grid(FormValues.at(values, "block_table_rows", index)),
                table_caption=cls.parse_optional(
                    FormValues.at(values, "block_table_caption", index)
                ),
                table_column_align=cls.parse_tokens(
                    FormValues.at(values, "block_table_column_align", index)
                ),
                table_emphasis_rows=cls.parse_indices(
                    FormValues.at(values, "block_table_emphasis_rows", index)
                ),
                media_id=cls.parse_uuid(FormValues.at(values, "block_media_id", index)),
                alt=FormValues.at(values, "block_alt", index),
                caption=cls.parse_optional(FormValues.at(values, "block_caption", index)),
                decorative=FormValues.flag(FormValues.at(values, "block_decorative", index)),
                attribution=cls.parse_optional(FormValues.at(values, "block_attribution", index)),
                url=cls.parse_optional(FormValues.at(values, "block_url", index)),
                embed_title=cls.parse_optional(FormValues.at(values, "block_embed_title", index)),
                title=FormValues.at(values, "block_title", index),
                display_name=FormValues.at(values, "block_display_name", index),
                transcript=cls.parse_optional(FormValues.at(values, "block_transcript", index)),
                description=cls.parse_optional(FormValues.at(values, "block_description", index)),
                mime_type=cls.parse_optional(FormValues.at(values, "block_mime_type", index)),
                byte_size=cls.parse_int(FormValues.at(values, "block_byte_size", index)),
                page_count=cls.parse_int(FormValues.at(values, "block_page_count", index)),
                poster_media_id=cls.parse_uuid(
                    FormValues.at(values, "block_poster_media_id", index)
                ),
                duration=cls.parse_int(FormValues.at(values, "block_duration", index)),
                captions_language=cls.parse_optional(
                    FormValues.at(values, "block_captions_language", index)
                ),
                captions_label=cls.parse_optional(
                    FormValues.at(values, "block_captions_label", index)
                ),
                captions_media_id=cls.parse_uuid(
                    FormValues.at(values, "block_captions_media_id", index)
                ),
                chem_kind=cls.parse_optional(FormValues.at(values, "block_chem_kind", index)),
                source=cls.parse_optional(FormValues.at(values, "block_source", index)),
                notation=cls.parse_optional(FormValues.at(values, "block_notation", index)),
                compound_name=cls.parse_optional(
                    FormValues.at(values, "block_compound_name", index)
                ),
                conditions=cls.parse_optional(FormValues.at(values, "block_conditions", index)),
                eyebrow=cls.parse_optional(FormValues.at(values, "block_eyebrow", index)),
                link_url=cls.parse_optional(FormValues.at(values, "block_link_url", index)),
                link_label=cls.parse_optional(FormValues.at(values, "block_link_label", index)),
                width=cls.parse_float(FormValues.at(values, "block_width", index)),
                align=cls.parse_optional(FormValues.at(values, "block_align", index)),
                style_foreground=cls.parse_optional(
                    FormValues.at(values, "block_style_foreground", index)
                ),
                style_background=cls.parse_optional(
                    FormValues.at(values, "block_style_background", index)
                ),
                style_gradient_direction=cls.parse_optional(
                    FormValues.at(values, "block_style_gradient_direction", index)
                ),
                style_gradient_start=cls.parse_optional(
                    FormValues.at(values, "block_style_gradient_start", index)
                ),
                style_gradient_end=cls.parse_optional(
                    FormValues.at(values, "block_style_gradient_end", index)
                ),
                style_border_color=cls.parse_optional(
                    FormValues.at(values, "block_style_border_color", index)
                ),
                style_border_weight=cls.parse_optional(
                    FormValues.at(values, "block_style_border_weight", index)
                ),
                style_radius=cls.parse_optional(FormValues.at(values, "block_style_radius", index)),
                style_align=cls.parse_optional(FormValues.at(values, "block_style_align", index)),
                parent=FormValues.at(values, "block_parent", index),
                layout=GroupLayout(
                    FormValues.at(values, "block_layout", index) or GroupLayout.STACK
                ),
                content=cls.parse_content(FormValues.at(values, "block_content", index)),
            )
            for index, block_id in enumerate(ids)
            if block_id
        )
        operation, _, target = FormValues.one(values, "operation").partition(":")
        raw_position = FormValues.one(values, "insert_position")
        return cls(
            rows=rows,
            operation=operation,
            target=target or None,
            insert_position=int(raw_position) if raw_position else None,
            new_type=FormValues.one(values, "new_type", "paragraph"),
            new_text=FormValues.one(values, "new_text"),
            new_level=cls.parse_level(FormValues.one(values, "new_level")),
            new_language=cls.parse_optional(FormValues.one(values, "new_language")),
            new_lang=cls.parse_optional(FormValues.one(values, "new_lang")),
            new_display=FormValues.flag(FormValues.one(values, "new_display")),
            new_ordered=FormValues.flag(FormValues.one(values, "new_ordered")),
            new_items=cls.parse_lines(FormValues.one(values, "new_items")),
            new_header=cls.parse_cells(FormValues.one(values, "new_header")),
            new_table_source=FormValues.one(values, "new_table_source"),
            new_table_format=cls.parse_format(FormValues.one(values, "new_table_format")),
            new_table_has_header=FormValues.flag(FormValues.one(values, "new_table_has_header")),
            new_table_rows=cls.parse_grid(FormValues.one(values, "new_table_rows")),
            new_table_caption=cls.parse_optional(FormValues.one(values, "new_table_caption")),
            new_table_column_align=cls.parse_tokens(
                FormValues.one(values, "new_table_column_align")
            ),
            new_table_emphasis_rows=cls.parse_indices(
                FormValues.one(values, "new_table_emphasis_rows")
            ),
            new_style_foreground=cls.parse_optional(FormValues.one(values, "new_style_foreground")),
            new_style_background=cls.parse_optional(FormValues.one(values, "new_style_background")),
            new_style_gradient_direction=cls.parse_optional(
                FormValues.one(values, "new_style_gradient_direction")
            ),
            new_style_gradient_start=cls.parse_optional(
                FormValues.one(values, "new_style_gradient_start")
            ),
            new_style_gradient_end=cls.parse_optional(
                FormValues.one(values, "new_style_gradient_end")
            ),
            new_style_border_color=cls.parse_optional(
                FormValues.one(values, "new_style_border_color")
            ),
            new_style_border_weight=cls.parse_optional(
                FormValues.one(values, "new_style_border_weight")
            ),
            new_style_radius=cls.parse_optional(FormValues.one(values, "new_style_radius")),
            new_style_align=cls.parse_optional(FormValues.one(values, "new_style_align")),
            new_media_id=cls.parse_uuid(FormValues.one(values, "new_media_id")),
            new_alt=FormValues.one(values, "new_alt"),
            new_caption=cls.parse_optional(FormValues.one(values, "new_caption")),
            new_attribution=cls.parse_optional(FormValues.one(values, "new_attribution")),
            new_url=cls.parse_optional(FormValues.one(values, "new_url")),
            new_embed_title=cls.parse_optional(FormValues.one(values, "new_embed_title")),
            new_layout=GroupLayout(FormValues.one(values, "new_layout") or GroupLayout.STACK),
            new_listing_source=FormValues.one(values, "new_listing_source", "articles"),
            new_listing_sort=FormValues.one(values, "new_listing_sort", "newest"),
            new_listing_limit=cls.parse_int(FormValues.one(values, "new_listing_limit")) or 10,
            new_listing_layout=FormValues.one(values, "new_listing_layout", "list"),
            new_title=FormValues.one(values, "new_title"),
            new_display_name=FormValues.one(values, "new_display_name"),
            new_transcript=cls.parse_optional(FormValues.one(values, "new_transcript")),
            new_description=cls.parse_optional(FormValues.one(values, "new_description")),
            new_mime_type=cls.parse_optional(FormValues.one(values, "new_mime_type")),
            new_byte_size=cls.parse_int(FormValues.one(values, "new_byte_size")),
            new_page_count=cls.parse_int(FormValues.one(values, "new_page_count")),
            new_poster_media_id=cls.parse_uuid(FormValues.one(values, "new_poster_media_id")),
            new_duration=cls.parse_int(FormValues.one(values, "new_duration")),
            new_captions_language=cls.parse_optional(
                FormValues.one(values, "new_captions_language")
            ),
            new_captions_label=cls.parse_optional(FormValues.one(values, "new_captions_label")),
            new_captions_media_id=cls.parse_uuid(FormValues.one(values, "new_captions_media_id")),
            new_speech=cls.parse_optional(FormValues.one(values, "new_speech")),
            new_alternative_id=cls.parse_optional(FormValues.one(values, "new_alternative_id")),
            new_chem_kind=cls.parse_optional(FormValues.one(values, "new_chem_kind")),
            new_source=cls.parse_optional(FormValues.one(values, "new_source")),
            new_notation=cls.parse_optional(FormValues.one(values, "new_notation")),
            new_compound_name=cls.parse_optional(FormValues.one(values, "new_compound_name")),
            new_conditions=cls.parse_optional(FormValues.one(values, "new_conditions")),
            new_eyebrow=cls.parse_optional(FormValues.one(values, "new_eyebrow")),
            new_link_url=cls.parse_optional(FormValues.one(values, "new_link_url")),
            new_link_label=cls.parse_optional(FormValues.one(values, "new_link_label")),
        )

    @staticmethod
    def parse_content(raw: str) -> tuple[InlineNode, ...] | None:
        """One row's inline AST, validated exactly like stored content.

        Empty means the browser sent no AST -- the no-JavaScript path -- and
        the plain ``block_text`` remains the fallback. The payload is bounded
        before it is parsed, must be a JSON array, and every node then goes
        through the domain's own discriminated union and its size rules, so an
        unknown kind, a disallowed link scheme or an oversized tree is refused
        here rather than stored.
        """
        if not raw.strip():
            return None
        if len(raw) > BlockRow.MAX_CONTENT_JSON:
            raise ValueError(f"block_content holds at most {BlockRow.MAX_CONTENT_JSON} characters")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("block_content is not valid JSON") from exc
        if not isinstance(parsed, list):
            raise ValueError("block_content must be a JSON array of inline nodes")
        return TypeAdapter(BlockContent).validate_python(parsed)

    @staticmethod
    def carry_extra(
        extra: dict[str, Any],
        *,
        row_type: str,
        lang: str | None,
        table_caption: str | None,
        transcript: str | None,
        speech: str | None = None,
        description: str | None = None,
        alternative_id: str | None = None,
    ) -> dict[str, Any]:
        """Fold the visible optional fields back into the preserved payload.

        ``extra`` is the stored shape minus identity, type and text; the new
        fields are typed block fields that also travel there, so the controller
        needs no second mapping. A table caption uses the block's own
        ``caption`` key; a video transcript is only carried for a video (an
        audio transcript already has its own controller path). ``speech``,
        ``description`` and ``alternative_id`` are carried for every kind: the
        model decides which kinds declare them, and a hidden empty input on a
        kind that does not means "absent", exactly like ``lang``.
        """
        carried = dict(extra)
        if lang:
            carried["lang"] = lang
        else:
            carried.pop("lang", None)
        for key, value in (
            ("speech", speech),
            ("description", description),
            ("alternative_id", alternative_id),
        ):
            if value:
                carried[key] = value
            else:
                carried.pop(key, None)
        if row_type == "table":
            if table_caption:
                carried["caption"] = table_caption
            else:
                carried.pop("caption", None)
        if row_type == "video":
            if transcript:
                carried["transcript"] = transcript
            else:
                carried.pop("transcript", None)
        return carried

    @staticmethod
    def parse_extra(raw: str) -> dict[str, Any]:
        """The preserved non-text fields of one block, carried as JSON."""
        if not raw.strip():
            return {}
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("block_extra must be a JSON object")
        return parsed

    @staticmethod
    def parse_optional(raw: str) -> str | None:
        """A field whose empty value means "not set"."""
        text = raw.strip()
        return text or None

    @staticmethod
    def parse_level(raw: str) -> int | None:
        """A heading level, or ``None`` when the row has no level field."""
        text = raw.strip()
        return int(text) if text else None

    @staticmethod
    def parse_uuid(raw: str) -> UUID | None:
        """A media id, or ``None`` when the field is empty."""
        text = raw.strip()
        return UUID(text) if text else None

    @staticmethod
    def parse_int(raw: str) -> int | None:
        """A whole number field, or ``None`` when it is empty."""
        text = raw.strip()
        return int(text) if text else None

    @staticmethod
    def parse_float(raw: str) -> float | None:
        """A decimal field (a width), or ``None`` when it is empty."""
        text = raw.strip()
        return float(text) if text else None

    @staticmethod
    def parse_tokens(raw: str) -> tuple[str, ...]:
        """A comma or whitespace separated list of vocabulary tokens."""
        return tuple(part for part in re.split(r"[,\s]+", raw.strip()) if part)

    @staticmethod
    def parse_indices(raw: str) -> tuple[int, ...]:
        """Zero-based row indices, one per line or comma separated."""
        return tuple(int(part) for part in BlockEditorForm.parse_tokens(raw))

    @staticmethod
    def parse_lines(raw: str) -> tuple[str, ...]:
        """A textarea of one entry per line, blank lines ignored."""
        return tuple(line for line in raw.splitlines() if line.strip())

    @staticmethod
    def parse_format(raw: str) -> TableFormat:
        """The delimiter a table source is written in; CSV when unset."""
        return TableFormat.parse(raw)

    @staticmethod
    def parse_cells(raw: str) -> tuple[str, ...]:
        """One ``a | b | c`` line as table header cells."""
        text = raw.strip()
        if not text:
            return ()
        return tuple(cell.strip() for cell in text.split("|"))

    @staticmethod
    def parse_grid(raw: str) -> tuple[tuple[str, ...], ...]:
        """A textarea of ``a | b`` lines as table rows."""
        return tuple(
            tuple(cell.strip() for cell in line.split("|"))
            for line in raw.splitlines()
            if line.strip()
        )


class AssistForm(BaseModel):
    """The copilot composer POST: one bounded message and its block references.

    References travel both as explicit repeated fields (the chip area) and as
    ``@block-id`` mentions in the message text, so the composer works without
    JavaScript. Nothing here names a user: identity is the browser session, and
    an unexpected ``user_id`` field makes the whole form invalid.

    ``previous_total`` is interface state, not content: the last rendered
    turn's estimated context size, round-tripped so the context panel can show
    the increment. It only drives a display and is bounded like any number.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_MESSAGE: ClassVar[int] = 4_000
    MAX_REFERENCES: ClassVar[int] = 8
    MAX_BODY: ClassVar[int] = 64 * 1024

    message: str = Field(min_length=1, max_length=MAX_MESSAGE)
    references: tuple[str, ...] = ()
    previous_total: int | None = Field(default=None, ge=0)

    MENTION: ClassVar[re.Pattern[str]] = re.compile(r"@([A-Za-z0-9][A-Za-z0-9._-]*)")

    @field_validator("references")
    @classmethod
    def bounded_unique_references(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """Each reference is a block id shape, at most eight, no repeats."""
        if len(values) > cls.MAX_REFERENCES:
            raise ValueError(f"at most {cls.MAX_REFERENCES} references are allowed")
        unique = tuple(dict.fromkeys(value.strip() for value in values if value.strip()))
        for value in unique:
            if len(value) > 80 or not BLOCK_ID.match(value):
                raise ValueError(f"reference {value!r} is not a block id")
        return unique

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> AssistForm:
        """Parse the message and merge chip references with @mentions.

        Every other submitted field goes through the model, so an unknown one
        (``user_id``, say) is a validation error, not silently ignored.
        """
        message = FormValues.one(values, "message").strip()
        explicit = FormValues.many(values, "references")
        mentioned = cls.MENTION.findall(message)
        rest = {key: value for key, value in values.items() if key not in ("message", "references")}
        return cls.model_validate(
            {**rest, "message": message, "references": [*explicit, *mentioned]}
        )


class MediaUploadForm(BaseModel):
    """The media upload POST: one file attached to the working copy."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    position: int = Field(default=0, ge=0)
    alt: str = Field(default="", max_length=2_000)
    caption: str | None = Field(default=None, max_length=20_000)
    draft_revision: int | None = Field(default=None, ge=0)
    base_version_id: UUID | None = None

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> MediaUploadForm:
        raw_position = FormValues.one(values, "position", "0")
        raw_revision = FormValues.one(values, "draft_revision")
        raw_base = FormValues.one(values, "base_version_id")
        return cls(
            position=int(raw_position) if raw_position else 0,
            alt=FormValues.one(values, "media_alt"),
            caption=FormValues.one(values, "media_caption") or None,
            draft_revision=int(raw_revision) if raw_revision else None,
            base_version_id=UUID(raw_base) if raw_base else None,
        )


class AutosaveForm(BaseModel):
    """The autosave POST: the working title and the edited block list."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1, max_length=500)
    draft_revision: int | None = Field(default=None, ge=0)
    base_version_id: UUID | None = None
    session_id: UUID | None = None
    editor: BlockEditorForm = Field(default_factory=BlockEditorForm)

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> AutosaveForm:
        raw_base = FormValues.one(values, "base_version_id")
        raw_revision = FormValues.one(values, "draft_revision")
        raw_session = FormValues.one(values, "session_id")
        return cls(
            title=FormValues.one(values, "title"),
            draft_revision=int(raw_revision) if raw_revision else None,
            base_version_id=UUID(raw_base) if raw_base else None,
            session_id=UUID(raw_session) if raw_session else None,
            editor=BlockEditorForm.from_values(values),
        )


class SaveForm(BaseModel):
    """The explicit save POST: the head and working copy the caller saw."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_revision: int | None = Field(default=None, ge=0)
    expected_draft_revision: int | None = Field(default=None, ge=0)
    session_id: UUID | None = None
    note: str | None = Field(default=None, max_length=2_000)

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> SaveForm:
        raw_revision = FormValues.one(values, "expected_revision")
        raw_draft = FormValues.one(values, "expected_draft_revision")
        raw_session = FormValues.one(values, "session_id")
        note = FormValues.one(values, "note")
        return cls(
            expected_revision=int(raw_revision) if raw_revision else None,
            expected_draft_revision=int(raw_draft) if raw_draft else None,
            session_id=UUID(raw_session) if raw_session else None,
            note=note or None,
        )


class PublishForm(BaseModel):
    """The publish POST: which immutable version, and accepted warnings.

    An acknowledgement is one warning code plus the reason an operator accepts
    it. The form names each reason field by the code (``ack_<code>``), so an
    empty field means "not acknowledged" and a filled one travels as a typed
    :class:`AcknowledgementInput`; the closed code vocabulary stays in the
    model rather than in the handler.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    version_id: UUID
    channel: str = Field(default="web", pattern=CHANNEL, max_length=50)
    acknowledgements: tuple[AcknowledgementInput, ...] = ()

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> PublishForm:
        """Read the publish POST, including the typed acknowledgement reasons."""
        reasons = tuple(
            AcknowledgementInput(code=code, reason=reason)
            for code in FindingCode
            if (reason := FormValues.one(values, f"ack_{code.value}").strip())
        )
        return cls(
            version_id=UUID(FormValues.one(values, "version_id")),
            channel=FormValues.one(values, "channel", "web"),
            acknowledgements=reasons,
        )


class UnpublishForm(BaseModel):
    """The unpublish POST: which channel stops being active."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    channel: str = Field(default="web", pattern=CHANNEL, max_length=50)


class RestoreForm(BaseModel):
    """The restore POST: which old version, from which document revision."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version_id: UUID
    expected_revision: int = Field(ge=0)
    note: str | None = Field(default=None, max_length=2_000)

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> RestoreForm:
        raw_revision = FormValues.one(values, "expected_revision")
        note = FormValues.one(values, "note")
        return cls(
            version_id=UUID(FormValues.one(values, "version_id")),
            expected_revision=int(raw_revision),
            note=note or None,
        )


class SuggestionDecisionForm(BaseModel):
    """The accept POST: the document revision the reviewer saw and the button.

    ``decision`` is the button of a confirm form: ``confirm`` accepts and
    ``cancel`` rejects. It defaults to ``confirm`` so the plain accept form
    (which has no such button) keeps meaning accept.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_revision: int = Field(ge=0)
    decision: Literal["confirm", "cancel"] = "confirm"

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> SuggestionDecisionForm:
        return cls(
            expected_revision=int(FormValues.one(values, "expected_revision")),
            decision=FormValues.one(values, "decision") or "confirm",
        )


class TagsForm(BaseModel):
    """The editor's tag POST: one comma- or newline-separated list of names.

    The textarea is the whole no-JavaScript path; the JavaScript enhancement
    only adds suggestions and chip rendering, never a second source of truth.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    tags: tuple[str, ...] = ()
    primary: str | None = None

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> TagsForm:
        """Parse the textarea, folding each name through the tag rules."""
        return cls.model_validate(
            {
                "tags": FormValues.lines(values, "tags"),
                "primary": FormValues.one(values, "primary").strip() or None,
            }
        )

    @model_validator(mode="after")
    def primary_is_member(self) -> Self:
        """The selected primary, when present, is one of the submitted names."""
        if self.primary is None:
            return self
        key = TagRules.normalize_key(self.primary)
        if key not in {TagRules.normalize_key(name) for name in self.tags}:
            raise ValueError("the primary tag must be one of the submitted tags")
        return self

    @field_validator("tags")
    @classmethod
    def canonical_tags(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """Canonical, folded-unique and bounded, exactly like the API input."""
        if len(values) > Document.MAX_TAGS:
            raise ValueError(f"a document holds at most {Document.MAX_TAGS} tags")
        canonical = tuple(TagRules.validate(value) for value in values)
        folded: dict[str, str] = {}
        for name in canonical:
            key = TagRules.normalize_key(name)
            if key in folded:
                raise ValueError(f"tag names {folded[key]!r} and {name!r} are the same tag")
            folded[key] = name
        return canonical


class TagAdminForm(BaseModel):
    """The vocabulary management POST: one operation per submission."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: Literal["update", "rename", "merge", "cleanup"]
    tag_id: UUID | None = None
    target_id: UUID | None = None
    name: str | None = None
    slug: TagSlug | None = None
    description: str | None = None
    cover_media_id: UUID | None = None
    seo_title: str | None = None
    seo_description: str | None = None
    noindex: bool = False
    is_internal: bool = False
    dry_run: bool = False

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> TagAdminForm:
        """Read one submission; blank fields are absent, checkboxes are flags."""
        return cls.model_validate(
            {
                "operation": FormValues.one(values, "operation", "update"),
                "tag_id": FormValues.one(values, "tag_id").strip() or None,
                "target_id": FormValues.one(values, "target_id").strip() or None,
                "name": FormValues.one(values, "name").strip() or None,
                "slug": FormValues.one(values, "slug").strip() or None,
                "description": FormValues.one(values, "description").strip() or None,
                "cover_media_id": FormValues.one(values, "cover_media_id").strip() or None,
                "seo_title": FormValues.one(values, "seo_title").strip() or None,
                "seo_description": FormValues.one(values, "seo_description").strip() or None,
                "noindex": FormValues.flag(FormValues.one(values, "noindex")),
                "is_internal": FormValues.flag(FormValues.one(values, "is_internal")),
                "dry_run": FormValues.flag(FormValues.one(values, "dry_run")),
            }
        )

    @field_validator("name")
    @classmethod
    def canonical_name(cls, value: str | None) -> str | None:
        """A rename target is canonical before the controller sees it."""
        return None if value is None else TagRules.validate(value)

    @field_validator("description", "seo_title", "seo_description")
    @classmethod
    def bounded_text(cls, value: str | None) -> str | None:
        """Optional prose is trimmed and empty means absent."""
        if value is None:
            return None
        trimmed = value.strip()
        return trimmed or None

    @model_validator(mode="after")
    def fields_by_operation(self) -> Self:
        """Each operation carries exactly the fields it needs."""
        required = {
            "update": ("tag_id",),
            "rename": ("tag_id", "name"),
            "merge": ("tag_id", "target_id"),
            "cleanup": (),
        }[self.operation]
        for field in required:
            if getattr(self, field) in (None, ""):
                raise ValueError(f"{field} is required for the {self.operation} operation")
        if self.operation == "merge" and self.tag_id == self.target_id:
            raise ValueError("a tag cannot be merged into itself")
        return self


class DiffSelection(BaseModel):
    """The two version references the diff page compares."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    from_version: str = Field(min_length=1, max_length=40)
    to_version: str = Field(min_length=1, max_length=40)


class ShareForm(BaseModel):
    """The sharing POST: audience, subjects and optional expiry.

    The three fields are the visibility policy, parsed but not yet interpreted:
    :meth:`visibility` builds the domain value, whose own validation (subjects
    exactly when the audience needs them, unique, bounded) decides whether the
    share is acceptable.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    audience: Audience = Audience.PRIVATE
    subjects: tuple[str, ...] = ()
    expires_at: AwareDatetime | None = None

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> ShareForm:
        return cls.model_validate(
            {
                "audience": FormValues.one(values, "audience", Audience.PRIVATE.value),
                "subjects": tuple(FormValues.lines(values, "subjects")),
                "expires_at": FormValues.moment(values, "expires_at"),
            }
        )

    def visibility(self) -> Visibility:
        """The policy value, validated by the domain model."""
        return Visibility(
            audience=self.audience,
            subjects=self.subjects,
            expires_at=self.expires_at,
        )

    @staticmethod
    def problems(exc: Exception) -> tuple[str, ...]:
        """The form fields a refused submission should be marked on.

        A cross-field visibility error (a model-level failure) is reported on
        the subjects field, the only list the audience rules constrain.
        """
        if isinstance(exc, FormValueError):
            return (exc.field,)
        if isinstance(exc, ValidationError):
            fields = []
            for error in exc.errors():
                location = error.get("loc") or ()
                fields.append(str(location[0]) if location else "subjects")
            return tuple(dict.fromkeys(fields))
        return ("subjects",)
