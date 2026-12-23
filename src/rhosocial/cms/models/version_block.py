# src/rhosocial/cms/models/version_block.py
"""Row model of ``cms.version_blocks``: one version's visibility mapping.

The row is the pair (version, block) plus where the block sits: its parent
container in the same version and its position among that parent's children.
It carries no timestamp -- a mapping is rewritten while a working copy is
edited, and the block row it points at keeps the creation time.
"""

from __future__ import annotations

from typing import ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy
from rhosocial.activerecord.field import CompositePKMixin

from ..tables import VERSION_BLOCKS
from .base import CmsRowModel


class VersionBlockModel(CompositePKMixin, CmsRowModel):  # type: ignore[misc]
    """One mapping row of ``cms.version_blocks``.

    The natural key ``(version_id, block_id)`` is the primary key, so the same
    block is mapped once per version. ``parent_block_id`` is ``None`` for a
    top-level block; the composite foreign key of the table keeps a parent in
    the same version.
    """

    __primary_key__: ClassVar[tuple[str, str]] = ("version_id", "block_id")

    c: ClassVar[FieldProxy] = FieldProxy()

    version_id: UUID
    block_id: UUID
    parent_block_id: UUID | None = None
    position: int

    @classmethod
    def table_name(cls) -> str:
        return VERSION_BLOCKS
