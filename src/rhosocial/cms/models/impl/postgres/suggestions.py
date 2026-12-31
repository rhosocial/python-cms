# src/rhosocial/cms/models/impl/postgres/suggestions.py
"""DDL of ``cms.suggestions``: proposed changes anchored to a base version.

The base version is ``ON DELETE RESTRICT`` on purpose: a suggestion's anchor is
history that must not disappear, even though versions are never deleted. The
document itself cascades, because a suggestion has no meaning without it.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    JsonBType,
    TextType,
    TimestampTzType,
    UUIDType,
    VarCharType,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ....tables import (
    DOCUMENT_VERSIONS,
    DOCUMENTS,
    IX_SUGGESTIONS_BASE_VERSION,
    IX_SUGGESTIONS_DOCUMENT_STATUS,
    SUGGESTIONS,
)
from .ddl import TableDdl


class SuggestionsTable(TableDdl):
    """The ``cms.suggestions`` table and its indexes."""

    NAME = SUGGESTIONS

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
                    "base_version_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.RESTRICT,
                ),
                cls.column(dialect, "action", VarCharType(dialect, 20), not_null=True),
                cls.column(dialect, "origin", VarCharType(dialect, 20), not_null=True),
                cls.column(dialect, "origin_model", VarCharType(dialect, 100)),
                cls.column(dialect, "proposed_blocks", JsonBType(dialect), not_null=True),
                cls.column(dialect, "proposed_title", VarCharType(dialect, 500)),
                cls.column(dialect, "note", TextType(dialect)),
                cls.column(
                    dialect,
                    "status",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="open",
                ),
                cls.column(dialect, "created_by", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "created_at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "decided_by", VarCharType(dialect, 255)),
                cls.column(dialect, "decided_at", TimestampTzType(dialect)),
                cls.column(dialect, "applied_version_id", UUIDType(dialect)),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (
            cls.ix_suggestions_document_status(dialect),
            cls.ix_suggestions_base_version(dialect),
        )

    @classmethod
    def ix_suggestions_document_status(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_suggestions_document_status`` index."""
        return cls.index(
            dialect, IX_SUGGESTIONS_DOCUMENT_STATUS, cls.NAME, ["document_id", "status"]
        )

    @classmethod
    def ix_suggestions_base_version(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_suggestions_base_version`` index."""
        return cls.index(dialect, IX_SUGGESTIONS_BASE_VERSION, cls.NAME, ["base_version_id"])
