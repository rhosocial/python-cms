# tests/test_copilot_ui_parts.py
"""The copilot panel's UI parts: the event mapping, the catalog and the postback.

The mapping is a pure value object over the shared assist vocabulary; the
macros are the webui ones the editor template loads; the postback goes through
the real Web surface on SQLite, so the confirm form and the decision route are
exercised together. No network, no model, no browser.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import ValidationError
from rhosocial.agentplane.assist import (
    AssistantEvent,
    ChangeCard,
    ChangePart,
    ContextUsage,
    ContextUsageReported,
    ErrorRaised,
    MessagePart,
    PartCreated,
    PartFinished,
    PartKind,
    PartUpdated,
    SessionCompacted,
    StepPart,
    StepStarted,
    SuggestionCreated,
    SummaryPart,
    TextPart,
    ToolCall,
    ToolCallPart,
    ToolOutcome,
    ToolResultPart,
    ToolState,
    ToolStateChanged,
    TurnEvent,
    UICatalog,
    UIConfirmPart,
    UIErrorPart,
    UIMarkdownPart,
    UIPart,
    UITablePart,
    UITextPart,
)
from rhosocial.webui.assets import WebUIAssets
from test_web_review import ReviewCalls
from test_web_surface import CSRF_ALICE, Calls, WebShell, sqlite_shell

from rhosocial.cms import i18n
from rhosocial.cms.copilot import CopilotUILabels, CopilotUIParts, ToolTablePayload
from rhosocial.cms.domain import SuggestionStatus
from rhosocial.cms.domain.copilot_events import CopilotError, CopilotEventCodec, MessageDelta

DOCUMENT = UUID("018f4a1e-0000-7000-8000-000000000101")
SUGGESTION = UUID("018f4a1e-0000-7000-8000-000000000102")
LOCALES = ("en", "zh_CN", "ar", "fr", "ru", "es")

#: The copilot catalog minus the confirm: a kind outside it must degrade.
NARROW_CATALOG = UICatalog(
    kinds=frozenset({PartKind.UI_TEXT, PartKind.UI_TABLE, PartKind.UI_ERROR})
)

TABLE_RESULT = ToolResultPart(
    id="result-1",
    call_id="call-1",
    outcome=ToolOutcome.ok(
        "",
        data={"columns": ["name", "runs"], "rows": [["build", "3"], ["test", "7"]]},
    ),
    finished=True,
)


class Macros:
    """The webui UI-part macros, loaded the way the editor template loads them."""

    @classmethod
    def environment(cls) -> Environment:
        return Environment(
            loader=FileSystemLoader(str(WebUIAssets.macros_directory())),
            autoescape=select_autoescape(["html"]),
        )

    @classmethod
    def render(cls, part: UIPart) -> str:
        template = cls.environment().from_string(
            '{% from "ui_parts.html" import ui_part %}{{ ui_part(part) }}'
        )
        return template.render(part=part)


class ConfirmForm:
    """The confirm macro's form, read back as the browser would submit it."""

    ACTION = re.compile(r'<form[^>]*action="([^"]*)"')
    HIDDEN = re.compile(r'<input type="hidden" name="([^"]+)" value="([^"]*)">')

    def __init__(self, html: str) -> None:
        action = self.ACTION.search(html)
        assert action is not None
        self.action = action.group(1)
        self.values = dict(self.HIDDEN.findall(html))

    def payload(self, decision: str) -> dict[str, str]:
        return {**self.values, "decision": decision}


class TestTextMapping:
    """A text part keeps its id, so an update replaces it in place."""

    def test_a_text_part_keeps_its_id_and_text(self) -> None:
        part = CopilotUIParts().of(PartCreated(part=TextPart(id="t1", text="Hello", finished=True)))

        assert isinstance(part, UITextPart)
        assert part.id == "t1"
        assert part.text == "Hello"
        assert part.tone == "info"

    def test_an_update_of_the_same_id_wins_in_the_panel(self) -> None:
        parts = CopilotUIParts().panel(
            (
                PartCreated(part=TextPart(id="t1", text="Hel")),
                PartUpdated(part=TextPart(id="t1", text="Hello")),
            )
        )

        assert len(parts) == 1
        assert parts[0].id == "t1"
        assert parts[0].text == "Hello"

    def test_a_message_delta_is_text(self) -> None:
        part = CopilotUIParts().of(MessageDelta(text="One chunk."))

        assert isinstance(part, UITextPart)
        assert part.text == "One chunk."

    def test_a_stored_turn_event_decodes_then_maps(self) -> None:
        stored = TurnEvent(
            turn_id=UUID(int=1),
            seq=1,
            event=MessageDelta(text="Stored.").to_json(),
            at=datetime(2026, 12, 24, tzinfo=UTC),
        )

        part = CopilotUIParts().of(CopilotEventCodec.decode(stored.event))

        assert isinstance(part, UITextPart)
        assert part.text == "Stored."


class TestToolResultMapping:
    """A structured result is a table; anything else stays readable text."""

    def test_table_shaped_data_becomes_a_table(self) -> None:
        part = CopilotUIParts().part_of(TABLE_RESULT)

        assert isinstance(part, UITablePart)
        assert part.columns == ("name", "runs")
        assert part.rows == (("build", "3"), ("test", "7"))

    def test_plain_content_stays_text(self) -> None:
        part = CopilotUIParts().part_of(
            ToolResultPart(id="r2", call_id="c2", outcome=ToolOutcome.ok("All good."))
        )

        assert isinstance(part, UITextPart)
        assert part.text == "All good."
        assert part.tone == "info"

    def test_a_failed_result_shows_its_reason(self) -> None:
        part = CopilotUIParts().part_of(
            ToolResultPart(id="r3", call_id="c3", outcome=ToolOutcome.failed("No such block."))
        )

        assert isinstance(part, UITextPart)
        assert part.text == "No such block."
        assert part.tone == "notice"

    def test_a_table_payload_follows_the_columns(self) -> None:
        with pytest.raises(ValidationError):
            ToolTablePayload.model_validate({"columns": ["name"], "rows": [["build", "3"]]})


class TestSuggestionMapping:
    """A suggestion becomes a confirm posting the existing decision route."""

    def test_a_suggestion_is_a_confirm_at_the_decision_route(self) -> None:
        mapper = CopilotUIParts(
            document_id=DOCUMENT,
            expected_revision=4,
            csrf_token="csrf-token",
        )

        part = mapper.of(SuggestionCreated(suggestion_id=SUGGESTION))

        assert isinstance(part, UIConfirmPart)
        assert part.action == f"/edit/{DOCUMENT}/suggestions/{SUGGESTION}/accept"
        assert part.values["expected_revision"] == "4"
        assert part.values["csrf_token"] == "csrf-token"
        assert part.confirm_label != part.cancel_label

    def test_the_deployment_prefix_keeps_the_action_reachable(self) -> None:
        mapper = CopilotUIParts(document_id=DOCUMENT, base_path="/cms/")

        part = mapper.of(SuggestionCreated(suggestion_id=SUGGESTION))

        assert isinstance(part, UIConfirmPart)
        assert part.action == f"/cms/edit/{DOCUMENT}/suggestions/{SUGGESTION}/accept"

    def test_without_a_document_a_suggestion_is_text(self) -> None:
        part = CopilotUIParts().of(SuggestionCreated(suggestion_id=SUGGESTION))

        assert isinstance(part, UITextPart)
        assert str(SUGGESTION) in part.text


class TestErrorMapping:
    """An error becomes the error part, with whether a retry can help."""

    def test_a_failure_is_retryable(self) -> None:
        part = CopilotUIParts().of(CopilotError(code="copilot_failed"))

        assert isinstance(part, UIErrorPart)
        assert part.code == "copilot_failed"
        assert part.retryable

    def test_a_refusal_is_not_retryable(self) -> None:
        part = CopilotUIParts().of(CopilotError(code="unknown_reference"))

        assert isinstance(part, UIErrorPart)
        assert not part.retryable

    def test_a_shared_error_event_maps_too(self) -> None:
        part = CopilotUIParts().of(ErrorRaised(message="boom", code="provider_unavailable"))

        assert isinstance(part, UIErrorPart)
        assert part.code == "provider_unavailable"


class TestStepMapping:
    """A step boundary is muted progress text."""

    def test_a_started_step_is_muted_text(self) -> None:
        part = CopilotUIParts().of(StepStarted(index=2))

        assert isinstance(part, UITextPart)
        assert part.id == "step-2"
        assert part.tone == "muted"

    def test_a_step_part_keeps_its_own_id(self) -> None:
        part = CopilotUIParts().part_of(StepPart(id="s1", index=1))

        assert isinstance(part, UITextPart)
        assert part.id == "s1"
        assert part.tone == "muted"


class TestUnknownContent:
    """Everything outside the table keeps the panel's existing rendering."""

    @pytest.mark.parametrize(
        "event",
        [
            PartFinished(part_id="t1"),
            ToolStateChanged(call_id="c1", state=ToolState.RUNNING),
            SessionCompacted(summary_part_id="s1", summary="Earlier."),
            ContextUsageReported(usage=ContextUsage(segments=(), budget=10)),
        ],
    )
    def test_an_unmapped_event_maps_to_nothing(self, event: AssistantEvent) -> None:
        assert CopilotUIParts().of(event) is None

    @pytest.mark.parametrize(
        "part",
        [
            ToolCallPart(id="p1", call=ToolCall(call_id="c1", name="read_block")),
            SummaryPart(id="s1", text="Earlier."),
            ChangePart(id="ch1", change=ChangeCard(label="b1", diff_ref="s1")),
        ],
    )
    def test_an_unmapped_part_maps_to_nothing(self, part: MessagePart) -> None:
        assert CopilotUIParts().part_of(part) is None


class TestCatalog:
    """The panel declares exactly the kinds it renders and downgrades the rest."""

    def test_the_catalog_is_exactly_the_rendered_kinds(self) -> None:
        assert CopilotUIParts.CATALOG.kinds == frozenset(
            {
                PartKind.UI_TEXT,
                PartKind.UI_TABLE,
                PartKind.UI_CONFIRM,
                PartKind.UI_ERROR,
            }
        )

    def test_an_out_of_catalog_kind_is_downgraded_to_text(self) -> None:
        part = CopilotUIParts().part_of(UIMarkdownPart(id="m1", markdown="**bold**"))

        assert isinstance(part, UITextPart)
        assert part.id == "m1"
        assert part.text == "**bold**"
        assert part.tone == "notice"

    def test_a_narrower_catalog_downgrades_a_mapped_kind(self) -> None:
        mapper = CopilotUIParts(catalog=NARROW_CATALOG)

        part = mapper.of(SuggestionCreated(suggestion_id=SUGGESTION))

        assert isinstance(part, UITextPart)
        assert part.tone == "notice"


class TestMacroRender:
    """Every kind the panel declares renders through the webui macro."""

    @pytest.mark.parametrize(
        ("event", "marker"),
        [
            (MessageDelta(text="Hello."), "ui-part--text"),
            (PartCreated(part=TABLE_RESULT), "ui-part--table"),
            (SuggestionCreated(suggestion_id=SUGGESTION), "ui-part--confirm"),
            (CopilotError(code="copilot_failed"), "ui-part--error"),
            (StepStarted(index=1), "ui-part--text"),
        ],
    )
    def test_each_mapped_kind_renders_its_macro(self, event: AssistantEvent, marker: str) -> None:
        part = CopilotUIParts(document_id=DOCUMENT).of(event)

        assert part is not None
        assert marker in Macros.render(part)

    def test_a_step_renders_with_the_muted_tone(self) -> None:
        part = CopilotUIParts().of(StepStarted(index=1))

        assert part is not None
        assert 'data-tone="muted"' in Macros.render(part)

    def test_the_confirm_renders_a_real_post_form(self) -> None:
        part = CopilotUIParts(document_id=DOCUMENT, csrf_token="token").of(
            SuggestionCreated(suggestion_id=SUGGESTION)
        )

        assert isinstance(part, UIConfirmPart)
        form = ConfirmForm(Macros.render(part))
        assert form.action == part.action
        assert form.values["csrf_token"] == "token"
        assert 'name="decision" value="confirm"' in Macros.render(part)
        assert 'name="decision" value="cancel"' in Macros.render(part)


class TestLanguages:
    """The mapped chrome comes from the request language, six of them here."""

    @pytest.mark.parametrize("locale", LOCALES)
    def test_the_step_label_is_translated(self, locale: str) -> None:
        language = i18n.language(locale, None)
        labels = CopilotUILabels.from_language(language)

        part = CopilotUIParts(labels=labels).of(StepStarted(index=1))

        assert isinstance(part, UITextPart)
        assert part.text == language.gettext("web.assist.step") % {"index": 1}
        assert part.text != "web.assist.step"

    @pytest.mark.parametrize("locale", LOCALES)
    def test_the_confirm_renders_in_each_language_with_its_direction(self, locale: str) -> None:
        language = i18n.language(locale, None)
        mapper = CopilotUIParts(
            labels=CopilotUILabels.from_language(language),
            document_id=DOCUMENT,
        )

        part = mapper.of(SuggestionCreated(suggestion_id=SUGGESTION))

        assert isinstance(part, UIConfirmPart)
        assert part.confirm_label == language.gettext("web.suggestions.accept")
        assert part.cancel_label == language.gettext("web.suggestions.reject")
        fragment = f'<div dir="{language.direction}">{Macros.render(part)}</div>'
        assert part.confirm_label in fragment
        if locale == "ar":
            assert 'dir="rtl"' in fragment
        else:
            assert 'dir="ltr"' in fragment


class TestSuggestionPostback:
    """The confirm form posts the existing decision route, both answers."""

    @staticmethod
    async def confirm_of(
        shell: WebShell,
        client: httpx.AsyncClient,
        document_id: str,
        suggestion_id: str,
        revision: int,
    ) -> ConfirmForm:
        mapper = CopilotUIParts(
            document_id=UUID(document_id),
            expected_revision=revision,
            csrf_token=CSRF_ALICE,
        )
        part = mapper.of(SuggestionCreated(suggestion_id=UUID(suggestion_id)))
        assert isinstance(part, UIConfirmPart)
        return ConfirmForm(Macros.render(part))

    async def test_confirm_accepts_the_suggestion(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                suggestion = await ReviewCalls.suggest(
                    shell, client, document_id, base_version_id=document["head"]["id"]
                )
                form = await self.confirm_of(
                    shell, client, document_id, suggestion["id"], revision=1
                )
                response = await client.post(
                    f"{shell.base}{form.action}",
                    data=form.payload("confirm"),
                    cookies=shell.cookies(),
                )
                decided = await ReviewCalls.suggestion(shell, suggestion["id"])

        assert response.status_code == 303
        assert "accepted=1" in response.headers["location"]
        assert decided.status is SuggestionStatus.ACCEPTED

    async def test_cancel_rejects_the_suggestion(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                suggestion = await ReviewCalls.suggest(
                    shell, client, document_id, base_version_id=document["head"]["id"]
                )
                form = await self.confirm_of(
                    shell, client, document_id, suggestion["id"], revision=1
                )
                response = await client.post(
                    f"{shell.base}{form.action}",
                    data=form.payload("cancel"),
                    cookies=shell.cookies(),
                )
                decided = await ReviewCalls.suggestion(shell, suggestion["id"])

        assert response.status_code == 303
        assert "rejected=1" in response.headers["location"]
        assert decided.status is SuggestionStatus.REJECTED


class TestPanel:
    """The editor page renders the mapped parts through the macro."""

    async def test_the_copilot_panel_shows_the_answer_as_a_ui_text_part(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from test_web_editor_shell import FakeCompletion

        completion = FakeCompletion("Nothing is due today.")
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            async with shell.client() as client:
                created = await Calls.create_document(shell, client)
                response = await client.post(
                    f"{shell.base}/edit/{created['document']['id']}/assist",
                    data={"csrf_token": CSRF_ALICE, "message": "Anything due?"},
                    cookies=shell.cookies(),
                )

        assert response.status_code == 200
        assert "ui-part--text" in response.text
        assert "Nothing is due today." in response.text
