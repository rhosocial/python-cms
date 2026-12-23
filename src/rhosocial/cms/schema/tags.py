# src/rhosocial/cms/schema/tags.py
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

from ..tables import TAGS, UX_TAGS_NORMALIZED_NAME
from ._ddl import CmsDdl, TableDdl


class TagsTable(TableDdl):
    """The ``cms.tags`` table and its indexes."""

    NAME = TAGS

    @classmethod
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        dialect = ddl.dialect
        return ddl.create_table(
            cls.NAME,
            [
                ddl.column("id", UUIDType(dialect), primary_key=True),
                ddl.column("name", VarCharType(dialect, 50), not_null=True),
                ddl.column("normalized_name", VarCharType(dialect, 100), not_null=True),
                ddl.column(
                    "merged_into_id",
                    UUIDType(dialect),
                    references=(TAGS, "id"),
                    on_delete=ReferentialAction.RESTRICT,
                ),
                ddl.column("created_by", VarCharType(dialect, 255), not_null=True),
                ddl.column("created_at", TimestampTzType(dialect), not_null=True),
                ddl.column("updated_by", VarCharType(dialect, 255)),
                ddl.column("updated_at", TimestampTzType(dialect)),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (
            ddl.index(
                UX_TAGS_NORMALIZED_NAME,
                cls.NAME,
                ["normalized_name"],
                unique=True,
            ),
        )
