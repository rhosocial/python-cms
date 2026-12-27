# tests/sqlite_support.py
"""A SQLite storage backend for the shell tests.

The production backend is PostgreSQL, but the shell's behaviour -- identity
gating, route/tool binding, dispatch errors -- must be testable without a live
database. SQLite through the same ActiveRecord stack is the substitute, with
one test-only adaptation:

* the JSONB save hook is disabled, because SQLite's own JSON adapter already
  serialises dict/list columns and would otherwise receive pre-serialised text.

The models are unqualified in production too -- the PostgreSQL schema is a
connection concern (``search_path``), not a model property -- so SQLite needs
no schema adaptation. The adaptation is applied with ``monkeypatch`` inside a
fixture and never touches production code.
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
from rhosocial.cms.models.base import JsonbFieldsMixin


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
            landing_document_id TEXT,
            metadata_schema TEXT NOT NULL,
            schema_version INTEGER NOT NULL,
            visibility TEXT NOT NULL,
            numbering_scope TEXT NOT NULL DEFAULT 'collection',
            toc_depth INTEGER NOT NULL DEFAULT 0,
            default_media_mode TEXT NOT NULL DEFAULT 'linked',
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
            kind TEXT NOT NULL DEFAULT 'article',
            layout TEXT NOT NULL DEFAULT 'article',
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
        CREATE TABLE IF NOT EXISTS blocks (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            content TEXT NOT NULL,
            content_hash BLOB NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS version_blocks (
            version_id TEXT NOT NULL,
            block_id TEXT NOT NULL,
            parent_block_id TEXT,
            position INTEGER NOT NULL,
            PRIMARY KEY (version_id, block_id),
            UNIQUE (version_id, parent_block_id, position),
            FOREIGN KEY (block_id) REFERENCES blocks(id)
        )
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ux_version_blocks_root_position
            ON version_blocks (version_id, position) WHERE parent_block_id IS NULL
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ux_version_blocks_child_position
            ON version_blocks (version_id, parent_block_id, position)
            WHERE parent_block_id IS NOT NULL
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_version_blocks_block
            ON version_blocks (block_id)
        """,
        """
        CREATE TABLE IF NOT EXISTS document_search (
            version_id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL,
            locale TEXT NOT NULL,
            lang TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            body TEXT NOT NULL,
            index_text TEXT NOT NULL,
            tags TEXT NOT NULL,
            headings TEXT NOT NULL,
            diagram TEXT NOT NULL,
            formula TEXT NOT NULL,
            chemistry TEXT NOT NULL,
            code TEXT NOT NULL,
            code_languages TEXT NOT NULL,
            tsv TEXT NOT NULL,
            block_count INTEGER NOT NULL DEFAULT 0,
            extractor_version INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS collection_members (
            collection_id TEXT NOT NULL,
            document_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            role TEXT NOT NULL,
            pinned_version_id TEXT,
            excluded INTEGER NOT NULL,
            PRIMARY KEY (collection_id, document_id),
            UNIQUE (collection_id, position)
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
        CREATE TABLE IF NOT EXISTS tags (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            slug TEXT NOT NULL,
            description TEXT,
            cover_media_id TEXT,
            seo_title TEXT,
            seo_description TEXT,
            noindex INTEGER NOT NULL DEFAULT 0,
            is_internal INTEGER NOT NULL DEFAULT 0,
            merged_into_id TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_by TEXT,
            updated_at TEXT,
            UNIQUE (normalized_name),
            UNIQUE (slug)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS document_tags (
            document_id TEXT NOT NULL,
            tag_id TEXT NOT NULL,
            assigned_by TEXT NOT NULL,
            assigned_at TEXT NOT NULL,
            position INTEGER NOT NULL DEFAULT 0,
            is_primary INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (document_id, tag_id)
        )
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ux_document_tags_primary
            ON document_tags (document_id) WHERE is_primary = 1
        """,
        """
        CREATE TABLE IF NOT EXISTS editing_sessions (
            id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL,
            base_version_id TEXT,
            status TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            committed_version_id TEXT,
            holder_secret_hash TEXT NOT NULL,
            holder_label TEXT,
            holder_user_agent TEXT,
            holder_ip TEXT,
            holder_seen_at TEXT NOT NULL
        )
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ux_editing_sessions_open_document
            ON editing_sessions (document_id) WHERE status = 'open'
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_editing_sessions_document_status
            ON editing_sessions (document_id, status, updated_at)
        """,
        """
        CREATE TABLE IF NOT EXISTS draft_changes (
            session_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            idempotency_key TEXT NOT NULL,
            actor TEXT NOT NULL,
            at TEXT NOT NULL,
            commands TEXT NOT NULL,
            PRIMARY KEY (session_id, revision),
            UNIQUE (session_id, idempotency_key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS session_events (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            actor TEXT NOT NULL,
            at TEXT NOT NULL,
            holder_label TEXT,
            holder_user_agent TEXT,
            holder_ip TEXT
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_session_events_session_at
            ON session_events (session_id, at)
        """,
        """
        CREATE TABLE IF NOT EXISTS drafts (
            document_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL UNIQUE,
            version_id TEXT,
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
        """
        CREATE TABLE IF NOT EXISTS site_routes (
            id TEXT PRIMARY KEY,
            purpose TEXT NOT NULL,
            locale TEXT NOT NULL,
            route TEXT,
            document_id TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_by TEXT,
            updated_at TEXT,
            UNIQUE (purpose, locale)
        )
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ix_site_routes_locale_route
            ON site_routes (locale, route) WHERE route IS NOT NULL
        """,
        """
        CREATE TABLE IF NOT EXISTS accessibility_acks (
            document_id TEXT NOT NULL,
            version_id TEXT NOT NULL,
            code TEXT NOT NULL,
            actor TEXT NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (version_id, code, actor)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS copilot_sessions (
            id TEXT PRIMARY KEY,
            document_id TEXT,
            created_by TEXT NOT NULL,
            title TEXT,
            context_summary TEXT,
            summarized_through TEXT,
            revision INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            archived_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS copilot_messages (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            role TEXT NOT NULL,
            parts TEXT NOT NULL,
            model TEXT,
            provider_request_id TEXT,
            token_count INTEGER,
            interrupted INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE (session_id, seq)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS copilot_turns (
            turn_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            owner TEXT NOT NULL,
            state TEXT NOT NULL,
            started_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            lease_expires_at TEXT NOT NULL,
            last_seq INTEGER NOT NULL DEFAULT 0
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS copilot_turn_events (
            turn_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            event TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (turn_id, seq)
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
        """Apply the test-only model adaptation."""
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
