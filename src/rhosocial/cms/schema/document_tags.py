# src/rhosocial/cms/schema/document_tags.py
"""DDL of ``cms.document_tags``: article membership in a tag.

The surrogate primary key keeps rows addressable; the membership itself is the
unique ``(document_id, tag_id)`` pair. Both foreign keys cascade: a membership
has no meaning without its article or its tag.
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

from ..tables import (
    DOCUMENT_TAGS,
    DOCUMENTS,
    IX_DOCUMENT_TAGS_TAG,
    TAGS,
    UX_DOCUMENT_TAGS_DOCUMENT_TAG,
)
from ._ddl import CmsDdl, TableDdl


class DocumentTagsTable(TableDdl):
    """The ``cms.document_tags`` table and its indexes."""

    NAME = DOCUMENT_TAGS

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
                    "tag_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(TAGS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                ddl.column("assigned_by", VarCharType(dialect, 255), not_null=True),
                ddl.column("assigned_at", TimestampTzType(dialect), not_null=True),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (
            ddl.index(
                UX_DOCUMENT_TAGS_DOCUMENT_TAG,
                cls.NAME,
                ["document_id", "tag_id"],
                unique=True,
            ),
            ddl.index(IX_DOCUMENT_TAGS_TAG, cls.NAME, ["tag_id"]),
        )
