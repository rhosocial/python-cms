# src/rhosocial/cms/adapters/llm/completion.py
"""The copilot's completion backend: one chat turn over llm-center's REST API.

llm-center serves a provider-neutral chat contract at ``POST /v1/chat``: one
JSON request whose ``messages`` carry text parts, one JSON answer whose
``message.content`` carries the reply and whose ``usage`` carries the tokens.
The CMS never talks to a provider itself, and the HTTP client is injected, so a
deployment chooses which center -- or which compatible gateway -- answers.

Authentication is the one service-to-service mechanism of this deployment: a
Keycloak service account exchanges its client credentials for a short-lived
bearer token, the token is cached until shortly before it expires, and one 401
is answered with a fresh token and a single retry. The secret and the token
never enter a request body, a log line or an error message.

The answer is untrusted input: it is validated as the part of the contract this
adapter reads, and anything else -- a transport failure, a non-2xx answer, a
reply with no text -- becomes exactly one typed
:class:`~rhosocial.cms.errors.CopilotCompletionError`.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, ClassVar, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from rhosocial.agentplane.assist import UsageReport

from ...errors import CompletionFailure, CopilotCompletionError

__all__ = [
    "ChatAssistantMessage",
    "ChatErrorBody",
    "ChatErrorEnvelope",
    "ChatTextPart",
    "ChatTurnRequest",
    "ChatTurnResponse",
    "ChatUsage",
    "ChatUserMessage",
    "CompletionHttpClient",
    "CompletionHttpResponse",
    "LlmCenterCompletion",
    "LlmCenterCompletionSettings",
    "ServiceAccountToken",
]


class CompletionHttpResponse(Protocol):
    """The two members the adapter reads from an injected HTTP response."""

    status_code: int

    def json(self) -> Any: ...


class CompletionHttpClient(Protocol):
    """The one call the adapter makes on an injected async HTTP client.

    ``httpx.AsyncClient.post`` satisfies it: the extra keyword arguments it
    accepts have defaults, and the adapter passes only these. A form body
    (``data``) carries the token exchange; a JSON body carries the turn.
    """

    async def post(
        self,
        url: str,
        *,
        json: Any = None,
        data: Any = None,
        headers: dict[str, str] | None = None,
    ) -> CompletionHttpResponse: ...


class ChatTextPart(BaseModel):
    """One text content part of the center's chat contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["text"] = "text"
    text: str


class ChatUserMessage(BaseModel):
    """One user turn: the prompt is a text part, never a raw string."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role: Literal["user"] = "user"
    content: tuple[ChatTextPart, ...] = Field(min_length=1)


class ChatTurnRequest(BaseModel):
    """The chat request this adapter sends.

    ``model`` empty is omitted from the payload, which leaves model selection
    to the center's capability rules. ``deadline_ms`` is the end-to-end budget
    the center enforces, taken from the client timeout so both ends agree.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    messages: tuple[ChatUserMessage, ...] = Field(min_length=1)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    max_output_tokens: int = Field(default=1024, ge=1, le=1_000_000)
    deadline_ms: int = Field(default=60_000, ge=1, le=3_600_000)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=256)


class ChatUsage(BaseModel):
    """The center's token accounting of one turn.

    ``cached_tokens`` is a subset of ``input_tokens`` by contract; a reply that
    breaks that is a malformed answer, not a report to show.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_cached_tokens(self) -> ChatUsage:
        if self.cached_tokens > self.input_tokens:
            raise ValueError("cached_tokens cannot exceed input_tokens")
        return self


class ChatAssistantMessage(BaseModel):
    """The visible answer of one turn; reasoning and tool calls stay unread."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    content: tuple[ChatTextPart, ...] = ()


class ChatTurnResponse(BaseModel):
    """The fields of a completed turn this adapter reads.

    llm-center extends its answer additively (cost, binding, fallback, latency,
    trace id), so this projection ignores what it does not need instead of
    refusing a newer center.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    message: ChatAssistantMessage
    usage: ChatUsage = Field(default_factory=ChatUsage)
    finish_reason: str = ""

    def answer(self) -> str:
        """The turn's text, its parts in the order the center returned them."""
        return "".join(part.text for part in self.message.content)


class ChatErrorBody(BaseModel):
    """One normalized error object of the center's REST envelope."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    code: str = ""
    message: str = ""


class ChatErrorEnvelope(BaseModel):
    """The ``{"error": {...}}`` body every REST failure carries."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    error: ChatErrorBody = Field(default_factory=ChatErrorBody)


class ServiceAccountToken(BaseModel):
    """A Keycloak token response, projected onto the two fields this client uses."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    access_token: str = Field(min_length=1)
    expires_in: float = Field(default=60.0, gt=0)


class LlmCenterCompletionSettings(BaseModel):
    """Where the chat endpoint is, who it authenticates as, and its budget.

    ``chat_url`` is the full endpoint (``https://llm-center/v1/chat``), so the
    adapter guesses no path. ``model`` empty leaves selection to the center.
    ``client_secret`` is excluded from serialisation and never appears in an
    error.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    chat_url: str = Field(min_length=1, max_length=2048)
    token_url: str = Field(min_length=1, max_length=2048)
    client_id: str = Field(min_length=1, max_length=200)
    client_secret: str = Field(min_length=1, exclude=True)
    model: str = Field(default="", max_length=200)
    timeout: float = Field(default=60.0, gt=0, le=3600)
    max_output_tokens: int = Field(default=1024, ge=1, le=1_000_000)
    retries: int = Field(default=0, ge=0, le=10)
    retry_backoff: float = Field(default=2.0, ge=0, le=60)

    @property
    def deadline_ms(self) -> int:
        """The center's end-to-end budget, in the unit it asks for."""
        return int(self.timeout * 1000)


class LlmCenterCompletion:
    """``AsyncCompletionClient`` over llm-center's ``POST /v1/chat``.

    Async-only on purpose: every dependency of this adapter -- the injected
    ``httpx.AsyncClient`` and the center's own async service -- exists only on
    the async track, so a synchronous twin would have to bridge an event loop
    for a caller that does not exist. The rest of the CMS keeps its ``X`` /
    ``AsyncX`` parity; this one class is single-track by dependency.

    The token is cached on the instance and shared by every turn: one process
    serves many turns and they all present the same service account. The cache
    is guarded by a lock so two simultaneous turns sign in once, and a spent
    token is replaced once rather than on every call.

    ``last_usage`` reports the tokens of the last answered turn. The context
    window is *not* reported: the center's answer does not carry the selected
    model's window, so the deployment's own budget (``CMS_COPILOT_CONTEXT_WINDOW``)
    stays the one source for the context meter.
    """

    #: How long before the announced expiry a token is treated as spent.
    SKEW_SECONDS: ClassVar[float] = 30.0

    def __init__(
        self,
        settings: LlmCenterCompletionSettings,
        client: CompletionHttpClient,
    ) -> None:
        self._settings = settings
        self._client = client
        self._last_usage: UsageReport | None = None
        self._token = ""
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    @property
    def model(self) -> str:
        """The model this client pins, or ``""`` when the center selects one."""
        return self._settings.model

    @property
    def last_usage(self) -> UsageReport | None:
        """The tokens of the last answered turn, or ``None`` before the first."""
        return self._last_usage

    def headers(self, token: str) -> dict[str, str]:
        """The turn's request headers, with the service account's bearer token."""
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        }

    def payload(self, prompt: str, *, idempotency_key: str = "") -> ChatTurnRequest:
        """The one-user-turn request the prompt becomes."""
        return ChatTurnRequest(
            messages=(ChatUserMessage(content=(ChatTextPart(text=prompt),)),),
            model=self._settings.model or None,
            max_output_tokens=self._settings.max_output_tokens,
            deadline_ms=self._settings.deadline_ms,
            idempotency_key=idempotency_key or None,
        )

    async def complete(self, prompt: str) -> str:
        """Send one user turn and return the model's answer.

        A retry is configured by the deployment (``CMS_COPILOT_RETRIES``), not
        guessed here: rate limits, upstream timeouts and unavailable providers
        are retried with exponential backoff, while a refusal or a malformed
        answer is returned immediately. One idempotency key spans the attempts,
        so a retried turn cannot be executed twice by the center.
        """
        self._last_usage = None
        idempotency_key = uuid4().hex if self._settings.retries else ""
        attempts = self._settings.retries + 1
        for attempt in range(attempts):
            try:
                return await self.turn(prompt, idempotency_key)
            except CopilotCompletionError as error:
                retryable = error.failure in {
                    CompletionFailure.RATE_LIMITED,
                    CompletionFailure.TIMEOUT,
                    CompletionFailure.UNAVAILABLE,
                }
                if not retryable or attempt + 1 >= attempts:
                    raise
                await asyncio.sleep(self._settings.retry_backoff * (2**attempt))
        raise AssertionError("the retry loop cannot complete without an answer")

    async def turn(self, prompt: str, idempotency_key: str) -> str:
        """One request/response turn, without retrying."""
        request = self.payload(prompt, idempotency_key=idempotency_key)
        token = await self.bearer_token()
        response = await self.send(request, token)
        if response.status_code == 401:
            token = await self.bearer_token(stale=token)
            response = await self.send(request, token)
        if response.status_code >= 400:
            raise self.refusal(response)
        reply = self.decode(response)
        answer = reply.answer()
        if not answer.strip():
            raise CopilotCompletionError(
                self._settings.chat_url,
                CompletionFailure.MALFORMED,
                status=response.status_code,
                detail="the answer carried no text",
            )
        self._last_usage = UsageReport(
            input_tokens=reply.usage.input_tokens,
            output_tokens=reply.usage.output_tokens,
            cached_tokens=reply.usage.cached_tokens,
        )
        return answer

    async def send(
        self,
        request: ChatTurnRequest,
        token: str,
    ) -> CompletionHttpResponse:
        """One turn request; a transport failure becomes one typed refusal."""
        try:
            return await self._client.post(
                self._settings.chat_url,
                json=request.model_dump(mode="json", exclude_none=True),
                headers=self.headers(token),
            )
        except Exception as error:  # noqa: BLE001 - every transport failure is one refusal
            raise self.transport_failure(error) from error

    async def bearer_token(self, *, stale: str = "") -> str:
        """The cached token, replaced when spent or when *stale* is named.

        The lock keeps two simultaneous turns from signing in twice; a caller
        that finds a token already fetched (and not the one it knows is spent)
        reuses it.
        """
        async with self._lock:
            if self._token and self._token != stale and time.monotonic() < self._expires_at:
                return self._token
            self._token = ""
            self._expires_at = 0.0
            return await self.token_exchange()

    async def token_exchange(self) -> str:
        """One client-credentials call, keeping the token until shortly before expiry."""
        settings = self._settings
        try:
            response = await self._client.post(
                settings.token_url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": settings.client_id,
                    "client_secret": settings.client_secret,
                },
                headers={"Accept": "application/json"},
            )
        except Exception as error:  # noqa: BLE001 - every transport failure is one refusal
            raise self.transport_failure(error, url=settings.token_url) from error
        if response.status_code >= 400:
            code, message = self.error_of(response)
            failure = self.failure_for(response.status_code)
            raise CopilotCompletionError(
                settings.token_url,
                failure,
                status=response.status_code,
                provider_code=code,
                detail=message or "the service account token exchange was refused",
            )
        try:
            issued = ServiceAccountToken.model_validate(response.json())
        except ValueError as error:
            raise CopilotCompletionError(
                settings.token_url,
                CompletionFailure.MALFORMED,
                status=response.status_code,
                detail="the token answer is not usable",
            ) from error
        self._token = issued.access_token
        self._expires_at = time.monotonic() + max(0.0, issued.expires_in - self.SKEW_SECONDS)
        return issued.access_token

    def decode(self, response: CompletionHttpResponse) -> ChatTurnResponse:
        """The answer validated as the part of the contract this adapter reads."""
        try:
            return ChatTurnResponse.model_validate(response.json())
        except ValueError as error:
            raise CopilotCompletionError(
                self._settings.chat_url,
                CompletionFailure.MALFORMED,
                status=response.status_code,
                detail="the answer is not the chat contract",
            ) from error

    def refusal(self, response: CompletionHttpResponse) -> CopilotCompletionError:
        """One non-2xx turn answer, with the center's own code and message."""
        code, message = self.error_of(response)
        return CopilotCompletionError(
            self._settings.chat_url,
            self.failure_for(response.status_code),
            status=response.status_code,
            provider_code=code,
            detail=message,
        )

    @classmethod
    def error_of(cls, response: CompletionHttpResponse) -> tuple[str, str]:
        """The center's error code and bounded message, or two empty strings."""
        try:
            envelope = ChatErrorEnvelope.model_validate(response.json())
        except ValueError:
            return "", ""
        return envelope.error.code, envelope.error.message[:200]

    @classmethod
    def failure_for(cls, status: int) -> CompletionFailure:
        """The local category of one HTTP status.

        The center maps its own vocabulary onto a fixed set of statuses
        (401 credential, 403 entitlement, 408 timeout, 422 request, 429 rate,
        503 unavailable); this projection keeps those distinctions without
        depending on the code strings.
        """
        if status == 401:
            return CompletionFailure.UNAUTHORIZED
        if status == 403:
            return CompletionFailure.FORBIDDEN
        if status in {408, 504}:
            return CompletionFailure.TIMEOUT
        if status == 429:
            return CompletionFailure.RATE_LIMITED
        if status >= 500:
            return CompletionFailure.UNAVAILABLE
        if status >= 400:
            return CompletionFailure.REJECTED
        return CompletionFailure.MALFORMED

    def transport_failure(
        self,
        error: Exception,
        *,
        url: str = "",
    ) -> CopilotCompletionError:
        """One exception from the injected client, as the category it belongs to.

        A timeout is told apart through ``httpx``'s own hierarchy when the
        package is installed (the adapter is wired with it); any other failure
        -- a refused connection, a broken TLS handshake, a client that raised
        on its own -- is one "unavailable" answer. The message is the
        exception's own words, bounded, and never a request header.
        """
        target = url or self._settings.chat_url
        failure = (
            CompletionFailure.TIMEOUT if self.is_timeout(error) else CompletionFailure.UNAVAILABLE
        )
        return CopilotCompletionError(
            target,
            failure,
            status=0,
            detail=f"{type(error).__name__}: {error}"[:200],
        )

    @staticmethod
    def is_timeout(error: Exception) -> bool:
        """Whether *error* is a timeout, by Python's or httpx's hierarchy."""
        if isinstance(error, TimeoutError):
            return True
        try:
            import httpx
        except ImportError:  # pragma: no cover - the adapter is wired with httpx
            return False
        return isinstance(error, httpx.TimeoutException)
