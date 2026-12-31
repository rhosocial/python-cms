# src/rhosocial/cms/models/impl/postgres/queries/accessibility.py
"""Named queries for accessibility_acks.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..accessibility_acks import (
    AccessibilityAcksTable,
)


def accessibility_acks_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.accessibility_acks`` table."""
    return AccessibilityAcksTable.create_table(dialect)


def ix_accessibility_acks_document(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_accessibility_acks_document`` index."""
    return AccessibilityAcksTable.ix_accessibility_acks_document(dialect)
