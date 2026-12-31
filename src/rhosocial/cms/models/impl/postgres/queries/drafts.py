# src/rhosocial/cms/models/impl/postgres/queries/drafts.py
"""Named queries for drafts.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..drafts import (
    DraftsTable,
)


def drafts_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.drafts`` table."""
    return DraftsTable.create_table(dialect)


def ix_drafts_updated_at(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_drafts_updated_at`` index."""
    return DraftsTable.ix_drafts_updated_at(dialect)
