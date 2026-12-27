# src/rhosocial/cms/schema/queries/document_search.py
"""Named queries for document_search.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect
from rhosocial.activerecord.backend.impl.postgres.expression.statements.ddl import (
    PostgresCreateExtensionStatement,
    PostgresCreateFunctionDdlStatement,
    PostgresCreateIndexExpression,
    PostgresDropTriggerStatement,
)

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


def pgroonga_extension(dialect: PostgresDialect) -> PostgresCreateExtensionStatement:
    """The ``pgroonga`` extension the tokenising index needs."""
    return SearchDdl.pgroonga_extension(dialect)


def pgroonga_document_search(dialect: PostgresDialect) -> PostgresCreateIndexExpression:
    """The ``pgroonga_document_search`` tokenising index."""
    return DocumentSearchTable.pgroonga_document_search(dialect)


def search_lang(
    dialect: PostgresDialect,
    schema: str,
) -> PostgresCreateFunctionDdlStatement:
    """The ``search_lang(locale)`` text-search configuration function."""
    return SearchDdl.search_lang(dialect, schema)


def search_cjk(
    dialect: PostgresDialect,
    schema: str,
) -> PostgresCreateFunctionDdlStatement:
    """The ``search_cjk(text)`` character-bigram function."""
    return SearchDdl.search_cjk(dialect, schema)


def search_cjk_query(
    dialect: PostgresDialect,
    schema: str,
) -> PostgresCreateFunctionDdlStatement:
    """The ``search_cjk_query(text)`` bigram query function."""
    return SearchDdl.search_cjk_query(dialect, schema)


def search_text(
    dialect: PostgresDialect,
    schema: str,
) -> PostgresCreateFunctionDdlStatement:
    """The ``search_text(blocks)`` block-tree extraction function."""
    return SearchDdl.search_text(dialect, schema)


def document_search_trigger_drop(dialect: PostgresDialect) -> PostgresDropTriggerStatement:
    """Removes the pre-normalization projection trigger, if it exists."""
    return SearchDdl.trigger_drop(dialect)


def pg_trgm_extension(dialect: PostgresDialect) -> PostgresCreateExtensionStatement:
    """The fuzzy-matching extension the two trigram indexes need."""
    return SearchDdl.trigram_extension(dialect)


def gin_documents_title_trgm(dialect: PostgresDialect) -> PostgresCreateIndexExpression:
    """The trigram index over ``lower(documents.title)``."""
    return SearchDdl.gin_documents_title_trgm(dialect)


def gin_tags_name_trgm(dialect: PostgresDialect) -> PostgresCreateIndexExpression:
    """The trigram index over ``lower(tags.name)``."""
    return SearchDdl.gin_tags_name_trgm(dialect)
