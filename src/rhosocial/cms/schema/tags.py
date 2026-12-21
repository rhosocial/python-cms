# src/rhosocial/cms/schema/tags.py
"""DDL of ``cms.tags``: the classification vocabulary.

The name is unique across the deployment: a tag is a global word, not a
per-collection one.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.types import (
    TimestampTzType,
    UUIDType,
    VarCharType,
)

from ..tables import TAGS, UX_TAGS_NAME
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
                ddl.column("name", VarCharType(dialect, 100), not_null=True),
                ddl.column("created_by", VarCharType(dialect, 255), not_null=True),
                ddl.column("created_at", TimestampTzType(dialect), not_null=True),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (ddl.index(UX_TAGS_NAME, cls.NAME, ["name"], unique=True),)
