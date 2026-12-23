# src/rhosocial/cms/copilot/parts.py
"""The copilot panel's UI parts: its catalog and the mapping of its events.

The panel renders typed ``UIPart`` values, never event payloads:
:class:`CopilotUIParts` is the one place that turns a stored copilot event into
the part it shows. The mapping is the panel's table:

===========================  ==============================================
event content                UI part
===========================  ==============================================
text part (created/updated)  ``UITextPart`` -- the source part id is kept, so
                             an update replaces the text in place
structured tool result       ``UITablePart`` when the outcome data parses as
                             a table, ``UITextPart`` otherwise
suggestion created           ``UIConfirmPart`` -- its form posts the existing
                             accept route, whose ``decision`` field also
                             carries the reject answer
error raised                 ``UIErrorPart``
step started / step part     ``UITextPart(tone="muted")``
anything else                ``None``: the panel keeps its existing
                             rendering (tool chips, change cards, ...)
===========================  ==============================================

The catalog is declared here too: exactly the kinds the panel renders. Every
mapped part is checked against it, and a kind outside it is downgraded to a
text part instead of being dropped.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import ClassVar, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from rhosocial.agentplane.assist import (
    AssistantEvent,
    ErrorRaised,
    MessagePart,
    PartCreated,
    PartKind,
    PartUpdated,
    StepPart,
    StepStarted,
    SuggestionCreated,
    TextPart,
    ToolResultPart,
    UICatalog,
    UIChoicePart,
    UIConfirmPart,
    UIDiffPart,
    UIErrorPart,
    UIFormPart,
    UIMarkdownPart,
    UIMediaPart,
    UIPart,
    UITablePart,
    UITextPart,
)

from ..i18n import WebLanguage

__all__ = ["CopilotUILabels", "CopilotUIParts", "ToolTablePayload"]


@dataclass(frozen=True)
class CopilotUILabels:
    """The localized chrome a mapped part carries.

    The mapper never reads a request's language itself: these strings are
    built from the web catalogue once per render (:meth:`from_language`) and
    handed in, so the same mapping is reproducible in a test.
    """

    step: str = "Step %(index)s"
    suggestion: str = "Review this suggestion."
    accept: str = "Accept"
    reject: str = "Reject"
    tool_result: str = "Tool result"
    error: str = "The copilot could not answer; the document is unchanged."
    errors: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def from_language(cls, language: WebLanguage) -> Self:
        """The labels of one request language, read from the web catalogue."""
        return cls(
            step=language.gettext("web.assist.step"),
            suggestion=language.gettext("web.assist.suggestion"),
            accept=language.gettext("web.suggestions.accept"),
            reject=language.gettext("web.suggestions.reject"),
            tool_result=language.gettext("web.assist.tool_result"),
            error=language.gettext("web.assist.failed"),
            errors={
                "copilot_failed": language.gettext("web.assist.failed"),
                "copilot_unavailable": language.gettext("web.assist.unavailable"),
                "unknown_reference": language.gettext("web.assist.unknown_reference"),
                "refused": language.gettext("web.assist.refused"),
            },
        )

    def step_text(self, index: int) -> str:
        """The step label of one round trip."""
        return self.step % {"index": index}

    def error_text(self, code: str) -> str:
        """The explanation of one error code, or the generic failure text."""
        return self.errors.get(code) or self.error


class ToolTablePayload(BaseModel):
    """A tool result's outcome data when it is a rectangular table.

    Tool outcome ``data`` is an open mapping; parsing it into this model is how
    a table is recognised. A mapping that does not validate is not a table, and
    the result renders as text instead.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    columns: tuple[str, ...] = Field(min_length=1)
    rows: tuple[tuple[str, ...], ...] = ()

    @model_validator(mode="after")
    def rectangular(self) -> Self:
        """Named, unique columns and one cell per column in every row."""
        if any(not column for column in self.columns):
            raise ValueError("table columns must be non-empty")
        if len(set(self.columns)) != len(self.columns):
            raise ValueError("table columns must be unique")
        for row in self.rows:
            if len(row) != len(self.columns):
                raise ValueError("every table row has one cell per column")
        return self


@dataclass(frozen=True)
class CopilotUIParts:
    """Maps the copilot event stream onto the UI parts the panel renders.

    ``catalog`` is the surface's declared capability set, ``labels`` its
    localized chrome. ``document_id``, ``expected_revision`` and ``csrf_token``
    are what a suggestion confirm needs to submit the existing decision form;
    without a document the suggestion still renders, as text, because a
    confirm that cannot post is not a confirm.
    """

    CATALOG: ClassVar[UICatalog] = UICatalog(
        kinds=frozenset(
            {
                PartKind.UI_TEXT,
                PartKind.UI_TABLE,
                PartKind.UI_CONFIRM,
                PartKind.UI_ERROR,
            }
        )
    )

    #: Codes a retry cannot fix: the request itself, the deployment or the
    #: scope is the problem, not a transient failure.
    NOT_RETRYABLE: ClassVar[frozenset[str]] = frozenset(
        {
            "unknown_reference",
            "copilot_unavailable",
            "refused",
            "copilot_unauthorized",
            "copilot_forbidden",
            "copilot_rejected",
        }
    )

    catalog: UICatalog = CATALOG
    labels: CopilotUILabels = CopilotUILabels()
    base_path: str = ""
    document_id: UUID | None = None
    expected_revision: int = 0
    csrf_token: str = ""

    def of(self, event: AssistantEvent) -> UIPart | None:
        """The UI part one event shows, or ``None`` to keep the current rendering."""
        if isinstance(event, (PartCreated, PartUpdated)):
            return self.part_of(event.part)
        if isinstance(event, StepStarted):
            return self.step(event.index)
        if isinstance(event, SuggestionCreated):
            return self.suggestion(event.suggestion_id)
        if isinstance(event, ErrorRaised):
            return self.error(event)
        return None

    def panel(self, events: Iterable[AssistantEvent]) -> tuple[UIPart, ...]:
        """The panel's parts: one per id, the last update winning, in first-seen order."""
        shown: dict[str, UIPart] = {}
        for event in events:
            part = self.of(event)
            if part is not None:
                shown[part.id] = part
        return tuple(shown.values())

    def part_of(self, part: MessagePart) -> UIPart | None:
        """One message part as its UI part, or ``None`` for the existing rendering."""
        if isinstance(part, UIPart):
            return self.renderable(part)
        if isinstance(part, TextPart):
            return self.renderable(UITextPart(id=part.id, text=part.text, finished=part.finished))
        if isinstance(part, ToolResultPart):
            return self.tool_result(part)
        if isinstance(part, StepPart):
            return self.step(part.index, part_id=part.id)
        return None

    def tool_result(self, part: ToolResultPart) -> UIPart:
        """A tool result as a table when its data is one, as text otherwise."""
        try:
            payload = ToolTablePayload.model_validate(dict(part.outcome.data))
        except ValidationError:
            return self.renderable(self.text_of_tool_result(part))
        return self.renderable(
            UITablePart(
                id=part.id,
                columns=payload.columns,
                rows=payload.rows,
                finished=part.finished,
            )
        )

    def text_of_tool_result(self, part: ToolResultPart) -> UITextPart:
        """The result's prose, or its error, under the result's own id."""
        outcome = part.outcome
        text = outcome.content.strip()
        if not text:
            text = outcome.error or self.labels.tool_result
        return UITextPart(
            id=part.id,
            text=text,
            tone="notice" if outcome.error else "info",
            finished=part.finished,
        )

    def suggestion(self, suggestion_id: UUID) -> UIPart:
        """A suggestion as a confirm posting the existing decision route."""
        part_id = f"suggestion-{suggestion_id}"
        if self.document_id is None:
            return self.renderable(
                UITextPart(
                    id=part_id,
                    text=f"{self.labels.suggestion} {suggestion_id}",
                    tone="notice",
                )
            )
        return self.renderable(
            UIConfirmPart(
                id=part_id,
                prompt=self.labels.suggestion,
                confirm_label=self.labels.accept,
                cancel_label=self.labels.reject,
                action=self.decision_action(suggestion_id),
                values={
                    "expected_revision": str(self.expected_revision),
                    "csrf_token": self.csrf_token,
                },
            )
        )

    def decision_action(self, suggestion_id: UUID) -> str:
        """The accept route of one suggestion, below the deployment prefix."""
        if self.document_id is None:
            raise ValueError("a suggestion decision needs the document it belongs to")
        prefix = self.base_path.rstrip("/")
        return f"{prefix}/edit/{self.document_id}/suggestions/{suggestion_id}/accept"

    def error(self, event: ErrorRaised) -> UIPart:
        """A raised error as the panel's error part, with its stable code."""
        code = event.code or "copilot_failed"
        return self.renderable(
            UIErrorPart(
                id=f"error-{code}",
                code=code,
                message=self.labels.error_text(code),
                retryable=code not in self.NOT_RETRYABLE,
            )
        )

    def step(self, index: int, *, part_id: str | None = None) -> UIPart:
        """A step boundary as muted progress text under a stable id."""
        return self.renderable(
            UITextPart(
                id=part_id or f"step-{index}",
                text=self.labels.step_text(index),
                tone="muted",
            )
        )

    def renderable(self, part: UIPart) -> UIPart:
        """``part`` when the catalog renders its kind, else its text downgrade."""
        if self.catalog.supports(part.kind):
            return part
        return UITextPart(
            id=part.id,
            text=self.text_of(part),
            tone="notice",
            finished=part.finished,
        )

    def text_of(self, part: UIPart) -> str:
        """The plain text a part outside the catalog degrades to."""
        if isinstance(part, UITextPart):
            return part.text
        if isinstance(part, UIMarkdownPart):
            return part.markdown
        if isinstance(part, UIFormPart):
            return part.title
        if isinstance(part, (UIConfirmPart, UIChoicePart)):
            return part.prompt
        if isinstance(part, UIDiffPart):
            return part.label or part.after or part.before
        if isinstance(part, UITablePart):
            rows = (" | ".join(row) for row in part.rows)
            return "\n".join((" | ".join(part.columns), *rows))
        if isinstance(part, UIMediaPart):
            return part.alt or part.media_id
        if isinstance(part, UIErrorPart):
            return f"{part.code}: {part.message}"
        return part.kind.value
