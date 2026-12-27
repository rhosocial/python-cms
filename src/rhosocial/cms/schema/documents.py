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
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..tables import (
    COLLECTIONS,
    DOCUMENTS,
    IX_DOCUMENTS_COLLECTION,
    IX_DOCUMENTS_STATUS,
    IX_DOCUMENTS_TRANSLATION_GROUP,
    UX_DOCUMENTS_SLUG_LOCALE,
)
from ._ddl import TableDdl
from .collections import PRIVATE_VISIBILITY


class DocumentsTable(TableDdl):
    """The ``cms.documents`` table and its indexes."""

    NAME = DOCUMENTS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(dialect, "id", UUIDType(dialect), primary_key=True),
                cls.column(dialect, "slug", VarCharType(dialect, 200), not_null=True),
                cls.column(dialect, "locale", VarCharType(dialect, 35), not_null=True),
                cls.column(dialect, "translation_group", UUIDType(dialect), not_null=True),
                cls.column(dialect, "title", VarCharType(dialect, 500), not_null=True),
                cls.column(dialect, "summary", TextType(dialect)),
                cls.column(
                    dialect,
                    "kind",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="article",
                ),
                cls.column(
                    dialect,
                    "layout",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="article",
                ),
                cls.column(
                    dialect,
                    "status",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="draft",
                ),
                cls.column(dialect, "tags", JsonBType(dialect), not_null=True, default="[]"),
                cls.column(
                    dialect,
                    "collection_id",
                    UUIDType(dialect),
                    references=(COLLECTIONS, "id"),
                    on_delete=ReferentialAction.SET_NULL,
                ),
                cls.column(
                    dialect,
                    "metadata",
                    JsonBType(dialect),
                    not_null=True,
                    default="{}",
                ),
                cls.column(
                    dialect,
                    "metadata_schema_version",
                    IntegerType(dialect),
                    check=cls.at_least(dialect, "metadata_schema_version", 1),
                ),
                cls.column(
                    dialect,
                    "visibility",
                    JsonBType(dialect),
                    not_null=True,
                    default=PRIVATE_VISIBILITY,
                ),
                cls.column(dialect, "head_version_id", UUIDType(dialect)),
                cls.column(
                    dialect,
                    "revision",
                    BigIntType(dialect),
                    not_null=True,
                    default=0,
                    check=cls.at_least(dialect, "revision", 0),
                ),
                cls.column(dialect, "created_by", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "updated_by", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "created_at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "updated_at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "deleted_at", TimestampTzType(dialect)),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (
            cls.ux_documents_slug_locale(dialect),
            cls.ix_documents_translation_group(dialect),
            cls.ix_documents_status(dialect),
            cls.ix_documents_collection(dialect),
        )

    @classmethod
    def ux_documents_slug_locale(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ux_documents_slug_locale`` index."""
        return cls.index(
            dialect,
            UX_DOCUMENTS_SLUG_LOCALE,
            cls.NAME,
            ["slug", "locale"],
            unique=True,
            where=Column(dialect, "deleted_at").is_null(),
        )

    @classmethod
    def ix_documents_translation_group(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_documents_translation_group`` index."""
        return cls.index(dialect, IX_DOCUMENTS_TRANSLATION_GROUP, cls.NAME, ["translation_group"])

    @classmethod
    def ix_documents_status(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_documents_status`` index."""
        return cls.index(dialect, IX_DOCUMENTS_STATUS, cls.NAME, ["status"])

    @classmethod
    def ix_documents_collection(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_documents_collection`` index."""
        return cls.index(dialect, IX_DOCUMENTS_COLLECTION, cls.NAME, ["collection_id"])
