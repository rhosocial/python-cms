# src/rhosocial/cms/models/impl/postgres/queries/collections.py
"""Named queries for collections, collection_members.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..collection_members import CollectionMembersTable
from ..collections import CollectionsTable


def collections_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.collections`` table."""
    return CollectionsTable.create_table(dialect)


def ux_collections_root_slug(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_collections_root_slug`` index."""
    return CollectionsTable.ux_collections_root_slug(dialect)


def ux_collections_parent_slug(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_collections_parent_slug`` index."""
    return CollectionsTable.ux_collections_parent_slug(dialect)


def collection_members_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.collection_members`` table."""
    return CollectionMembersTable.create_table(dialect)


def ix_collection_members_document(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_collection_members_document`` index."""
    return CollectionMembersTable.ix_collection_members_document(dialect)


def ix_collection_members_pinned_version(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_collection_members_pinned_version`` index."""
    return CollectionMembersTable.ix_collection_members_pinned_version(dialect)
