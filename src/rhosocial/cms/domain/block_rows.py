# src/rhosocial/cms/domain/block_rows.py
"""The block tree as normalized rows, and back.

The persisted block model keeps two things apart: a block row is an immutable
value (``type`` + ``content`` + a canonical hash), and a mapping row says where
that block is visible in one version (parent, position). This module is the
pure translation between that pair of tables and the domain's
:class:`~rhosocial.cms.domain.blocks.BlockList`:

- :meth:`BlockTreeCodec.flatten` walks a tree into slots: one block each, with
  its parent named by *slot index* and its position among its siblings. The
  caller assigns row keys; nothing here knows a database.
- :meth:`BlockTreeCodec.assemble` turns positioned rows back into a forest,
  ordered by position, bounded in depth and refusing cycles or orphans.

Encoding is lossless by construction: ``content`` is the block's own payload
without the ``type`` discriminator, so decoding is ``{"type": type,
**content}`` through the closed block union -- an unknown type is refused, not
guessed.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .blocks import Block, BlockList, GroupBlock

__all__ = [
    "BlockEncoding",
    "BlockSlot",
    "BlockTreeCodec",
    "PositionedBlock",
]


class BlockEncoding(BaseModel):
    """One block's stored payload: the discriminator, the content, the hash."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str = Field(min_length=1)
    content: dict[str, Any]
    content_hash: bytes


class BlockSlot(BaseModel):
    """One block of a tree before row keys exist.

    ``parent`` is the index of the containing slot in the flattened sequence
    (``None`` at the top level) and ``position`` is the index among the
    parent's children -- the exact values the mapping table stores.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    block: Block
    parent: int | None = None
    position: int = Field(ge=0)


class PositionedBlock(BaseModel):
    """One mapping row with its block payload, as a read returns it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version_id: UUID
    block_id: UUID
    parent_block_id: UUID | None = None
    position: int = Field(ge=0)
    encoding: BlockEncoding


class BlockTreeCodec:
    """Lossless translation between a ``BlockList`` and positioned rows."""

    #: Storage-level depth bound; the domain's own container bound is smaller.
    MAX_DEPTH: ClassVar[int] = 32

    #: The closed block union as a validating adapter.
    ADAPTER: ClassVar[TypeAdapter[Block]] = TypeAdapter(Block)

    @classmethod
    def encode(cls, block: Block) -> BlockEncoding:
        """One block as its stored payload.

        The ``type`` discriminator becomes the column and a container's
        children are not duplicated into its content: they are their own rows,
        linked by ``parent_block_id``. A group's payload is therefore rebuilt
        from the tree on read, never trusted from the stored content.
        """
        payload = block.model_dump(mode="json", exclude={"blocks"})
        block_type = str(payload.pop("type"))
        return BlockEncoding(
            type=block_type,
            content=payload,
            content_hash=cls.digest(block_type, payload),
        )

    @classmethod
    def decode(cls, encoding: BlockEncoding) -> Block:
        """One stored payload as a block of the closed union."""
        return cls.ADAPTER.validate_python({**encoding.content, "type": encoding.type})

    @classmethod
    def digest(cls, block_type: str, content: Mapping[str, Any]) -> bytes:
        """``sha256(type || canonical(content))``, the design's content hash.

        The canonical form is sorted-key, separator-minimal JSON in UTF-8, and
        the type is length-prefixed so two different splits of the same bytes
        cannot collide.
        """
        canonical = json.dumps(
            content,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        prefix = block_type.encode("utf-8")
        return hashlib.sha256(len(prefix).to_bytes(4, "big") + prefix + canonical).digest()

    @classmethod
    def content_of(cls, value: object) -> dict[str, Any]:
        """A JSONB content value as a mapping.

        The PostgreSQL driver returns an object already decoded; a text-backed
        substitute returns the JSON text. Both are the same stored value, so
        both are accepted -- anything else is refused.
        """
        if isinstance(value, Mapping):
            return {str(key): item for key, item in value.items()}
        if isinstance(value, str):
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        raise ValueError(f"block content must be a JSON object, got {type(value).__name__}")

    @classmethod
    def flatten(cls, blocks: BlockList) -> tuple[BlockSlot, ...]:
        """Every block of the tree, depth-first, a container before its children."""
        slots: list[BlockSlot] = []
        pending: list[tuple[tuple[Block, ...], int | None]] = [(blocks.root, None)]
        while pending:
            siblings, parent = pending.pop()
            base = len(slots)
            for position, block in enumerate(siblings):
                slots.append(BlockSlot(block=block, parent=parent, position=position))
            # Children are appended after every sibling; pushing in reverse
            # keeps the depth-first order of the tree.
            for position in range(len(siblings) - 1, -1, -1):
                block = siblings[position]
                if isinstance(block, GroupBlock) and block.blocks:
                    pending.append((block.blocks, base + position))
        return tuple(slots)

    @classmethod
    def assemble(cls, rows: Sequence[PositionedBlock]) -> BlockList:
        """The ordered forest of one version's mapping rows.

        The tree is rebuilt from ``(parent, position)`` alone -- never from the
        order the rows arrived in -- with three structural refusals: a parent
        outside the version, a cycle, and nesting deeper than
        :attr:`MAX_DEPTH`.
        """
        known = {row.block_id for row in rows}
        grouped: dict[UUID | None, list[PositionedBlock]] = {}
        for row in rows:
            if row.parent_block_id is not None and row.parent_block_id not in known:
                raise ValueError(f"block {row.block_id} names a parent outside its version")
            grouped.setdefault(row.parent_block_id, []).append(row)
        seen: set[UUID] = set()
        root = cls.subtree(grouped, None, depth=1, seen=seen)
        if len(seen) != len(rows):
            raise ValueError("version_blocks contains a cycle or an unreachable block")
        return BlockList(root=root)

    @classmethod
    def subtree(
        cls,
        grouped: Mapping[UUID | None, Sequence[PositionedBlock]],
        parent: UUID | None,
        *,
        depth: int,
        seen: set[UUID],
    ) -> tuple[Block, ...]:
        """The blocks under ``parent``, each container rebuilt with its children."""
        if depth > cls.MAX_DEPTH:
            raise ValueError(f"the block tree nests deeper than {cls.MAX_DEPTH} levels")
        ordered = sorted(grouped.get(parent, ()), key=lambda row: row.position)
        built: list[Block] = []
        for row in ordered:
            if row.block_id in seen:
                raise ValueError(f"block {row.block_id} appears twice on one path")
            seen.add(row.block_id)
            block = cls.decode(row.encoding)
            if isinstance(block, GroupBlock):
                block = block.model_copy(
                    update={
                        "blocks": cls.subtree(
                            grouped,
                            row.block_id,
                            depth=depth + 1,
                            seen=seen,
                        )
                    }
                )
            built.append(block)
        return tuple(built)
