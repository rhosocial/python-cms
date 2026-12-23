# tests/test_http_embeddings.py
"""The OpenAI-compatible embeddings adapter, over a mocked transport.

No network: ``httpx.MockTransport`` answers as llm-center (or a local server)
would, so the test pins the request shape and what the adapter does with a
response -- reorder, validate, or refuse as one typed error.
"""

from __future__ import annotations

import json

import httpx
import pytest

from rhosocial.cms.adapters.llm.embeddings import HttpEmbeddingProvider, HttpEmbeddingSettings
from rhosocial.cms.errors import EmbeddingProviderError

URL = "https://llm.example/v1/embeddings"
TOKEN = "secret-token-value"


def settings(**overrides: object) -> HttpEmbeddingSettings:
    values: dict[str, object] = {
        "url": URL,
        "model": "bge-m3",
        "dims": 2,
        "version": "1.0.0",
        "token": TOKEN,
    }
    values.update(overrides)
    return HttpEmbeddingSettings.model_validate(values)


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def vector_body(count: int, dims: int = 2, *, reversed_order: bool = False) -> dict:
    items = [{"index": index, "embedding": [float(index)] * dims} for index in range(count)]
    if reversed_order:
        items.reverse()
    return {"data": items}


class TestRequestShape:
    async def test_it_posts_the_openai_body_with_the_bearer_token(self) -> None:
        seen: dict[str, object] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["auth"] = request.headers.get("authorization")
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json=vector_body(2))

        provider = HttpEmbeddingProvider(settings(), client(handler))
        result = await provider.embed(("first text", "second text"))

        assert seen["url"] == URL
        assert seen["auth"] == f"Bearer {TOKEN}"
        assert seen["body"] == {"model": "bge-m3", "input": ["first text", "second text"]}
        assert [vector.model for vector in result] == ["bge-m3", "bge-m3"]

    async def test_an_empty_batch_makes_no_request(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("no request expected")

        provider = HttpEmbeddingProvider(settings(), client(handler))
        assert await provider.embed(()) == ()

    async def test_without_a_token_no_authorization_header_is_sent(self) -> None:
        seen: dict[str, object] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            seen["auth"] = request.headers.get("authorization")
            return httpx.Response(200, json=vector_body(1))

        provider = HttpEmbeddingProvider(settings(token=None), client(handler))
        await provider.embed(("text",))

        assert seen["auth"] is None


class TestResponseHandling:
    async def test_items_are_reordered_by_their_index(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=vector_body(3, reversed_order=True))

        provider = HttpEmbeddingProvider(settings(), client(handler))
        result = await provider.embed(("a", "b", "c"))

        assert [vector.values for vector in result] == [(0.0, 0.0), (1.0, 1.0), (2.0, 2.0)]

    async def test_a_wrong_dimension_is_refused(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=vector_body(1, dims=3))

        provider = HttpEmbeddingProvider(settings(), client(handler))
        with pytest.raises(EmbeddingProviderError, match="2 dimensions"):
            await provider.embed(("text",))

    async def test_a_short_answer_is_refused(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=vector_body(1))

        provider = HttpEmbeddingProvider(settings(), client(handler))
        with pytest.raises(EmbeddingProviderError, match="item count"):
            await provider.embed(("a", "b"))

    async def test_a_non_json_answer_is_refused(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="not json")

        provider = HttpEmbeddingProvider(settings(), client(handler))
        with pytest.raises(EmbeddingProviderError, match="not JSON"):
            await provider.embed(("text",))


class TestFailures:
    async def test_an_http_error_names_the_status_and_never_the_token(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(502, json={"error": "bad gateway"})

        provider = HttpEmbeddingProvider(settings(), client(handler))
        with pytest.raises(EmbeddingProviderError) as raised:
            await provider.embed(("text",))

        assert raised.value.status == 502
        assert TOKEN not in str(raised.value)
        assert URL in str(raised.value)

    def test_the_token_is_not_serialised(self) -> None:
        dumped = settings().model_dump()
        assert "token" not in dumped


class TestCompositionRoot:
    """The provider is built from deployment settings, or not at all."""

    @staticmethod
    def settings(**overrides: str):
        from test_settings import Environments

        from rhosocial.cms.settings import Settings

        return Settings.from_env(Environments.local(**overrides))

    def test_no_coordinates_mean_no_provider(self) -> None:
        from rhosocial.cms.container import Container

        assert Container.embedding_provider_from(self.settings()) is None

    def test_a_partial_configuration_is_refused_at_settings_time(self) -> None:
        from rhosocial.cms.settings import ConfigurationError

        with pytest.raises(ConfigurationError, match="EMBEDDING"):
            self.settings(CMS_SEARCH_EMBEDDING_URL="https://llm.example/v1/embeddings")

    def test_configured_coordinates_build_the_provider(self) -> None:
        from rhosocial.cms.container import Container

        settings = self.settings(
            CMS_SEARCH_EMBEDDING_URL=URL,
            CMS_SEARCH_EMBEDDING_MODEL="bge-m3",
            CMS_SEARCH_EMBEDDING_DIMS="1024",
            CMS_SEARCH_EMBEDDING_VERSION="1.0.0",
        )
        provider = Container.embedding_provider_from(
            settings, client(handler=lambda request: httpx.Response(200, json={}))
        )

        assert isinstance(provider, HttpEmbeddingProvider)
        assert provider.model == "bge-m3"
        assert provider.dims == 1024
        assert provider.version == "1.0.0"
