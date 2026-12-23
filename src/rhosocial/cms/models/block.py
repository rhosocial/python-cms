# src/rhosocial/cms/models/block.py
"""Row model of ``cms.blocks``: the immutable, position-free block.

A block row is a value: its payload never changes and it names no document,
version, parent or position. An edit writes a new row; the mapping table is
what makes a row visible in a version (see ``cms.version_blocks``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import BLOCKS
from .base import CmsRowModel, JsonbFieldsMixin


class BlockModel(JsonbFieldsMixin, CmsRowModel):
    """One row of ``cms.blocks``.

    ``type`` is the discriminator of the block union and ``content`` the rest
    of the block payload (the block's own ``type`` is not duplicated inside
    it). ``content_hash`` is the canonical hash of the pair, kept for diffs
    and a future content-addressed dedup; it is not unique in this slice.
    """

    __jsonb_fields__: ClassVar[tuple[str, ...]] = ("content",)
    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    type: str
    content: dict[str, Any]
    content_hash: bytes
    created_at: datetime

    @classmethod
    def table_name(cls) -> str:
        return BLOCKS
