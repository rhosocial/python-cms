# src/rhosocial/cms/repositories/suggestions.py
"""The suggestion port and its ActiveRecord implementation.

A suggestion is inserted once and later only decided: its status and decision
fields change, its proposal never does (project rule 3). Nothing here touches
the document head or a version row -- accepting a suggestion is what creates a
version, and that belongs to the editor's atomic head change.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast
from uuid import UUID

from ..domain import Suggestion
from ..models import SuggestionModel
from ..storage import ConnectionSource
from .documents import DocumentRowMapper


class SuggestionRepository(ABC):
    """Persistence port of proposed changes."""

    @abstractmethod
    async def add(self, suggestion: Suggestion) -> Suggestion:
        """Insert one proposal; it is never applied by this call."""

    @abstractmethod
    async def get(self, suggestion_id: UUID) -> Suggestion | None:
        """Return the stored proposal, or ``None``."""


class ActiveRecordSuggestionRepository(SuggestionRepository):
    """Reads and writes proposals through ``cms.suggestions``."""

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self, *, write: bool = False) -> AsyncIterator[None]:
        if self._connections is None:
            yield
            return
        async with self._connections.connection() as backend:
            if write:
                async with backend.transaction():
                    yield
            else:
                yield

    async def add(self, suggestion: Suggestion) -> Suggestion:
        async with self._scope(write=True):
            await DocumentRowMapper.from_suggestion(suggestion).save()
        return suggestion

    async def get(self, suggestion_id: UUID) -> Suggestion | None:
        async with self._scope():
            row = cast(SuggestionModel | None, await SuggestionModel.find_one(suggestion_id))
        if row is None:
            return None
        return DocumentRowMapper.to_suggestion(row)
