# src/rhosocial/cms/adapters/llm/__init__.py
"""Clients for the model-access services a deployment talks to.

The CMS declares no HTTP dependency of its own: an adapter takes an already
constructed async client, so llm-center (or any OpenAI-compatible endpoint)
is one injected dependency rather than a hard one.
"""

from .embeddings import AsyncHttpClient, HttpEmbeddingProvider, HttpEmbeddingSettings
from .search_answer import (
    AnswerExcerpt,
    AnswerReply,
    AnswerReplyDefect,
    LlmSearchAnswerer,
    SearchAnswerError,
    SearchAnswerPayload,
    SearchAnswerPrompt,
)
from .search_intent import LlmSearchIntentPlanner, SearchIntentPrompt, SearchIntentReply

__all__ = [
    "AnswerExcerpt",
    "AnswerReply",
    "AnswerReplyDefect",
    "AsyncHttpClient",
    "HttpEmbeddingProvider",
    "HttpEmbeddingSettings",
    "LlmSearchAnswerer",
    "LlmSearchIntentPlanner",
    "SearchAnswerError",
    "SearchAnswerPayload",
    "SearchAnswerPrompt",
    "SearchIntentPrompt",
    "SearchIntentReply",
]
