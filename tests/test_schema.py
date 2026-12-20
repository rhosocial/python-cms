# tests/test_schema.py
"""DDL assembly: every statement is cms-qualified, ordered and idempotent.

No database is involved: a PostgreSQL dialect renders the statements, which is
exactly the contract this package owns. Whether the server accepts them is the
integration suite's job, not this one's.
"""

from __future__ import annotations

import pytest
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from rhosocial.cms.schema import CmsSchema
from rhosocial.cms.tables import ALL_TABLES, DROP_ORDER


@pytest.fixture
def dialect() -> PostgresDialect:
    """A version-pinned PostgreSQL dialect; no connection is opened."""
    return PostgresDialect(version=(18, 0, 0))


def sql_of(dialect: PostgresDialect) -> tuple[str, ...]:
    """The rendered CREATE statements, parameters dropped (all are inline)."""
    return tuple(sql for sql, _ in CmsSchema.create_statements(dialect))


class TestCreateStatements:
    """The CREATE half of the assembly."""

    def test_schema_comes_first(self, dialect: PostgresDialect) -> None:
        statements = sql_of(dialect)
        assert statements[0] == 'CREATE SCHEMA IF NOT EXISTS "cms"'

    def test_every_table_is_schema_qualified_and_idempotent(self, dialect: PostgresDialect) -> None:
        tables = [sql for sql in sql_of(dialect) if sql.startswith("CREATE TABLE")]
        assert len(tables) == len(ALL_TABLES)
        for name in ALL_TABLES:
            prefix = f'CREATE TABLE IF NOT EXISTS "cms"."{name}" ('
            matching = [sql for sql in tables if sql.startswith(prefix)]
            assert len(matching) == 1, name

    def test_documents_declares_its_columns(self, dialect: PostgresDialect) -> None:
        sql = next(s for s in sql_of(dialect) if '"cms"."documents"' in s and "TABLE" in s)
        assert '"id" UUID PRIMARY KEY' in sql
        assert '"slug" VARCHAR(200) NOT NULL' in sql
        assert '"locale" VARCHAR(35) NOT NULL' in sql
        assert "\"status\" VARCHAR(20) NOT NULL DEFAULT 'draft'" in sql
        assert "\"tags\" JSONB NOT NULL DEFAULT '[]'" in sql
        assert '"revision" BIGINT NOT NULL DEFAULT 0 CHECK ("revision" >= 0)' in sql
        assert '"deleted_at" TIMESTAMP WITH TIME ZONE' in sql

    def test_versions_cascade_from_documents(self, dialect: PostgresDialect) -> None:
        sql = next(s for s in sql_of(dialect) if '"cms"."document_versions"' in s)
        assert 'REFERENCES "cms"."documents"("id") ON DELETE CASCADE' in sql
        assert '"blocks" JSONB NOT NULL' in sql
        assert '"version_no" INTEGER NOT NULL CHECK ("version_no" >= 1)' in sql

    def test_suggestions_reference_document_and_base_version(
        self, dialect: PostgresDialect
    ) -> None:
        sql = next(s for s in sql_of(dialect) if '"cms"."suggestions"' in s)
        assert 'REFERENCES "cms"."documents"("id") ON DELETE CASCADE' in sql
        assert 'REFERENCES "cms"."document_versions"("id") ON DELETE RESTRICT' in sql
        assert '"proposed_blocks" JSONB NOT NULL' in sql

    def test_slug_unique_only_among_live_rows(self, dialect: PostgresDialect) -> None:
        sql = next(s for s in sql_of(dialect) if "ux_documents_slug_locale" in s)
        assert sql.startswith('CREATE UNIQUE INDEX IF NOT EXISTS "ux_documents_slug_locale"')
        assert 'ON "cms"."documents" ("slug", "locale")' in sql
        assert 'WHERE "deleted_at" IS NULL' in sql

    def test_version_numbers_are_unique_per_document(self, dialect: PostgresDialect) -> None:
        sql = next(s for s in sql_of(dialect) if "ux_document_versions_document_no" in s)
        assert "UNIQUE" in sql
        assert '("document_id", "version_no")' in sql

    def test_every_index_is_schema_qualified(self, dialect: PostgresDialect) -> None:
        indexes = [sql for sql in sql_of(dialect) if sql.startswith("CREATE INDEX")]
        uniques = [sql for sql in sql_of(dialect) if sql.startswith("CREATE UNIQUE INDEX")]
        assert indexes and uniques
        for sql in (*indexes, *uniques):
            assert 'ON "cms".' in sql


class TestDropStatements:
    """The DROP half of the assembly."""

    def test_children_are_dropped_before_parents(self, dialect: PostgresDialect) -> None:
        statements = tuple(sql for sql, _ in CmsSchema.drop_statements(dialect))
        assert statements == tuple(f'DROP TABLE IF EXISTS "cms"."{name}"' for name in DROP_ORDER)
        assert statements.index('DROP TABLE IF EXISTS "cms"."suggestions"') < statements.index(
            'DROP TABLE IF EXISTS "cms"."document_versions"'
        )
        assert statements.index(
            'DROP TABLE IF EXISTS "cms"."document_versions"'
        ) < statements.index('DROP TABLE IF EXISTS "cms"."documents"')

    def test_the_schema_itself_is_never_dropped(self, dialect: PostgresDialect) -> None:
        statements = tuple(sql for sql, _ in CmsSchema.drop_statements(dialect))
        assert all("SCHEMA" not in sql for sql in statements)
