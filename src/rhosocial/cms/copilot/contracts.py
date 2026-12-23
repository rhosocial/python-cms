# src/rhosocial/cms/copilot/contracts.py
"""Typed contracts of copilot mode: context summaries and the prompt value.

Everything here is prompt material, so every projection stays small: an id, a
title, a time or a status. No model carries a credential, and none names the
caller -- the current user is already the owner of whatever the downstream
tool transport returns.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

__all__ = ["ContactSummary", "CopilotContext", "CopilotPrompt", "ScheduleSummary"]


class ScheduleSummary(BaseModel):
    """One schedule reduced to what a prompt needs: identity, time and state."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    title: str = Field(min_length=1)
    status: str | None = None
    start_time: datetime | None = None
    due_time: datetime | None = None

    @field_validator("start_time", "due_time", mode="before")
    @classmethod
    def empty_time_as_none(cls, value: Any) -> Any:
        """An empty timestamp is absence, not a malformed value."""
        return None if value == "" else value

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> ScheduleSummary:
        """Project one schedule-manager record; the model owns validation."""
        return cls.model_validate(
            {
                "id": payload.get("id"),
                "title": payload.get("title"),
                "status": payload.get("status"),
                "start_time": payload.get("start_time"),
                "due_time": payload.get("due_time"),
            }
        )

    def describe(self) -> str:
        """One prompt line: id, title, status and the nearest time."""
        when = self.due_time or self.start_time
        parts = [f"#{self.id}", self.title]
        if self.status:
            parts.append(f"[{self.status}]")
        if when is not None:
            parts.append(f"at {when.isoformat()}")
        return " ".join(parts)


class ContactSummary(BaseModel):
    """One contact reduced to identity and the best way to reach them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    name: str = Field(min_length=1)
    company: str | None = None
    primary_contact_point: str | None = None

    @field_validator("company", "primary_contact_point", mode="before")
    @classmethod
    def blank_text_as_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @classmethod
    def primary_point(cls, points: Any) -> str | None:
        """The primary contact point value of a grouped or flat point list.

        ``get_contact_card`` groups points by kind with the primary entry first
        inside each group; a flat list of entries is accepted as well. A flagged
        primary wins, otherwise the first value in server order is used.
        """
        entries: list[Mapping[str, Any]] = []
        if isinstance(points, Mapping):
            groups: Sequence[Any] = [points[key] for key in points]
        elif isinstance(points, Sequence) and not isinstance(points, (str, bytes, bytearray)):
            groups = [points]
        else:
            groups = []
        for group in groups:
            if isinstance(group, Mapping):
                entries.append(group)
            elif isinstance(group, Sequence) and not isinstance(group, (str, bytes, bytearray)):
                entries.extend(entry for entry in group if isinstance(entry, Mapping))
        for entry in entries:
            if entry.get("is_primary") and entry.get("value"):
                return str(entry["value"])
        for entry in entries:
            if entry.get("value"):
                return str(entry["value"])
        return None

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> ContactSummary:
        """Project one contact-manager record, points included when present."""
        return cls.model_validate(
            {
                "id": payload.get("id"),
                "name": payload.get("name"),
                "company": payload.get("company"),
                "primary_contact_point": cls.primary_point(payload.get("points")),
            }
        )

    def describe(self) -> str:
        """One prompt line: id, name, company and the primary point."""
        parts = [f"#{self.id}", self.name]
        if self.company:
            parts.append(f"({self.company})")
        if self.primary_contact_point:
            parts.append(f"<{self.primary_contact_point}>")
        return " ".join(parts)


class CopilotContext(BaseModel):
    """Everything one copilot turn knows about the current user's resources."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schedules: tuple[ScheduleSummary, ...] = ()
    contacts: tuple[ContactSummary, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def degraded(self) -> bool:
        """Whether at least one downstream could not contribute in full."""
        return bool(self.warnings)


class CopilotPrompt(BaseModel):
    """The completion request: one question over one context.

    :meth:`render` is the only place that turns the context into text, so the
    prompt format is testable without any completion backend.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    question: str = Field(min_length=1)
    context: CopilotContext = Field(default_factory=CopilotContext)

    def schedule_lines(self) -> tuple[str, ...]:
        """The schedule section, one line per summary."""
        return tuple(schedule.describe() for schedule in self.context.schedules)

    def contact_lines(self) -> tuple[str, ...]:
        """The contact section, one line per summary."""
        return tuple(contact.describe() for contact in self.context.contacts)

    @classmethod
    def system(cls) -> str:
        """The server-owned instruction lines, shared by every copilot turn.

        Kept as one classmethod so the prompt and the context meter attribute
        the exact same text to the stable prefix instead of counting a copy.
        """
        return "\n".join(
            (
                "You are the RhoSocial CMS copilot. Answer the editor's question.",
                "Use the context when it is relevant; say what is missing when it is not.",
            )
        )

    def render(self) -> str:
        """The prompt text sent to the completion backend."""
        lines = [
            *self.system().splitlines(),
            "",
            f"Question: {self.question}",
            "",
            "Schedules:",
        ]
        lines.extend(f"- {line}" for line in self.schedule_lines() or ("(none)",))
        lines.append("")
        lines.append("Contacts:")
        lines.extend(f"- {line}" for line in self.contact_lines() or ("(none)",))
        if self.context.warnings:
            lines.append("")
            lines.append("Warnings:")
            lines.extend(f"- {warning}" for warning in self.context.warnings)
        return "\n".join(lines)
