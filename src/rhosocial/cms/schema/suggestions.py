# src/rhosocial/cms/schema/suggestions.py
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

from ..tables import (
    DOCUMENT_VERSIONS,
    DOCUMENTS,
    IX_SUGGESTIONS_BASE_VERSION,
    IX_SUGGESTIONS_DOCUMENT_STATUS,
    SUGGESTIONS,
)
from ._ddl import CmsDdl, TableDdl


class SuggestionsTable(TableDdl):
    """The ``cms.suggestions`` table and its indexes."""

    NAME = SUGGESTIONS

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
                    "base_version_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.RESTRICT,
                ),
                ddl.column("action", VarCharType(dialect, 20), not_null=True),
                ddl.column("origin", VarCharType(dialect, 20), not_null=True),
                ddl.column("origin_model", VarCharType(dialect, 100)),
                ddl.column("proposed_blocks", JsonBType(dialect), not_null=True),
                ddl.column("proposed_title", VarCharType(dialect, 500)),
                ddl.column("note", TextType(dialect)),
                ddl.column(
                    "status",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="open",
                ),
                ddl.column("created_by", VarCharType(dialect, 255), not_null=True),
                ddl.column("created_at", TimestampTzType(dialect), not_null=True),
                ddl.column("decided_by", VarCharType(dialect, 255)),
                ddl.column("decided_at", TimestampTzType(dialect)),
                ddl.column("applied_version_id", UUIDType(dialect)),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (
            ddl.index(
                IX_SUGGESTIONS_DOCUMENT_STATUS,
                cls.NAME,
                ["document_id", "status"],
            ),
            ddl.index(
                IX_SUGGESTIONS_BASE_VERSION,
                cls.NAME,
                ["base_version_id"],
            ),
        )
