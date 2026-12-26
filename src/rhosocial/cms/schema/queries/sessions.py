# src/rhosocial/cms/schema/queries/sessions.py
"""Named queries for editing sessions, their change log and their timeline.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..sessions import DraftChangesTable, EditingSessionsTable, SessionEventsTable


def editing_sessions_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.editing_sessions`` table."""
    return EditingSessionsTable.create_table(dialect)


def ux_editing_sessions_open_document(dialect: PostgresDialect) -> CreateIndexStatement:
    """The one-open-session-per-document partial unique index."""
    return EditingSessionsTable.ux_editing_sessions_open_document(dialect)


def ix_editing_sessions_document_status(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_editing_sessions_document_status`` index."""
    return EditingSessionsTable.ix_editing_sessions_document_status(dialect)


def draft_changes_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.draft_changes`` table."""
    return DraftChangesTable.create_table(dialect)


def session_events_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.session_events`` table."""
    return SessionEventsTable.create_table(dialect)


def ix_session_events_session_at(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_session_events_session_at`` index."""
    return SessionEventsTable.ix_session_events_session_at(dialect)
