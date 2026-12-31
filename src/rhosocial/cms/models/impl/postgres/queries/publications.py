# src/rhosocial/cms/models/impl/postgres/queries/publications.py
"""Named queries for publications.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..publications import (
    PublicationsTable,
)


def publications_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.publications`` table."""
    return PublicationsTable.create_table(dialect)


def ux_publications_document_channel_active(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_publications_document_channel_active`` index."""
    return PublicationsTable.ux_publications_document_channel_active(dialect)


def ix_publications_version(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_publications_version`` index."""
    return PublicationsTable.ix_publications_version(dialect)


def ix_publications_document_published(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_publications_document_published`` index."""
    return PublicationsTable.ix_publications_document_published(dialect)
