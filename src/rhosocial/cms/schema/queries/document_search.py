# src/rhosocial/cms/schema/queries/document_search.py
"""Named queries for document_search.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
    RawSQL,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ...tables import SCHEMA
from ..document_search import (
    DocumentSearchTable,
    SearchDdl,
)


def document_search_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.document_search`` table."""
    return DocumentSearchTable.create_table(dialect)


def ix_document_search_document(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_document_search_document`` index."""
    return DocumentSearchTable.ix_document_search_document(dialect)


def gin_document_search_tsv(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``gin_document_search_tsv`` index."""
    return DocumentSearchTable.gin_document_search_tsv(dialect)


def gin_document_search_cjk(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``gin_document_search_cjk`` index."""
    return DocumentSearchTable.gin_document_search_cjk(dialect)


def search_lang(dialect: PostgresDialect, schema: str = SCHEMA) -> RawSQL:
    """The ``search_lang(locale)`` text-search configuration function."""
    return RawSQL(dialect, SearchDdl.statement_text(SearchDdl.SEARCH_LANG, schema))


def search_cjk(dialect: PostgresDialect, schema: str = SCHEMA) -> RawSQL:
    """The ``search_cjk(text)`` character-bigram function."""
    return RawSQL(dialect, SearchDdl.statement_text(SearchDdl.SEARCH_CJK, schema))


def search_cjk_query(dialect: PostgresDialect, schema: str = SCHEMA) -> RawSQL:
    """The ``search_cjk_query(text)`` bigram query function."""
    return RawSQL(dialect, SearchDdl.statement_text(SearchDdl.SEARCH_CJK_QUERY, schema))


def search_text(dialect: PostgresDialect, schema: str = SCHEMA) -> RawSQL:
    """The ``search_text(blocks)`` block-tree extraction function."""
    return RawSQL(dialect, SearchDdl.statement_text(SearchDdl.SEARCH_TEXT, schema))


def document_search_trigger_drop(dialect: PostgresDialect) -> RawSQL:
    """Removes the pre-normalization projection trigger, if it exists."""
    return RawSQL(dialect, SearchDdl.statement_text(SearchDdl.TRIGGER_DROP))


def trigram_indexes(dialect: PostgresDialect) -> RawSQL:
    """The trigram indexes, created only when pg_trgm is installed."""
    return RawSQL(dialect, SearchDdl.statement_text(SearchDdl.TRIGRAM_INDEXES))
