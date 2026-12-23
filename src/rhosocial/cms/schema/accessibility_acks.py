# src/rhosocial/cms/schema/accessibility_acks.py
"""DDL of ``cms.accessibility_acks``: why a warning was accepted.

A version is immutable, so an accessibility warning can never be fixed inside
the snapshot that carries it. The acknowledgement is therefore a separate,
append-only row beside the version: ``(version_id, code, actor)`` is the whole
identity, which is also the uniqueness rule. Republishing the same version by
the same actor with the same reason is one fact, not two.

The primary key is the uniqueness rule, so no second unique index exists.
``version_id`` cascades with its version row and ``document_id`` with its
document; an acknowledgement has no meaning without either. The document column
exists for "show me every acknowledgement of this article" without joining
through versions.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    TextType,
    TimestampTzType,
    UUIDType,
    VarCharType,
)

from ..tables import (
    ACCESSIBILITY_ACKS,
    DOCUMENT_VERSIONS,
    DOCUMENTS,
    IX_ACCESSIBILITY_ACKS_DOCUMENT,
)
from ._ddl import CmsDdl, TableDdl


class AccessibilityAcksTable(TableDdl):
    """The ``cms.accessibility_acks`` table and its indexes."""

    NAME = ACCESSIBILITY_ACKS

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
                    "version_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                ddl.column("code", VarCharType(dialect, 60), not_null=True),
                ddl.column("actor", VarCharType(dialect, 255), not_null=True),
                ddl.column("reason", TextType(dialect), not_null=True),
                ddl.column("created_at", TimestampTzType(dialect), not_null=True),
            ],
            table_constraints=[ddl.primary_key("version_id", "code", "actor")],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (
            ddl.index(
                IX_ACCESSIBILITY_ACKS_DOCUMENT,
                cls.NAME,
                ["document_id", "created_at"],
            ),
        )
