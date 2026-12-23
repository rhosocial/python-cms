# src/rhosocial/cms/adapters/llm/embeddings.py
"""OpenAI-compatible embeddings over an injected async HTTP client.

llm-center serves this shape (``/v1/embeddings``), and so does every local
serving stack (text-embeddings-inference, llama.cpp, vLLM): one adapter covers
a hosted provider and an on-premise model, and the deployment chooses which by
its URL. The client is injected because the CMS declares no HTTP dependency of
its own; ``httpx.AsyncClient`` is the reference and anything with the same
``post`` works.

The response is untrusted input: items are reordered by their index, every
vector goes through :class:`EmbeddingVector` (identity, width, finite values),
and a malformed answer becomes one typed error, never a partial batch.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from ...domain.embeddings import EmbeddingVector
from ...errors import EmbeddingProviderError

__all__ = [
    "AsyncHttpClient",
    "HttpEmbeddingProvider",
    "HttpEmbeddingSettings",
]


class AsyncHttpClient(Protocol):
    """The one method the adapter needs from an HTTP client.

    ``httpx.AsyncClient.post`` satisfies it: the extra keyword arguments it
    accepts have defaults, and the adapter passes only these.
    """

    async def post(
        self,
        url: str,
        *,
        json: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any: ...


class HttpEmbeddingSettings(BaseModel):
    """Where the embeddings endpoint is and what identity it serves.

    ``url`` is the full endpoint (``https://host/v1/embeddings``), so no adapter
    has to guess a provider's path. ``version`` names the engine build and is
    part of the CMS cache key: two different engines must never share a vector.
    ``token`` is excluded from serialisation and never appears in an error.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=200)
    dims: int = Field(ge=1, le=16_000)
    version: str = Field(min_length=1, max_length=100)
    token: str | None = Field(default=None, exclude=True)
    timeout: float = Field(default=30.0, gt=0)


class HttpEmbeddingProvider:
    """``AsyncEmbeddingProvider`` over an OpenAI-compatible endpoint."""

    def __init__(self, settings: HttpEmbeddingSettings, client: AsyncHttpClient) -> None:
        self._settings = settings
        self._client = client

    @property
    def model(self) -> str:
        """The model identity stored on every vector."""
        return self._settings.model

    @property
    def dims(self) -> int:
        """The vector width the deployment's column was created with."""
        return self._settings.dims

    @property
    def version(self) -> str:
        """The engine build, part of the cache identity."""
        return self._settings.version

    def headers(self) -> dict[str, str]:
        """The request headers, with the bearer token only when configured."""
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self._settings.token:
            headers["Authorization"] = f"Bearer {self._settings.token}"
        return headers

    async def embed(self, texts: Sequence[str]) -> tuple[EmbeddingVector, ...]:
        """One batch, in the order it was sent, validated by the domain model."""
        if not texts:
            return ()
        url = self._settings.url
        response = await self._client.post(
            url,
            json={"model": self.model, "input": list(texts)},
            headers=self.headers(),
        )
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            raise EmbeddingProviderError(url, status)
        try:
            body = response.json()
        except ValueError as error:
            raise EmbeddingProviderError(url, status, "the answer is not JSON") from error
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list) or len(data) != len(texts):
            raise EmbeddingProviderError(url, status, "unexpected item count")
        ordered = sorted(
            data,
            key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0,
        )
        vectors: list[EmbeddingVector] = []
        for item in ordered:
            raw = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(raw, list) or len(raw) != self.dims:
                raise EmbeddingProviderError(url, status, f"expected {self.dims} dimensions")
            vectors.append(EmbeddingVector(model=self.model, dims=self.dims, values=tuple(raw)))
        return tuple(vectors)
