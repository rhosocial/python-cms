# tests/sqlite_support.py
"""A SQLite storage backend for the shell tests.

The production backend is PostgreSQL, but the shell's behaviour -- identity
gating, route/tool binding, dispatch errors -- must be testable without a live
database. SQLite through the same ActiveRecord stack is the substitute, with
two test-only adaptations:

* the models are unqualified (SQLite has no ``cms`` schema namespace);
* the JSONB save hook is disabled, because SQLite's own JSON adapter already
  serialises dict/list columns and would otherwise receive pre-serialised text.

Neither adaptation touches production code: both are applied with
``monkeypatch`` inside a fixture.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from rhosocial.activerecord.backend.impl.sqlite.backend.async_backend import (
    AsyncSQLiteBackend,
)
from rhosocial.activerecord.backend.impl.sqlite.config import SQLiteConnectionConfig
from rhosocial.activerecord.connection.pool.context import (
    _reset_async_connection_backend,
    _set_async_connection_backend,
)

from rhosocial.cms.models import MODELS, DocumentModel
from rhosocial.cms.models.base import CmsRowModel, JsonbFieldsMixin


class SqliteSchema:
    """The slice's tables as SQLite sees them (TEXT for every rich type)."""

    STATEMENTS: tuple[str, ...] = (
        """
        CREATE TABLE IF NOT EXISTS collections (
            id TEXT PRIMARY KEY,
            parent_id TEXT,
            slug TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            metadata_schema TEXT NOT NULL,
            schema_version INTEGER NOT NULL,
            visibility TEXT NOT NULL,
            created_by TEXT NOT NULL,
            updated_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY,
            slug TEXT NOT NULL,
            locale TEXT NOT NULL,
            translation_group TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT,
            status TEXT NOT NULL,
            tags TEXT NOT NULL,
            collection_id TEXT,
            metadata TEXT NOT NULL,
            metadata_schema_version INTEGER,
            visibility TEXT NOT NULL,
            head_version_id TEXT,
            revision INTEGER NOT NULL,
            created_by TEXT NOT NULL,
            updated_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS document_versions (
            id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL,
            version_no INTEGER NOT NULL,
            title TEXT NOT NULL,
            summary TEXT,
            blocks TEXT NOT NULL,
            block_schema_version INTEGER NOT NULL,
            note TEXT,
            source TEXT NOT NULL,
            base_version_id TEXT,
            suggestion_id TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (document_id, version_no)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS suggestions (
            id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL,
            base_version_id TEXT NOT NULL,
            action TEXT NOT NULL,
            origin TEXT NOT NULL,
            origin_model TEXT,
            proposed_blocks TEXT NOT NULL,
            proposed_title TEXT,
            note TEXT,
            status TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            decided_by TEXT,
            decided_at TEXT,
            applied_version_id TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS drafts (
            document_id TEXT PRIMARY KEY,
            base_version_id TEXT,
            title TEXT NOT NULL,
            summary TEXT,
            blocks TEXT NOT NULL,
            block_schema_version INTEGER NOT NULL,
            revision INTEGER NOT NULL,
            updated_by TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS publications (
            id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL,
            version_id TEXT NOT NULL,
            channel TEXT NOT NULL,
            published_at TEXT NOT NULL,
            published_by TEXT NOT NULL,
            active INTEGER NOT NULL,
            deactivated_at TEXT,
            deactivated_by TEXT
        )
        """,
    )


class SqliteStorage:
    """One SQLite backend exposed through the container's storage seam."""

    def __init__(self, backend: AsyncSQLiteBackend) -> None:
        self._backend = backend

    @property
    def backend(self) -> AsyncSQLiteBackend:
        return self._backend

    async def open(self) -> None:
        """The fixture already configured and connected the backend."""

    async def close(self) -> None:
        """The fixture owns the backend's lifetime."""

    async def ping(self, timeout_seconds: float = 2.0) -> bool:
        try:
            await self._backend.execute("SELECT 1")
            return True
        except Exception:  # noqa: BLE001 - a probe reports, it never raises
            return False

    @asynccontextmanager
    async def connection(self, timeout: float | None = None) -> AsyncIterator[Any]:
        """Publish the backend to every model for the section, like a pool."""
        token = _set_async_connection_backend(self._backend)
        try:
            yield self._backend
        finally:
            _reset_async_connection_backend(token)


class SqliteEnvironment:
    """Configure the CMS models against one SQLite file and create the tables."""

    def __init__(self, database: Path) -> None:
        self._database = database

    def adapt(self, monkeypatch: Any) -> None:
        """Apply the two test-only model adaptations."""
        monkeypatch.setattr(
            CmsRowModel,
            "schema_name",
            classmethod(lambda cls: None),
        )
        monkeypatch.setattr(
            JsonbFieldsMixin,
            "prepare_save_data",
            lambda self, data, is_new: data,
        )

    async def prepare(self) -> SqliteStorage:
        config = SQLiteConnectionConfig(database=str(self._database))
        for model in MODELS:
            await model.configure(config, AsyncSQLiteBackend)
        backend = DocumentModel.backend()
        await backend.connect()
        for statement in SqliteSchema.STATEMENTS:
            await backend.execute(statement)
        return SqliteStorage(backend)

    async def release(self) -> None:
        for model in MODELS:
            backend = model.backend()
            try:
                await backend.disconnect()
            except Exception:  # noqa: BLE001 - best-effort teardown
                pass
