# src/rhosocial/cms/models/impl/postgres/document_versions.py
"""DDL of ``cms.document_versions``: the append-only version snapshots.

``(document_id, version_no)`` is unique, which is what makes a version number
gapless and non-repeatable per document. The table has no UPDATE or DELETE path
in this package; a database trigger guarding it is a later hardening step, not
part of the first slice.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    IntegerType,
    JsonBType,
    TextType,
    TimestampTzType,
    UUIDType,
    VarCharType,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ....tables import DOCUMENT_VERSIONS, DOCUMENTS, UX_DOCUMENT_VERSIONS_DOCUMENT_NO
from .ddl import TableDdl


class DocumentVersionsTable(TableDdl):
    """The ``cms.document_versions`` table and its indexes."""

    NAME = DOCUMENT_VERSIONS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(dialect, "id", UUIDType(dialect), primary_key=True),
                cls.column(
                    dialect,
                    "document_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(
                    dialect,
                    "version_no",
                    IntegerType(dialect),
                    not_null=True,
                    check=cls.at_least(dialect, "version_no", 1),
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
                cls.column(dialect, "note", TextType(dialect)),
                cls.column(
                    dialect,
                    "source",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="edit",
                ),
                cls.column(dialect, "base_version_id", UUIDType(dialect)),
                cls.column(dialect, "suggestion_id", UUIDType(dialect)),
                cls.column(dialect, "created_by", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "created_at", TimestampTzType(dialect), not_null=True),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (cls.ux_document_versions_document_no(dialect),)

    @classmethod
    def ux_document_versions_document_no(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ux_document_versions_document_no`` index."""
        return cls.index(
            dialect,
            UX_DOCUMENT_VERSIONS_DOCUMENT_NO,
            cls.NAME,
            ["document_id", "version_no"],
            unique=True,
        )
