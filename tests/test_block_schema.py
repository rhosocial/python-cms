# tests/test_block_schema.py
"""DDL and row models of the normalized block model.

No database: a PostgreSQL dialect renders the statements and the models are
constructed in Python. The schema comes from the caller, so these tests pass
one explicitly and expect no schema qualifier in the SQL.
"""

import json
from uuid import uuid4

import pytest
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from rhosocial.cms.models import BlockModel, VersionBlockModel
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


class TestBlockTables:
    """The two new tables carry the design's columns, keys and references."""

    def test_blocks_are_position_free_immutable_values(self, dialect: PostgresDialect) -> None:
        sql = table_sql(dialect, "blocks")
        assert '"id" UUID PRIMARY KEY' in sql
        assert '"type" TEXT NOT NULL' in sql
        assert '"content" JSONB NOT NULL' in sql
        assert '"content_hash" BYTEA NOT NULL' in sql
        assert '"created_at" TIMESTAMP WITH TIME ZONE NOT NULL' in sql
        for absent in ("document_id", "version_id", "parent_block_id", '"position"'):
            assert absent not in sql

    def test_blocks_content_hash_is_indexed_but_not_unique(self, dialect: PostgresDialect) -> None:
        sql = index_sql(dialect, "ix_blocks_content_hash")
        assert (
            'CREATE INDEX IF NOT EXISTS "ix_blocks_content_hash" '
            'ON "blocks" ("content_hash")' in sql
        )
        assert "UNIQUE" not in sql

    def test_version_blocks_map_positions_under_a_parent(self, dialect: PostgresDialect) -> None:
        sql = table_sql(dialect, "version_blocks")
        assert '"version_id" UUID NOT NULL' in sql
        assert '"block_id" UUID NOT NULL REFERENCES "blocks"("id") ON DELETE RESTRICT' in sql
        assert '"parent_block_id" UUID' in sql
        assert '"position" INTEGER NOT NULL CHECK ("position" >= 0)' in sql
        assert 'PRIMARY KEY ("version_id", "block_id")' in sql
        assert 'UNIQUE ("version_id", "parent_block_id", "position")' in sql
        assert (
            'FOREIGN KEY ("version_id", "parent_block_id") '
            'REFERENCES "version_blocks"("version_id", "block_id")' in sql
        )

    def test_version_blocks_do_not_cascade_from_versions(self, dialect: PostgresDialect) -> None:
        # A draft is a mapping namespace too, and it is not a document version:
        # the design's version_id -> document_versions foreign key has no shape
        # that admits both, so the column stays unconstrained.
        sql = table_sql(dialect, "version_blocks")
        assert 'REFERENCES "document_versions"' not in sql

    def test_root_positions_are_unique_with_a_partial_index(self, dialect: PostgresDialect) -> None:
        sql = index_sql(dialect, "ux_version_blocks_root_position")
        assert (
            'CREATE UNIQUE INDEX IF NOT EXISTS "ux_version_blocks_root_position" '
            'ON "version_blocks" ("version_id", "position")' in sql
        )
        assert 'WHERE "parent_block_id" IS NULL' in sql

    def test_child_positions_are_unique_with_a_partial_index(
        self, dialect: PostgresDialect
    ) -> None:
        sql = index_sql(dialect, "ux_version_blocks_child_position")
        assert (
            'CREATE UNIQUE INDEX IF NOT EXISTS "ux_version_blocks_child_position" '
            'ON "version_blocks" ("version_id", "parent_block_id", "position")' in sql
        )
        assert 'WHERE "parent_block_id" IS NOT NULL' in sql

    def test_the_block_side_of_the_mapping_is_indexed(self, dialect: PostgresDialect) -> None:
        sql = index_sql(dialect, "ix_version_blocks_block")
        assert (
            'CREATE INDEX IF NOT EXISTS "ix_version_blocks_block" '
            'ON "version_blocks" ("block_id")' in sql
        )

    def test_blocks_are_created_after_versions_and_mappings_after_blocks(
        self, dialect: PostgresDialect
    ) -> None:
        statements = sql_of(dialect)

        def position(table: str) -> int:
            prefix = f'CREATE TABLE IF NOT EXISTS "{table}" ('
            return next(i for i, sql in enumerate(statements) if sql.startswith(prefix))

        assert position("document_versions") < position("blocks")
        assert position("blocks") < position("version_blocks")

    def test_drop_order_collects_mappings_before_blocks(self) -> None:
        assert DROP_ORDER.index("version_blocks") < DROP_ORDER.index("blocks")
        assert DROP_ORDER.index("blocks") < DROP_ORDER.index("document_versions")


class TestBlockRowModels:
    """The row models own the Python side: names, keys and JSONB encoding."""

    def test_block_model_is_keyed_by_its_id(self) -> None:
        assert BlockModel.table_name() == "blocks"
        assert BlockModel.primary_key() == "id"

    def test_block_content_is_jsonb_bound(self) -> None:
        row = BlockModel(
            id=uuid4(),
            type="paragraph",
            content={"content": [{"kind": "text", "text": "Hello"}]},
            content_hash=b"\x00\x01",
            created_at="2026-12-24T00:00:00Z",
        )
        prepared = row.prepare_save_data({"content": row.content}, is_new=True)
        assert json.loads(prepared["content"]) == row.content

    def test_version_block_model_has_the_natural_composite_key(self) -> None:
        assert VersionBlockModel.table_name() == "version_blocks"
        assert VersionBlockModel.primary_key() == ("version_id", "block_id")

    def test_version_block_model_carries_no_timestamp(self) -> None:
        fields = set(VersionBlockModel.model_fields)
        assert fields == {"version_id", "block_id", "parent_block_id", "position"}
