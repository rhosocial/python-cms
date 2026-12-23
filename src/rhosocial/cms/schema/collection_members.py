# src/rhosocial/cms/schema/collection_members.py
"""DDL of ``cms.collection_members``: the ordered composition of collections.

The pair ``(collection_id, document_id)`` is the primary key: one document
appears at most once per collection, and the domain member carries no surrogate
id. ``(collection_id, position)`` is unique and *deferrable initially
deferred*: reordering rewrites every position inside one transaction, and a
transient duplicate must not abort it -- the constraint is judged at COMMIT.

Foreign keys state the ownership:

- ``collection_id`` cascades: the member list belongs to the collection, and
  deleting a collection must not touch the documents.
- ``document_id`` restricts: a hard delete of a document would silently change
  what a compiled collection means, so memberships must be removed first
  (documents are soft-deleted in normal operation; this is the last line).
- ``pinned_version_id`` restricts: versions are immutable history and are never
  deleted (project rule 2).

The ``document_id`` reference also makes nested collections impossible at the
database level: a collection id is not a document id.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    BooleanType,
    IntegerType,
    UUIDType,
    VarCharType,
)

from ..tables import (
    COLLECTION_MEMBERS,
    COLLECTIONS,
    DOCUMENT_VERSIONS,
    DOCUMENTS,
    IX_COLLECTION_MEMBERS_DOCUMENT,
    IX_COLLECTION_MEMBERS_PINNED_VERSION,
    UX_COLLECTION_MEMBERS_POSITION,
)
from ._ddl import CmsDdl, TableDdl


class CollectionMembersTable(TableDdl):
    """The ``cms.collection_members`` table and its indexes."""

    NAME = COLLECTION_MEMBERS

    @classmethod
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        dialect = ddl.dialect
        return ddl.create_table(
            cls.NAME,
            [
                ddl.column(
                    "collection_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(COLLECTIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                ddl.column(
                    "document_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.RESTRICT,
                ),
                ddl.column(
                    "position",
                    IntegerType(dialect),
                    not_null=True,
                    check=ddl.at_least("position", 0),
                ),
                ddl.column(
                    "role",
                    VarCharType(dialect, 20),
                    not_null=True,
                    default="chapter",
                ),
                ddl.column(
                    "pinned_version_id",
                    UUIDType(dialect),
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.RESTRICT,
                ),
                ddl.column(
                    "excluded",
                    BooleanType(dialect),
                    not_null=True,
                    default=False,
                ),
            ],
            table_constraints=[
                ddl.primary_key("collection_id", "document_id"),
                ddl.unique(
                    "collection_id",
                    "position",
                    name=UX_COLLECTION_MEMBERS_POSITION,
                    deferrable=True,
                    initially_deferred=True,
                ),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (
            ddl.index(IX_COLLECTION_MEMBERS_DOCUMENT, cls.NAME, ["document_id"]),
            ddl.index(
                IX_COLLECTION_MEMBERS_PINNED_VERSION,
                cls.NAME,
                ["pinned_version_id"],
            ),
        )
