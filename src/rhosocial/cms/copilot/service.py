# src/rhosocial/cms/copilot/service.py
"""The copilot service: context aggregation plus one completion call.

The completion backend is a Protocol, not a client: the llm-center HTTP client
belongs to an adapter layer that a deployment wires in. The service never sees
a user id or a token -- the context's tool callers already carry the caller's
verified credential.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, ConfigDict

from .context import AsyncCopilotContextService
from .contracts import CopilotContext, CopilotPrompt

__all__ = ["AsyncCompletionClient", "AsyncCopilotService", "CopilotAnswer"]


class AsyncCompletionClient(Protocol):
    """A completion backend, without any transport baked in."""

    async def complete(self, prompt: str) -> str:
        """Return the model's answer to *prompt*."""
        ...


class CopilotAnswer(BaseModel):
    """One typed copilot reply plus the context it was grounded on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: str
    context: CopilotContext

    @property
    def warnings(self) -> tuple[str, ...]:
        """The degradation warnings that applied to this answer."""
        return self.context.warnings


class AsyncCopilotService:
    """Compose context aggregation with one completion call per turn."""

    def __init__(
        self, context: AsyncCopilotContextService, completion: AsyncCompletionClient
    ) -> None:
        self._context = context
        self._completion = completion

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
        return CopilotAnswer(
            answer=await self._completion.complete(prompt.render()),
            context=prompt.context,
        )
