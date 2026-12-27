# src/rhosocial/cms/schema/collections.py
"""DDL of ``cms.collections``: the nestable article groupings.

``parent_id`` references the same table (``ON DELETE RESTRICT``: a parent with
children must be emptied or moved first). Sibling slugs are unique through two
partial indexes, because PostgreSQL treats NULL parents as distinct in a plain
unique index and every root would otherwise be allowed the same slug.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    Column,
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

from ..tables import (
    COLLECTIONS,
    UX_COLLECTIONS_PARENT_SLUG,
    UX_COLLECTIONS_ROOT_SLUG,
)
from ._ddl import TableDdl

#: The default visibility policy: private, no subjects, no expiry.
PRIVATE_VISIBILITY = '{"audience": "private", "subjects": [], "expires_at": null}'


class CollectionsTable(TableDdl):
    """The ``cms.collections`` table and its indexes."""

    NAME = COLLECTIONS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(dialect, "id", UUIDType(dialect), primary_key=True),
                cls.column(
                    dialect,
                    "parent_id",
                    UUIDType(dialect),
                    references=(COLLECTIONS, "id"),
                    on_delete=ReferentialAction.RESTRICT,
                ),
                cls.column(dialect, "slug", VarCharType(dialect, 200), not_null=True),
                cls.column(dialect, "name", VarCharType(dialect, 200), not_null=True),
                cls.column(dialect, "description", TextType(dialect)),
                cls.column(dialect, "landing_document_id", UUIDType(dialect)),
                cls.column(
                    dialect,
                    "metadata_schema",
                    JsonBType(dialect),
                    not_null=True,
                    default="{}",
                ),
                cls.column(
                    dialect,
                    "schema_version",
                    IntegerType(dialect),
                    not_null=True,
                    default=1,
                    check=cls.at_least(dialect, "schema_version", 1),
                ),
                cls.column(
                    dialect,
                    "visibility",
                    JsonBType(dialect),
                    not_null=True,
                    default=PRIVATE_VISIBILITY,
                ),
                cls.column(
                    dialect,
                    "numbering_scope",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="collection",
                ),
                cls.column(
                    dialect,
                    "toc_depth",
                    IntegerType(dialect),
                    not_null=True,
                    default=0,
                    check=cls.at_least(dialect, "toc_depth", 0),
                ),
                cls.column(
                    dialect,
                    "default_media_mode",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="linked",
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
            cls.ux_collections_root_slug(dialect),
            cls.ux_collections_parent_slug(dialect),
        )

    @classmethod
    def ux_collections_root_slug(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ux_collections_root_slug`` index."""
        return cls.index(
            dialect,
            UX_COLLECTIONS_ROOT_SLUG,
            cls.NAME,
            ["slug"],
            unique=True,
            where=Column(dialect, "parent_id").is_null(),
        )

    @classmethod
    def ux_collections_parent_slug(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ux_collections_parent_slug`` index."""
        return cls.index(
            dialect,
            UX_COLLECTIONS_PARENT_SLUG,
            cls.NAME,
            ["parent_id", "slug"],
            unique=True,
            where=Column(dialect, "parent_id").is_not_null(),
        )
