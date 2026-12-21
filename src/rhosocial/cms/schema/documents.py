# src/rhosocial/cms/schema/documents.py
"""DDL of ``cms.documents``: one row per locale variant.

The slug/locale pair is unique only among live rows, so the unique index is
partial (``WHERE deleted_at IS NULL``): a soft-deleted document must not hold a
slug hostage. ``head_version_id`` stays a plain UUID -- see the model docstring
for why a database-level foreign key is impossible.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    Column,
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

from ..tables import (
    COLLECTIONS,
    DOCUMENTS,
    IX_DOCUMENTS_COLLECTION,
    IX_DOCUMENTS_STATUS,
    IX_DOCUMENTS_TRANSLATION_GROUP,
    UX_DOCUMENTS_SLUG_LOCALE,
)
from ._ddl import CmsDdl, TableDdl
from .collections import PRIVATE_VISIBILITY


class DocumentsTable(TableDdl):
    """The ``cms.documents`` table and its indexes."""

    NAME = DOCUMENTS

    @classmethod
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        dialect = ddl.dialect
        return ddl.create_table(
            cls.NAME,
            [
                ddl.column("id", UUIDType(dialect), primary_key=True),
                ddl.column("slug", VarCharType(dialect, 200), not_null=True),
                ddl.column("locale", VarCharType(dialect, 35), not_null=True),
                ddl.column("translation_group", UUIDType(dialect), not_null=True),
                ddl.column("title", VarCharType(dialect, 500), not_null=True),
                ddl.column("summary", TextType(dialect)),
                ddl.column(
                    "status",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="draft",
                ),
                ddl.column("tags", JsonBType(dialect), not_null=True, default="[]"),
                ddl.column(
                    "collection_id",
                    UUIDType(dialect),
                    references=(COLLECTIONS, "id"),
                    on_delete=ReferentialAction.SET_NULL,
                ),
                ddl.column(
                    "metadata",
                    JsonBType(dialect),
                    not_null=True,
                    default="{}",
                ),
                ddl.column(
                    "metadata_schema_version",
                    IntegerType(dialect),
                    check=ddl.at_least("metadata_schema_version", 1),
                ),
                ddl.column(
                    "visibility",
                    JsonBType(dialect),
                    not_null=True,
                    default=PRIVATE_VISIBILITY,
                ),
                ddl.column("head_version_id", UUIDType(dialect)),
                ddl.column(
                    "revision",
                    BigIntType(dialect),
                    not_null=True,
                    default=0,
                    check=ddl.at_least("revision", 0),
                ),
                ddl.column("created_by", VarCharType(dialect, 255), not_null=True),
                ddl.column("updated_by", VarCharType(dialect, 255), not_null=True),
                ddl.column("created_at", TimestampTzType(dialect), not_null=True),
                ddl.column("updated_at", TimestampTzType(dialect), not_null=True),
                ddl.column("deleted_at", TimestampTzType(dialect)),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        active = Column(ddl.dialect, "deleted_at").is_null()
        return (
            ddl.index(
                UX_DOCUMENTS_SLUG_LOCALE,
                cls.NAME,
                ["slug", "locale"],
                unique=True,
                where=active,
            ),
            ddl.index(
                IX_DOCUMENTS_TRANSLATION_GROUP,
                cls.NAME,
                ["translation_group"],
            ),
            ddl.index(IX_DOCUMENTS_STATUS, cls.NAME, ["status"]),
            ddl.index(IX_DOCUMENTS_COLLECTION, cls.NAME, ["collection_id"]),
        )
