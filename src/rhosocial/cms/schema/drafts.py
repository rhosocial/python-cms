# src/rhosocial/cms/schema/drafts.py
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

from ..tables import DOCUMENT_VERSIONS, DOCUMENTS, DRAFTS, IX_DRAFTS_UPDATED_AT
from ._ddl import CmsDdl, TableDdl


class DraftsTable(TableDdl):
    """The ``cms.drafts`` table and its indexes."""

    NAME = DRAFTS

    @classmethod
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        dialect = ddl.dialect
        return ddl.create_table(
            cls.NAME,
            [
                ddl.column(
                    "document_id",
                    UUIDType(dialect),
                    primary_key=True,
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                ddl.column(
                    "base_version_id",
                    UUIDType(dialect),
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.SET_NULL,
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
                ddl.column(
                    "revision",
                    BigIntType(dialect),
                    not_null=True,
                    default=0,
                    check=ddl.at_least("revision", 0),
                ),
                ddl.column("updated_by", VarCharType(dialect, 255), not_null=True),
                ddl.column("updated_at", TimestampTzType(dialect), not_null=True),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (ddl.index(IX_DRAFTS_UPDATED_AT, cls.NAME, ["updated_at"]),)
