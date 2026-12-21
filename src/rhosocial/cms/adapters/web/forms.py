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


class BlockRow(BaseModel):
    """One editable block row: its identity, kind, text and preserved fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    type: str = Field(min_length=1, max_length=40)
    text: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)


class BlockEditorForm(BaseModel):
    """The block list of the editor form plus the button that was pressed.

    Rows are parallel repeated fields (``block_id`` / ``block_type`` /
    ``block_text`` / ``block_extra``); the operation is the submit button's
    value, ``add`` or ``<operation>:<row index>``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    OPERATIONS: ClassVar[tuple[str, ...]] = ("add", "move-up", "move-down", "remove")
    TEXT_TYPES: ClassVar[tuple[str, ...]] = (
        "paragraph",
        "heading",
        "quote",
        "code",
        "markdown",
        "latex",
        "mermaid",
    )

    rows: tuple[BlockRow, ...] = ()
    operation: str = ""
    target: int | None = None
    new_type: str = "paragraph"
    new_text: str = ""

    @model_validator(mode="after")
    def enforce_operation(self) -> BlockEditorForm:
        if not self.operation:
            return self
        if self.operation not in self.OPERATIONS:
            raise ValueError(f"unknown block operation {self.operation!r}")
        if self.operation == "add":
            if self.new_type not in self.TEXT_TYPES:
                raise ValueError(f"cannot add block type {self.new_type!r}")
            if not self.new_text.strip():
                raise ValueError("a new block needs some text")
            return self
        if self.target is None or not 0 <= self.target < len(self.rows):
            raise ValueError(f"operation {self.operation!r} names no existing block")
        return self

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> BlockEditorForm:
        """Parse the repeated block fields and the pressed button."""
        ids = FormValues.many(values, "block_id")
        types = FormValues.many(values, "block_type")
        texts = FormValues.many(values, "block_text")
        extras = FormValues.many(values, "block_extra")
        lengths = {len(ids), len(types), len(texts), len(extras)}
        if len(lengths) != 1:
            raise ValueError("block_id, block_type, block_text and block_extra must pair up")
        operation, _, index = FormValues.one(values, "operation").partition(":")
        return cls(
            rows=tuple(
                BlockRow(
                    id=block_id,
                    type=block_type,
                    text=text,
                    extra=cls.parse_extra(extra),
                )
                for block_id, block_type, text, extra in zip(ids, types, texts, extras, strict=True)
            ),
            operation=operation,
            target=int(index) if index else None,
            new_type=FormValues.one(values, "new_type", "paragraph"),
            new_text=FormValues.one(values, "new_text"),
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
