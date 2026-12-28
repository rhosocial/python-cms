# tests/test_copilot_completion.py
"""The copilot's llm-center completion client, over a mocked transport.

No network: ``httpx.MockTransport`` answers as Keycloak and llm-center would,
so the test pins the token exchange, the request body, the auth header and what
the adapter makes of an answer -- text, usage, or one typed refusal. The last
section proves the composition root wires the copilot service from ``CMS_COPILOT_*``
and that one real turn runs end to end over the fake endpoint.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from rhosocial.agentplane.assist import UsageReport

from rhosocial.cms.adapters.llm.completion import (
    LlmCenterCompletion,
    LlmCenterCompletionSettings,
)
from rhosocial.cms.container import Container
from rhosocial.cms.copilot import CopilotContext, CopilotPrompt
from rhosocial.cms.errors import CompletionFailure, CopilotCompletionError
from rhosocial.cms.settings import ConfigurationError, Settings

ChatHandler = Callable[[httpx.Request], Awaitable[httpx.Response]]

CHAT_URL = "https://llm.example/v1/chat"
ISSUER = "https://keycloak.example.com/realms/rhosocial"
TOKEN_URL = f"{ISSUER}/protocol/openid-connect/token"
CLIENT_ID = "cms"
SECRET = "service-secret-value"
TOKEN = "access-token-1"
PROMPT = "Summarise the third paragraph."


def settings(**overrides: object) -> LlmCenterCompletionSettings:
    values: dict[str, object] = {
        "chat_url": CHAT_URL,
        "token_url": TOKEN_URL,
        "client_id": CLIENT_ID,
        "client_secret": SECRET,
        "model": "gpt-copilot",
        "timeout": 60.0,
        "max_output_tokens": 512,
    }
    values.update(overrides)
    return LlmCenterCompletionSettings.model_validate(values)


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def token_body(token: str = TOKEN, expires_in: int = 300) -> dict:
    return {"access_token": token, "expires_in": expires_in, "token_type": "Bearer"}


def answer_body(
    parts: tuple[str, ...] = ("The third paragraph is about caches.",),
    *,
    input_tokens: int = 11,
    output_tokens: int = 7,
    cached_tokens: int = 3,
) -> dict:
    """A full llm-center answer: the fields read plus the fields it adds."""
    return {
        "message": {
            "content": [{"type": "text", "text": text} for text in parts],
            "tool_calls": [],
            "reasoning": [],
        },
        "finish_reason": "stop",
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cached_tokens": cached_tokens,
            "reasoning_tokens": 0,
            "cache_write_tokens": 0,
            "source": "provider",
        },
        "cost": {"currency": "USD", "amount": "0.0", "price_version": "price-1"},
        "binding": {
            "provider": "openai",
            "model": "gpt-copilot",
            "upstream_model": "gpt-4o-mini",
            "revision": "1",
            "price_version": "price-1",
            "affinity": None,
        },
        "fallback": [],
        "trace_id": "trace-1",
        "latency_ms": 12,
        "ttft_ms": 12,
    }


def error_body(code: str, message: str = "refused") -> dict:
    return {"error": {"code": code, "message": message, "details": {}}}


def endpoint(chat: ChatHandler) -> ChatHandler:
    """A handler that serves the token endpoint and delegates the chat turn."""

    async def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            return httpx.Response(200, json=token_body())
        return await chat(request)

    return handler


class TestRequestShape:
    async def test_the_turn_is_one_user_message_with_the_bearer_token(self) -> None:
        seen: dict[str, object] = {}

        async def chat(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["method"] = request.method
            seen["auth"] = request.headers.get("authorization")
            seen["content_type"] = request.headers.get("content-type")
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json=answer_body())

        completion = LlmCenterCompletion(settings(), client(endpoint(chat)))
        answer = await completion.complete(PROMPT)

        assert seen["url"] == CHAT_URL
        assert seen["method"] == "POST"
        assert seen["auth"] == f"Bearer {TOKEN}"
        assert seen["content_type"] == "application/json"
        assert seen["body"] == {
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": PROMPT}]},
            ],
            "model": "gpt-copilot",
            "max_output_tokens": 512,
            "deadline_ms": 60_000,
        }
        assert answer == "The third paragraph is about caches."

    async def test_the_token_request_is_a_client_credentials_form(self) -> None:
        forms: list[dict[str, list[str]]] = []

        async def chat(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=answer_body())

        async def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                forms.append(parse_qs(request.content.decode()))
                return httpx.Response(200, json=token_body())
            return await chat(request)

        completion = LlmCenterCompletion(settings(), client(handler))
        await completion.complete(PROMPT)

        assert forms == [
            {
                "grant_type": ["client_credentials"],
                "client_id": [CLIENT_ID],
                "client_secret": [SECRET],
            }
        ]

    async def test_without_a_pinned_model_the_field_is_omitted(self) -> None:
        bodies: list[dict] = []

        async def chat(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json=answer_body())

        completion = LlmCenterCompletion(settings(model=""), client(endpoint(chat)))
        await completion.complete(PROMPT)

        assert "model" not in bodies[0]

    async def test_the_token_is_cached_between_turns(self) -> None:
        exchanges: list[str] = []

        async def chat(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=answer_body())

        async def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                exchanges.append("token")
                return httpx.Response(200, json=token_body())
            return await chat(request)

        completion = LlmCenterCompletion(settings(), client(handler))
        await completion.complete(PROMPT)
        await completion.complete(PROMPT)

        assert exchanges == ["token"]


class TestResponseHandling:
    async def test_the_text_parts_are_joined_in_order(self) -> None:
        async def chat(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=answer_body(("Caches ", "keep the answer short.")))

        completion = LlmCenterCompletion(settings(), client(endpoint(chat)))

        assert await completion.complete(PROMPT) == "Caches keep the answer short."

    async def test_the_usage_of_the_turn_is_reported(self) -> None:
        async def chat(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=answer_body())

        completion = LlmCenterCompletion(settings(), client(endpoint(chat)))
        assert completion.last_usage is None

        await completion.complete(PROMPT)

        assert completion.last_usage == UsageReport(
            input_tokens=11, output_tokens=7, cached_tokens=3
        )

    async def test_a_reply_without_text_is_malformed(self) -> None:
        async def chat(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=answer_body(("",)))

        completion = LlmCenterCompletion(settings(), client(endpoint(chat)))
        with pytest.raises(CopilotCompletionError) as raised:
            await completion.complete(PROMPT)

        assert raised.value.failure is CompletionFailure.MALFORMED
        assert raised.value.status == 200

    async def test_a_non_json_reply_is_malformed(self) -> None:
        async def chat(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="not json")

        completion = LlmCenterCompletion(settings(), client(endpoint(chat)))
        with pytest.raises(CopilotCompletionError) as raised:
            await completion.complete(PROMPT)

        assert raised.value.failure is CompletionFailure.MALFORMED

    async def test_cached_tokens_above_input_tokens_are_malformed(self) -> None:
        async def chat(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=answer_body(input_tokens=4, cached_tokens=9))

        completion = LlmCenterCompletion(settings(), client(endpoint(chat)))
        with pytest.raises(CopilotCompletionError) as raised:
            await completion.complete(PROMPT)

        assert raised.value.failure is CompletionFailure.MALFORMED

    async def test_usage_is_cleared_before_a_failing_turn(self) -> None:
        turns: list[int] = []

        async def chat(request: httpx.Request) -> httpx.Response:
            turns.append(1)
            if len(turns) == 1:
                return httpx.Response(200, json=answer_body())
            return httpx.Response(503, json={})

        completion = LlmCenterCompletion(settings(), client(endpoint(chat)))
        await completion.complete(PROMPT)
        with pytest.raises(CopilotCompletionError):
            await completion.complete(PROMPT)

        assert completion.last_usage is None


class TestFailures:
    @pytest.mark.parametrize(
        ("status", "code", "failure"),
        (
            (401, "unauthorized", CompletionFailure.UNAUTHORIZED),
            (403, "not_entitled", CompletionFailure.FORBIDDEN),
            (408, "upstream_timeout", CompletionFailure.TIMEOUT),
            (422, "invalid_request", CompletionFailure.REJECTED),
            (429, "quota_exceeded", CompletionFailure.RATE_LIMITED),
            (500, "internal_error", CompletionFailure.UNAVAILABLE),
            (503, "upstream_unavailable", CompletionFailure.UNAVAILABLE),
        ),
    )
    async def test_a_non_2xx_answer_maps_to_its_category(
        self, status: int, code: str, failure: CompletionFailure
    ) -> None:
        async def chat(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json=error_body(code, "the center refused"))

        completion = LlmCenterCompletion(settings(), client(endpoint(chat)))
        with pytest.raises(CopilotCompletionError) as raised:
            await completion.complete(PROMPT)

        error = raised.value
        assert error.failure is failure
        assert error.status == status
        assert error.provider_code == code
        assert "the center refused" in str(error)
        assert SECRET not in str(error)
        assert TOKEN not in str(error)

    async def test_a_timeout_is_its_own_category(self) -> None:
        async def chat(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("the center was too slow")

        completion = LlmCenterCompletion(settings(), client(endpoint(chat)))
        with pytest.raises(CopilotCompletionError) as raised:
            await completion.complete(PROMPT)

        assert raised.value.failure is CompletionFailure.TIMEOUT
        assert raised.value.status == 0
        assert "the center was too slow" in str(raised.value)

    async def test_a_connection_failure_is_unavailable(self) -> None:
        async def chat(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        completion = LlmCenterCompletion(settings(), client(endpoint(chat)))
        with pytest.raises(CopilotCompletionError) as raised:
            await completion.complete(PROMPT)

        assert raised.value.failure is CompletionFailure.UNAVAILABLE
        assert raised.value.status == 0

    async def test_a_refused_service_account_is_unauthorized(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"error": "invalid_client"})

        completion = LlmCenterCompletion(settings(), client(handler))
        with pytest.raises(CopilotCompletionError) as raised:
            await completion.complete(PROMPT)

        assert raised.value.failure is CompletionFailure.UNAUTHORIZED
        assert raised.value.url == TOKEN_URL
        assert SECRET not in str(raised.value)

    async def test_a_broken_token_answer_is_malformed(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={})

        completion = LlmCenterCompletion(settings(), client(handler))
        with pytest.raises(CopilotCompletionError) as raised:
            await completion.complete(PROMPT)

        assert raised.value.failure is CompletionFailure.MALFORMED

    async def test_a_401_is_retried_once_with_a_fresh_token(self) -> None:
        chat_tokens: list[str] = []
        tokens = ["access-token-1", "access-token-2"]

        async def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                return httpx.Response(200, json=token_body(tokens.pop(0)))
            chat_tokens.append(request.headers["authorization"])
            if len(chat_tokens) == 1:
                return httpx.Response(401, json=error_body("unauthorized"))
            return httpx.Response(200, json=answer_body())

        completion = LlmCenterCompletion(settings(), client(handler))
        answer = await completion.complete(PROMPT)

        assert answer == "The third paragraph is about caches."
        assert chat_tokens == ["Bearer access-token-1", "Bearer access-token-2"]


class TestCompositionRoot:
    """The client is built from ``CMS_COPILOT_*``, or not at all."""

    @staticmethod
    def settings(tmp_path: Path, **overrides: str) -> Settings:
        from test_app_shell import Environments

        return Environments.settings(tmp_path, **overrides)

    def test_no_base_url_means_no_client(self, tmp_path: Path) -> None:
        assert Container.completion_from(self.settings(tmp_path)) is None

    def test_the_base_url_alone_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigurationError, match="CMS_COPILOT_BASE_URL needs"):
            self.settings(tmp_path, CMS_COPILOT_BASE_URL="https://llm.example")

    def test_the_token_endpoint_defaults_to_the_identity_issuer(self, tmp_path: Path) -> None:
        settings = self.settings(
            tmp_path,
            CMS_COPILOT_BASE_URL="https://llm.example",
            CMS_COPILOT_CLIENT_ID=CLIENT_ID,
            CMS_COPILOT_CLIENT_SECRET=SECRET,
            CMS_COPILOT_MODEL="gpt-copilot",
        )

        assert settings.copilot.token_url == f"{ISSUER}/protocol/openid-connect/token"
        assert settings.copilot.chat_url == CHAT_URL
        assert settings.copilot.enabled

    def test_an_explicit_token_endpoint_wins(self, tmp_path: Path) -> None:
        settings = self.settings(
            tmp_path,
            CMS_COPILOT_BASE_URL="https://llm.example",
            CMS_COPILOT_CLIENT_ID=CLIENT_ID,
            CMS_COPILOT_CLIENT_SECRET=SECRET,
            CMS_COPILOT_TOKEN_URL=TOKEN_URL,
        )

        assert settings.copilot.token_url == TOKEN_URL

    def test_non_positive_budgets_are_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigurationError, match="CMS_COPILOT_TIMEOUT"):
            self.settings(tmp_path, CMS_COPILOT_TIMEOUT="0")

    def test_retry_controls_are_read_and_bounded(self, tmp_path: Path) -> None:
        configured = self.settings(
            tmp_path,
            CMS_COPILOT_BASE_URL="https://llm.example",
            CMS_COPILOT_CLIENT_ID=CLIENT_ID,
            CMS_COPILOT_CLIENT_SECRET=SECRET,
            CMS_COPILOT_RETRIES="2",
            CMS_COPILOT_RETRY_BACKOFF="1.5",
        )
        assert configured.copilot.retries == 2
        assert configured.copilot.retry_backoff == 1.5

        with pytest.raises(ConfigurationError, match="CMS_COPILOT_RETRIES"):
            self.settings(tmp_path, CMS_COPILOT_RETRIES="11")
        with pytest.raises(ConfigurationError, match="CMS_COPILOT_RETRY_BACKOFF"):
            self.settings(tmp_path, CMS_COPILOT_RETRY_BACKOFF="61")

    def test_the_secret_is_not_serialised(self) -> None:
        assert "client_secret" not in settings().model_dump()

    def test_the_client_is_built_only_when_configured(self, tmp_path: Path) -> None:
        configured = self.settings(
            tmp_path,
            CMS_COPILOT_BASE_URL="https://llm.example",
            CMS_COPILOT_CLIENT_ID=CLIENT_ID,
            CMS_COPILOT_CLIENT_SECRET=SECRET,
            CMS_COPILOT_MODEL="gpt-copilot",
        )
        transport = client(lambda request: httpx.Response(200, json=answer_body()))

        built = Container.completion_from(configured, client=transport)

        assert isinstance(built, LlmCenterCompletion)
        assert built.model == "gpt-copilot"

    def test_the_copilot_service_is_wired_only_when_configured(self, tmp_path: Path) -> None:
        from test_app_shell import memory_repositories

        repositories = memory_repositories()
        without = Container.from_settings(self.settings(tmp_path), repositories=repositories)
        with_client = Container.from_settings(
            self.settings(
                tmp_path,
                CMS_COPILOT_BASE_URL="https://llm.example",
                CMS_COPILOT_CLIENT_ID=CLIENT_ID,
                CMS_COPILOT_CLIENT_SECRET=SECRET,
                CMS_COPILOT_MODEL="gpt-copilot",
            ),
            repositories=repositories,
            completion=Container.completion_from(
                self.settings(
                    tmp_path,
                    CMS_COPILOT_BASE_URL="https://llm.example",
                    CMS_COPILOT_CLIENT_ID=CLIENT_ID,
                    CMS_COPILOT_CLIENT_SECRET=SECRET,
                    CMS_COPILOT_MODEL="gpt-copilot",
                ),
                client=client(endpoint(lambda request: httpx.Response(200, json=answer_body()))),
            ),
        )

        assert without.copilot is None
        assert with_client.copilot is not None


class TestOneTurn:
    """One real copilot turn runs over the adapter, not over a scripted client."""

    async def test_a_turn_answers_and_reports_its_usage(self, tmp_path: Path) -> None:
        from test_app_shell import Environments, memory_repositories

        prompts: list[str] = []

        async def chat(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            prompts.append(body["messages"][0]["content"][0]["text"])
            return httpx.Response(200, json=answer_body(("Use the cache.",), cached_tokens=0))

        settings = Environments.settings(
            tmp_path,
            CMS_COPILOT_BASE_URL="https://llm.example",
            CMS_COPILOT_CLIENT_ID=CLIENT_ID,
            CMS_COPILOT_CLIENT_SECRET=SECRET,
            CMS_COPILOT_MODEL="gpt-copilot",
        )
        completion = Container.completion_from(settings, client=client(endpoint(chat)))
        container = Container.from_settings(
            settings,
            repositories=memory_repositories(),
            completion=completion,
        )
        assert container.copilot is not None

        answer = await container.copilot.answer(CopilotPrompt(question="What does the cache do?"))

        assert answer.answer == "Use the cache."
        assert answer.usage == UsageReport(input_tokens=11, output_tokens=7, cached_tokens=0)
        assert "What does the cache do?" in prompts[0]
        # The caller supplied no document: the prompt says so instead of
        # pretending the turn is grounded on one.
        assert "Document: (none was provided)" in prompts[0]
        assert answer.context == CopilotContext()


class TestRetries:
    """Deployment-selected retries, one idempotency key across attempts."""

    async def test_a_rate_limit_is_retried_then_served(self) -> None:
        bodies: list[dict] = []

        async def chat(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            if len(bodies) == 1:
                return httpx.Response(
                    429,
                    json={
                        "error": {
                            "code": "rate_limited",
                            "message": "slow down",
                        }
                    },
                )
            return httpx.Response(200, json=answer_body())

        completion = LlmCenterCompletion(
            settings(retries=1, retry_backoff=0),
            client(endpoint(chat)),
        )

        answer = await completion.complete(PROMPT)

        assert answer == "The third paragraph is about caches."
        assert len(bodies) == 2
        assert bodies[0]["idempotency_key"] == bodies[1]["idempotency_key"]
        assert bodies[0]["idempotency_key"]

    async def test_a_refusal_is_not_retried(self) -> None:
        calls: list[int] = []

        async def chat(request: httpx.Request) -> httpx.Response:
            calls.append(1)
            return httpx.Response(
                403,
                json={"error": {"code": "forbidden", "message": "not entitled"}},
            )

        completion = LlmCenterCompletion(
            settings(retries=3, retry_backoff=0),
            client(endpoint(chat)),
        )

        with pytest.raises(CopilotCompletionError):
            await completion.complete(PROMPT)
        assert len(calls) == 1
