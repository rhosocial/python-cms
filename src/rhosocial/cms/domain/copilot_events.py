# src/rhosocial/cms/domain/copilot_events.py
"""The assistant event stream, adopted from the shared assist contracts.

The model's answer is never markup: it arrives as a sequence of events --
parts created, updated and finished, tool state changes, a created suggestion,
an error -- and the page renders each by type. The vocabulary, the event
shapes and :class:`AssistantReply` are ``rhosocial.agentplane.assist``'s; this
module re-exports them so CMS code keeps one import point, and adds the two
constructor shortcuts the editor adapter already speaks:

- :class:`MessageDelta` is a ``part.created`` event carrying one finished text
  part;
- :class:`CopilotError` is an ``error`` event whose stable code is also its
  message, with the code's parameters kept beside it.

Both are real assist events (subclasses), so folding them goes through the
shared ``AssistantReply.apply`` and no CMS-only event kind can exist.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from rhosocial.agentplane.assist import (
    SCHEMA_VERSION,
    AssistantEvent,
    AssistantReply,
    ErrorRaised,
    EventKind,
    PartCreated,
    SuggestionCreated,
    TextPart,
)

__all__ = [
    "AssistantReply",
    "CopilotError",
    "CopilotEvent",
    "CopilotEventCodec",
    "EventKind",
    "MessageDelta",
    "SuggestionCreated",
]

#: The shared event base; ``AssistantEvent.from_json`` dispatches by kind.
CopilotEvent = AssistantEvent


@dataclass(frozen=True, kw_only=True, init=False)
class MessageDelta(PartCreated):
    """One text chunk, as the shared ``part.created`` event.

    ``text`` is kept as a field for the adapter's convenience; the event
    itself is a ``PartCreated`` whose part is the finished text part, so the
    shared reply fold treats it exactly like any other created part.
    """

    text: str

    def __init__(self, text: str) -> None:
        if not text:
            raise ValueError("a message delta carries text")
        object.__setattr__(self, "text", text)
        object.__setattr__(
            self,
            "part",
            TextPart(id=f"delta-{uuid4().hex}", text=text, finished=True),
        )

    def to_json(self) -> dict[str, Any]:
        """The shared ``part.created`` envelope: ``text`` is a local shortcut.

        The shared decoder rejects unknown fields, so the convenience ``text``
        field is not written -- the part carries it. A stored event stays
        readable by any assist consumer.
        """
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": self.kind.value,
            "part": self.part.to_json(),
        }


@dataclass(frozen=True, kw_only=True, init=False)
class CopilotError(ErrorRaised):
    """A failed turn with a stable code and its data, never a sentence.

    The code doubles as the message so the shared reply records the code in
    ``errors``; ``params`` is CMS's data for translating the code later.
    """

    params: Mapping[str, str] = field(default_factory=dict)

    def __init__(self, code: str, params: Mapping[str, str] | None = None) -> None:
        if not code:
            raise ValueError("an error event carries a code")
        object.__setattr__(self, "message", code)
        object.__setattr__(self, "code", code)
        object.__setattr__(self, "params", dict(params or {}))


class CopilotEventCodec:
    """Decodes the stored JSON form back into the typed event union.

    The shared ``AssistantEvent.from_json`` dispatches by kind and rejects
    unknown fields; an ``error`` event is the one CMS extends (its ``params``
    field is CMS data beside the shared code/message), so it is rebuilt here.
    Everything else goes through the shared decoder unchanged.
    """

    @classmethod
    def decode(cls, data: Mapping[str, Any]) -> CopilotEvent:
        """One stored event as its typed value."""
        if data.get("kind") == EventKind.ERROR.value:
            code = data.get("code")
            params = data.get("params")
            return CopilotError(
                code=str(code or "copilot_failed"),
                params=(
                    {str(key): str(value) for key, value in params.items()}
                    if isinstance(params, Mapping)
                    else None
                ),
            )
        return AssistantEvent.from_json(data)
