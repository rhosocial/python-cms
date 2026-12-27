# src/rhosocial/cms/schema/document_tags.py
"""DDL of ``cms.document_tags``: article membership in a tag.

The natural key ``(document_id, tag_id)`` is the whole identity of a membership:
the pair is also the "tags by article" index and the uniqueness rule, so no
surrogate id and no second unique constraint exist. ``(tag_id, document_id)``
serves "articles by tag", the usage count and the tag-side cascade; the
``document_id`` side is covered by the leading column of the primary key.
Both foreign keys cascade: a membership has no meaning without its article or
its tag.

The DDL is create-only: an existing deployment whose ``document_tags`` still
carries a surrogate ``id`` and the ``(document_id, tag_id)`` unique index is
upgraded by a deployment script that first removes duplicate pairs, then adds
the composite primary key, drops the redundant unique index and redefines
``ix_document_tags_tag`` over ``(tag_id, document_id)``.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    BooleanType,
    IntegerType,
    TimestampTzType,
    UUIDType,
    VarCharType,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..tables import DOCUMENT_TAGS, DOCUMENTS, IX_DOCUMENT_TAGS_TAG, TAGS, UX_DOCUMENT_TAGS_PRIMARY
from ._ddl import TableDdl


class DocumentTagsTable(TableDdl):
    """The ``cms.document_tags`` table and its indexes."""

    NAME = DOCUMENT_TAGS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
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
                    "tag_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(TAGS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(dialect, "assigned_by", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "assigned_at", TimestampTzType(dialect), not_null=True),
                cls.column(
                    dialect,
                    "position",
                    IntegerType(dialect),
                    not_null=True,
                    default=0,
                    check=cls.at_least(dialect, "position", 0),
                ),
                cls.column(
                    dialect,
                    "is_primary",
                    BooleanType(dialect),
                    not_null=True,
                    default=False,
                ),
            ],
            table_constraints=[cls.primary_key(dialect, "document_id", "tag_id")],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (
            cls.ix_document_tags_tag(dialect),
            cls.ux_document_tags_primary(dialect),
        )

    @classmethod
    def ix_document_tags_tag(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_document_tags_tag`` index."""
        return cls.index(dialect, IX_DOCUMENT_TAGS_TAG, cls.NAME, ["tag_id", "document_id"])

    @classmethod
    def ux_document_tags_primary(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """At most one primary tag per document, and only where it is primary."""
        return cls.index(
            dialect,
            UX_DOCUMENT_TAGS_PRIMARY,
            cls.NAME,
            ["document_id"],
            unique=True,
            where=cls.equals(dialect, "is_primary", True),
        )
