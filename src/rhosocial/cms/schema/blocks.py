# src/rhosocial/cms/schema/blocks.py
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

from ..tables import (
    BLOCKS,
    IX_BLOCKS_CONTENT_HASH,
    IX_VERSION_BLOCKS_BLOCK,
    UX_VERSION_BLOCKS_CHILD_POSITION,
    UX_VERSION_BLOCKS_ROOT_POSITION,
    VERSION_BLOCKS,
)
from ._ddl import CmsDdl, TableDdl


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
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        dialect = ddl.dialect
        return ddl.create_table(
            cls.NAME,
            [
                ddl.column("id", UUIDType(dialect), primary_key=True),
                ddl.column("type", TextType(dialect), not_null=True),
                ddl.column("content", JsonBType(dialect), not_null=True),
                ddl.column("content_hash", BlobType(dialect), not_null=True),
                ddl.column("created_at", TimestampTzType(dialect), not_null=True),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (ddl.index(IX_BLOCKS_CONTENT_HASH, cls.NAME, ["content_hash"]),)


class VersionBlocksTable(TableDdl):
    """The ``cms.version_blocks`` mapping table and its indexes.

    The primary key makes a block appear once per version; the partial unique
    indexes make a position unique per parent (a separate index per case
    because a NULL parent is never equal to itself in a plain unique).
    """

    NAME = VERSION_BLOCKS

    @classmethod
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        dialect = ddl.dialect
        return ddl.create_table(
            cls.NAME,
            [
                ddl.column("version_id", UUIDType(dialect), not_null=True),
                ddl.column(
                    "block_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(BLOCKS, "id"),
                    on_delete=ReferentialAction.RESTRICT,
                ),
                ddl.column("parent_block_id", UUIDType(dialect)),
                ddl.column(
                    "position",
                    IntegerType(dialect),
                    not_null=True,
                    check=ddl.at_least("position", 0),
                ),
            ],
            table_constraints=[
                ddl.primary_key("version_id", "block_id"),
                ddl.unique("version_id", "parent_block_id", "position"),
                ddl.foreign_key(
                    ["version_id", "parent_block_id"],
                    VERSION_BLOCKS,
                    ["version_id", "block_id"],
                ),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        dialect = ddl.dialect
        return (
            ddl.index(
                UX_VERSION_BLOCKS_ROOT_POSITION,
                cls.NAME,
                ["version_id", "position"],
                unique=True,
                where=Column(dialect, "parent_block_id").is_null(),
            ),
            ddl.index(
                UX_VERSION_BLOCKS_CHILD_POSITION,
                cls.NAME,
                ["version_id", "parent_block_id", "position"],
                unique=True,
                where=Column(dialect, "parent_block_id").is_not_null(),
            ),
            # The maintenance task collects a block only when no mapping row
            # names it: that anti-join reads this side of the pair.
            ddl.index(IX_VERSION_BLOCKS_BLOCK, cls.NAME, ["block_id"]),
        )
