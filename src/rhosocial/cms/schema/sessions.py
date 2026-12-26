# src/rhosocial/cms/schema/sessions.py
"""DDL of the editing session, its change log and its event timeline.

``editing_sessions`` records which version is being edited and who currently
holds the session. A partial unique index on ``document_id`` where
``status = 'open'`` allows exactly one live editing session per document: a
second concurrent "begin" fails in the database instead of creating two
divergent working copies. The change log and the event timeline are children
of the session and are dropped with it.

``draft_changes`` is append-only and bounded by the service (entry count, never
age); ``session_events`` is the small audit trail of begin/takeover/commit/
discard/stale transitions.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    BigIntType,
    JsonBType,
    TimestampTzType,
    UUIDType,
    VarCharType,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..tables import (
    DOCUMENT_VERSIONS,
    DOCUMENTS,
    DRAFT_CHANGES,
    EDITING_SESSIONS,
    IX_EDITING_SESSIONS_DOCUMENT_STATUS,
    IX_SESSION_EVENTS_SESSION_AT,
    SESSION_EVENTS,
    UX_EDITING_SESSIONS_OPEN_DOCUMENT,
)
from ._ddl import TableDdl


class EditingSessionsTable(TableDdl):
    """The ``cms.editing_sessions`` table and its indexes."""

    NAME = EDITING_SESSIONS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(dialect, "id", UUIDType(dialect), primary_key=True),
                cls.column(
                    dialect,
                    "document_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(
                    dialect,
                    "base_version_id",
                    UUIDType(dialect),
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.SET_NULL,
                ),
                cls.column(dialect, "status", VarCharType(dialect, 16), not_null=True),
                cls.column(dialect, "created_by", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "created_at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "updated_at", TimestampTzType(dialect), not_null=True),
                cls.column(
                    dialect,
                    "committed_version_id",
                    UUIDType(dialect),
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.SET_NULL,
                ),
                cls.column(dialect, "holder_secret_hash", VarCharType(dialect, 128), not_null=True),
                cls.column(dialect, "holder_label", VarCharType(dialect, 80)),
                cls.column(dialect, "holder_user_agent", VarCharType(dialect, 500)),
                cls.column(dialect, "holder_ip", VarCharType(dialect, 64)),
                cls.column(dialect, "holder_seen_at", TimestampTzType(dialect), not_null=True),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (
            cls.ux_editing_sessions_open_document(dialect),
            cls.ix_editing_sessions_document_status(dialect),
        )

    @classmethod
    def ux_editing_sessions_open_document(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """Only one open editing session per document, enforced by the database."""
        return cls.index(
            dialect,
            UX_EDITING_SESSIONS_OPEN_DOCUMENT,
            cls.NAME,
            ["document_id"],
            unique=True,
            where=cls.equals(dialect, "status", "open"),
        )

    @classmethod
    def ix_editing_sessions_document_status(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_editing_sessions_document_status`` index."""
        return cls.index(
            dialect,
            IX_EDITING_SESSIONS_DOCUMENT_STATUS,
            cls.NAME,
            ["document_id", "status", "updated_at"],
        )


class DraftChangesTable(TableDdl):
    """The ``cms.draft_changes`` table: one append-only row per working-copy change."""

    NAME = DRAFT_CHANGES

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(
                    dialect,
                    "session_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(EDITING_SESSIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(dialect, "revision", BigIntType(dialect), not_null=True),
                cls.column(dialect, "idempotency_key", VarCharType(dialect, 64), not_null=True),
                cls.column(dialect, "actor", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "commands", JsonBType(dialect), not_null=True),
            ],
            table_constraints=[
                cls.primary_key(dialect, "session_id", "revision"),
                cls.unique(dialect, "session_id", "idempotency_key"),
            ],
        )


class SessionEventsTable(TableDdl):
    """The ``cms.session_events`` table: begin/takeover/commit/discard/stale."""

    NAME = SESSION_EVENTS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(dialect, "id", UUIDType(dialect), primary_key=True),
                cls.column(
                    dialect,
                    "session_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(EDITING_SESSIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(dialect, "kind", VarCharType(dialect, 16), not_null=True),
                cls.column(dialect, "actor", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "holder_label", VarCharType(dialect, 80)),
                cls.column(dialect, "holder_user_agent", VarCharType(dialect, 500)),
                cls.column(dialect, "holder_ip", VarCharType(dialect, 64)),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (cls.ix_session_events_session_at(dialect),)

    @classmethod
    def ix_session_events_session_at(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_session_events_session_at`` index."""
        return cls.index(dialect, IX_SESSION_EVENTS_SESSION_AT, cls.NAME, ["session_id", "at"])
