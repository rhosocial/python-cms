# src/rhosocial/cms/copilot/service.py
"""The copilot service: context aggregation plus one completion call.

The completion backend is a Protocol, not a client: the llm-center HTTP client
belongs to an adapter layer that a deployment wires in. The service never sees
a user id or a token -- the context's tool callers already carry the caller's
verified credential.

Accounting is optional and separate from the call: a client that also reports
its token usage implements :class:`UsageReportingCompletion`, one that knows
the current model's window implements :class:`ContextWindowCompletion`. The
plain :class:`AsyncCompletionClient` stays one method, so an existing client
keeps working unchanged.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict
from rhosocial.agentplane.assist import UsageReport

from .context import AsyncCopilotContextService
from .contracts import CopilotContext, CopilotPrompt

__all__ = [
    "AsyncCompletionClient",
    "AsyncCopilotService",
    "ContextWindowCompletion",
    "CopilotAnswer",
    "UsageReportingCompletion",
]


class AsyncCompletionClient(Protocol):
    """A completion backend, without any transport baked in."""

    async def complete(self, prompt: str) -> str:
        """Return the model's answer to *prompt*."""
        ...


@runtime_checkable
class UsageReportingCompletion(Protocol):
    """A completion backend that also reports the last call's token usage.

    The report is read after ``complete`` returns, so the call signature stays
    the single-method one above. ``None`` (or a report without input tokens)
    means the backend knows no usage: the interface says so instead of
    showing a zero hit rate it did not measure.
    """

    @property
    def last_usage(self) -> UsageReport | None:
        """Prompt / output / cached tokens of the last completion, if known."""
        ...


@runtime_checkable
class ContextWindowCompletion(Protocol):
    """A completion backend that knows the current model's context window."""

    @property
    def context_window(self) -> int | None:
        """The model's prompt budget in tokens, or ``None`` when unknown."""
        ...


class CopilotAnswer(BaseModel):
    """One typed copilot reply plus the context it was grounded on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: str
    context: CopilotContext
    usage: UsageReport | None = None

    @property
    def warnings(self) -> tuple[str, ...]:
        """The degradation warnings that applied to this answer."""
        return self.context.warnings

    @property
    def cache_hit_rate(self) -> float | None:
        """The provider-reported cache hit rate, or ``None`` without usage."""
        if self.usage is None or self.usage.input_tokens == 0:
            return None
        return self.usage.cache_hit_rate


class AsyncCopilotService:
    """Compose context aggregation with one completion call per turn."""

    def __init__(
        self, context: AsyncCopilotContextService, completion: AsyncCompletionClient
    ) -> None:
        self._context = context
        self._completion = completion

    @property
    def context_window(self) -> int | None:
        """The current model's window when the client knows it, else ``None``."""
        source = self._completion
        if not isinstance(source, ContextWindowCompletion):
            return None
        window = source.context_window
        return window if isinstance(window, int) and window > 0 else None

    async def answer(
        self, question: str, *, schedule_limit: int = 5, contact_limit: int = 5
    ) -> CopilotAnswer:
        """Answer *question* from the current user's aggregated context."""
        prompt = CopilotPrompt(
            question=question,
            context=await self._context.gather(
                schedule_limit=schedule_limit, contact_limit=contact_limit
            ),
        )
        reply = await self._completion.complete(prompt.render())
        usage = (
            self._completion.last_usage
            if isinstance(self._completion, UsageReportingCompletion)
            else None
        )
        return CopilotAnswer(answer=reply, context=prompt.context, usage=usage)
