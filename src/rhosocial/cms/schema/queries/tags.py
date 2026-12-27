# src/rhosocial/cms/schema/queries/tags.py
"""Named queries for tags, document_tags.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..document_tags import DocumentTagsTable
from ..tags import TagsTable


def tags_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.tags`` table."""
    return TagsTable.create_table(dialect)


def ux_tags_normalized_name(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_tags_normalized_name`` index."""
    return TagsTable.ux_tags_normalized_name(dialect)


def ux_tags_slug(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_tags_slug`` index."""
    return TagsTable.ux_tags_slug(dialect)


def document_tags_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.document_tags`` table."""
    return DocumentTagsTable.create_table(dialect)


def ix_document_tags_tag(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_document_tags_tag`` index."""
    return DocumentTagsTable.ix_document_tags_tag(dialect)


def ux_document_tags_primary(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_document_tags_primary`` index."""
    return DocumentTagsTable.ux_document_tags_primary(dialect)
