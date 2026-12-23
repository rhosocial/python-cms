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
    TimestampTzType,
    UUIDType,
    VarCharType,
)

from ..tables import DOCUMENT_TAGS, DOCUMENTS, IX_DOCUMENT_TAGS_TAG, TAGS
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
            table_constraints=[ddl.primary_key("document_id", "tag_id")],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (
            ddl.index(
                IX_DOCUMENT_TAGS_TAG,
                cls.NAME,
                ["tag_id", "document_id"],
            ),
        )
