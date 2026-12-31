# tests/test_content_schema.py
"""DDL of the content-core tables: unqualified, ordered and well constrained.

No database is involved: a PostgreSQL dialect renders the statements, which is
exactly the contract this package owns. The schema comes from the caller, so
these tests pass one explicitly and expect no schema qualifier in the SQL.
"""

import pytest
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from rhosocial.cms.models.impl.postgres.schema import CmsSchema
from rhosocial.cms.tables import DROP_ORDER

DEPLOYED_SCHEMA = "tenant_cms"


@pytest.fixture
def dialect() -> PostgresDialect:
    """A version-pinned PostgreSQL dialect; no connection is opened."""
    return PostgresDialect(version=(18, 0, 0))


def sql_of(dialect: PostgresDialect) -> tuple[str, ...]:
    return tuple(sql for sql, _ in CmsSchema.create_statements(dialect, DEPLOYED_SCHEMA))


def table_sql(dialect: PostgresDialect, table: str) -> str:
    prefix = f'CREATE TABLE IF NOT EXISTS "{table}" ('
    return next(sql for sql in sql_of(dialect) if sql.startswith(prefix))


def index_sql(dialect: PostgresDialect, name: str) -> str:
    return next(sql for sql in sql_of(dialect) if name in sql)


class TestContentTables:
    """Each new table carries its columns, keys and references."""

    def test_documents_carry_article_metadata_and_visibility(
        self, dialect: PostgresDialect
    ) -> None:
        sql = table_sql(dialect, "documents")
        assert '"collection_id" UUID REFERENCES "collections"("id") ON DELETE SET NULL' in sql
        assert "\"metadata\" JSONB NOT NULL DEFAULT '{}'" in sql
        assert '"metadata_schema_version" INTEGER CHECK ("metadata_schema_version" >= 1)' in sql
        assert '"visibility" JSONB NOT NULL DEFAULT' in sql
        assert '"audience": "private"' in sql

    def test_collections_reference_themselves(self, dialect: PostgresDialect) -> None:
        sql = table_sql(dialect, "collections")
        assert '"parent_id" UUID REFERENCES "collections"("id") ON DELETE RESTRICT' in sql
        assert "\"metadata_schema\" JSONB NOT NULL DEFAULT '{}'" in sql
        assert '"schema_version" INTEGER NOT NULL DEFAULT 1 CHECK ("schema_version" >= 1)' in sql

    def test_collection_slugs_are_unique_among_siblings(self, dialect: PostgresDialect) -> None:
        root = index_sql(dialect, "ux_collections_root_slug")
        assert root.startswith('CREATE UNIQUE INDEX IF NOT EXISTS "ux_collections_root_slug"')
        assert 'ON "collections" ("slug")' in root
        assert 'WHERE "parent_id" IS NULL' in root
        nested = index_sql(dialect, "ux_collections_parent_slug")
        assert '("parent_id", "slug")' in nested
        assert 'WHERE "parent_id" IS NOT NULL' in nested

    def test_tag_names_are_unique_after_folding(self, dialect: PostgresDialect) -> None:
        sql = index_sql(dialect, "ux_tags_normalized_name")
        assert sql.startswith('CREATE UNIQUE INDEX IF NOT EXISTS "ux_tags_normalized_name"')
        assert 'ON "tags" ("normalized_name")' in sql

    def test_document_tags_is_a_unique_membership(self, dialect: PostgresDialect) -> None:
        sql = table_sql(dialect, "document_tags")
        assert '"document_id" UUID NOT NULL REFERENCES "documents"("id") ON DELETE CASCADE' in sql
        assert '"tag_id" UUID NOT NULL REFERENCES "tags"("id") ON DELETE CASCADE' in sql
        assert 'PRIMARY KEY ("document_id", "tag_id")' in sql
        assert "UNIQUE" not in sql
        tag_lookup = index_sql(dialect, "ix_document_tags_tag")
        assert 'ON "document_tags" ("tag_id", "document_id")' in tag_lookup

    def test_drafts_are_keyed_by_document_and_are_not_versions(
        self, dialect: PostgresDialect
    ) -> None:
        sql = table_sql(dialect, "drafts")
        assert (
            '"document_id" UUID PRIMARY KEY REFERENCES "documents"("id") ' "ON DELETE CASCADE"
        ) in sql
        assert (
            '"base_version_id" UUID REFERENCES "document_versions"("id") ' "ON DELETE SET NULL"
        ) in sql
        assert '"blocks" JSONB NOT NULL' in sql
        assert '"revision" BIGINT NOT NULL DEFAULT 0 CHECK ("revision" >= 0)' in sql
        assert '"version_no"' not in sql

    def test_publications_point_at_versions(self, dialect: PostgresDialect) -> None:
        sql = table_sql(dialect, "publications")
        assert '"document_id" UUID NOT NULL REFERENCES "documents"("id") ON DELETE CASCADE' in sql
        assert (
            '"version_id" UUID NOT NULL REFERENCES "document_versions"("id") ' "ON DELETE RESTRICT"
        ) in sql
        assert '"active" BOOLEAN NOT NULL DEFAULT TRUE' in sql

    def test_one_active_publication_per_document_and_channel(
        self, dialect: PostgresDialect
    ) -> None:
        sql = index_sql(dialect, "ux_publications_document_channel_active")
        assert sql.startswith(
            'CREATE UNIQUE INDEX IF NOT EXISTS "ux_publications_document_channel_active"'
        )
        assert 'ON "publications" ("document_id", "channel")' in sql
        assert 'WHERE "active" = TRUE' in sql

    def test_tables_are_created_in_dependency_order(self, dialect: PostgresDialect) -> None:
        statements = sql_of(dialect)

        def position(table: str) -> int:
            prefix = f'CREATE TABLE IF NOT EXISTS "{table}" ('
            return next(i for i, sql in enumerate(statements) if sql.startswith(prefix))

        assert position("collections") < position("documents")
        assert position("documents") < position("document_versions")
        assert position("document_versions") < position("suggestions")
        assert position("tags") < position("document_tags")
        assert position("documents") < position("document_tags")
        assert position("document_versions") < position("drafts")
        assert position("document_versions") < position("publications")

    def test_drop_order_starts_with_publications_and_ends_with_collections(self) -> None:
        assert DROP_ORDER[0] == "publications"
        assert DROP_ORDER[-1] == "collections"
        assert DROP_ORDER.index("drafts") < DROP_ORDER.index("documents")
