# src/rhosocial/cms/schema/drafts.py
"""DDL of ``cms.drafts``: the mutable working copy of one editing session.

``document_id`` stays the primary key (one working copy per document);
``session_id`` is unique and identifies the session that owns it;
``version_id`` is the working copy's normalized block-mapping namespace.
``base_version_id`` is ``ON DELETE SET NULL``: versions are never deleted, but
a draft must not keep a version alive if one ever is.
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

from ..tables import (
    DOCUMENT_VERSIONS,
    DOCUMENTS,
    DRAFTS,
    EDITING_SESSIONS,
    IX_DRAFTS_UPDATED_AT,
)
from ._ddl import TableDdl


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
                    "session_id",
                    UUIDType(dialect),
                    not_null=True,
                    unique=True,
                    references=(EDITING_SESSIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(dialect, "version_id", UUIDType(dialect)),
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
