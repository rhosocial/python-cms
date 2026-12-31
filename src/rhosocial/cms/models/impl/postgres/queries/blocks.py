# src/rhosocial/cms/models/impl/postgres/queries/blocks.py
"""Named queries for blocks, version_blocks.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..blocks import (
    BlocksTable,
    VersionBlocksTable,
)


def blocks_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.blocks`` table."""
    return BlocksTable.create_table(dialect)


def ix_blocks_content_hash(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_blocks_content_hash`` index."""
    return BlocksTable.ix_blocks_content_hash(dialect)


def version_blocks_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.version_blocks`` table."""
    return VersionBlocksTable.create_table(dialect)


def ux_version_blocks_root_position(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_version_blocks_root_position`` index."""
    return VersionBlocksTable.ux_version_blocks_root_position(dialect)


def ux_version_blocks_child_position(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_version_blocks_child_position`` index."""
    return VersionBlocksTable.ux_version_blocks_child_position(dialect)


def ix_version_blocks_block(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_version_blocks_block`` index."""
    return VersionBlocksTable.ix_version_blocks_block(dialect)
