# tests/test_assist_adoption.py
"""M2: CMS composes the shared assist contracts without losing its semantics.

What the adoption claims, pinned one claim per test:

- the assistant reply and event vocabulary are agentplane's, not copies;
- a CMS session and message project onto the shared ``Session`` / ``Message``;
- the context budget is the shared planner, fed by a CMS ``TokenCounter``;
- message parts in JSONB are assist JSON with ``schema_version``, decoded by
  ``MessagePart.from_json``; legacy CMS shapes are migrated, unknown ones
  refused;
- a command is the shared ``CommandSpec`` plus CMS's own fields;
- the tool registry's authoriser is CMS's scope rule.
"""

from datetime import UTC, datetime
from uuid import UUID

import pytest
from pydantic import BaseModel
from rhosocial.agentplane import assist
from rhosocial.agentplane.assist import (
    SCHEMA_VERSION,
    CommandSpec,
    EventKind,
    MessagePart,
    PartKind,
    Role,
    SummaryPart,
    TextPart,
    TokenCounter,
    ToolAuthorizer,
    ToolCall,
    ToolCallPart,
    ToolRegistry,
    ToolResultPart,
    ToolSpec,
    ToolState,
)

from rhosocial.cms.domain.copilot import (
    ContextBudget,
    CopilotMessage,
    CopilotPartCodec,
    CopilotSession,
    CopilotTokenCounter,
    CopilotToolAuthorizer,
)
from rhosocial.cms.domain.copilot_commands import CopilotCommandRegistry
from rhosocial.cms.domain.copilot_events import AssistantReply
from rhosocial.cms.models.copilot_session import CopilotMessageModel
from rhosocial.cms.repositories.copilot_sessions import CopilotSessionRowMapper

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
SESSION_ID = UUID("018f4a1e-5000-7000-8000-000000000001")
DOCUMENT_ID = UUID("018f4a1e-5000-7000-8000-000000000002")
MESSAGE_ID = UUID("018f4a1e-5000-7000-8000-000000000003")
SUGGESTION_ID = UUID("018f4a1e-5000-7000-8000-000000000004")


def make_message(
    *parts: MessagePart,
    role: Role = Role.ASSISTANT,
    seq: int = 1,
) -> CopilotMessage:
    return CopilotMessage(
        id=MESSAGE_ID,
        session_id=SESSION_ID,
        seq=seq,
        role=role,
        parts=parts,
        created_at=NOW,
    )


class TestSharedTypes:
    def test_the_reply_and_event_vocabulary_are_shared(self) -> None:
        assert AssistantReply is assist.AssistantReply
        assert EventKind.SUGGESTION_CREATED.value == "suggestion.created"
        assert EventKind.PART_CREATED.value == "part.created"

    def test_the_session_projects_to_the_shared_shape(self) -> None:
        session = CopilotSession(
            id=SESSION_ID,
            document_id=DOCUMENT_ID,
            created_by="author",
            revision=3,
            created_at=NOW,
            updated_at=NOW,
        )

        shared = session.as_assist()

        assert shared == assist.Session(
            id=SESSION_ID,
            owner="author",
            document_id=DOCUMENT_ID,
            revision=3,
        )
        assert assist.Session.from_json(shared.to_json()) == shared

    def test_the_message_projects_to_the_shared_shape(self) -> None:
        message = make_message(TextPart(id="text", text="Hi", finished=True), seq=2)

        shared = message.as_assist()

        assert isinstance(shared, assist.Message)
        assert shared.role is Role.ASSISTANT
        assert shared.seq == 2
        assert shared.parts[0].kind is PartKind.TEXT


class TestContextBudget:
    def test_the_token_counter_satisfies_the_shared_protocol(self) -> None:
        counter = CopilotTokenCounter(chars_per_token=4)

        assert isinstance(counter, TokenCounter)
        assert counter.count("") == 0
        assert counter.count("abcd") == 1
        assert counter.count("abcde") == 2
        with pytest.raises(ValueError):
            CopilotTokenCounter(chars_per_token=0)

    def test_the_budget_is_the_shared_planner(self) -> None:
        thread = (
            make_message(TextPart(id="text", text="First question.", finished=True), seq=1),
            make_message(TextPart(id="text", text="First answer.", finished=True), seq=2),
            make_message(TextPart(id="text", text="Second question.", finished=True), seq=3),
        )
        budget = ContextBudget(token_budget=100, recent_messages=2, keep_tool_results=1)
        shared = assist.ContextBudget(
            max_tokens=100,
            recent_messages=2,
            keep_tool_results=1,
        ).plan(
            tuple(message.as_assist() for message in thread),
            counter=budget.counter(),
        )

        plan = budget.plan(thread)

        assert plan.tokens == shared.total_tokens
        assert plan.over_budget == (not shared.fits)
        assert plan.stable_prefix == shared.stable_prefix_json()


class TestParts:
    def test_parts_are_stored_with_the_shared_schema_version(self) -> None:
        message = make_message(TextPart(id="text", text="Stored.", finished=True))

        payload = message.model_dump(mode="json")["parts"]

        assert payload[0]["schema_version"] == SCHEMA_VERSION
        assert MessagePart.from_json(payload[0]) == message.parts[0]

    def test_a_versioned_part_with_an_unknown_field_is_refused(self) -> None:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "kind": "text",
            "id": "x",
            "finished": True,
            "text": "hi",
            "html": "<b>hi</b>",
        }

        with pytest.raises(ValueError):
            CopilotPartCodec.decode(payload, index=0)

    def test_a_part_from_another_schema_version_is_refused(self) -> None:
        payload = {
            "schema_version": SCHEMA_VERSION + 1,
            "kind": "text",
            "id": "x",
            "finished": True,
            "text": "hi",
        }

        with pytest.raises(ValueError):
            CopilotPartCodec.decode(payload, index=0)

    def test_a_legacy_text_part_is_migrated(self) -> None:
        part = CopilotPartCodec.decode({"kind": "text", "text": "Hello."}, index=0)

        assert isinstance(part, TextPart)
        assert part.text == "Hello."

    def test_a_legacy_tool_call_is_migrated(self) -> None:
        part = CopilotPartCodec.decode(
            {
                "kind": "tool_call",
                "call_id": "c1",
                "name": "read_blocks",
                "arguments": {"id": "b1"},
            },
            index=0,
        )

        assert isinstance(part, ToolCallPart)
        assert part.call == ToolCall(call_id="c1", name="read_blocks", arguments={"id": "b1"})
        assert part.state is ToolState.PENDING

    def test_a_legacy_elided_tool_result_keeps_its_flag(self) -> None:
        part = CopilotPartCodec.decode(
            {
                "kind": "tool_result",
                "call_id": "c1",
                "outcome": "refused",
                "content": None,
                "error_code": "no_scope",
                "elided": True,
            },
            index=0,
        )

        assert isinstance(part, ToolResultPart)
        assert part.outcome.state is ToolState.REFUSED
        assert part.outcome.error == "no_scope"
        assert part.outcome.content == ""
        assert part.outcome.data["elided"] is True

    def test_a_legacy_suggestion_is_a_change_card(self) -> None:
        part = CopilotPartCodec.decode(
            {"kind": "suggestion_ref", "suggestion_id": str(SUGGESTION_ID), "block_id": "b1"},
            index=0,
        )

        assert part.kind is PartKind.CHANGE
        assert part.change.diff_ref == str(SUGGESTION_ID)
        assert part.change.label == "b1"

    def test_a_legacy_summary_keeps_its_boundary(self) -> None:
        through = UUID("018f4a1e-5000-7000-8000-000000000009")
        part = CopilotPartCodec.decode(
            {"kind": "summary", "text": "Earlier.", "through": str(through), "covered": 4},
            index=0,
        )

        assert isinstance(part, SummaryPart)
        assert part.covers == (str(through),)

    def test_an_unknown_legacy_part_is_refused(self) -> None:
        with pytest.raises(ValueError, match="no assist equivalent"):
            CopilotPartCodec.decode({"kind": "message.html", "html": "<b>x</b>"}, index=0)

    def test_a_legacy_row_still_loads_through_the_mapper(self) -> None:
        row = CopilotMessageModel(
            id=MESSAGE_ID,
            session_id=SESSION_ID,
            seq=1,
            role="user",
            parts=[{"kind": "text", "text": "A row from before the adoption."}],
            created_at=NOW,
        )

        message = CopilotSessionRowMapper.to_message(row)

        assert message.parts[0].text == "A row from before the adoption."
        assert message.parts[0].id == f"{MESSAGE_ID}:0"


class TestCommands:
    def test_a_command_is_the_shared_spec_plus_cms_fields(self) -> None:
        command = CopilotCommandRegistry.standard().command("summarize")

        assert isinstance(command.spec, CommandSpec)
        assert CommandSpec.from_json(command.spec.to_json()) == command.spec
        assert issubclass(command.output_model, BaseModel)
        assert command.output_model.model_json_schema() == command.spec.output_schema


class TestToolAuthorization:
    def test_the_authorizer_is_the_shared_protocol(self) -> None:
        assert isinstance(CopilotToolAuthorizer(), ToolAuthorizer)

    def test_a_tool_runs_only_with_its_scope(self) -> None:
        spec = ToolSpec(
            name="read_blocks",
            description="Read article blocks.",
            schema={"type": "object"},
            required_scope="cms.copilot:read",
        )
        registry = ToolRegistry(specs={"read_blocks": spec}, authorizer=CopilotToolAuthorizer())

        assert registry.permits(
            "read_blocks", subject="author", scopes=frozenset({"cms.copilot:read"})
        )
        assert not registry.permits("read_blocks", subject="author", scopes=frozenset())
        assert not registry.permits(
            "read_blocks", subject="author", scopes=frozenset({"cms.documents:read"})
        )

    def test_an_undeclared_scope_is_never_authorised(self) -> None:
        spec = ToolSpec(name="open_bar", description="No scope declared.", schema={})
        registry = ToolRegistry(specs={"open_bar": spec}, authorizer=CopilotToolAuthorizer())

        assert not registry.permits(
            "open_bar", subject="author", scopes=frozenset({"cms.copilot:read"})
        )
