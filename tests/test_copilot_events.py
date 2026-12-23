# tests/test_copilot_events.py
"""The shared assistant event stream and what a sequence of it accumulates into.

The vocabulary and the reply fold are agentplane's assist contracts; CMS only
adds the two constructor shortcuts its editor adapter speaks. An event is a
frozen value and the reply is a pure transition, so a streamed turn is
reproducible from its events.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from rhosocial.agentplane.assist import (
    AssistantEvent,
    AssistantReply,
    ContextUsage,
    ContextUsageReported,
    ErrorRaised,
    EventKind,
    MessagePart,
    PartCreated,
    PartFinished,
    PartUpdated,
    SessionCompacted,
    StepFinished,
    StepStarted,
    SuggestionCreated,
    TextPart,
    ToolCall,
    ToolCallPart,
    ToolState,
    ToolStateChanged,
)
from rhosocial.agentplane.errors import ValidationError as AssistValidationError

from rhosocial.cms.domain.copilot_events import CopilotError, MessageDelta

SUGGESTION = UUID("018f4a1e-0000-7000-8000-000000000901")


class TestEventVocabulary:
    def test_the_cms_helpers_are_shared_events(self) -> None:
        delta = MessageDelta(text="Hello")
        assert isinstance(delta, PartCreated)
        assert delta.text == "Hello"
        assert isinstance(delta.part, TextPart)
        assert delta.part.finished

        error = CopilotError(code="provider_unavailable", params={"model": "m"})
        assert isinstance(error, ErrorRaised)
        assert error.message == "provider_unavailable"
        assert error.params == {"model": "m"}

    def test_each_shared_kind_roundtrips_through_json(self) -> None:
        events = (
            PartCreated(part=TextPart(id="t1", text="Hello", finished=True)),
            PartUpdated(part=TextPart(id="t1", text="Hello!", finished=False)),
            PartFinished(part_id="t1"),
            ToolStateChanged(call_id="c1", state=ToolState.RUNNING),
            StepStarted(index=0),
            StepFinished(index=0),
            SuggestionCreated(suggestion_id=SUGGESTION),
            ErrorRaised(message="boom", code="provider_unavailable"),
            SessionCompacted(summary_part_id="s1", summary="Earlier."),
            ContextUsageReported(usage=ContextUsage(segments=(), budget=100)),
        )
        for event in events:
            assert AssistantEvent.from_json(event.to_json()) == event

    def test_an_unknown_kind_is_refused(self) -> None:
        with pytest.raises(ValueError):
            AssistantEvent.from_json(
                {"schema_version": 1, "kind": "message.html", "text": "<b>x</b>"}
            )

    def test_a_part_carries_no_markup_field(self) -> None:
        with pytest.raises(ValueError):
            MessagePart.from_json(
                {
                    "schema_version": 1,
                    "kind": "text",
                    "id": "t1",
                    "finished": True,
                    "text": "x",
                    "html": "<b>x</b>",
                }
            )

    def test_an_unversioned_event_is_refused(self) -> None:
        with pytest.raises(ValueError):
            AssistantEvent.from_json({"kind": "error", "message": "boom", "code": "x"})

    def test_a_kind_mismatch_is_refused(self) -> None:
        with pytest.raises(ValueError):
            MessagePart.from_json(
                {
                    "schema_version": 1,
                    "kind": "tool_call",
                    "id": "t1",
                    "finished": True,
                    "text": "not a tool call",
                }
            )


class TestAssistantReply:
    def test_text_accumulates_in_order(self) -> None:
        reply = AssistantReply.fold((MessageDelta(text="One "), MessageDelta(text="two")))

        assert reply.text == "One two"

    def test_a_part_is_updated_in_place(self) -> None:
        reply = AssistantReply().apply(PartCreated(part=TextPart(id="t1", text="a")))
        updated = reply.apply(PartUpdated(part=TextPart(id="t1", text="ab")))

        assert reply.text == "a"
        assert updated.text == "ab"
        assert len(updated.parts) == 1

    def test_a_tool_call_moves_through_its_state_machine(self) -> None:
        call = ToolCall(call_id="c1", name="read_block", arguments={"id": "b1"})
        reply = AssistantReply().apply(PartCreated(part=ToolCallPart(id="p1", call=call)))

        assert reply.tools[0].state is ToolState.PENDING

        running = reply.apply(ToolStateChanged(call_id="c1", state=ToolState.RUNNING))
        finished = running.apply(ToolStateChanged(call_id="c1", state=ToolState.COMPLETED))
        assert finished.tools[0].state is ToolState.COMPLETED

    def test_an_illegal_tool_transition_is_refused(self) -> None:
        call = ToolCall(call_id="c1", name="read_block")
        reply = AssistantReply().apply(PartCreated(part=ToolCallPart(id="p1", call=call)))

        with pytest.raises(AssistValidationError):
            reply.apply(ToolStateChanged(call_id="c1", state=ToolState.COMPLETED))

    def test_a_suggestion_is_referenced_by_id(self) -> None:
        reply = AssistantReply().apply(SuggestionCreated(suggestion_id=SUGGESTION))

        assert reply.suggestions == (SUGGESTION,)

    def test_an_error_keeps_the_text_before_it(self) -> None:
        reply = AssistantReply.fold(
            (MessageDelta(text="partial"), CopilotError(code="provider_unavailable"))
        )

        assert reply.text == "partial"
        assert reply.errors == ("provider_unavailable",)

    def test_the_reply_is_a_value_not_a_buffer(self) -> None:
        first = AssistantReply().apply(MessageDelta(text="a"))
        second = first.apply(MessageDelta(text="b"))

        assert first.text == "a"
        assert second.text == "ab"

    def test_fold_replays_a_sequence_in_order(self) -> None:
        events = (
            MessageDelta(text="Hel"),
            PartCreated(part=ToolCallPart(id="p1", call=ToolCall(call_id="c1", name="read_block"))),
            MessageDelta(text="lo"),
            ToolStateChanged(call_id="c1", state=ToolState.RUNNING),
            ToolStateChanged(call_id="c1", state=ToolState.COMPLETED),
            CopilotError(code="provider_unavailable"),
        )

        reply = AssistantReply.fold(events)

        assert reply.text == "Hello"
        assert reply.tools[0].state is ToolState.COMPLETED
        assert reply.errors == ("provider_unavailable",)

    def test_the_reply_roundtrips_through_json(self) -> None:
        reply = AssistantReply.fold(
            (
                MessageDelta(text="Hello"),
                SuggestionCreated(suggestion_id=SUGGESTION),
                CopilotError(code="provider_unavailable"),
            )
        )

        assert AssistantReply.from_json(reply.to_json()) == reply

    def test_event_kind_values_are_the_published_ones(self) -> None:
        assert EventKind.SUGGESTION_CREATED.value == "suggestion.created"
        assert EventKind.ERROR.value == "error"
