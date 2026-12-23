# src/rhosocial/cms/adapters/text/render.py
"""Caller-selected representation of one document read.

Three concerns live here, all of them projections of the same V envelope:

* :class:`BlockTextRenderer` projects a :class:`BlockList` to Markdown or to
  linearised plain text. Every text-bearing block reuses the inline AST's own
  ``markdown()`` / ``plain_text()`` projections; this module only adds the
  block-level structure (headings, lists, tables, fences, quotes) and the
  escaping that structure needs.
* :class:`ReadScope` parses and applies ``document`` / ``section:<name>`` /
  ``block:<ref>[,<ref>...]``. Section lookup goes through :class:`SectionTree`,
  block lookup accepts a block id or a block name, and an unknown target is a
  typed not-found error -- never an unhandled exception.
* :class:`DocumentProjection` turns the envelope into the requested
  representation. The HTML arm delegates to the Web adapter's allowlisted
  renderer (there is exactly one HTML renderer).

Block content is hostile input (project rule 5): the Markdown projection
escapes line starts that would otherwise open a new block, fences are made
longer than any backtick run they contain, table cells escape the pipe and
collapse newlines, and quote lines stay quoted. Output is bounded by
:attr:`BlockTextRenderer.MAX_OUTPUT` and ends with an explicit truncation
marker when the bound applied.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Any, ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from rhosocial.agentplane.errors import NotFound

from ...domain import (
    Block,
    BlockList,
    CardBlock,
    ChemistryBlock,
    ChemistryKind,
    CodeBlock,
    DividerBlock,
    EmbedBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    MarkdownBlock,
    MediaBlock,
    MermaidBlock,
    ParagraphBlock,
    QuoteBlock,
    TableBlock,
    TableColumnAlign,
)
from ...domain.blocks import GroupBlock
from ...domain.naming import NameRules
from ...domain.sections import SectionNotFoundError, SectionTree
from ...views import DocumentDetailView

__all__ = [
    "BlockTextRenderer",
    "DocumentFormat",
    "DocumentProjection",
    "DocumentReadParameters",
    "ReadScope",
    "ReadScopeKind",
    "ScopeNotFoundError",
]


class ScopeNotFoundError(NotFound):
    """A scope named a section or block that this document does not contain.

    It is a framework ``NotFound`` (REST 404, MCP error answer) carrying the
    domain's stable token in ``code``: ``section_not_found`` or
    ``block_not_found``. The target is kept verbatim for the client.
    """

    def __init__(self, code: str, target: str) -> None:
        super().__init__(
            f"no section or block matches {target!r}",
            details={"target": target},
        )
        self.code = code


class ReadScopeKind(StrEnum):
    """What a read selects from a document."""

    DOCUMENT = "document"
    SECTION = "section"
    BLOCK = "block"


class ReadScope(BaseModel):
    """One parsed ``scope`` value: the whole document, a section or blocks.

    The URL grammar is ``document``, ``section:<name>`` or
    ``block:<ref>[,<ref>...]``. A block reference is a block id or a block
    name; the two are resolved against the document, so a selection may mix
    them. Selections are bounded and unique (compared case-insensitively).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_BLOCKS: ClassVar[int] = 100
    MAX_REF: ClassVar[int] = 80

    kind: ReadScopeKind = ReadScopeKind.DOCUMENT
    section: str | None = None
    blocks: tuple[str, ...] = ()

    @field_validator("section")
    @classmethod
    def validate_section(cls, value: str | None) -> str | None:
        """A section target is a block name, so it follows the name rules."""
        if value is None:
            return None
        return NameRules.validate(value)

    @field_validator("blocks")
    @classmethod
    def validate_blocks(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Each reference is a bounded token; resolution decides the rest."""
        cleaned: list[str] = []
        for reference in value:
            text = reference.strip()
            if not text:
                raise ValueError("a block reference must not be empty")
            if len(text) > cls.MAX_REF:
                raise ValueError(f"a block reference holds at most {cls.MAX_REF} characters")
            if any(character.isspace() or ord(character) < 32 for character in text):
                raise ValueError(f"block reference {text!r} contains whitespace or controls")
            cleaned.append(text)
        return tuple(cleaned)

    @model_validator(mode="after")
    def enforce_shape(self) -> Self:
        """Each kind names exactly its own target."""
        if self.kind is ReadScopeKind.DOCUMENT:
            if self.section is not None or self.blocks:
                raise ValueError("a document scope names no section and no blocks")
        elif self.kind is ReadScopeKind.SECTION:
            if self.section is None or self.blocks:
                raise ValueError("a section scope names one section and no blocks")
        else:
            if self.section is not None or not self.blocks:
                raise ValueError("a block scope names blocks and no section")
            if len(self.blocks) > self.MAX_BLOCKS:
                raise ValueError(f"a block scope selects at most {self.MAX_BLOCKS} blocks")
            folded = [reference.casefold() for reference in self.blocks]
            if len(set(folded)) != len(folded):
                raise ValueError("block references are unique, compared case-insensitively")
        return self

    @classmethod
    def parse(cls, value: str) -> Self:
        """Parse one URL value; a malformed scope is a validation error."""
        raw = (value or "").strip()
        if raw == "document":
            return cls()
        kind, separator, rest = raw.partition(":")
        target = rest.strip()
        if not separator or not target:
            raise ValueError(
                "scope must be 'document', 'section:<name>' or 'block:<ref>[,<ref>...]'"
            )
        if kind == "section":
            return cls(kind=ReadScopeKind.SECTION, section=target)
        if kind == "block":
            return cls(
                kind=ReadScopeKind.BLOCK,
                blocks=tuple(part.strip() for part in target.split(",")),
            )
        raise ValueError(f"unknown scope kind {kind!r}; expected document, section or block")

    @property
    def label(self) -> str:
        """The canonical spelling echoed back to the caller."""
        if self.kind is ReadScopeKind.SECTION:
            return f"section:{self.section}"
        if self.kind is ReadScopeKind.BLOCK:
            return "block:" + ",".join(self.blocks)
        return "document"

    def select(self, blocks: BlockList) -> BlockList:
        """The blocks this scope covers, in document order.

        A section is the half-open range the :class:`SectionTree` derives for
        the named heading (the heading itself included). A block selection is
        resolved reference by reference and returned in the caller's order.
        """
        if self.kind is ReadScopeKind.DOCUMENT:
            return blocks
        if self.kind is ReadScopeKind.SECTION:
            tree = SectionTree.build(tuple(blocks.walk()))
            name = self.section or ""
            try:
                node = tree.by_name(name)
            except SectionNotFoundError as exc:
                raise ScopeNotFoundError("section_not_found", name) from exc
            return blocks.range(node.start, node.end)
        selected: list[Block] = []
        seen: set[str] = set()
        for reference in self.blocks:
            block = self._resolve(blocks, reference)
            if block.id not in seen:
                seen.add(block.id)
                selected.append(block)
        return BlockList(root=tuple(selected))

    @classmethod
    def _resolve(cls, blocks: BlockList, reference: str) -> Block:
        """One block by exact id first, then by case-insensitive name."""
        for block in blocks.walk():
            if block.id == reference:
                return block
        try:
            key = NameRules.uniqueness_key(reference)
        except ValueError as exc:
            raise ScopeNotFoundError("block_not_found", reference) from exc
        for block in blocks.walk():
            if block.name is not None and NameRules.uniqueness_key(block.name) == key:
                return block
        raise ScopeNotFoundError("block_not_found", reference)


class DocumentFormat(StrEnum):
    """The representations the machine protocols accept.

    It is a subset of the domain's :class:`~rhosocial.cms.domain.rendering.RenderFormat`:
    the shell exposes the four formats it can actually produce today, and an
    unknown value is a validation error rather than a silent fallback.
    """

    BLOCKS = "blocks"
    MARKDOWN = "markdown"
    TEXT = "text"
    HTML = "html"

    @classmethod
    def negotiate(cls, accept: str | None) -> Self:
        """The representation a bare ``Accept`` prefers, defaulting to blocks.

        JSON is the native representation: only a header whose most preferred
        media type is one of the three text representations selects another
        format, so ``application/json, text/plain, */*`` still means blocks.
        """
        if not accept:
            return cls.BLOCKS
        best: str | None = None
        best_quality = -1.0
        for part in accept.split(","):
            media, *parameters = (piece.strip() for piece in part.split(";"))
            if not media:
                continue
            quality = 1.0
            for parameter in parameters:
                if parameter.startswith("q="):
                    try:
                        quality = float(parameter[2:])
                    except ValueError:
                        quality = 0.0
            # A higher quality wins; equal qualities keep the header's order.
            if quality > best_quality and quality > 0:
                best_quality = quality
                best = media.lower()
        targets = {
            "text/markdown": cls.MARKDOWN,
            "text/x-markdown": cls.MARKDOWN,
            "text/plain": cls.TEXT,
            "text/html": cls.HTML,
        }
        return targets.get(best or "", cls.BLOCKS)

    @property
    def media_type(self) -> str:
        """The response media type of this representation."""
        if self is DocumentFormat.MARKDOWN:
            return "text/markdown"
        if self is DocumentFormat.TEXT:
            return "text/plain"
        if self is DocumentFormat.HTML:
            return "text/html"
        return "application/json"


class DocumentReadParameters(BaseModel):
    """The ``format``/``scope`` pair of one document read.

    ``format`` defaults to ``blocks`` (and to what ``Accept`` asks for when it
    names a text representation); ``scope`` defaults to the whole document.
    Neither is ever named by an input model of the action itself: the adapter
    consumes them before the action sees the request, so identity and content
    selection stay where they belong.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    FIELDS: ClassVar[frozenset[str]] = frozenset({"format", "scope"})

    format: DocumentFormat = DocumentFormat.BLOCKS
    scope: ReadScope = Field(default_factory=ReadScope)

    @field_validator("scope", mode="before")
    @classmethod
    def parse_scope(cls, value: Any) -> Any:
        """Accept the URL spelling as well as an already-parsed scope."""
        if isinstance(value, str):
            return ReadScope.parse(value)
        return value

    @classmethod
    def from_query(
        cls,
        query: Mapping[str, str],
        *,
        accept: str | None = None,
    ) -> Self:
        """Validate the query string; unknown representation values are refused."""
        raw: dict[str, Any] = {}
        if "format" in query:
            raw["format"] = query["format"]
        elif accept is not None:
            raw["format"] = DocumentFormat.negotiate(accept)
        if "scope" in query:
            raw["scope"] = query["scope"]
        return cls.model_validate(raw)

    @property
    def is_default(self) -> bool:
        """Whether the request asks for the native, whole-document answer."""
        return self.format is DocumentFormat.BLOCKS and self.scope.kind is ReadScopeKind.DOCUMENT


class DocumentProjection(BaseModel):
    """One V envelope projected through a format and a scope.

    ``blocks`` is always the selected sequence; ``body`` is the rendered string
    for a text representation (``None`` for ``blocks``, whose representation is
    the envelope itself).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: DocumentFormat
    scope: ReadScope
    blocks: BlockList

    @classmethod
    def of(
        cls,
        detail: DocumentDetailView,
        representation: DocumentFormat,
        scope: ReadScope,
    ) -> Self:
        """Select the scope from the envelope's head version and project it."""
        source = detail.head.blocks if detail.head is not None else BlockList.empty()
        return cls(format=representation, scope=scope, blocks=scope.select(source))

    @property
    def body(self) -> str | None:
        """The rendered representation, or ``None`` when the envelope is it."""
        if self.format is DocumentFormat.BLOCKS:
            return None
        if self.format is DocumentFormat.MARKDOWN:
            return BlockTextRenderer.markdown(self.blocks)
        if self.format is DocumentFormat.TEXT:
            return BlockTextRenderer.text(self.blocks)
        # The one HTML renderer lives in the Web adapter; reuse it rather than
        # growing a second, divergent implementation.
        from ..web.render import BlockRenderer

        return str(BlockRenderer().render_blocks(self.blocks))

    def detail(self, detail: DocumentDetailView) -> DocumentDetailView:
        """The envelope with its head blocks narrowed to the selection."""
        if detail.head is None:
            return detail
        return detail.model_copy(
            update={"head": detail.head.model_copy(update={"blocks": self.blocks})}
        )


class BlockTextRenderer:
    """Project a block list to Markdown or linearised plain text.

    Every method is a classmethod: the renderer carries no state, so one
    instance is never needed. Blocks are separated by a blank line and the
    whole output is bounded by :attr:`MAX_OUTPUT`; when the bound cuts the
    document the result ends with an explicit marker instead of pretending to
    be complete.

    The Markdown projection is deliberately structural, not a Markdown engine:
    it emits the syntax for each block and escapes content where that syntax
    could be reopened by hostile input. The plain-text projection removes the
    markers and keeps the reading order.
    """

    MAX_OUTPUT: ClassVar[int] = 10 * 1024 * 1024
    SEPARATOR: ClassVar[str] = "\n\n"
    TRUNCATION: ClassVar[str] = "[output truncated]"

    #: A line that would open a new Markdown block if left alone.
    BLOCK_OPENER: ClassVar[re.Pattern[str]] = re.compile(
        r"^(\s{0,3})(?:#{1,6}\s|>|[-*+]\s|\d{1,9}[.)]\s|`{3,}|~{3,}|\||\$\$|(?:---|\*\*\*|___)\s*$)"
    )
    #: A fence line (opening or closing), used to balance a raw Markdown block.
    FENCE: ClassVar[re.Pattern[str]] = re.compile(r"^(`{3,}|~{3,})")

    @classmethod
    def markdown(cls, blocks: BlockList) -> str:
        """The Markdown projection of every block, bounded."""
        return cls._render(blocks, cls._markdown_of)

    @classmethod
    def text(cls, blocks: BlockList) -> str:
        """The plain-text projection of every block, bounded."""
        return cls._render(blocks, cls._text_of)

    # --- the bounded projection -------------------------------------------

    @classmethod
    def _render(cls, blocks: BlockList, project: Callable[[Block], str]) -> str:
        """Join projected blocks, cutting at :attr:`MAX_OUTPUT` if needed."""
        marker = f"{cls.SEPARATOR}{cls.TRUNCATION}"
        budget = max(cls.MAX_OUTPUT - len(marker), 0)
        pieces: list[str] = []
        size = 0
        truncated = False
        for block in blocks.blocks():
            piece = project(block)
            if not piece:
                continue
            separator = len(cls.SEPARATOR) if pieces else 0
            if size + separator + len(piece) > budget:
                room = budget - size - separator
                if room > 0:
                    pieces.append(piece[:room])
                truncated = True
                break
            pieces.append(piece)
            size += separator + len(piece)
        body = cls.SEPARATOR.join(pieces)
        return f"{body}{marker}" if truncated else body

    # --- per-block Markdown ----------------------------------------------

    @classmethod
    def _markdown_of(cls, block: Block) -> str:
        """One typed block as Markdown."""
        if isinstance(block, ParagraphBlock):
            return cls._escape_line_starts(block.markdown())
        if isinstance(block, HeadingBlock):
            return f"{'#' * block.level} {cls._one_line(block.markdown())}"
        if isinstance(block, ListBlock):
            return cls._list_markdown(block)
        if isinstance(block, TableBlock):
            return cls._table_markdown(block)
        if isinstance(block, QuoteBlock):
            return cls._quote_markdown(block)
        if isinstance(block, CodeBlock):
            return cls._fenced(block.plain_text, block.language)
        if isinstance(block, MarkdownBlock):
            return cls._balanced(block.markdown())
        if isinstance(block, LatexBlock):
            return cls._math_markdown(block)
        if isinstance(block, MermaidBlock):
            return cls._fenced(block.plain_text, "mermaid")
        if isinstance(block, ImageBlock):
            return cls._image_markdown(block)
        if isinstance(block, MediaBlock):
            return cls._media_markdown(block)
        if isinstance(block, ChemistryBlock):
            return cls._chemistry_markdown(block)
        if isinstance(block, CardBlock):
            return cls._card_markdown(block)
        if isinstance(block, DividerBlock):
            return "---"
        if isinstance(block, EmbedBlock):
            title = cls._escape_brackets(block.title or str(block.url))
            return f"[{title}](<{block.url}>)"
        if isinstance(block, GroupBlock):
            return cls.SEPARATOR.join(
                part for part in (cls._markdown_of(child) for child in block.blocks) if part
            )
        return ""

    @classmethod
    def _list_markdown(cls, block: ListBlock) -> str:
        """A bullet or numbered list; continuation lines stay inside the item."""
        lines: list[str] = []
        for position, item in enumerate(block.items, start=1):
            marker = f"{position}. " if block.ordered else "- "
            first, *rest = item.split("\n")
            lines.append(f"{marker}{first}")
            indent = " " * len(marker)
            lines.extend(
                f"{indent}{cls._escape_line_starts(line)}" if line else "" for line in rest
            )
        return "\n".join(lines)

    @classmethod
    def _table_markdown(cls, block: TableBlock) -> str:
        """A pipe table; the first row is the header (an explicit one wins).

        The delimiter row carries the authored column alignment; emphasis rows
        are presentational and change nothing here.
        """
        rows = [tuple(block.header)] if block.header else []
        rows.extend(tuple(row) for row in block.rows)
        if not rows:
            return ""
        width = len(rows[0])
        lines = [cls._table_row(rows[0]), cls._table_row(cls._alignments_of(block, width))]
        lines.extend(cls._table_row(row) for row in rows[1:])
        return "\n".join(lines)

    @classmethod
    def _alignments_of(cls, block: TableBlock, width: int) -> tuple[str, ...]:
        """The delimiter cells of one table, one per column."""
        if not block.column_align:
            return ("---",) * width
        markers = {
            TableColumnAlign.START: "---",
            TableColumnAlign.CENTER: ":---:",
            TableColumnAlign.END: "---:",
        }
        return tuple(markers[align] for align in block.column_align)

    @classmethod
    def _table_row(cls, cells: tuple[str, ...]) -> str:
        """One pipe-table row with each cell escaped."""
        escaped = (cls._table_cell(cell) for cell in cells)
        return f"| {' | '.join(escaped)} |"

    @classmethod
    def _table_cell(cls, value: str) -> str:
        """Escape the pipe and flatten newlines so the row cannot be split."""
        text = value.replace("\\", "\\\\").replace("|", "\\|")
        return re.sub(r"[\r\n]+", " ", text).strip()

    @classmethod
    def _quote_markdown(cls, block: QuoteBlock) -> str:
        """A blockquote; every line stays quoted, attribution included."""
        lines = [f"> {line}" if line else ">" for line in block.markdown().split("\n")]
        if block.attribution:
            lines.append(f"> -- {cls._one_line(block.attribution)}")
        return "\n".join(lines)

    @classmethod
    def _math_markdown(cls, block: LatexBlock) -> str:
        """A formula in the delimiters its own source cannot close early."""
        source = block.plain_text
        if block.display:
            if "$$" not in source:
                return f"$$\n{source}\n$$"
            return f"\\[\n{source}\n\\]"
        if "$" not in source:
            return f"${source}$"
        return f"\\({source}\\)"

    @classmethod
    def _image_markdown(cls, block: ImageBlock) -> str:
        """An image reference by media id (never a path) plus its caption."""
        alt = cls._escape_brackets(block.alt)
        line = f"![{alt}](media:{block.media_id})"
        if block.caption:
            caption = cls._escape_brackets(block.caption).replace("*", "\\*")
            line = f"{line}{cls.SEPARATOR}*{caption}*"
        return line

    @classmethod
    def _media_markdown(cls, block: MediaBlock) -> str:
        """One media asset by id: a labelled link, then its own prose.

        The label is a single line by the model's own rules, and every bracket
        in it is escaped, so a hostile title cannot close the label and open a
        second link. The prose (a transcript or a description) follows as an
        ordinary paragraph with its line starts escaped, so it cannot reopen a
        block either.
        """
        title = cls._escape_brackets(block.media_title)
        line = f"[{block.MEDIA_LABEL}: {title}](media:{block.media_id})"
        prose = block.media_prose
        if prose:
            line = f"{line}{cls.SEPARATOR}{cls._escape_line_starts(prose)}"
        return line

    @classmethod
    def _chemistry_markdown(cls, block: ChemistryBlock) -> str:
        """Chemical source as text: a mhchem formula or a written notation.

        A reaction or a formula is display math -- the drawing is the formula
        itself. A structure is never drawn here: its name and its notation plus
        source stand in, which is what a reader without chemistry rendering
        gets anyway. ``alt`` is not repeated: it describes a drawing this
        projection does not make.
        """
        parts: list[str] = []
        if block.compound_name:
            parts.append(cls._escape_line_starts(cls._one_line(block.compound_name)))
        if block.kind is ChemistryKind.STRUCTURE:
            parts.extend(cls._structure_markdown(block))
        else:
            parts.append(cls._formula_markdown(block.source))
        if block.conditions:
            note = cls._one_line(cls._escape_line_starts(block.conditions))
            parts.append(f"Conditions: {note}")
        if block.caption:
            caption = cls._escape_brackets(block.caption).replace("*", "\\*")
            parts.append(f"*{caption}*")
        return cls.SEPARATOR.join(parts)

    @classmethod
    def _formula_markdown(cls, source: str) -> str:
        """A one-line mhchem source in delimiters its own text cannot close."""
        command = f"\\ce{{{source}}}"
        if "$" not in source:
            return f"$$ {command} $$"
        if "\\]" not in source:
            return f"\\[ {command} \\]"
        # A source carrying both delimiters cannot be matched safely, so it
        # degrades to a fenced block: readable, bounded and inert.
        return cls._fenced(source, "chem")

    @classmethod
    def _structure_markdown(cls, block: ChemistryBlock) -> list[str]:
        """A structure as ``notation: source``; a molfile keeps its own lines."""
        notation = block.notation.value if block.notation is not None else "structure"
        if "\n" not in block.source:
            # The notation prefix keeps the hostile part off the line start,
            # and escaping the brackets stops it opening a link of its own.
            return [f"{notation}: {cls._escape_brackets(block.source)}"]
        return [f"{notation}:", cls._fenced(block.source, notation)]

    @classmethod
    def _card_markdown(cls, block: CardBlock) -> str:
        """A card as a linear run: eyebrow, title, body, image, link.

        The title is one line, the body keeps its lines; both reuse the inline
        AST's own Markdown and then escape line starts, so a hostile body cannot
        open a heading, a list or a table in the middle of the card. Both the
        image alt and the link label are escaped, so neither can close its own
        bracket and invent a second destination.
        """
        parts: list[str] = []
        if block.eyebrow:
            eyebrow = cls._escape_brackets(block.eyebrow).replace("*", "\\*")
            parts.append(f"*{eyebrow}*")
        title = cls._one_line("".join(node.markdown() for node in block.title))
        if title:
            parts.append(cls._escape_line_starts(title))
        body = "".join(node.markdown() for node in block.body)
        if body.strip():
            parts.append(cls._escape_line_starts(body))
        if block.image_media_id is not None:
            alt = cls._escape_brackets(block.image_alt or "")
            parts.append(f"![{alt}](media:{block.image_media_id})")
        if block.link_url is not None and block.link_label is not None:
            label = cls._escape_brackets(block.link_label)
            parts.append(f"[{label}](<{block.link_url}>)")
        return cls.SEPARATOR.join(parts)

    @classmethod
    def _fenced(cls, source: str, language: str | None) -> str:
        """A fenced code block whose fence outlives every backtick run."""
        longest = 0
        current = 0
        for character in source:
            current = current + 1 if character == "`" else 0
            longest = max(longest, current)
        fence = "`" * max(3, longest + 1)
        body = source if source.endswith("\n") else f"{source}\n"
        return f"{fence}{language or ''}\n{body}{fence}"

    @classmethod
    def _balanced(cls, source: str) -> str:
        """Close a fence the Markdown block left open, so it cannot swallow the rest."""
        opening: str | None = None
        for line in source.split("\n"):
            stripped = line.lstrip()
            if opening is None:
                match = cls.FENCE.match(stripped)
                if match:
                    opening = match.group(1)
            else:
                character = re.escape(opening[0])
                if re.match(rf"^{character}{{{len(opening)},}}\s*$", stripped):
                    opening = None
        if opening is None:
            return source
        return f"{source.rstrip(chr(10))}\n{opening}"

    @classmethod
    def _escape_line_starts(cls, text: str) -> str:
        """Escape lines that hostile text would turn into a new Markdown block."""
        escaped: list[str] = []
        for line in text.split("\n"):
            match = cls.BLOCK_OPENER.match(line)
            if match is None or line.startswith("\\"):
                escaped.append(line)
                continue
            indent = match.group(1)
            escaped.append(f"{indent}\\{line[len(indent) :]}")
        return "\n".join(escaped)

    @classmethod
    def _one_line(cls, text: str) -> str:
        """Collapse a multi-line payload into the single line a marker needs."""
        return re.sub(r"\s*\n\s*", " ", text).strip()

    @classmethod
    def _escape_brackets(cls, text: str) -> str:
        """Escape the brackets that would end a Markdown label."""
        return cls._one_line(text).replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")

    # --- per-block plain text --------------------------------------------

    @classmethod
    def _text_of(cls, block: Block) -> str:
        """One typed block as readable plain text."""
        if isinstance(block, ParagraphBlock):
            return block.plain_text
        if isinstance(block, HeadingBlock):
            return block.plain_text
        if isinstance(block, ListBlock):
            return cls._list_text(block)
        if isinstance(block, TableBlock):
            return cls._table_text(block)
        if isinstance(block, QuoteBlock):
            attribution = f"\n-- {block.attribution}" if block.attribution else ""
            return f"{block.plain_text}{attribution}"
        if isinstance(block, CodeBlock):
            return cls._indented(block.plain_text)
        if isinstance(block, MarkdownBlock):
            return block.plain_text
        if isinstance(block, LatexBlock):
            return block.plain_text
        if isinstance(block, MermaidBlock):
            return f"[Diagram]\n{block.plain_text}"
        if isinstance(block, ImageBlock):
            label = f"[Image: {block.alt}]" if block.alt else "[Image]"
            return f"{label}\n{block.caption}" if block.caption else label
        if isinstance(block, MediaBlock):
            return block.plain_text
        if isinstance(block, ChemistryBlock):
            return block.plain_text
        if isinstance(block, CardBlock):
            return block.plain_text
        if isinstance(block, DividerBlock):
            return "---"
        if isinstance(block, EmbedBlock):
            title = block.title.strip()
            return f"{title}: {block.url}" if title else str(block.url)
        if isinstance(block, GroupBlock):
            return cls.SEPARATOR.join(
                part for part in (cls._text_of(child) for child in block.blocks) if part
            )
        return ""

    @classmethod
    def _list_text(cls, block: ListBlock) -> str:
        """The same markers as Markdown, without any other syntax."""
        lines: list[str] = []
        for position, item in enumerate(block.items, start=1):
            marker = f"{position}. " if block.ordered else "- "
            first, *rest = item.split("\n")
            lines.append(f"{marker}{first}")
            lines.extend(f"  {line}" for line in rest)
        return "\n".join(lines)

    @classmethod
    def _table_text(cls, block: TableBlock) -> str:
        """Every row (header included) as ``cell | cell``."""
        rows = ([tuple(block.header)] if block.header else []) + [tuple(row) for row in block.rows]
        return "\n".join(
            " | ".join(re.sub(r"[\r\n]+", " ", cell).strip() for cell in row) for row in rows
        )

    @classmethod
    def _indented(cls, source: str) -> str:
        """A code block in the classic four-space text form."""
        return "\n".join(f"    {line}" if line else "" for line in source.split("\n"))
