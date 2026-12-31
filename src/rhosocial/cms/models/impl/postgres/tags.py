# src/rhosocial/cms/models/impl/postgres/tags.py
"""DDL of ``cms.tags``: the classification vocabulary.

The vocabulary is global to the deployment: one word, one row. The unique key
is ``normalized_name`` (NFC plus case-folded), never the authored display name,
so ``Rust`` and ``rust`` collide while the authored case survives on screen.
``merged_into_id`` is the one-hop tombstone a merge leaves behind: the source
row keeps its key reserved and its id addressable, and names the survivor.

The DDL is create-only, so an existing deployment whose ``tags`` table carries
the earlier exact ``name`` index is upgraded by a deployment script: add
``normalized_name`` (backfilled with the Python fold, never SQL ``lower``),
``merged_into_id``, ``updated_by`` and ``updated_at``, drop ``ux_tags_name``
and create ``ux_tags_normalized_name`` in its place.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    TimestampTzType,
    UUIDType,
    VarCharType,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ....tables import TAGS, UX_TAGS_NORMALIZED_NAME
from .ddl import TableDdl


class TagsTable(TableDdl):
    """The ``cms.tags`` table and its indexes."""

    NAME = TAGS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(dialect, "id", UUIDType(dialect), primary_key=True),
                cls.column(dialect, "name", VarCharType(dialect, 50), not_null=True),
                cls.column(dialect, "normalized_name", VarCharType(dialect, 100), not_null=True),
                cls.column(
                    dialect,
                    "merged_into_id",
                    UUIDType(dialect),
                    references=(TAGS, "id"),
                    on_delete=ReferentialAction.RESTRICT,
                ),
                cls.column(dialect, "created_by", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "created_at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "updated_by", VarCharType(dialect, 255)),
                cls.column(dialect, "updated_at", TimestampTzType(dialect)),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (cls.ux_tags_normalized_name(dialect),)

    @classmethod
    def ux_tags_normalized_name(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ux_tags_normalized_name`` index."""
        return cls.index(
            dialect, UX_TAGS_NORMALIZED_NAME, cls.NAME, ["normalized_name"], unique=True
        )
