# src/rhosocial/cms/models/impl/postgres/queries/documents.py
"""Named queries for documents, document_versions.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..document_versions import DocumentVersionsTable
from ..documents import DocumentsTable


def documents_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.documents`` table."""
    return DocumentsTable.create_table(dialect)


def ux_documents_slug_locale(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_documents_slug_locale`` index."""
    return DocumentsTable.ux_documents_slug_locale(dialect)


def ix_documents_translation_group(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_documents_translation_group`` index."""
    return DocumentsTable.ix_documents_translation_group(dialect)


def ix_documents_status(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_documents_status`` index."""
    return DocumentsTable.ix_documents_status(dialect)


def ix_documents_collection(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_documents_collection`` index."""
    return DocumentsTable.ix_documents_collection(dialect)


def document_versions_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.document_versions`` table."""
    return DocumentVersionsTable.create_table(dialect)


def ux_document_versions_document_no(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_document_versions_document_no`` index."""
    return DocumentVersionsTable.ux_document_versions_document_no(dialect)
