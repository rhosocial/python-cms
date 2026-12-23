# src/rhosocial/cms/domain/sections.py
"""The section tree derived from heading blocks.

A document's heading structure is computed once and consumed everywhere: the
editor outline, feed sections, ``get_section`` on MCP/REST and fragment render
scopes all read this tree (plan section 2.4). Each node is anchored to the id
of the heading block that opens it, so a section survives renumbering, moving
and re-rendering: the number is display-only, the block id is the identity.

The tree is rooted at a synthetic level-0 node. The root owns the preamble
(blocks before the first heading) and every block no heading section covers,
which means a block always resolves to some section -- the root when nothing
else contains it. A heading closes every open section whose level is greater
than or equal to its own, mirroring :meth:`BlockList.section`.

Known limitation: the input is a flat block sequence, so a heading inside a
future container block is invisible to the tree. The descent in
:meth:`SectionTree.section_of` walks one child level at a time instead of
recursing, so container support can later change what "child" means without
changing the lookup contract.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..errors import DomainError
from .blocks import Block, BlockId, BlockList, BlockName, HeadingBlock
from .naming import NameRules


class SectionNotFoundError(DomainError):
    """A section lookup found nothing for the given heading id, name or index.

    It lives next to the tree it belongs to; ``target`` keeps the caller's
    value verbatim (an id, a name or a block index), so an adapter can echo it
    without parsing the message.
    """

    code = "section_not_found"

    def __init__(self, target: int | str) -> None:
        self.target = target
        super().__init__(f"no section matches {target!r}")


class SectionNode(BaseModel):
    """One heading-opened section, or the synthetic root of a tree.

    ``block_id`` is the stable key: the id of the heading block that opens the
    section, and ``None`` only on the synthetic root (level 0). ``name`` is the
    optional authored block name; ``start`` is the heading's own block index
    and ``end`` is one past the last block of the section, so a section owns
    the half-open range ``[start, end)``.

    ``number_path`` is the display path -- ``(1, 2)`` renders as ``"1.2"`` --
    and ``number`` derives from it. Numbers are presentation only and never
    identities: renumbering a document changes no ``block_id``.

    Children are numbered by sibling position (first child is ``.1``, second
    ``.2``), not by heading level, so a skipped level (an h3 directly after an
    h1) still gets a contiguous number.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_LEVEL: ClassVar[int] = 6
    MAX_TITLE: ClassVar[int] = 20_000

    block_id: BlockId | None = None
    name: BlockName | None = None
    level: int = Field(default=0, ge=0, le=MAX_LEVEL)
    start: int = Field(default=0, ge=0)
    end: int = Field(default=0, ge=0)
    parent_id: BlockId | None = None
    title: str = Field(default="", max_length=MAX_TITLE)
    number_path: tuple[int, ...] = ()
    children: tuple[SectionNode, ...] = ()

    @property
    def number(self) -> str:
        """The display number (``"1.2"``); empty for the synthetic root."""
        return ".".join(str(part) for part in self.number_path)

    def is_root(self) -> bool:
        """Whether this is the synthetic level-0 node."""
        return self.block_id is None

    def walk(self) -> Iterator[SectionNode]:
        """Depth-first, pre-order: this node, then each child's subtree."""
        yield self
        for child in self.children:
            yield from child.walk()

    @model_validator(mode="after")
    def enforce_shape(self) -> Self:
        """The root is level 0; children nest by position inside the range."""
        if self.end < self.start:
            raise ValueError("a section range ends before it starts")
        if self.block_id is None:
            if self.level != 0:
                raise ValueError("the synthetic root is level 0")
            if self.name is not None or self.parent_id is not None:
                raise ValueError("the synthetic root has no name and no parent")
            if self.number_path:
                raise ValueError("the synthetic root has no display number")
            if self.start != 0:
                raise ValueError("the synthetic root starts at block 0")
        else:
            if self.level < 1:
                raise ValueError("a heading section is at least level 1")
            if not self.number_path:
                raise ValueError("a heading section has a display number")
            if self.end <= self.start:
                raise ValueError("a heading section contains at least its heading")
        if len(self.number_path) > self.MAX_LEVEL:
            raise ValueError(f"a section nests at most {self.MAX_LEVEL} levels deep")
        previous = self.start
        for position, child in enumerate(self.children, start=1):
            if child.parent_id != self.block_id:
                raise ValueError(
                    f"child {child.block_id!r} names {child.parent_id!r} as its parent"
                )
            if child.number_path != (*self.number_path, position):
                raise ValueError("child numbers follow their sibling position")
            if child.start < self.start or child.end > self.end:
                raise ValueError(f"child {child.block_id!r} is outside its parent range")
            if child.start < previous:
                raise ValueError("child sections are ordered and do not overlap")
            if self.block_id is not None and child.start <= self.start:
                raise ValueError("a child section starts after its parent heading")
            previous = child.end
        return self


SectionNode.model_rebuild()


class SectionTree(BaseModel):
    """All sections of one flat block sequence, rooted at a synthetic node.

    ``block_ids`` keeps the build sequence in order, which lets
    :meth:`section_of` accept a block id as well as a block index and lets the
    root range be checked against the real block count. Sections are bounded
    (``MAX_SECTIONS``) and so is the scanned sequence (``MAX_BLOCKS``).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_SECTIONS: ClassVar[int] = 1_000
    MAX_BLOCKS: ClassVar[int] = 10_000

    root: SectionNode
    block_ids: tuple[BlockId, ...] = ()

    @model_validator(mode="after")
    def enforce_tree(self) -> Self:
        """The root covers the sequence; ids and names are unique and bounded."""
        if not self.root.is_root():
            raise ValueError("a section tree is rooted at the synthetic node")
        if self.root.end != len(self.block_ids):
            raise ValueError("the root range covers every block")
        if len(self.block_ids) > self.MAX_BLOCKS:
            raise ValueError(f"a section tree scans at most {self.MAX_BLOCKS} blocks")
        if len(set(self.block_ids)) != len(self.block_ids):
            raise ValueError("block ids in a section tree are unique")
        seen_ids: set[str] = set()
        seen_names: set[str] = set()
        count = 0
        for node in self.sections():
            count += 1
            if node.block_id is None:
                continue
            if node.block_id in seen_ids:
                raise ValueError(f"duplicate section block id {node.block_id!r}")
            seen_ids.add(node.block_id)
            if node.name is not None:
                folded = NameRules.uniqueness_key(node.name)
                if folded in seen_names:
                    raise ValueError(f"duplicate section name {node.name!r}")
                seen_names.add(folded)
        if count > self.MAX_SECTIONS:
            raise ValueError(f"a section tree holds at most {self.MAX_SECTIONS} sections")
        return self

    @classmethod
    def build(cls, blocks: Iterable[Block] | BlockList) -> Self:
        """Derive the tree from one flat block sequence.

        Each heading opens a section. The block id of every heading is its
        stable key and duplicate ids or names are rejected, so lookups stay
        unambiguous even for a sequence that did not come through
        :class:`BlockList` first.
        """
        sequence: tuple[Block, ...] = (
            blocks.root if isinstance(blocks, BlockList) else tuple(blocks)
        )
        if len(sequence) > cls.MAX_BLOCKS:
            raise ValueError(f"a section tree scans at most {cls.MAX_BLOCKS} blocks")
        block_ids: list[str] = []
        seen: set[str] = set()
        headings: list[tuple[int, HeadingBlock]] = []
        for index, block in enumerate(sequence):
            if block.id in seen:
                raise ValueError(f"duplicate block id {block.id!r}")
            seen.add(block.id)
            block_ids.append(block.id)
            if isinstance(block, HeadingBlock):
                headings.append((index, block))
        if len(headings) > cls.MAX_SECTIONS:
            raise ValueError(f"a section tree holds at most {cls.MAX_SECTIONS} sections")

        parents: list[int | None] = [None] * len(headings)
        ends: list[int] = [len(sequence)] * len(headings)
        open_sections: list[int] = []
        for position, (index, heading) in enumerate(headings):
            while open_sections and headings[open_sections[-1]][1].level >= heading.level:
                ends[open_sections.pop()] = index
            parents[position] = open_sections[-1] if open_sections else None
            open_sections.append(position)

        children: list[list[int]] = [[] for _ in headings]
        roots: list[int] = []
        ranks: list[int] = [0] * len(headings)
        for position, parent in enumerate(parents):
            siblings = roots if parent is None else children[parent]
            ranks[position] = len(siblings) + 1
            siblings.append(position)

        paths: list[tuple[int, ...]] = [()] * len(headings)
        for position in range(len(headings)):
            parent = parents[position]
            prefix = paths[parent] if parent is not None else ()
            paths[position] = (*prefix, ranks[position])

        built: dict[int, SectionNode] = {}
        for position in range(len(headings) - 1, -1, -1):
            index, heading = headings[position]
            parent = parents[position]
            built[position] = SectionNode(
                block_id=heading.id,
                name=heading.name,
                level=heading.level,
                start=index,
                end=ends[position],
                parent_id=headings[parent][1].id if parent is not None else None,
                title=heading.plain_text,
                number_path=paths[position],
                children=tuple(built[child] for child in children[position]),
            )
        root = SectionNode(
            start=0,
            end=len(sequence),
            children=tuple(built[position] for position in roots),
        )
        return cls(root=root, block_ids=tuple(block_ids))

    def walk(self) -> Iterator[SectionNode]:
        """Depth-first walk over the synthetic root and every section."""
        return self.root.walk()

    def sections(self) -> Iterator[SectionNode]:
        """Every real section, depth-first, without the synthetic root."""
        return (node for node in self.root.walk() if not node.is_root())

    def outline(self) -> tuple[SectionNode, ...]:
        """The flat depth-first outline (root excluded) for a TOC or editor."""
        return tuple(self.sections())

    def by_block_id(self, block_id: str) -> SectionNode:
        """The section opened by heading ``block_id``, or raise."""
        for node in self.sections():
            if node.block_id == block_id:
                return node
        raise SectionNotFoundError(block_id)

    def by_name(self, name: str) -> SectionNode:
        """The section whose heading carries ``name``, compared folded, or raise."""
        try:
            key = NameRules.uniqueness_key(name)
        except ValueError as exc:
            raise SectionNotFoundError(name) from exc
        for node in self.sections():
            if node.name is not None and NameRules.uniqueness_key(node.name) == key:
                return node
        raise SectionNotFoundError(name)

    def index_of(self, block_id: str) -> int:
        """The position of ``block_id`` in the build sequence."""
        try:
            return self.block_ids.index(block_id)
        except ValueError as exc:
            raise SectionNotFoundError(block_id) from exc

    def section_of(self, target: int | str) -> SectionNode:
        """The deepest section containing a block index or block id.

        Preamble blocks belong to the synthetic root. The descent walks one
        child level at a time (no recursion), so a future container-aware
        sequence only has to change what "child" means.
        """
        index = target if isinstance(target, int) else self.index_of(target)
        if not 0 <= index < len(self.block_ids):
            raise SectionNotFoundError(index)
        node = self.root
        while True:
            child = next(
                (item for item in node.children if item.start <= index < item.end),
                None,
            )
            if child is None:
                return node
            node = child
