# src/rhosocial/cms/models/impl/postgres/copilot_sessions.py
"""DDL of the copilot conversation tables.

``copilot_sessions`` is the thread's owner row: one conversation, optionally
bound to one document, carrying the compressed summary and the optimistic-lock
``revision``. ``copilot_messages`` is append-only, and ``(session_id, seq)`` is
unique -- that index is what makes the server-assigned order gapless and what
turns two racing appends into one winner plus one constraint violation.

Both foreign keys cascade: a deleted document takes its sessions with it, and a
deleted session takes its whole thread.

The table and index names are declared here because this slice is self-contained;
:mod:`rhosocial.cms.tables` is their eventual home and the row models import
them from this module until they move.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    BigIntType,
    BooleanType,
    IntegerType,
    JsonBType,
    TextType,
    TimestampTzType,
    UUIDType,
    VarCharType,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ....tables import (
    COPILOT_MESSAGES,
    COPILOT_SESSIONS,
    DOCUMENTS,
    IX_COPILOT_MESSAGES_SESSION_CREATED,
    IX_COPILOT_SESSIONS_DOCUMENT,
    IX_COPILOT_SESSIONS_OWNER_UPDATED,
    UX_COPILOT_MESSAGES_SESSION_SEQ,
)
from .ddl import TableDdl


class CopilotSessionsTable(TableDdl):
    """The ``copilot_sessions`` table and its indexes."""

    NAME = COPILOT_SESSIONS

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
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(dialect, "created_by", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "title", VarCharType(dialect, 200)),
                cls.column(dialect, "context_summary", TextType(dialect)),
                cls.column(dialect, "summarized_through", UUIDType(dialect)),
                cls.column(
                    dialect,
                    "revision",
                    BigIntType(dialect),
                    not_null=True,
                    default=0,
                    check=cls.at_least(dialect, "revision", 0),
                ),
                cls.column(dialect, "created_at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "updated_at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "archived_at", TimestampTzType(dialect)),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (
            cls.ix_copilot_sessions_owner_updated(dialect),
            cls.ix_copilot_sessions_document(dialect),
        )

    @classmethod
    def ix_copilot_sessions_owner_updated(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_copilot_sessions_owner_updated`` index."""
        return cls.index(
            dialect, IX_COPILOT_SESSIONS_OWNER_UPDATED, cls.NAME, ["created_by", "updated_at"]
        )

    @classmethod
    def ix_copilot_sessions_document(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_copilot_sessions_document`` index."""
        return cls.index(dialect, IX_COPILOT_SESSIONS_DOCUMENT, cls.NAME, ["document_id"])


class CopilotMessagesTable(TableDdl):
    """The ``copilot_messages`` table and its indexes."""

    NAME = COPILOT_MESSAGES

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
                    references=(COPILOT_SESSIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(
                    dialect,
                    "seq",
                    IntegerType(dialect),
                    not_null=True,
                    check=cls.at_least(dialect, "seq", 1),
                ),
                cls.column(dialect, "role", VarCharType(dialect, 20), not_null=True),
                cls.column(dialect, "parts", JsonBType(dialect), not_null=True),
                cls.column(dialect, "model", VarCharType(dialect, 100)),
                cls.column(dialect, "provider_request_id", VarCharType(dialect, 100)),
                cls.column(
                    dialect,
                    "token_count",
                    IntegerType(dialect),
                    check=cls.at_least(dialect, "token_count", 0),
                ),
                cls.column(
                    dialect,
                    "interrupted",
                    BooleanType(dialect),
                    not_null=True,
                    default=False,
                ),
                cls.column(dialect, "created_at", TimestampTzType(dialect), not_null=True),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (
            cls.ux_copilot_messages_session_seq(dialect),
            cls.ix_copilot_messages_session_created(dialect),
        )

    @classmethod
    def ux_copilot_messages_session_seq(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ux_copilot_messages_session_seq`` index."""
        return cls.index(
            dialect, UX_COPILOT_MESSAGES_SESSION_SEQ, cls.NAME, ["session_id", "seq"], unique=True
        )

    @classmethod
    def ix_copilot_messages_session_created(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_copilot_messages_session_created`` index."""
        return cls.index(
            dialect, IX_COPILOT_MESSAGES_SESSION_CREATED, cls.NAME, ["session_id", "created_at"]
        )
