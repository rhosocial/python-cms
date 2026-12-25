# tests/test_schema.py
"""DDL assembly: unqualified statements, ordered and idempotent.

No database is involved: a PostgreSQL dialect renders the statements, which is
exactly the contract this package owns. Whether the server accepts them is the
integration suite's job, not this one's. The schema is a caller argument, so
the tests use one that is deliberately not the ``cms`` default: a statement
that embedded the module constant would fail here.
"""

from __future__ import annotations

import pytest
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from rhosocial.cms.schema import CmsSchema
from rhosocial.cms.tables import ALL_TABLES, DROP_ORDER, IDENTITY_TABLES

#: Deliberately not ``tables.SCHEMA``: proves the DDL uses its argument.
DEPLOYED_SCHEMA = "tenant_cms"

#: The identity tables were created first, so they are dropped after the content.
IDENTITY_DROP_ORDER = ("local_tokens", "password_auths", "users")


@pytest.fixture
def dialect() -> PostgresDialect:
    """A version-pinned PostgreSQL dialect; no connection is opened."""
    return PostgresDialect(version=(18, 0, 0))


def sql_of(dialect: PostgresDialect, schema: str = DEPLOYED_SCHEMA) -> tuple[str, ...]:
    """The rendered CREATE statements, parameters dropped (all are inline)."""
    return tuple(sql for sql, _ in CmsSchema.create_statements(dialect, schema))


def table_sql(dialect: PostgresDialect, table: str) -> str:
    prefix = f'CREATE TABLE IF NOT EXISTS "{table}" ('
    return next(sql for sql in sql_of(dialect) if sql.startswith(prefix))


class TestCreateStatements:
    """The CREATE half of the assembly."""

    def test_the_given_schema_is_created_first(self, dialect: PostgresDialect) -> None:
        statements = sql_of(dialect)
        assert statements[0] == f'CREATE SCHEMA IF NOT EXISTS "{DEPLOYED_SCHEMA}"'

    def test_no_statement_embeds_the_module_constant(self, dialect: PostgresDialect) -> None:
        assert all('"cms"' not in sql for sql in sql_of(dialect))

    def test_every_table_is_unqualified_and_idempotent(self, dialect: PostgresDialect) -> None:
        tables = [sql for sql in sql_of(dialect) if sql.startswith("CREATE TABLE")]
        expected = (*ALL_TABLES, *IDENTITY_TABLES)
        assert len(tables) == len(expected)
        for name in expected:
            prefix = f'CREATE TABLE IF NOT EXISTS "{name}" ('
            matching = [sql for sql in tables if sql.startswith(prefix)]
            assert len(matching) == 1, name

    def test_the_standalone_identity_tables_are_in_the_same_plan(
        self, dialect: PostgresDialect
    ) -> None:
        """``users`` and its dependants are the library's DDL, not a second copy."""
        users = table_sql(dialect, "users")
        assert '"id" SERIAL PRIMARY KEY' in users
        assert '"session_epoch" INTEGER DEFAULT 0 NOT NULL' in users
        for name in ("password_auths", "local_tokens"):
            sql = table_sql(dialect, name)
            assert 'REFERENCES "users"("id") ON DELETE CASCADE' in sql
        token_index = next(s for s in sql_of(dialect) if "idx_local_tokens_user" in s)
        assert token_index.startswith('CREATE INDEX IF NOT EXISTS "idx_local_tokens_user"')
        assert 'ON "local_tokens" ("user_id")' in token_index

    def test_no_table_is_created_in_the_public_schema(self, dialect: PostgresDialect) -> None:
        """An unqualified table follows the connection schema, never ``public``."""
        tables = [sql for sql in sql_of(dialect) if sql.startswith("CREATE TABLE")]
        assert all('"public".' not in sql for sql in tables)

    def test_documents_declares_its_columns(self, dialect: PostgresDialect) -> None:
        sql = table_sql(dialect, "documents")
        assert '"id" UUID PRIMARY KEY' in sql
        assert '"slug" VARCHAR(200) NOT NULL' in sql
        assert '"locale" VARCHAR(35) NOT NULL' in sql
        assert "\"status\" VARCHAR(20) NOT NULL DEFAULT 'draft'" in sql
        assert "\"tags\" JSONB NOT NULL DEFAULT '[]'" in sql
        assert '"revision" BIGINT NOT NULL DEFAULT 0 CHECK ("revision" >= 0)' in sql
        assert '"deleted_at" TIMESTAMP WITH TIME ZONE' in sql

    def test_versions_cascade_from_documents(self, dialect: PostgresDialect) -> None:
        sql = table_sql(dialect, "document_versions")
        assert 'REFERENCES "documents"("id") ON DELETE CASCADE' in sql
        assert '"blocks" JSONB NOT NULL' in sql
        assert '"version_no" INTEGER NOT NULL CHECK ("version_no" >= 1)' in sql

    def test_suggestions_reference_document_and_base_version(
        self, dialect: PostgresDialect
    ) -> None:
        sql = table_sql(dialect, "suggestions")
        assert 'REFERENCES "documents"("id") ON DELETE CASCADE' in sql
        assert 'REFERENCES "document_versions"("id") ON DELETE RESTRICT' in sql
        assert '"proposed_blocks" JSONB NOT NULL' in sql

    def test_slug_unique_only_among_live_rows(self, dialect: PostgresDialect) -> None:
        sql = next(s for s in sql_of(dialect) if "ux_documents_slug_locale" in s)
        assert sql.startswith('CREATE UNIQUE INDEX IF NOT EXISTS "ux_documents_slug_locale"')
        assert 'ON "documents" ("slug", "locale")' in sql
        assert 'WHERE "deleted_at" IS NULL' in sql

    def test_version_numbers_are_unique_per_document(self, dialect: PostgresDialect) -> None:
        sql = next(s for s in sql_of(dialect) if "ux_document_versions_document_no" in s)
        assert "UNIQUE" in sql
        assert '("document_id", "version_no")' in sql

    def test_every_index_is_unqualified(self, dialect: PostgresDialect) -> None:
        indexes = [sql for sql in sql_of(dialect) if sql.startswith("CREATE INDEX")]
        uniques = [sql for sql in sql_of(dialect) if sql.startswith("CREATE UNIQUE INDEX")]
        assert indexes and uniques
        for sql in (*indexes, *uniques):
            assert 'ON "' in sql
            assert f'ON "{DEPLOYED_SCHEMA}".' not in sql


class TestDropStatements:
    """The DROP half of the assembly."""

    def test_children_are_dropped_before_parents(self, dialect: PostgresDialect) -> None:
        statements = tuple(sql for sql, _ in CmsSchema.drop_statements(dialect))
        expected = tuple(f'DROP TABLE IF EXISTS "{name}"' for name in DROP_ORDER) + tuple(
            f'DROP TABLE IF EXISTS "{name}"' for name in IDENTITY_DROP_ORDER
        )
        assert statements == expected
        assert statements.index('DROP TABLE IF EXISTS "suggestions"') < statements.index(
            'DROP TABLE IF EXISTS "document_versions"'
        )
        assert statements.index('DROP TABLE IF EXISTS "document_versions"') < statements.index(
            'DROP TABLE IF EXISTS "documents"'
        )
        assert statements.index('DROP TABLE IF EXISTS "local_tokens"') < statements.index(
            'DROP TABLE IF EXISTS "password_auths"'
        )
        assert statements.index('DROP TABLE IF EXISTS "password_auths"') < statements.index(
            'DROP TABLE IF EXISTS "users"'
        )

    def test_the_schema_itself_is_never_dropped(self, dialect: PostgresDialect) -> None:
        statements = tuple(sql for sql, _ in CmsSchema.drop_statements(dialect))
        assert all("SCHEMA" not in sql for sql in statements)
