# src/rhosocial/cms/domain/numbering.py
"""Two-pass numbering and reference resolution over block sequences.

Pass one (:class:`NumberingPlan`) walks the blocks in order and assigns a
display number to every numbered thing: sections come from the section tree,
images are figures, tables are tables, a named LaTeX block is a formula and a
footnote reference numbers the footnote it points at. Pass two
(:class:`ReferenceResolution`) walks every inline reference node and maps its
target to the entry pass one produced, warning instead of failing when a
target has no number.

Numbers are display-only (plan decision D6): content stores ids and names,
never a number, so renumbering never changes a version. The scope decides
where counters restart -- ``local`` for one fragment, ``document`` for one
document (the default) and ``collection`` for a compilation that continues
across documents from a previous plan or an explicit starting counter.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from enum import StrEnum
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .blocks import (
    Block,
    BlockId,
    BlockList,
    BlockName,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    TableBlock,
    TextBlock,
)
from .inline import FootnoteRefNode, InlineNode, ReferenceNode
from .naming import NameRules
from .rendering import NumberingScope
from .sections import SectionTree


class NumberKind(StrEnum):
    """The kinds of things a document numbers for display.

    Every kind keeps its own counter, so inserting a figure never shifts a
    table number. Only sections are hierarchical; the other kinds are a
    single increasing sequence.
    """

    SECTION = "section"
    FIGURE = "figure"
    TABLE = "table"
    FORMULA = "formula"
    FOOTNOTE = "footnote"

    @property
    def label(self) -> str:
        """The English kind word a rendered reference starts with."""
        if self is NumberKind.SECTION:
            return "Section"
        if self is NumberKind.FIGURE:
            return "Figure"
        if self is NumberKind.TABLE:
            return "Table"
        if self is NumberKind.FORMULA:
            return "Formula"
        return "Footnote"

    @classmethod
    def zero_counters(cls) -> dict[NumberKind, int]:
        """A fresh all-zero counter map, one key per kind."""
        return dict.fromkeys(cls, 0)


class NumberLabels:
    """The words a display number starts with, in the article's language.

    Numbering is a rendering-time projection, and so is its wording: a Chinese
    article says "图 3" even when the interface is English. The interface
    catalogues are not used here -- this is the *content* language -- so the
    six working languages are carried explicitly with English as the fallback
    for a language without a table.
    """

    WORDS: ClassVar[Mapping[str, Mapping[NumberKind, str]]] = {
        "en": {
            NumberKind.SECTION: "Section",
            NumberKind.FIGURE: "Figure",
            NumberKind.TABLE: "Table",
            NumberKind.FORMULA: "Formula",
            NumberKind.FOOTNOTE: "Footnote",
        },
        "zh-CN": {
            NumberKind.SECTION: "第",
            NumberKind.FIGURE: "图",
            NumberKind.TABLE: "表",
            NumberKind.FORMULA: "公式",
            NumberKind.FOOTNOTE: "脚注",
        },
        "ar": {
            NumberKind.SECTION: "القسم",
            NumberKind.FIGURE: "شكل",
            NumberKind.TABLE: "جدول",
            NumberKind.FORMULA: "معادلة",
            NumberKind.FOOTNOTE: "حاشية",
        },
        "fr": {
            NumberKind.SECTION: "Section",
            NumberKind.FIGURE: "Figure",
            NumberKind.TABLE: "Tableau",
            NumberKind.FORMULA: "Formule",
            NumberKind.FOOTNOTE: "Note",
        },
        "ru": {
            NumberKind.SECTION: "Раздел",
            NumberKind.FIGURE: "Рисунок",
            NumberKind.TABLE: "Таблица",
            NumberKind.FORMULA: "Формула",
            NumberKind.FOOTNOTE: "Сноска",
        },
        "es": {
            NumberKind.SECTION: "Sección",
            NumberKind.FIGURE: "Figura",
            NumberKind.TABLE: "Tabla",
            NumberKind.FORMULA: "Fórmula",
            NumberKind.FOOTNOTE: "Nota",
        },
    }

    #: Chinese joins its word to the number without a space ("图 3" reads
    #: "图3"); its section wording is the circumfix 第…节.
    NO_SPACE: ClassVar[frozenset[str]] = frozenset({"zh-CN"})

    #: Words that close the phrase after the number (the section circumfix).
    SUFFIX: ClassVar[Mapping[str, Mapping[NumberKind, str]]] = {
        "zh-CN": {NumberKind.SECTION: "节"},
    }

    def __init__(self, language: str | None = None) -> None:
        self._tag = self.language_of(language)
        self._words = self.WORDS[self._tag]

    @classmethod
    def language_of(cls, language: str | None) -> str:
        """The table tag for an article language, or ``en`` when unknown."""
        if language is None:
            return "en"
        candidate = language.strip()
        if candidate in cls.WORDS:
            return candidate
        primary = candidate.split("-")[0].lower()
        for tag in cls.WORDS:
            if tag.split("-")[0].lower() == primary:
                return tag
        return "en"

    @property
    def language(self) -> str:
        """The table tag in use."""
        return self._tag

    def word(self, kind: NumberKind) -> str:
        """The kind word in this language."""
        return self._words[kind]

    def display(self, kind: NumberKind, number: str) -> str:
        """The rendered wording, e.g. ``"Figure 3"``, ``"图3"`` or ``"第1节"``."""
        word = self.word(kind)
        separator = "" if self._tag in self.NO_SPACE else " "
        suffix = self.SUFFIX.get(self._tag, {}).get(kind, "")
        return f"{word}{separator}{number}{suffix}"


class NumberedEntry(BaseModel):
    """One numbered thing: what it is, where it is and how it displays.

    ``block_id`` is the identity; ``label`` is the block's authored name when
    it has one, i.e. the alias a reference may use instead of the id;
    ``number`` is the display number. ``display`` joins the kind word with the
    number for rendering ("Figure 3", "Section 1.2").
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_NUMBER: ClassVar[int] = 40
    NUMBER_PATTERN: ClassVar[str] = r"^[1-9][0-9]*(\.[1-9][0-9]*)*$"

    kind: NumberKind
    block_id: BlockId
    label: BlockName | None = None
    number: str = Field(min_length=1, max_length=MAX_NUMBER, pattern=NUMBER_PATTERN)

    @property
    def display(self) -> str:
        """The rendered wording, e.g. ``"Figure 3"`` or ``"Section 1.2"``."""
        return f"{self.kind.label} {self.number}"

    def displayed(self, labels: NumberLabels) -> str:
        """The wording in one language, e.g. ``"图 3"``."""
        return labels.display(self.kind, self.number)


class InlineTargets:
    """Walks a block's inline payload for target-bearing nodes.

    Both references and footnote markers carry a target; containers (strong,
    emphasis, link) are descended into so a reference inside emphasis is still
    found. Depth is bounded by the inline model itself.
    """

    @classmethod
    def of_block(cls, block: Block) -> Iterator[ReferenceNode | FootnoteRefNode]:
        """Every reference or footnote marker of ``block``, in document order."""
        if isinstance(block, TextBlock):
            yield from cls.of_nodes(block.content)

    @classmethod
    def of_nodes(cls, nodes: Iterable[InlineNode]) -> Iterator[ReferenceNode | FootnoteRefNode]:
        """Every reference or footnote marker of an inline node sequence."""
        for node in nodes:
            if isinstance(node, (ReferenceNode, FootnoteRefNode)):
                yield node
            yield from cls.of_nodes(node.child_nodes())


class NumberingPlan(BaseModel):
    """Pass one: every numbered thing in one scope plus the counters after it.

    ``counters`` holds the last value issued per kind. For sections it is the
    highest *top-level* section number, because section numbers are
    hierarchical and only their first component is a linear counter; for the
    other kinds it is the highest number issued.

    Invariants: every kind has a counter, one block carries at most one
    number, and one folded name points at one entry. A reference may target a
    block id or a block name; the id wins when both match.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_ENTRIES: ClassVar[int] = 2_000
    MAX_COUNTER: ClassVar[int] = 1_000_000

    scope: NumberingScope = NumberingScope.DOCUMENT
    counters: dict[NumberKind, int] = Field(default_factory=NumberKind.zero_counters)
    entries: tuple[NumberedEntry, ...] = Field(default=(), max_length=MAX_ENTRIES)

    @model_validator(mode="after")
    def enforce_plan(self) -> Self:
        """Counters are complete and ahead of entries; ids and names unique."""
        if set(self.counters) != set(NumberKind):
            raise ValueError("a plan counts every number kind")
        for kind, value in self.counters.items():
            if not 0 <= value <= self.MAX_COUNTER:
                raise ValueError(f"counter {kind.value} is between 0 and {self.MAX_COUNTER}")
        block_ids: set[str] = set()
        names: set[str] = set()
        highest: dict[NumberKind, int] = NumberKind.zero_counters()
        for entry in self.entries:
            if entry.block_id in block_ids:
                raise ValueError(f"block {entry.block_id!r} carries more than one number")
            block_ids.add(entry.block_id)
            if entry.label is not None:
                folded = NameRules.uniqueness_key(entry.label)
                if folded in names:
                    raise ValueError(f"duplicate number label {entry.label!r}")
                names.add(folded)
            top = int(entry.number.split(".")[0])
            highest[entry.kind] = max(highest[entry.kind], top)
        for kind, value in highest.items():
            if value > self.counters[kind]:
                raise ValueError(f"counter {kind.value} is behind the entries it numbered")
        return self

    @classmethod
    def build(
        cls,
        blocks: Iterable[Block] | BlockList,
        *,
        scope: NumberingScope = NumberingScope.DOCUMENT,
        continue_from: NumberingPlan | None = None,
        start_offsets: Mapping[NumberKind, int] | None = None,
    ) -> Self:
        """Number one block sequence: pass one of a two-pass render.

        ``continue_from`` seeds every counter from a previous plan and
        ``start_offsets`` seeds them explicitly; both values mean "the last
        number already issued", and both are only valid in collection scope,
        where a compilation spans documents. Local and document plans always
        start from zero.

        A named LaTeX block is a formula; an unnamed one is not numbered. A
        footnote reference numbers its target block the first time it is
        referenced, so two references to one footnote share a number.
        """
        if continue_from is not None and start_offsets is not None:
            raise ValueError("continue from a plan or from explicit offsets, not both")
        if (
            continue_from is not None or start_offsets is not None
        ) and scope is not NumberingScope.COLLECTION:
            raise ValueError("continuing numbering is a collection-scope operation")
        sequence: tuple[Block, ...] = (
            blocks.root if isinstance(blocks, BlockList) else tuple(blocks)
        )
        if len(sequence) > BlockList.MAX_BLOCKS:
            raise ValueError(f"a plan numbers at most {BlockList.MAX_BLOCKS} blocks")
        by_id: dict[str, Block] = {}
        by_name: dict[str, Block] = {}
        for block in sequence:
            if block.id in by_id:
                raise ValueError(f"duplicate block id {block.id!r}")
            by_id[block.id] = block
            if block.name is not None:
                folded = NameRules.uniqueness_key(block.name)
                if folded in by_name:
                    raise ValueError(f"duplicate block name {block.name!r}")
                by_name[folded] = block

        counters: dict[NumberKind, int] = NumberKind.zero_counters()
        if continue_from is not None:
            counters.update(continue_from.counters)
        if start_offsets is not None:
            for kind, value in start_offsets.items():
                if not isinstance(kind, NumberKind):
                    raise ValueError(f"{kind!r} is not a number kind")
                if not 0 <= value <= cls.MAX_COUNTER:
                    raise ValueError(f"offset of {kind.value} is between 0 and {cls.MAX_COUNTER}")
                counters[kind] = value

        tree = SectionTree.build(sequence)
        section_base = counters[NumberKind.SECTION]
        section_numbers: dict[str, str] = {}
        for section in tree.sections():
            parts = [int(part) for part in section.number.split(".")]
            parts[0] += section_base
            if section.block_id is not None:
                section_numbers[section.block_id] = ".".join(str(part) for part in parts)
        counters[NumberKind.SECTION] = section_base + len(tree.root.children)

        entries: list[NumberedEntry] = []
        footnoted: set[str] = set()
        for block in sequence:
            if isinstance(block, HeadingBlock):
                entries.append(
                    NumberedEntry(
                        kind=NumberKind.SECTION,
                        block_id=block.id,
                        label=block.name,
                        number=section_numbers[block.id],
                    )
                )
            elif isinstance(block, ImageBlock):
                counters[NumberKind.FIGURE] += 1
                entries.append(
                    NumberedEntry(
                        kind=NumberKind.FIGURE,
                        block_id=block.id,
                        label=block.name,
                        number=str(counters[NumberKind.FIGURE]),
                    )
                )
            elif isinstance(block, TableBlock):
                counters[NumberKind.TABLE] += 1
                entries.append(
                    NumberedEntry(
                        kind=NumberKind.TABLE,
                        block_id=block.id,
                        label=block.name,
                        number=str(counters[NumberKind.TABLE]),
                    )
                )
            elif isinstance(block, LatexBlock) and block.name is not None:
                counters[NumberKind.FORMULA] += 1
                entries.append(
                    NumberedEntry(
                        kind=NumberKind.FORMULA,
                        block_id=block.id,
                        label=block.name,
                        number=str(counters[NumberKind.FORMULA]),
                    )
                )
            for marker in InlineTargets.of_block(block):
                if not isinstance(marker, FootnoteRefNode):
                    continue
                target = by_id.get(marker.target)
                if target is None:
                    try:
                        target = by_name.get(NameRules.uniqueness_key(marker.target))
                    except ValueError:
                        target = None
                if target is None or target.id in footnoted:
                    continue
                footnoted.add(target.id)
                counters[NumberKind.FOOTNOTE] += 1
                entries.append(
                    NumberedEntry(
                        kind=NumberKind.FOOTNOTE,
                        block_id=target.id,
                        label=target.name,
                        number=str(counters[NumberKind.FOOTNOTE]),
                    )
                )
        return cls(scope=scope, counters=counters, entries=tuple(entries))

    def counter(self, kind: NumberKind) -> int:
        """The last value issued for ``kind``."""
        return self.counters[kind]

    def entries_of(self, kind: NumberKind) -> tuple[NumberedEntry, ...]:
        """Every entry of one kind, in document order."""
        return tuple(entry for entry in self.entries if entry.kind is kind)

    def number_of(self, target: str) -> NumberedEntry | None:
        """The entry for a block id or block name (id first), or ``None``."""
        for entry in self.entries:
            if entry.block_id == target:
                return entry
        try:
            key = NameRules.uniqueness_key(target)
        except ValueError:
            return None
        for entry in self.entries:
            if entry.label is not None and NameRules.uniqueness_key(entry.label) == key:
                return entry
        return None

    def continue_with(self, blocks: Iterable[Block] | BlockList) -> NumberingPlan:
        """The plan of the next document in a collection compilation."""
        return NumberingPlan.build(
            blocks,
            scope=NumberingScope.COLLECTION,
            continue_from=self,
        )


class ReferenceResolution(BaseModel):
    """Pass two: every reference target mapped to its number, plus warnings.

    ``resolved`` is keyed by the target text exactly as authored (a block id
    or a name). ``warnings`` reports each distinct (source block, target) that
    could not be numbered -- an unknown target or a block without a display
    number -- so rendering can emit a visible placeholder without failing the
    document. Both collections are bounded.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_RESOLVED: ClassVar[int] = 2 * NumberingPlan.MAX_ENTRIES
    MAX_WARNINGS: ClassVar[int] = 200
    MAX_WARNING_LENGTH: ClassVar[int] = 500
    MAX_TARGET_LENGTH: ClassVar[int] = 80

    resolved: dict[str, NumberedEntry] = Field(default_factory=dict)
    warnings: tuple[str, ...] = Field(default=(), max_length=MAX_WARNINGS)

    @model_validator(mode="after")
    def enforce_bounds(self) -> Self:
        """Targets and warnings stay short and non-empty."""
        if len(self.resolved) > self.MAX_RESOLVED:
            raise ValueError(f"a resolution holds at most {self.MAX_RESOLVED} targets")
        for target in self.resolved:
            if not target or len(target) > self.MAX_TARGET_LENGTH:
                raise ValueError("a resolved target is non-empty and bounded")
        for warning in self.warnings:
            if not warning.strip():
                raise ValueError("a warning must not be blank")
            if len(warning) > self.MAX_WARNING_LENGTH:
                raise ValueError(f"a warning holds at most {self.MAX_WARNING_LENGTH} characters")
        return self

    @classmethod
    def resolve(
        cls,
        blocks: Iterable[Block] | BlockList,
        plan: NumberingPlan,
    ) -> ReferenceResolution:
        """Resolve every inline reference of ``blocks`` against ``plan``.

        A target resolves through the plan (id first, then folded name). An
        unresolved target produces one warning per source block, capped: once
        the budget is spent the remaining problems are summarised in a final
        warning instead of growing the list.
        """
        sequence: tuple[Block, ...] = (
            blocks.root if isinstance(blocks, BlockList) else tuple(blocks)
        )
        ids = {block.id for block in sequence}
        names = {
            NameRules.uniqueness_key(block.name) for block in sequence if block.name is not None
        }
        resolved: dict[str, NumberedEntry] = {}
        warnings: list[str] = []
        reported: set[tuple[str, str]] = set()
        omitted = False
        for block in sequence:
            for node in InlineTargets.of_block(block):
                target = node.target
                entry = plan.number_of(target)
                if entry is not None:
                    if target in resolved:
                        continue
                    if len(resolved) < cls.MAX_RESOLVED:
                        resolved[target] = entry
                    else:
                        omitted = True
                    continue
                if (block.id, target) in reported:
                    continue
                reported.add((block.id, target))
                if len(warnings) >= cls.MAX_WARNINGS - 1:
                    omitted = True
                    continue
                try:
                    folded = NameRules.uniqueness_key(target)
                except ValueError:
                    folded = None
                if target in ids or (folded is not None and folded in names):
                    warnings.append(
                        f"block {block.id!r} references {target!r}, " "which has no display number"
                    )
                else:
                    warnings.append(f"block {block.id!r} references unknown target {target!r}")
        if omitted:
            warnings.append("further references were omitted")
        return cls(resolved=resolved, warnings=tuple(warnings))
