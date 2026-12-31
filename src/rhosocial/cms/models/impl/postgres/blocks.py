# src/rhosocial/cms/models/impl/postgres/blocks.py
"""DDL of the normalized block model: ``cms.blocks`` and ``cms.version_blocks``.

A version snapshot used to be one JSONB value on the version row. The
normalized model keeps the two halves apart, MVCC-style:

- ``blocks`` is the block itself: immutable, position-free, shared by any
  number of versions. Editing a block inserts a new row; an old version keeps
  pointing at the old one.
- ``version_blocks`` is the visibility mapping of one version: which block is
  visible where (parent, position). The same block may appear in many versions.

Two table shapes are deliberate and worth naming:

- ``version_blocks.version_id`` has **no** foreign key to
  ``document_versions``. A draft is a working copy with its own mapping rows
  (see the design: "drafts are another version id's mapping rows"), and it is
  not a version row. Versions are never deleted, so the cascade the design
  sketched is not load-bearing either; the parent mapping keeps the mapping
  internally consistent.
- The parent reference is a *composite* foreign key over
  ``(version_id, parent_block_id)`` into ``(version_id, block_id)``, so a block
  can only name a parent that is mapped in the same version.

The two partial unique indexes are what make a position unique under one
parent: PostgreSQL treats NULLs as distinct, so the plain unique constraint
does not constrain root rows.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    Column,
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    BlobType,
    IntegerType,
    JsonBType,
    TextType,
    TimestampTzType,
    UUIDType,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ....tables import (
    BLOCKS,
    IX_BLOCKS_CONTENT_HASH,
    IX_VERSION_BLOCKS_BLOCK,
    UX_VERSION_BLOCKS_CHILD_POSITION,
    UX_VERSION_BLOCKS_ROOT_POSITION,
    VERSION_BLOCKS,
)
from .ddl import TableDdl


class BlocksTable(TableDdl):
    """The ``cms.blocks`` table and its indexes.

    ``content`` is the block's own payload without the ``type`` discriminator
    (that is the column): decoding is ``{"type": type, **content}`` through the
    block union. ``content_hash`` is ``sha256(type || canonical(content))``;
    it is kept for diffing and a future dedup switch, but is not unique in this
    first slice (the design's option A: a repeated paragraph is two rows).
    """

    NAME = BLOCKS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(dialect, "id", UUIDType(dialect), primary_key=True),
                cls.column(dialect, "type", TextType(dialect), not_null=True),
                cls.column(dialect, "content", JsonBType(dialect), not_null=True),
                cls.column(dialect, "content_hash", BlobType(dialect), not_null=True),
                cls.column(dialect, "created_at", TimestampTzType(dialect), not_null=True),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (cls.ix_blocks_content_hash(dialect),)

    @classmethod
    def ix_blocks_content_hash(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_blocks_content_hash`` index."""
        return cls.index(dialect, IX_BLOCKS_CONTENT_HASH, cls.NAME, ["content_hash"])


class VersionBlocksTable(TableDdl):
    """The ``cms.version_blocks`` mapping table and its indexes.

    The primary key makes a block appear once per version; the partial unique
    indexes make a position unique per parent (a separate index per case
    because a NULL parent is never equal to itself in a plain unique).
    """

    NAME = VERSION_BLOCKS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(dialect, "version_id", UUIDType(dialect), not_null=True),
                cls.column(
                    dialect,
                    "block_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(BLOCKS, "id"),
                    on_delete=ReferentialAction.RESTRICT,
                ),
                cls.column(dialect, "parent_block_id", UUIDType(dialect)),
                cls.column(
                    dialect,
                    "position",
                    IntegerType(dialect),
                    not_null=True,
                    check=cls.at_least(dialect, "position", 0),
                ),
            ],
            table_constraints=[
                cls.primary_key(dialect, "version_id", "block_id"),
                cls.unique(dialect, "version_id", "parent_block_id", "position"),
                cls.foreign_key(
                    dialect,
                    ["version_id", "parent_block_id"],
                    VERSION_BLOCKS,
                    ["version_id", "block_id"],
                ),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (
            cls.ux_version_blocks_root_position(dialect),
            cls.ux_version_blocks_child_position(dialect),
            cls.ix_version_blocks_block(dialect),
        )

    @classmethod
    def ux_version_blocks_root_position(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ux_version_blocks_root_position`` index."""
        return cls.index(
            dialect,
            UX_VERSION_BLOCKS_ROOT_POSITION,
            cls.NAME,
            ["version_id", "position"],
            unique=True,
            where=Column(dialect, "parent_block_id").is_null(),
        )

    @classmethod
    def ux_version_blocks_child_position(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ux_version_blocks_child_position`` index."""
        return cls.index(
            dialect,
            UX_VERSION_BLOCKS_CHILD_POSITION,
            cls.NAME,
            ["version_id", "parent_block_id", "position"],
            unique=True,
            where=Column(dialect, "parent_block_id").is_not_null(),
        )

    @classmethod
    def ix_version_blocks_block(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_version_blocks_block`` index."""
        return cls.index(dialect, IX_VERSION_BLOCKS_BLOCK, cls.NAME, ["block_id"])
