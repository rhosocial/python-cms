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

from ..tables import (
    COLLECTIONS,
    UX_COLLECTIONS_PARENT_SLUG,
    UX_COLLECTIONS_ROOT_SLUG,
)
from ._ddl import CmsDdl, TableDdl

#: The default visibility policy: private, no subjects, no expiry.
PRIVATE_VISIBILITY = '{"audience": "private", "subjects": [], "expires_at": null}'


class CollectionsTable(TableDdl):
    """The ``cms.collections`` table and its indexes."""

    NAME = COLLECTIONS

    @classmethod
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        dialect = ddl.dialect
        return ddl.create_table(
            cls.NAME,
            [
                ddl.column("id", UUIDType(dialect), primary_key=True),
                ddl.column(
                    "parent_id",
                    UUIDType(dialect),
                    references=(COLLECTIONS, "id"),
                    on_delete=ReferentialAction.RESTRICT,
                ),
                ddl.column("slug", VarCharType(dialect, 200), not_null=True),
                ddl.column("name", VarCharType(dialect, 200), not_null=True),
                ddl.column("description", TextType(dialect)),
                ddl.column(
                    "metadata_schema",
                    JsonBType(dialect),
                    not_null=True,
                    default="{}",
                ),
                ddl.column(
                    "schema_version",
                    IntegerType(dialect),
                    not_null=True,
                    default=1,
                    check=ddl.at_least("schema_version", 1),
                ),
                ddl.column(
                    "visibility",
                    JsonBType(dialect),
                    not_null=True,
                    default=PRIVATE_VISIBILITY,
                ),
                ddl.column(
                    "numbering_scope",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="collection",
                ),
                ddl.column(
                    "toc_depth",
                    IntegerType(dialect),
                    not_null=True,
                    default=0,
                    check=ddl.at_least("toc_depth", 0),
                ),
                ddl.column(
                    "default_media_mode",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="linked",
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
        parent = Column(ddl.dialect, "parent_id")
        return (
            ddl.index(
                UX_COLLECTIONS_ROOT_SLUG,
                cls.NAME,
                ["slug"],
                unique=True,
                where=parent.is_null(),
            ),
            ddl.index(
                UX_COLLECTIONS_PARENT_SLUG,
                cls.NAME,
                ["parent_id", "slug"],
                unique=True,
                where=parent.is_not_null(),
            ),
        )
