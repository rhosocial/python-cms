# src/rhosocial/cms/models/impl/postgres/publications.py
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
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ....tables import (
    DOCUMENT_VERSIONS,
    DOCUMENTS,
    IX_PUBLICATIONS_DOCUMENT_PUBLISHED,
    IX_PUBLICATIONS_VERSION,
    PUBLICATIONS,
    UX_PUBLICATIONS_DOCUMENT_CHANNEL_ACTIVE,
)
from .ddl import TableDdl


class PublicationsTable(TableDdl):
    """The ``cms.publications`` table and its indexes."""

    NAME = PUBLICATIONS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(dialect, "id", UUIDType(dialect), primary_key=True),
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
                    "version_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.RESTRICT,
                ),
                cls.column(dialect, "channel", VarCharType(dialect, 50), not_null=True),
                cls.column(dialect, "published_at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "published_by", VarCharType(dialect, 255), not_null=True),
                cls.column(
                    dialect,
                    "active",
                    BooleanType(dialect),
                    not_null=True,
                    default=True,
                ),
                cls.column(dialect, "deactivated_at", TimestampTzType(dialect)),
                cls.column(dialect, "deactivated_by", VarCharType(dialect, 255)),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (
            cls.ux_publications_document_channel_active(dialect),
            cls.ix_publications_version(dialect),
            cls.ix_publications_document_published(dialect),
        )

    @classmethod
    def ux_publications_document_channel_active(
        cls, dialect: PostgresDialect
    ) -> CreateIndexStatement:
        """The ``ux_publications_document_channel_active`` index."""
        return cls.index(
            dialect,
            UX_PUBLICATIONS_DOCUMENT_CHANNEL_ACTIVE,
            cls.NAME,
            ["document_id", "channel"],
            unique=True,
            where=cls.equals(dialect, "active", True),
        )

    @classmethod
    def ix_publications_version(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_publications_version`` index."""
        return cls.index(dialect, IX_PUBLICATIONS_VERSION, cls.NAME, ["version_id"])

    @classmethod
    def ix_publications_document_published(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_publications_document_published`` index."""
        return cls.index(
            dialect, IX_PUBLICATIONS_DOCUMENT_PUBLISHED, cls.NAME, ["document_id", "published_at"]
        )
