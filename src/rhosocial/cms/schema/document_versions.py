# src/rhosocial/cms/schema/document_versions.py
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

from ..tables import DOCUMENT_VERSIONS, DOCUMENTS, UX_DOCUMENT_VERSIONS_DOCUMENT_NO
from ._ddl import CmsDdl, TableDdl


class DocumentVersionsTable(TableDdl):
    """The ``cms.document_versions`` table and its indexes."""

    NAME = DOCUMENT_VERSIONS

    @classmethod
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        dialect = ddl.dialect
        return ddl.create_table(
            cls.NAME,
            [
                ddl.column("id", UUIDType(dialect), primary_key=True),
                ddl.column(
                    "document_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                ddl.column(
                    "version_no",
                    IntegerType(dialect),
                    not_null=True,
                    check=ddl.at_least("version_no", 1),
                ),
                ddl.column("title", VarCharType(dialect, 500), not_null=True),
                ddl.column("summary", TextType(dialect)),
                ddl.column("blocks", JsonBType(dialect), not_null=True),
                ddl.column(
                    "block_schema_version",
                    IntegerType(dialect),
                    not_null=True,
                    default=1,
                    check=ddl.at_least("block_schema_version", 1),
                ),
                ddl.column("note", TextType(dialect)),
                ddl.column(
                    "source",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="edit",
                ),
                ddl.column("base_version_id", UUIDType(dialect)),
                ddl.column("suggestion_id", UUIDType(dialect)),
                ddl.column("created_by", VarCharType(dialect, 255), not_null=True),
                ddl.column("created_at", TimestampTzType(dialect), not_null=True),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (
            ddl.index(
                UX_DOCUMENT_VERSIONS_DOCUMENT_NO,
                cls.NAME,
                ["document_id", "version_no"],
                unique=True,
            ),
        )
