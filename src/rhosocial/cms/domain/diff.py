# src/rhosocial/cms/domain/diff.py
"""Block-level differences between two immutable versions.

A block's identity is its stable id, so a diff is a set comparison keyed by
that id: a block only in the newer list was added, one only in the older list
was removed, and one present in both with a different payload was changed.
Order is reported through the indexes but is not itself a change kind -- a
moved block keeps its id and is therefore unchanged, which is exactly what a
reviewer needs: the proposal's content is compared, not its position.

Nothing here knows about HTML or a protocol: an adapter renders the blocks with
the same whitelist renderer it uses for a version.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from .blocks import Block, BlockList


class DiffKind(StrEnum):
    """The three ways one stable block id can differ between versions."""

    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"


class BlockChange(BaseModel):
    """One block-level change: its kind, stable id and the two payloads.

    ``before`` is set for removed and changed entries, ``after`` for added and
    changed ones. Both are typed blocks, so an adapter renders them through
    the ordinary block renderer instead of re-interpreting a raw mapping.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: DiffKind
    block_id: str
    block_type: str
    before_index: int | None = None
    after_index: int | None = None
    before: Block | None = None
    after: Block | None = None


class BlockDiff(BaseModel):
    """The ordered changes between two block lists, with per-kind counts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    RANK: ClassVar[dict[DiffKind, int]] = {
        DiffKind.ADDED: 0,
        DiffKind.CHANGED: 1,
        DiffKind.REMOVED: 2,
    }

    changes: tuple[BlockChange, ...] = ()

    @classmethod
    def between(cls, before: BlockList, after: BlockList) -> BlockDiff:
        """Compare two snapshots by stable block id.

        Changed means the full JSON payload differs -- any field of the block,
        not only its text -- so a metadata-only edit is still reported.
        Entries are ordered by the position they occupy in the newer list, and
        removed blocks by their position in the older one.
        """
        before_positions = {block.id: index for index, block in enumerate(before.root)}
        after_positions = {block.id: index for index, block in enumerate(after.root)}
        changes: list[BlockChange] = []
        for index, block in enumerate(after.root):
            previous = before_positions.get(block.id)
            if previous is None:
                changes.append(
                    BlockChange(
                        kind=DiffKind.ADDED,
                        block_id=block.id,
                        block_type=block.type,
                        after_index=index,
                        after=block,
                    )
                )
                continue
            old = before.root[previous]
            if cls._payload(old) != cls._payload(block):
                changes.append(
                    BlockChange(
                        kind=DiffKind.CHANGED,
                        block_id=block.id,
                        block_type=block.type,
                        before_index=previous,
                        after_index=index,
                        before=old,
                        after=block,
                    )
                )
        for index, block in enumerate(before.root):
            if block.id in after_positions:
                continue
            changes.append(
                BlockChange(
                    kind=DiffKind.REMOVED,
                    block_id=block.id,
                    block_type=block.type,
                    before_index=index,
                    before=block,
                )
            )
        changes.sort(key=cls._order)
        return cls(changes=tuple(changes))

    @staticmethod
    def _payload(block: Any) -> dict[str, Any]:
        """The full JSON payload compared by the diff."""
        return dict(block.model_dump(mode="json"))

    @classmethod
    def _order(cls, change: BlockChange) -> tuple[int, int]:
        """Newer position first, then the older one, then the kind's rank."""
        position = change.after_index if change.after_index is not None else change.before_index
        return (position or 0, cls.RANK[change.kind])

    def count(self, kind: DiffKind) -> int:
        """How many changes of ``kind`` the diff holds."""
        return sum(1 for change in self.changes if change.kind is kind)

    @property
    def added(self) -> int:
        """Number of added blocks."""
        return self.count(DiffKind.ADDED)

    @property
    def removed(self) -> int:
        """Number of removed blocks."""
        return self.count(DiffKind.REMOVED)

    @property
    def changed(self) -> int:
        """Number of changed blocks."""
        return self.count(DiffKind.CHANGED)

    @property
    def empty(self) -> bool:
        """Whether the two versions have the same blocks."""
        return not self.changes
