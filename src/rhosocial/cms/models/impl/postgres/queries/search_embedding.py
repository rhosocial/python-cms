# src/rhosocial/cms/models/impl/postgres/queries/search_embedding.py
"""Named queries for search_embedding, search_embedding_job.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..search_embedding import (
    SearchEmbeddingDdl,
    SearchEmbeddingJobTable,
    SearchEmbeddingTable,
)


def search_embedding_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.search_embedding`` table."""
    return SearchEmbeddingTable.create_table(dialect)


def ux_search_embedding_target(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_search_embedding_target`` index."""
    return SearchEmbeddingTable.ux_search_embedding_target(dialect)


def ix_search_embedding_document(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_search_embedding_document`` index."""
    return SearchEmbeddingTable.ix_search_embedding_document(dialect)


def search_embedding_hnsw_index(dialect: PostgresDialect) -> CreateIndexStatement:
    """The adopted cosine HNSW index over the dimensioned vector column."""
    return SearchEmbeddingDdl.hnsw_index(dialect)


def search_embedding_job_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.search_embedding_job`` table."""
    return SearchEmbeddingJobTable.create_table(dialect)


def ux_search_embedding_job_target(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_search_embedding_job_target`` index."""
    return SearchEmbeddingJobTable.ux_search_embedding_job_target(dialect)


def ix_search_embedding_job_pending(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_search_embedding_job_pending`` index."""
    return SearchEmbeddingJobTable.ix_search_embedding_job_pending(dialect)
