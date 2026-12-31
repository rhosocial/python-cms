# src/rhosocial/cms/models/impl/postgres/drafts.py
"""DDL of ``cms.drafts``: one mutable autosave row per document.

``document_id`` is the primary key, so an autosave is an upsert of a single row
rather than an append. ``base_version_id`` is ``ON DELETE SET NULL``: versions
are never deleted, but a draft must not keep a version alive if one ever is.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    BigIntType,
    IntegerType,
    JsonBType,
    TextType,
    TimestampTzType,
    UUIDType,
    VarCharType,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ....tables import DOCUMENT_VERSIONS, DOCUMENTS, DRAFTS, IX_DRAFTS_UPDATED_AT
from .ddl import TableDdl


class DraftsTable(TableDdl):
    """The ``cms.drafts`` table and its indexes."""

    NAME = DRAFTS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(
                    dialect,
                    "document_id",
                    UUIDType(dialect),
                    primary_key=True,
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(
                    dialect,
                    "base_version_id",
                    UUIDType(dialect),
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.SET_NULL,
                ),
                cls.column(dialect, "title", VarCharType(dialect, 500), not_null=True),
                cls.column(dialect, "summary", TextType(dialect)),
                cls.column(dialect, "blocks", JsonBType(dialect), not_null=True),
                cls.column(
                    dialect,
                    "block_schema_version",
                    IntegerType(dialect),
                    not_null=True,
                    default=1,
                    check=cls.at_least(dialect, "block_schema_version", 1),
                ),
                cls.column(
                    dialect,
                    "revision",
                    BigIntType(dialect),
                    not_null=True,
                    default=0,
                    check=cls.at_least(dialect, "revision", 0),
                ),
                cls.column(dialect, "updated_by", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "updated_at", TimestampTzType(dialect), not_null=True),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (cls.ix_drafts_updated_at(dialect),)

    @classmethod
    def ix_drafts_updated_at(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_drafts_updated_at`` index."""
        return cls.index(dialect, IX_DRAFTS_UPDATED_AT, cls.NAME, ["updated_at"])
