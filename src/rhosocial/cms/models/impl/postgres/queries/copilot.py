# src/rhosocial/cms/models/impl/postgres/queries/copilot.py
"""Named queries for copilot_sessions, copilot_messages, copilot_turns, copilot_turn_events.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..copilot_sessions import (
    CopilotMessagesTable,
    CopilotSessionsTable,
)
from ..copilot_turns import (
    CopilotTurnEventsTable,
    CopilotTurnsTable,
)


def copilot_sessions_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.copilot_sessions`` table."""
    return CopilotSessionsTable.create_table(dialect)


def ix_copilot_sessions_owner_updated(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_copilot_sessions_owner_updated`` index."""
    return CopilotSessionsTable.ix_copilot_sessions_owner_updated(dialect)


def ix_copilot_sessions_document(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_copilot_sessions_document`` index."""
    return CopilotSessionsTable.ix_copilot_sessions_document(dialect)


def copilot_messages_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.copilot_messages`` table."""
    return CopilotMessagesTable.create_table(dialect)


def ux_copilot_messages_session_seq(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_copilot_messages_session_seq`` index."""
    return CopilotMessagesTable.ux_copilot_messages_session_seq(dialect)


def ix_copilot_messages_session_created(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_copilot_messages_session_created`` index."""
    return CopilotMessagesTable.ix_copilot_messages_session_created(dialect)


def copilot_turns_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.copilot_turns`` table."""
    return CopilotTurnsTable.create_table(dialect)


def ix_copilot_turns_session(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_copilot_turns_session`` index."""
    return CopilotTurnsTable.ix_copilot_turns_session(dialect)


def ix_copilot_turns_lease(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_copilot_turns_lease`` index."""
    return CopilotTurnsTable.ix_copilot_turns_lease(dialect)


def copilot_turn_events_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.copilot_turn_events`` table."""
    return CopilotTurnEventsTable.create_table(dialect)
