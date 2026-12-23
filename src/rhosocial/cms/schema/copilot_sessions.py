# src/rhosocial/cms/schema/copilot_sessions.py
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

from ..tables import (
    COPILOT_MESSAGES,
    COPILOT_SESSIONS,
    DOCUMENTS,
    IX_COPILOT_MESSAGES_SESSION_CREATED,
    IX_COPILOT_SESSIONS_DOCUMENT,
    IX_COPILOT_SESSIONS_OWNER_UPDATED,
    UX_COPILOT_MESSAGES_SESSION_SEQ,
)
from ._ddl import CmsDdl, TableDdl


class CopilotSessionsTable(TableDdl):
    """The ``copilot_sessions`` table and its indexes."""

    NAME = COPILOT_SESSIONS

    @classmethod
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        dialect = ddl.dialect
        return ddl.create_table(
            cls.NAME,
            [
                ddl.column("id", UUIDType(dialect), primary_key=True),
                ddl.column(
                    "document_id",
                    UUIDType(dialect),
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                ddl.column("created_by", VarCharType(dialect, 255), not_null=True),
                ddl.column("title", VarCharType(dialect, 200)),
                ddl.column("context_summary", TextType(dialect)),
                ddl.column("summarized_through", UUIDType(dialect)),
                ddl.column(
                    "revision",
                    BigIntType(dialect),
                    not_null=True,
                    default=0,
                    check=ddl.at_least("revision", 0),
                ),
                ddl.column("created_at", TimestampTzType(dialect), not_null=True),
                ddl.column("updated_at", TimestampTzType(dialect), not_null=True),
                ddl.column("archived_at", TimestampTzType(dialect)),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (
            ddl.index(
                IX_COPILOT_SESSIONS_OWNER_UPDATED,
                cls.NAME,
                ["created_by", "updated_at"],
            ),
            ddl.index(IX_COPILOT_SESSIONS_DOCUMENT, cls.NAME, ["document_id"]),
        )


class CopilotMessagesTable(TableDdl):
    """The ``copilot_messages`` table and its indexes."""

    NAME = COPILOT_MESSAGES

    @classmethod
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        dialect = ddl.dialect
        return ddl.create_table(
            cls.NAME,
            [
                ddl.column("id", UUIDType(dialect), primary_key=True),
                ddl.column(
                    "session_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(COPILOT_SESSIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                ddl.column(
                    "seq",
                    IntegerType(dialect),
                    not_null=True,
                    check=ddl.at_least("seq", 1),
                ),
                ddl.column("role", VarCharType(dialect, 20), not_null=True),
                ddl.column("parts", JsonBType(dialect), not_null=True),
                ddl.column("model", VarCharType(dialect, 100)),
                ddl.column("provider_request_id", VarCharType(dialect, 100)),
                ddl.column(
                    "token_count",
                    IntegerType(dialect),
                    check=ddl.at_least("token_count", 0),
                ),
                ddl.column(
                    "interrupted",
                    BooleanType(dialect),
                    not_null=True,
                    default=False,
                ),
                ddl.column("created_at", TimestampTzType(dialect), not_null=True),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (
            ddl.index(
                UX_COPILOT_MESSAGES_SESSION_SEQ,
                cls.NAME,
                ["session_id", "seq"],
                unique=True,
            ),
            ddl.index(
                IX_COPILOT_MESSAGES_SESSION_CREATED,
                cls.NAME,
                ["session_id", "created_at"],
            ),
        )
