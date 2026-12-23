# src/rhosocial/cms/schema/publications.py
"""DDL of ``cms.publications``: the publication pointer history.

One active row per ``(document_id, channel)`` is enforced by a partial unique
index, so a concurrent second publish fails in the database rather than
silently creating two pointers. ``version_id`` is ``ON DELETE RESTRICT``: a
published version is referenced history and must not disappear.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    BooleanType,
    TimestampTzType,
    UUIDType,
    VarCharType,
)

from ..tables import (
    DOCUMENT_VERSIONS,
    DOCUMENTS,
    IX_PUBLICATIONS_DOCUMENT_PUBLISHED,
    IX_PUBLICATIONS_VERSION,
    PUBLICATIONS,
    UX_PUBLICATIONS_DOCUMENT_CHANNEL_ACTIVE,
)
from ._ddl import CmsDdl, TableDdl


class PublicationsTable(TableDdl):
    """The ``cms.publications`` table and its indexes."""

    NAME = PUBLICATIONS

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
                    "version_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.RESTRICT,
                ),
                ddl.column("channel", VarCharType(dialect, 50), not_null=True),
                ddl.column("published_at", TimestampTzType(dialect), not_null=True),
                ddl.column("published_by", VarCharType(dialect, 255), not_null=True),
                ddl.column(
                    "active",
                    BooleanType(dialect),
                    not_null=True,
                    default=True,
                ),
                ddl.column("deactivated_at", TimestampTzType(dialect)),
                ddl.column("deactivated_by", VarCharType(dialect, 255)),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (
            ddl.index(
                UX_PUBLICATIONS_DOCUMENT_CHANNEL_ACTIVE,
                cls.NAME,
                ["document_id", "channel"],
                unique=True,
                where=ddl.equals("active", True),
            ),
            ddl.index(IX_PUBLICATIONS_VERSION, cls.NAME, ["version_id"]),
            ddl.index(
                IX_PUBLICATIONS_DOCUMENT_PUBLISHED,
                cls.NAME,
                ["document_id", "published_at"],
            ),
        )
