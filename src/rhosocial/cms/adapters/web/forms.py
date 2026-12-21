# src/rhosocial/cms/adapters/web/forms.py
"""Typed Web form input.

The browser sends strings (and repeated fields as lists); these models are the
one place that shape is interpreted. Every rule -- a block id's alphabet, a
known operation, a version id being a UUID -- is declared here, so the route
handlers only move validated values.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, ClassVar
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from ...domain import Audience, Visibility

__all__ = [
    "AutosaveForm",
    "BlockEditorForm",
    "BlockRow",
    "DiffSelection",
    "FormValueError",
    "FormValues",
    "MediaUploadForm",
    "PublishForm",
    "RestoreForm",
    "SaveForm",
    "ShareForm",
    "SuggestionDecisionForm",
    "UnpublishForm",
]

#: A channel name follows the domain's publication rules.
CHANNEL = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"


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
    preserved instead of dropped.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    type: str = Field(min_length=1, max_length=40)
    text: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)
    level: int | None = Field(default=None, ge=1, le=6)
    language: str | None = None
    display: bool = False
    ordered: bool = False
    items: tuple[str, ...] = ()
    header: tuple[str, ...] = ()
    table_rows: tuple[tuple[str, ...], ...] = ()
    media_id: UUID | None = None
    alt: str = ""
    caption: str | None = None
    decorative: bool = False
    attribution: str | None = None
    url: str | None = None
    embed_title: str | None = None


class BlockEditorForm(BaseModel):
    """The block list of the editor form plus the button that was pressed.

    Rows are parallel repeated fields (``block_id`` / ``block_type`` /
    ``block_text`` / ``block_extra`` and the type-specific fields); the
    operation is the submit button's value, ``add`` or ``<operation>:<target>``
    where the target is a block id (or, for older forms, a row index).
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
    new_display: bool = False
    new_ordered: bool = False
    new_items: tuple[str, ...] = ()
    new_header: tuple[str, ...] = ()
    new_table_rows: tuple[tuple[str, ...], ...] = ()
    new_media_id: UUID | None = None
    new_alt: str = ""
    new_caption: str | None = None
    new_attribution: str | None = None
    new_url: str | None = None
    new_embed_title: str | None = None

    @model_validator(mode="after")
    def enforce_operation(self) -> BlockEditorForm:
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
        if self.resolve is None:
            raise ValueError(f"operation {self.operation!r} names no existing block")
        return self

    @property
    def resolve(self) -> int | None:
        """The row index the operation targets, by block id or legacy index."""
        if self.target is None:
            return None
        for index, row in enumerate(self.rows):
            if row.id == self.target:
                return index
        if self.target.isdigit():
            index = int(self.target)
            if 0 <= index < len(self.rows):
                return index
        return None

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> BlockEditorForm:
        """Parse the repeated block fields and the pressed button."""
        ids = FormValues.many(values, "block_id")
        rows = tuple(
            BlockRow(
                id=block_id,
                type=FormValues.at(values, "block_type", index),
                text=FormValues.at(values, "block_text", index),
                extra=cls.parse_extra(FormValues.at(values, "block_extra", index)),
                level=cls.parse_level(FormValues.at(values, "block_level", index)),
                language=cls.parse_optional(FormValues.at(values, "block_language", index)),
                display=FormValues.flag(FormValues.at(values, "block_display", index)),
                ordered=FormValues.flag(FormValues.at(values, "block_ordered", index)),
                items=cls.parse_lines(FormValues.at(values, "block_items", index)),
                header=cls.parse_cells(FormValues.at(values, "block_table_header", index)),
                table_rows=cls.parse_grid(FormValues.at(values, "block_table_rows", index)),
                media_id=cls.parse_uuid(FormValues.at(values, "block_media_id", index)),
                alt=FormValues.at(values, "block_alt", index),
                caption=cls.parse_optional(FormValues.at(values, "block_caption", index)),
                decorative=FormValues.flag(FormValues.at(values, "block_decorative", index)),
                attribution=cls.parse_optional(FormValues.at(values, "block_attribution", index)),
                url=cls.parse_optional(FormValues.at(values, "block_url", index)),
                embed_title=cls.parse_optional(FormValues.at(values, "block_embed_title", index)),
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
            new_display=FormValues.flag(FormValues.one(values, "new_display")),
            new_ordered=FormValues.flag(FormValues.one(values, "new_ordered")),
            new_items=cls.parse_lines(FormValues.one(values, "new_items")),
            new_header=cls.parse_cells(FormValues.one(values, "new_header")),
            new_table_rows=cls.parse_grid(FormValues.one(values, "new_table_rows")),
            new_media_id=cls.parse_uuid(FormValues.one(values, "new_media_id")),
            new_alt=FormValues.one(values, "new_alt"),
            new_caption=cls.parse_optional(FormValues.one(values, "new_caption")),
            new_attribution=cls.parse_optional(FormValues.one(values, "new_attribution")),
            new_url=cls.parse_optional(FormValues.one(values, "new_url")),
            new_embed_title=cls.parse_optional(FormValues.one(values, "new_embed_title")),
        )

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
    def parse_lines(raw: str) -> tuple[str, ...]:
        """A textarea of one entry per line, blank lines ignored."""
        return tuple(line for line in raw.splitlines() if line.strip())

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
    editor: BlockEditorForm = Field(default_factory=BlockEditorForm)

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> AutosaveForm:
        raw_base = FormValues.one(values, "base_version_id")
        raw_revision = FormValues.one(values, "draft_revision")
        return cls(
            title=FormValues.one(values, "title"),
            draft_revision=int(raw_revision) if raw_revision else None,
            base_version_id=UUID(raw_base) if raw_base else None,
            editor=BlockEditorForm.from_values(values),
        )


class SaveForm(BaseModel):
    """The explicit save POST: which head the caller saw, and an optional note."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_revision: int | None = Field(default=None, ge=0)
    note: str | None = Field(default=None, max_length=2_000)

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> SaveForm:
        raw_revision = FormValues.one(values, "expected_revision")
        note = FormValues.one(values, "note")
        return cls(
            expected_revision=int(raw_revision) if raw_revision else None,
            note=note or None,
        )


class PublishForm(BaseModel):
    """The publish POST: which immutable version the channel points at."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version_id: UUID
    channel: str = Field(default="web", pattern=CHANNEL, max_length=50)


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
    """The accept POST: the document revision the reviewer saw."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_revision: int = Field(ge=0)

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> SuggestionDecisionForm:
        return cls(expected_revision=int(FormValues.one(values, "expected_revision")))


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
