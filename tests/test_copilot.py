# tests/test_copilot.py
"""Copilot context aggregation and service composition, against fakes only.

No network and no database: ToolCallers answer from tables and record every
call, and the completion client records the prompt it was given.
"""

from collections.abc import Mapping
from typing import Any

import pytest

from rhosocial.cms.copilot import (
    AsyncCopilotContextService,
    AsyncCopilotService,
    ContactSummary,
    CopilotAnswer,
    CopilotContext,
    CopilotPrompt,
    ScheduleSummary,
    ToolAuthorizationError,
)


class FakeToolCaller:
    """A tool caller answering from a table and recording every call."""

    def __init__(self, answers: Mapping[str, Any]) -> None:
        self._answers = dict(answers)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, tool: str, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        self.calls.append((tool, dict(arguments)))
        answer = self._answers[tool]  # a missing tool is a test bug
        if isinstance(answer, BaseException):
            raise answer
        return answer


class FakeCompletion:
    """A completion backend that records prompts."""

    def __init__(self, answer: str = "Nothing is due today.") -> None:
        self._answer = answer
        self.prompts: list[str] = []

    async def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self._answer


class RefusedError(Exception):
    """A transport error carrying an HTTP-shaped refusal status."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"refused with {status_code}")


SCHEDULES = {
    "items": [
        {
            "id": 1,
            "title": "Write the brief",
            "status": "pending",
            "start_time": None,
            "due_time": "2026-12-21T10:00:00",
        },
        {
            "id": 2,
            "title": "Review proofs",
            "status": "in_progress",
            "start_time": "2026-12-20T09:00:00",
            "due_time": None,
        },
        {
            "id": 3,
            "title": "Ship the issue",
            "status": "pending",
            "start_time": None,
            "due_time": "2026-12-22T17:30:00",
        },
    ],
    "total": 3,
    "page": 1,
    "page_size": 20,
}

CONTACTS = {
    "items": [
        {"id": 10, "name": "Alice Chen", "company": "Acme"},
        {"id": 11, "name": "Bob Li", "company": None},
    ],
    "total": 2,
    "page": 1,
    "page_size": 20,
}

ALICE_CARD = {
    "id": 10,
    "name": "Alice Chen",
    "company": "Acme",
    "points": {
        "email": [
            {"id": 1, "kind": "email", "value": "alice@example.com", "is_primary": True},
        ],
        "mobile": [
            {"id": 2, "kind": "mobile", "value": "+8613800000000", "is_primary": True},
        ],
    },
}

BOB_CARD = {
    "id": 11,
    "name": "Bob Li",
    "company": None,
    "points": {"im": [{"id": 3, "kind": "im", "value": "bob-im", "is_primary": False}]},
}


# -- contracts ----------------------------------------------------------------


def test_contracts_carry_no_credential_or_identity_fields() -> None:
    forbidden = {"user_id", "tenant_id", "token", "access_token", "principal"}
    for model in (ScheduleSummary, ContactSummary, CopilotContext, CopilotPrompt):
        assert forbidden.isdisjoint(model.model_fields), model.__name__


def test_prompt_renders_empty_sections_and_warnings() -> None:
    prompt = CopilotPrompt(
        question="Anything today?",
        context=CopilotContext(warnings=("contact: list_contacts failed",)),
    )

    rendered = prompt.render()

    assert "Question: Anything today?" in rendered
    assert rendered.count("- (none)") == 2
    assert "Warnings:" in rendered
    assert "contact: list_contacts failed" in rendered


# -- context gathering --------------------------------------------------------


async def test_gather_reads_both_downstreams_and_applies_limits() -> None:
    schedules = FakeToolCaller({"list_schedules": SCHEDULES})
    contacts = FakeToolCaller({"list_contacts": CONTACTS, "get_contact_card": ALICE_CARD})
    service = AsyncCopilotContextService({"schedule": schedules, "contact": contacts})

    context = await service.gather(schedule_limit=2, contact_limit=1)

    assert [schedule.id for schedule in context.schedules] == [1, 2]
    assert context.schedules[0].title == "Write the brief"
    assert context.schedules[0].due_time is not None
    assert len(context.contacts) == 1
    assert context.contacts[0].primary_contact_point == "alice@example.com"
    assert context.warnings == ()
    assert not context.degraded
    assert schedules.calls == [("list_schedules", {"page": 1, "page_size": 2})]
    assert contacts.calls == [
        ("list_contacts", {"page": 1, "page_size": 1}),
        ("get_contact_card", {"contact_id": 10}),
    ]


async def test_gather_with_empty_results_is_not_degraded() -> None:
    schedules = FakeToolCaller({"list_schedules": {"items": []}})
    contacts = FakeToolCaller({"list_contacts": {"items": []}})

    context = await AsyncCopilotContextService(
        {"schedule": schedules, "contact": contacts}
    ).gather()

    assert context == CopilotContext()


async def test_unavailable_downstream_degrades_with_a_warning() -> None:
    schedules = FakeToolCaller({"list_schedules": RuntimeError("connection refused")})
    contacts = FakeToolCaller({"list_contacts": CONTACTS, "get_contact_card": BOB_CARD})

    context = await AsyncCopilotContextService({"schedule": schedules, "contact": contacts}).gather(
        contact_limit=1
    )

    assert context.schedules == ()
    assert len(context.contacts) == 1
    assert context.degraded
    assert any(
        "schedule" in warning and "connection refused" in warning for warning in context.warnings
    )


async def test_missing_downstream_caller_degrades_with_a_warning() -> None:
    context = await AsyncCopilotContextService({}).gather()

    assert context == CopilotContext(
        warnings=(
            "schedule: no caller configured for list_schedules",
            "contact: no caller configured for list_contacts",
        )
    )


async def test_malformed_payload_degrades_with_warnings() -> None:
    schedules = FakeToolCaller(
        {
            "list_schedules": {
                "items": [
                    {"id": 1, "title": "Good"},
                    {"title": "no id"},
                    "not an object",
                ]
            }
        }
    )
    contacts = FakeToolCaller({"list_contacts": {"items": "not a list"}})

    context = await AsyncCopilotContextService(
        {"schedule": schedules, "contact": contacts}
    ).gather()

    assert [schedule.id for schedule in context.schedules] == [1]
    assert context.contacts == ()
    assert any("item 1 is malformed" in warning for warning in context.warnings)
    assert any("item 2 is not an object" in warning for warning in context.warnings)
    assert any("returned no item list" in warning for warning in context.warnings)


async def test_authorization_refusal_is_propagated() -> None:
    schedules = FakeToolCaller(
        {"list_schedules": ToolAuthorizationError("list_schedules", "forbidden", status=403)}
    )
    contacts = FakeToolCaller({"list_contacts": {"items": []}})

    with pytest.raises(ToolAuthorizationError) as raised:
        await AsyncCopilotContextService({"schedule": schedules, "contact": contacts}).gather()

    assert raised.value.status == 403


@pytest.mark.parametrize("status", [401, 403])
async def test_http_shaped_refusal_is_propagated_as_a_tool_refusal(status: int) -> None:
    schedules = FakeToolCaller({"list_schedules": RefusedError(status)})
    contacts = FakeToolCaller({"list_contacts": {"items": []}})

    with pytest.raises(ToolAuthorizationError) as raised:
        await AsyncCopilotContextService({"schedule": schedules, "contact": contacts}).gather()

    assert raised.value.status == status


async def test_no_tool_call_carries_a_user_id() -> None:
    schedules = FakeToolCaller({"list_schedules": SCHEDULES})
    contacts = FakeToolCaller({"list_contacts": CONTACTS, "get_contact_card": ALICE_CARD})
    subject = "kc-123"  # the caller's principal; the copilot never learns it

    await AsyncCopilotContextService({"schedule": schedules, "contact": contacts}).gather(
        contact_limit=1
    )

    forbidden = {"user_id", "tenant_id", "subject", "userId", "tenantId"}
    for caller in (schedules, contacts):
        assert caller.calls
        for _tool, arguments in caller.calls:
            assert forbidden.isdisjoint(arguments)
            assert subject not in str(arguments)


async def test_search_uses_the_search_tools() -> None:
    schedules = FakeToolCaller({"search_schedules": {"items": [{"id": 5, "title": "Budget"}]}})
    contacts = FakeToolCaller({"search_contacts": {"items": []}})

    context = await AsyncCopilotContextService({"schedule": schedules, "contact": contacts}).search(
        "budget"
    )

    assert [schedule.id for schedule in context.schedules] == [5]
    assert schedules.calls == [
        ("search_schedules", {"page": 1, "page_size": 5, "keyword": "budget"})
    ]
    assert contacts.calls == [("search_contacts", {"page": 1, "page_size": 5, "keyword": "budget"})]


async def test_limits_are_validated_and_capped() -> None:
    schedules = FakeToolCaller({"list_schedules": {"items": []}})
    contacts = FakeToolCaller({"list_contacts": {"items": []}})
    service = AsyncCopilotContextService({"schedule": schedules, "contact": contacts})

    await service.gather(schedule_limit=0, contact_limit=999)

    assert schedules.calls == []
    assert contacts.calls == [
        ("list_contacts", {"page": 1, "page_size": AsyncCopilotContextService.MAX_ITEMS})
    ]
    with pytest.raises(ValueError):
        await service.gather(schedule_limit=-1)


# -- service composition ------------------------------------------------------


async def test_service_composes_context_into_a_typed_answer() -> None:
    completion = FakeCompletion("The brief is due tomorrow.")
    service = AsyncCopilotService(
        AsyncCopilotContextService(
            {
                "schedule": FakeToolCaller({"list_schedules": SCHEDULES}),
                "contact": FakeToolCaller({"list_contacts": {"items": []}}),
            }
        ),
        completion,
    )

    answer = await service.answer("What is due?")

    assert isinstance(answer, CopilotAnswer)
    assert answer.answer == "The brief is due tomorrow."
    assert answer.context.schedules[0].title == "Write the brief"
    assert answer.warnings == ()
    assert len(completion.prompts) == 1
    assert "What is due?" in completion.prompts[0]
    assert "Write the brief" in completion.prompts[0]
    assert "Contacts:" in completion.prompts[0]


async def test_service_answers_even_when_context_is_degraded() -> None:
    completion = FakeCompletion()
    service = AsyncCopilotService(
        AsyncCopilotContextService(
            {
                "schedule": FakeToolCaller({"list_schedules": RuntimeError("down")}),
                "contact": FakeToolCaller({"list_contacts": {"items": []}}),
            }
        ),
        completion,
    )

    answer = await service.answer("What is due?")

    assert answer.answer == "Nothing is due today."
    assert answer.warnings
    assert "Warnings:" in completion.prompts[0]
    assert "schedule: list_schedules failed: down" in completion.prompts[0]
