# src/rhosocial/cms/adapters/llm/__init__.py
"""Clients for the model-access services a deployment talks to.

The CMS declares no HTTP dependency of its own: an adapter takes an already
constructed async client, so llm-center (or any OpenAI-compatible endpoint)
is one injected dependency rather than a hard one.
"""

from .completion import (
    ChatAssistantMessage,
    ChatErrorBody,
    ChatErrorEnvelope,
    ChatTextPart,
    ChatTurnRequest,
    ChatTurnResponse,
    ChatUsage,
    ChatUserMessage,
    CompletionHttpClient,
    CompletionHttpResponse,
    LlmCenterCompletion,
    LlmCenterCompletionSettings,
    ServiceAccountToken,
)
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
    "HttpEmbeddingProvider",
    "HttpEmbeddingSettings",
    "LlmCenterCompletion",
    "LlmCenterCompletionSettings",
    "LlmSearchAnswerer",
    "LlmSearchIntentPlanner",
    "SearchAnswerError",
    "SearchAnswerPayload",
    "SearchAnswerPrompt",
    "SearchIntentPrompt",
    "SearchIntentReply",
    "ServiceAccountToken",
]
