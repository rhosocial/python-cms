# src/rhosocial/cms/models/impl/postgres/queries/suggestions.py
"""Named queries for suggestions.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..suggestions import (
    SuggestionsTable,
)


def suggestions_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.suggestions`` table."""
    return SuggestionsTable.create_table(dialect)


def ix_suggestions_document_status(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_suggestions_document_status`` index."""
    return SuggestionsTable.ix_suggestions_document_status(dialect)


def ix_suggestions_base_version(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_suggestions_base_version`` index."""
    return SuggestionsTable.ix_suggestions_base_version(dialect)
