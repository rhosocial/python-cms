# src/rhosocial/cms/domain/copilot.py
"""Persisted copilot conversations, composed over the shared assist contracts.

A conversation is a :class:`CopilotSession` row plus an append-only thread of
:class:`CopilotMessage` rows. Messages are never rewritten: a streamed answer
is written once when it completes, an interrupted one is marked as such, and
only what the reader saw is stored -- no hidden reasoning, no token deltas.

What is shared with other agentplane applications comes from
``rhosocial.agentplane.assist``: the role vocabulary, the typed message parts,
the tool shapes, the context planner and its ``TokenCounter`` protocol. What
stays here is what belongs to this CMS: the session row (document association,
``revision`` optimistic lock, ``summarized_through`` boundary, timestamps,
archive state), the message row's metadata, and the projection of the shared
context plan back onto stored messages.

Message parts are stored as assist JSON: every entry carries
``schema_version`` and is decoded through ``MessagePart.from_json``. Rows
written before the adoption stored CMS's own flat shapes (no version, a bare
``kind``); :class:`CopilotPartCodec` migrates the known legacy shapes
deterministically and refuses an unknown one instead of guessing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from math import ceil
from typing import Any, ClassVar, Self
from uuid import UUID, uuid4

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)
from rhosocial.agentplane import assist
from rhosocial.agentplane.assist import (
    SCHEMA_VERSION,
    ChangeCard,
    ChangePart,
    MessagePart,
    PartKind,
    Role,
    SummaryPart,
    TextPart,
    TokenCounter,
    ToolAuthorizer,
    ToolCall,
    ToolCallPart,
    ToolOutcome,
    ToolResultPart,
    ToolSpec,
    ToolState,
)

from ..errors import DomainError


class CopilotError(DomainError):
    """Base class of copilot session errors."""


class CopilotSessionNotFoundError(CopilotError):
    """No stored session with this id exists."""

    code = "copilot_session_not_found"

    def __init__(self, session_id: UUID) -> None:
        self.session_id = session_id
        super().__init__(f"copilot session {session_id} was not found")


class CopilotSessionArchivedError(CopilotError):
    """The session is archived, so it accepts no further messages or changes."""

    code = "copilot_session_archived"

    def __init__(self, session_id: UUID) -> None:
        self.session_id = session_id
        super().__init__(f"copilot session {session_id} is archived")


class CopilotRevisionConflictError(CopilotError):
    """An append or save expected an older session revision than the stored one."""

    code = "copilot_revision_conflict"

    def __init__(self, session_id: UUID, expected: int, actual: int) -> None:
        self.session_id = session_id
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"copilot session {session_id}: expected revision {expected}, found {actual}"
        )


class CopilotSummaryBoundaryError(CopilotError):
    """A summary boundary is not a later message of the same session."""

    code = "copilot_summary_boundary"

    def __init__(self, session_id: UUID, through: UUID) -> None:
        self.session_id = session_id
        self.through = through
        super().__init__(f"copilot session {session_id}: message {through} is not a later message")


class CopilotTokenCounter(TokenCounter):
    """CMS's deterministic ``TokenCounter`` for the shared context planner.

    The estimate is characters over a fixed ratio, at least one token for any
    non-empty text: no tokenizer and no model call, and the same input always
    yields the same count -- a stable prefix must stay byte-for-byte stable.
    """

    def __init__(self, chars_per_token: int = 4) -> None:
        if chars_per_token < 1:
            raise ValueError("chars_per_token must be positive")
        self._chars_per_token = chars_per_token

    @property
    def chars_per_token(self) -> int:
        return self._chars_per_token

    def count(self, text: str) -> int:
        """A deterministic token estimate for one piece of text."""
        if not text:
            return 0
        return max(1, ceil(len(text) / self._chars_per_token))


class CopilotPartCodec:
    """The JSONB boundary of message parts: assist JSON, plus legacy migration.

    A stored part is assist JSON: it carries ``schema_version`` and decodes
    through :meth:`MessagePart.from_json`, which rejects unknown and missing
    fields. A payload without a version is a row from before the adoption and
    is migrated from the known CMS shapes:

    =========================  =============================================
    legacy ``kind``            migrated to
    =========================  =============================================
    ``text``                   ``TextPart``
    ``tool_call``              ``ToolCallPart`` (pending, no display)
    ``tool_result``            ``ToolResultPart``; ``elided`` becomes
                               ``outcome.data["elided"]``
    ``suggestion_ref``         ``ChangePart`` (suggestion id in ``diff_ref``)
    ``summary``                ``SummaryPart``; the legacy ``through``
                               becomes the only entry of ``covers`` and the
                               ``covered`` count is dropped because the
                               session boundary is the single truth
    =========================  =============================================

    Anything else is refused with ``ValueError``: a legacy shape is never
    silently reinterpreted as a different kind.
    """

    LEGACY_OUTCOMES: ClassVar[Mapping[str, ToolState]] = {
        "ok": ToolState.COMPLETED,
        "error": ToolState.ERROR,
        "refused": ToolState.REFUSED,
    }

    @classmethod
    def decode(cls, payload: Mapping[str, Any], *, index: int) -> MessagePart:
        """One stored part: assist JSON, or a migrated legacy shape."""
        if not isinstance(payload, Mapping):
            raise TypeError(
                f"copilot part {index} must be a JSON object, got {type(payload).__name__}"
            )
        if "schema_version" in payload:
            return MessagePart.from_json(payload)
        return cls.migrate(payload, index=index)

    @classmethod
    def migrate(cls, payload: Mapping[str, Any], *, index: int) -> MessagePart:
        """A legacy CMS part as its assist equivalent, or ``ValueError``."""
        kind = payload.get("kind")
        part_id = f"legacy:{index}"
        if kind == "text":
            return TextPart(id=part_id, text=str(payload.get("text", "")), finished=True)
        if kind == "tool_call":
            return ToolCallPart(
                id=part_id,
                call=ToolCall(
                    call_id=str(payload.get("call_id", "")),
                    name=str(payload.get("name", "")),
                    arguments=dict(payload.get("arguments") or {}),
                ),
                state=ToolState.PENDING,
            )
        if kind == "tool_result":
            return cls.migrate_tool_result(payload, part_id=part_id)
        if kind == "suggestion_ref":
            suggestion_id = payload.get("suggestion_id")
            if suggestion_id is None:
                raise ValueError(f"legacy suggestion part {index} has no suggestion_id")
            block_id = payload.get("block_id")
            return ChangePart(
                id=part_id,
                change=ChangeCard(
                    label=str(block_id) if block_id else "suggestion",
                    diff_ref=str(suggestion_id),
                ),
                applied=False,
                finished=True,
            )
        if kind == "summary":
            through = payload.get("through")
            return SummaryPart(
                id=part_id,
                text=str(payload.get("text", "")),
                covers=() if through is None else (str(through),),
                finished=True,
            )
        raise ValueError(
            f"legacy copilot part {kind!r} at position {index} has no assist equivalent; "
            f"re-store it as schema_version {SCHEMA_VERSION} JSON"
        )

    @classmethod
    def migrate_tool_result(cls, payload: Mapping[str, Any], *, part_id: str) -> MessagePart:
        """A legacy tool result, keeping its outcome, error and elision flag."""
        state = cls.LEGACY_OUTCOMES.get(str(payload.get("outcome", "ok")))
        if state is None:
            raise ValueError(f"legacy tool result {part_id} has an unknown outcome")
        error = payload.get("error_code")
        if state is ToolState.ERROR and not error:
            error = "tool_error"
        elided = bool(payload.get("elided", False))
        content = "" if elided else str(payload.get("content") or "")
        return ToolResultPart(
            id=part_id,
            call_id=str(payload.get("call_id", "")),
            outcome=ToolOutcome(
                state=state,
                content=content,
                error=error,
                data={"elided": True} if elided else {},
            ),
            finished=True,
        )


class CopilotMessageContent(BaseModel):
    """One message as a caller wants it stored; the store assigns ``seq``.

    The parts are the shared assist parts. Their JSON form carries
    ``schema_version`` and decodes through :class:`CopilotPartCodec`; their ids
    are normalised to ``<message id>:<position>`` so a stored part is
    addressable across the whole thread and a context plan can attribute a
    dropped segment back to its message.

    ``id`` already exists here so a caller can correlate its own retry with the
    stored row; ``seq`` does not, because only the store can assign the next
    position of a session's thread without a race.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    MAX_MODEL_LENGTH: ClassVar[int] = 100
    MAX_PROVIDER_REQUEST_ID_LENGTH: ClassVar[int] = 100

    id: UUID = Field(default_factory=uuid4)
    role: Role
    parts: tuple[MessagePart, ...] = Field(min_length=1)
    model: str | None = Field(default=None, max_length=MAX_MODEL_LENGTH)
    provider_request_id: str | None = Field(
        default=None,
        max_length=MAX_PROVIDER_REQUEST_ID_LENGTH,
    )
    token_count: int | None = Field(default=None, ge=0)
    interrupted: bool = False
    created_at: AwareDatetime

    @field_validator("parts", mode="before")
    @classmethod
    def decode_parts(cls, value: Any) -> Any:
        """Stored JSON (or raw mappings) through the codec; parts pass as-is."""
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            return value
        return tuple(
            item if isinstance(item, MessagePart) else CopilotPartCodec.decode(item, index=index)
            for index, item in enumerate(value)
        )

    @field_serializer("parts")
    def encode_parts(self, value: tuple[MessagePart, ...]) -> list[dict[str, Any]]:
        """The JSONB form: every part is assist JSON with its schema version."""
        return [part.to_json() for part in value]

    @field_validator("parts", mode="after")
    @classmethod
    def normalize_parts(
        cls, value: tuple[MessagePart, ...], info: ValidationInfo
    ) -> tuple[MessagePart, ...]:
        """Give every part the stable id ``<message id>:<position>``."""
        message_id = info.data.get("id")
        if message_id is None:
            return value
        return tuple(replace(part, id=f"{message_id}:{index}") for index, part in enumerate(value))

    @model_validator(mode="after")
    def enforce_role_parts(self) -> Self:
        kinds = {part.kind for part in self.parts}
        if PartKind.SUMMARY in kinds and self.role is not Role.SUMMARY:
            raise ValueError("a summary part belongs to a summary message")
        if self.role is Role.SUMMARY and kinds != {PartKind.SUMMARY}:
            raise ValueError("a summary message carries only summary parts")
        if self.role is Role.TOOL and PartKind.TOOL_RESULT not in kinds:
            raise ValueError("a tool message carries at least one tool result")
        if self.role is Role.USER and kinds & {PartKind.TOOL_RESULT, PartKind.SUMMARY}:
            raise ValueError("a user message carries no tool result and no summary")
        for part in self.parts:
            if isinstance(part, TextPart) and not part.text:
                raise ValueError("a text part carries text")
            if (
                isinstance(part, ToolResultPart)
                and part.outcome.state is ToolState.REFUSED
                and not part.outcome.error
            ):
                raise ValueError("a refused tool result names its reason")
        return self

    def stamped(self, *, session_id: UUID, seq: int) -> CopilotMessage:
        """The stored message: this content placed in its session's thread."""
        return CopilotMessage.model_validate(
            {**self.model_dump(), "session_id": session_id, "seq": seq}
        )


class CopilotMessage(CopilotMessageContent):
    """One stored message: the content plus its server-assigned position."""

    session_id: UUID
    seq: int = Field(ge=1)

    def as_assist(self) -> assist.Message:
        """The shared message shape: role, parts and sequence."""
        return assist.Message(role=self.role, parts=self.parts, seq=self.seq)

    @property
    def has_tool_results(self) -> bool:
        """Whether any part of this message is a tool result."""
        return any(isinstance(part, ToolResultPart) for part in self.parts)

    def elided_tool_results(self, part_ids: frozenset[str] | None = None) -> CopilotMessage:
        """A copy whose tool results keep only their identity, state and error.

        ``part_ids`` selects which results to elide; ``None`` elides all of
        them. The drop is recorded in ``outcome.data["elided"]`` so a reader
        can tell a shortened result from a genuinely empty one.
        """
        if not self.has_tool_results:
            return self
        return self.model_copy(
            update={
                "parts": tuple(
                    self.elide(part, part_ids) if isinstance(part, ToolResultPart) else part
                    for part in self.parts
                )
            }
        )

    @staticmethod
    def elide(part: ToolResultPart, part_ids: frozenset[str] | None) -> ToolResultPart:
        """One tool result with its payload dropped and the elision recorded."""
        if part_ids is not None and part.id not in part_ids:
            return part
        return replace(
            part,
            outcome=ToolOutcome(
                state=part.outcome.state,
                content="",
                error=part.outcome.error,
                data={**dict(part.outcome.data), "elided": True},
            ),
            finished=True,
        )


class CopilotSession(BaseModel):
    """One persisted conversation, owned by its creator.

    ``revision`` is the optimistic lock of appends, not a message count: every
    durable change (append, summary, archive) advances it by one. Messages may
    quote article text, so a session is private data and is only listed to its
    owner. ``context_summary`` and ``summarized_through`` are written together:
    the summary text and the last message it covers.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_TITLE_LENGTH: ClassVar[int] = 200
    MAX_OWNER_LENGTH: ClassVar[int] = 255

    id: UUID
    document_id: UUID | None = None
    created_by: str = Field(min_length=1, max_length=MAX_OWNER_LENGTH)
    title: str | None = Field(default=None, max_length=MAX_TITLE_LENGTH)
    context_summary: str | None = None
    summarized_through: UUID | None = None
    revision: int = Field(default=0, ge=0)
    created_at: AwareDatetime
    updated_at: AwareDatetime
    archived_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def enforce_timeline(self) -> Self:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot precede created_at")
        if self.archived_at is not None:
            if self.archived_at < self.created_at:
                raise ValueError("archived_at cannot precede created_at")
            if self.archived_at > self.updated_at:
                raise ValueError("an archived session cannot be updated after archiving")
        if (self.context_summary is None) != (self.summarized_through is None):
            raise ValueError("context_summary and summarized_through are written together")
        return self

    @property
    def archived(self) -> bool:
        """Whether the session is closed to new messages."""
        return self.archived_at is not None

    def as_assist(self) -> assist.Session:
        """The shared session shape; the row remains the owner of the rest."""
        return assist.Session(
            id=self.id,
            owner=self.created_by,
            document_id=self.document_id,
            revision=self.revision,
        )

    def assert_open(self) -> None:
        """Refuse any change of an archived session."""
        if self.archived:
            raise CopilotSessionArchivedError(self.id)

    def appended(self, *, at: AwareDatetime) -> CopilotSession:
        """The successor after one durable message."""
        self.assert_open()
        if at < self.updated_at:
            raise ValueError("an append cannot move time backwards")
        return self.model_copy(update={"revision": self.revision + 1, "updated_at": at})

    def summarized(self, *, summary: str, through: UUID, at: AwareDatetime) -> CopilotSession:
        """The successor after older turns are folded into one summary."""
        self.assert_open()
        if not summary.strip():
            raise ValueError("a summary cannot be empty")
        if through == self.summarized_through:
            raise ValueError("a summary must advance the boundary")
        if at < self.updated_at:
            raise ValueError("a summary cannot move time backwards")
        return self.model_copy(
            update={
                "context_summary": summary,
                "summarized_through": through,
                "revision": self.revision + 1,
                "updated_at": at,
            }
        )

    def archived_copy(self, *, at: AwareDatetime) -> CopilotSession:
        """The successor after archiving; an archived session never reopens."""
        self.assert_open()
        if at < self.updated_at:
            raise ValueError("an archive cannot move time backwards")
        return self.model_copy(
            update={
                "archived_at": at,
                "updated_at": at,
                "revision": self.revision + 1,
            }
        )


class CopilotAppend(BaseModel):
    """One durable append: the stored message and the session it advanced."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session: CopilotSession
    message: CopilotMessage


class ContextPlan(BaseModel):
    """What one request carries after the shared budget trimmed the thread.

    ``messages`` are in sequence order and may carry elided tool results;
    ``summarized`` are the older messages the caller should fold into the
    summary next; ``summarized_through`` is the boundary in effect after that
    fold (or the unchanged one when nothing is to be summarized).
    ``stable_prefix`` is the reproducible cacheable prefix the shared planner
    produced, or empty when CMS shortened the summary afterwards.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    summary: str | None = None
    summary_truncated: bool = False
    messages: tuple[CopilotMessage, ...] = ()
    summarized: tuple[UUID, ...] = ()
    summarized_through: UUID | None = None
    elided: tuple[UUID, ...] = ()
    tokens: int = Field(default=0, ge=0)
    over_budget: bool = False
    stable_prefix: str = ""

    @property
    def needs_summary(self) -> bool:
        """Whether older turns must be folded before the next request."""
        return bool(self.summarized)


class ContextBudget(BaseModel):
    """The token budget of one request, planned by the shared assist planner.

    ``recent_messages`` is the newest window the shared planner keeps as its
    variable tail, and ``keep_tool_results`` how many of the newest tool
    results stay in context under pressure (the rest are dropped first: tool
    results are the main inflater). ``chars_per_token`` configures the CMS
    ``TokenCounter`` the planner requires.

    When the shared plan fits, CMS re-plans without the tool-result cap and
    keeps that plan if it fits too: a budget that is not under pressure must
    not discard content. After the shared plan, CMS applies one last sacrifice
    of its own: if the plan still overruns and a summary is present, the
    summary is truncated before the overrun is reported. The summary is never
    dropped by the planner, and the newest message is never dropped.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    token_budget: int = Field(gt=0)
    recent_messages: int = Field(default=4, ge=1)
    keep_tool_results: int = Field(default=1, ge=0)
    chars_per_token: int = Field(default=4, ge=1)

    def counter(self) -> CopilotTokenCounter:
        """The CMS token counter this budget hands to the shared planner."""
        return CopilotTokenCounter(self.chars_per_token)

    def assist_budget(self, *, keep_tool_results: int | None = None) -> assist.ContextBudget:
        """The shared planner configured with this budget's policy."""
        return assist.ContextBudget(
            max_tokens=self.token_budget,
            recent_messages=self.recent_messages,
            keep_tool_results=(
                self.keep_tool_results if keep_tool_results is None else keep_tool_results
            ),
        )

    def plan(
        self,
        messages: Sequence[CopilotMessage],
        *,
        summary: str | None = None,
        summarized_through: UUID | None = None,
    ) -> ContextPlan:
        """Decide what one request carries and what must be compressed."""
        ordered = tuple(sorted(messages, key=lambda item: item.seq))
        boundary = self.boundary(ordered, summarized_through)
        pending = tuple(
            message for message in ordered[boundary:] if message.role is not Role.SUMMARY
        )
        summary_text = summary.strip() if summary is not None else None
        counter = self.counter()
        shared_messages = tuple(message.as_assist() for message in pending)
        shared = self.assist_budget().plan(
            shared_messages,
            summary_text or None,
            counter=counter,
        )
        shared = self.uncapped_if_it_fits(shared, shared_messages, summary_text, counter)
        final_summary, truncated, tokens, over = self.finalize_summary(shared, summary_text)
        messages_out, summarized, elided = self.project(shared, pending)
        through = summarized[-1] if summarized else summarized_through
        return ContextPlan(
            summary=final_summary,
            summary_truncated=truncated,
            messages=messages_out,
            summarized=summarized,
            summarized_through=through,
            elided=elided,
            tokens=tokens,
            over_budget=over,
            stable_prefix="" if truncated else shared.stable_prefix_json(),
        )

    def uncapped_if_it_fits(
        self,
        shared: assist.ContextPlan,
        messages: Sequence[assist.Message],
        summary: str | None,
        counter: CopilotTokenCounter,
    ) -> assist.ContextPlan:
        """Keep all tool results when the budget is not the reason to drop them.

        The shared planner always drops all but the newest ``keep_tool_results``
        results. A budget that is not under pressure must not discard content,
        so if the first plan fits and dropped only tool results, CMS re-plans
        without that cap and uses the result only when it fits too. Under
        pressure the shared plan stands -- turns are never traded for tool
        results, since tool results are trimmed first by design.
        """
        tool_results = sum(
            1 for message in messages for part in message.parts if part.kind is PartKind.TOOL_RESULT
        )
        only_tool_results = all(
            segment.kind == PartKind.TOOL_RESULT.value for segment in shared.dropped
        )
        if not shared.fits or not only_tool_results or tool_results <= self.keep_tool_results:
            return shared
        relaxed = self.assist_budget(keep_tool_results=tool_results).plan(
            messages,
            summary,
            counter=counter,
        )
        return relaxed if relaxed.fits else shared

    @staticmethod
    def boundary(messages: Sequence[CopilotMessage], summarized_through: UUID | None) -> int:
        """Where the uncompressed tail starts; an unknown boundary keeps all."""
        if summarized_through is None:
            return 0
        for index, message in enumerate(messages):
            if message.id == summarized_through:
                return index + 1
        return 0

    def project(
        self,
        shared: assist.ContextPlan,
        pending: Sequence[CopilotMessage],
    ) -> tuple[tuple[CopilotMessage, ...], tuple[UUID, ...], tuple[UUID, ...]]:
        """Map the shared plan's dropped segments back onto stored messages.

        A message is dropped when every part was dropped, or when a
        non-tool-result part was: a message is carried whole (tool results
        elided in place) or not at all, never half. ``summarized`` is the
        oldest contiguous run of dropped messages -- only that run can advance
        the summary boundary. A dropped message after a carried one is simply
        omitted from this request by the shared plan; it is not folded,
        because folding it would advance the boundary past messages still
        carried.
        """
        dropped = {segment.source_id for segment in shared.dropped}
        carried: list[CopilotMessage] = []
        elided: list[UUID] = []
        dropped_ids: list[UUID] = []
        for message in pending:
            lost = frozenset(part.id for part in message.parts if part.id in dropped)
            if len(lost) == len(message.parts) or any(
                not isinstance(part, ToolResultPart) for part in message.parts if part.id in lost
            ):
                dropped_ids.append(message.id)
                continue
            if lost:
                elided.append(message.id)
                carried.append(message.elided_tool_results(lost))
            else:
                carried.append(message)
        summarized: list[UUID] = []
        for index, message_id in enumerate(dropped_ids):
            if index >= len(pending) or pending[index].id != message_id:
                break
            summarized.append(message_id)
        return tuple(carried), tuple(summarized), tuple(elided)

    def finalize_summary(
        self,
        shared: assist.ContextPlan,
        summary: str | None,
    ) -> tuple[str | None, bool, int, bool]:
        """Apply the last sacrifice: truncate the summary, or report the overrun."""
        if shared.fits:
            return summary, False, shared.total_tokens, False
        counter = self.counter()
        summary_tokens = counter.count(summary) if summary else 0
        base = shared.total_tokens - summary_tokens
        if summary is None:
            return None, False, base, True
        allowed = self.token_budget - base
        if allowed <= 0:
            return None, True, base, True
        truncated = self.truncate_summary(summary, allowed, counter)
        return truncated, True, base + counter.count(truncated), False

    @staticmethod
    def truncate_summary(summary: str, allowed: int, counter: CopilotTokenCounter) -> str:
        """Shorten a summary to at most ``allowed`` tokens, marking the cut."""
        if counter.count(summary) <= allowed:
            return summary
        marker = "…"
        chars = allowed * counter.chars_per_token
        return summary[: max(0, chars - len(marker))].rstrip() + marker


class CopilotToolAuthorizer(ToolAuthorizer):
    """CMS's ``ToolAuthorizer``: a call needs the CMS scope the tool declares.

    CMS scopes are ``resource:action`` strings carried by the verified token;
    the subject is already authenticated when a scope set reaches this
    callback, so the decision only consults the scopes. A tool that declares
    no scope is never callable: an undeclared capability must not become an
    authorised one by omission.
    """

    def permits(self, spec: ToolSpec, *, subject: str, scopes: frozenset[str]) -> bool:
        """Whether ``scopes`` include everything ``spec`` requires."""
        if spec.required_scope is None:
            return False
        return spec.required_scope in scopes


__all__ = [
    "ContextBudget",
    "ContextPlan",
    "CopilotAppend",
    "CopilotError",
    "CopilotMessage",
    "CopilotMessageContent",
    "CopilotPartCodec",
    "CopilotRevisionConflictError",
    "CopilotSession",
    "CopilotSessionArchivedError",
    "CopilotSessionNotFoundError",
    "CopilotSummaryBoundaryError",
    "CopilotTokenCounter",
    "CopilotToolAuthorizer",
]
