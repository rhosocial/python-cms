# src/rhosocial/cms/domain/search.py
"""Search values: projected text, tokenisation, matching, ranking and snippets.

This module is the protocol-free half of search. It knows a block tree, an
inline AST, a locale and a query string -- and nothing about SQL, HTTP or MCP:

- :class:`SearchTextProjector` turns a version's :class:`BlockList` into the
  text a lexical index stores (the per-block rule of the search design);
- :class:`SearchLanguage` maps a locale onto a PostgreSQL text-search
  configuration name and answers whether a locale is CJK;
- :class:`CjkBigrams` is the character-bigram fallback for scripts without a
  parser (no CJK tokeniser exists on the target server);
- :class:`SearchTerms` parses the ``websearch_to_tsquery``-style input, and
  :class:`SearchMatcher` / :class:`LexicalRanker` / :class:`Headline` are the
  deterministic in-memory mirror used by the fake repository and its tests;
- :class:`SearchIntent` is the model's only structured output -- labels, never
  SQL -- and :class:`SearchIntentCompiler` turns it into :class:`SearchFilters`
  (ids) or a tuple of :class:`FilterIssue`, the deterministic half of
  natural-language search.

The PostgreSQL implementation ranks in SQL; this module is what keeps the two
answers comparable, and what lets the whole query path run without a database.
"""

from __future__ import annotations

import base64
import html
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from enum import StrEnum
from typing import ClassVar, Protocol
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .blocks import (
    AudioBlock,
    Block,
    BlockList,
    CardBlock,
    ChemistryBlock,
    CodeBlock,
    DividerBlock,
    DocumentBlock,
    EmbedBlock,
    FileBlock,
    GroupBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    MermaidBlock,
    TableBlock,
    TextBlock,
    VideoBlock,
)
from .documents import DocumentStatus, Locale
from .inline import (
    CodeNode,
    EmphasisNode,
    InlineNode,
    LinkNode,
    MathNode,
    StrongNode,
    TextNode,
)

__all__ = [
    "AnswerRefusal",
    "BlockKind",
    "CjkBigrams",
    "CollectionLabels",
    "FilterCompilation",
    "FilterIssue",
    "FilterIssueReason",
    "FilterSlot",
    "FusedRank",
    "Headline",
    "LabelCandidate",
    "LabelResolver",
    "LabelSnapshot",
    "LabelSource",
    "LexicalRank",
    "LexicalRanker",
    "LocaleLabels",
    "ReciprocalRankFusion",
    "SEARCH_EXTRACTOR_VERSION",
    "SearchAnswer",
    "SearchAnswerer",
    "SearchCandidate",
    "SearchCitation",
    "SearchClause",
    "SearchCursor",
    "SearchDocument",
    "SearchFilters",
    "SearchGranularity",
    "SearchInlineText",
    "SearchIntent",
    "SearchIntentCompiler",
    "SearchMatcher",
    "SearchMode",
    "SearchPage",
    "SearchPhrase",
    "SearchPlan",
    "SearchPlanner",
    "SearchPlanStatus",
    "SearchProjection",
    "SearchRequest",
    "SearchScope",
    "SearchSort",
    "SearchSuggestRequest",
    "SearchSuggestion",
    "SearchSuggestionKind",
    "SearchTextProjector",
    "SearchTerms",
    "TagLabels",
    "TechnicalProjection",
    "TechnicalProjector",
]


class SearchMode(StrEnum):
    """What the caller asked for; the effective mode may be narrower."""

    LEXICAL = "lexical"
    VECTOR = "vector"
    HYBRID = "hybrid"
    NATURAL = "natural"


class SearchScope(StrEnum):
    """Which versions a query may read."""

    HEAD = "head"
    PUBLISHED = "published"
    VERSION = "version"


class SearchGranularity(StrEnum):
    """Whether a result is one row per document or per block."""

    DOCUMENT = "document"
    BLOCK = "block"


class SearchSort(StrEnum):
    """The order of a result page."""

    RELEVANCE = "relevance"
    RECENT = "recent"
    TITLE = "title"


class SearchCursor(BaseModel):
    """An opaque page position, carried between requests as a URL token.

    The token is URL-safe base64 over a tiny JSON object, so it is opaque to a
    caller yet deterministic to this value object: the same position always
    encodes to the same token. This slice carries an offset into the ranked
    list; the page order is stable (score, update time, document id), so the
    same offset names the same page while the corpus is unchanged.

    Decoding is total: any malformed, foreign or out-of-range token raises one
    readable ``ValueError`` that the input model turns into a validation error,
    never a server error.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    PREFIX: ClassVar[str] = "s1"
    MAX_OFFSET: ClassVar[int] = 10_000
    INVALID: ClassVar[str] = "the page cursor is not valid"

    offset: int = Field(ge=0, le=MAX_OFFSET)

    def encode(self) -> str:
        """The URL-safe token of this position."""
        payload = json.dumps(self.model_dump(mode="json"), separators=(",", ":")).encode("utf-8")
        body = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        return f"{self.PREFIX}.{body}"

    @classmethod
    def parse(cls, token: str) -> SearchCursor:
        """Decode one token, raising the one readable error on any defect."""
        prefix, _, body = str(token).partition(".")
        if prefix != cls.PREFIX or not body:
            raise ValueError(cls.INVALID)
        padding = "=" * (-len(body) % 4)
        try:
            data = json.loads(base64.urlsafe_b64decode(body + padding))
        except (ValueError, TypeError) as exc:
            raise ValueError(cls.INVALID) from exc
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise ValueError(cls.INVALID) from exc


class SearchSuggestionKind(StrEnum):
    """What a completion names: a document title or a tag."""

    TITLE = "title"
    TAG = "tag"


class BlockKind(StrEnum):
    """The closed block-type vocabulary, one member per block ``type`` literal.

    It is a filter vocabulary, not a second block model: the values are exactly
    the discriminators of the block union, so a filter can never name a type
    the domain cannot store.
    """

    PARAGRAPH = "paragraph"
    HEADING = "heading"
    LIST = "list"
    TABLE = "table"
    QUOTE = "quote"
    CODE = "code"
    MARKDOWN = "markdown"
    LATEX = "latex"
    MERMAID = "mermaid"
    IMAGE = "image"
    DIVIDER = "divider"
    EMBED = "embed"
    AUDIO = "audio"
    VIDEO = "video"
    FILE = "file"
    DOCUMENT = "document"
    CHEMISTRY = "chemistry"
    CARD = "card"
    GROUP = "group"


class SearchLanguage:
    """The PostgreSQL text-search configuration of one document locale.

    The mapping is the design's: the five stemmed configurations for the
    languages that have one, ``simple`` for everything else (a script the
    stemmer does not know would only get invented tokens). CJK locales are the
    ones the bigram column is consulted for.
    """

    DEFAULT: ClassVar[str] = "simple"
    CONFIGURATIONS: ClassVar[dict[str, str]] = {
        "en": "english",
        "fr": "french",
        "es": "spanish",
        "ru": "russian",
        "ar": "arabic",
    }
    #: Every configuration the projection can hold, in resolution order.
    ALL: ClassVar[tuple[str, ...]] = (
        "english",
        "french",
        "spanish",
        "russian",
        "arabic",
        "simple",
    )
    CJK_PRIMARIES: ClassVar[frozenset[str]] = frozenset({"zh", "ja", "ko"})

    @classmethod
    def primary(cls, locale: Locale | str) -> str:
        """The primary subtag of a locale tag, lowercased."""
        return str(locale).split("-")[0].split("_")[0].lower()

    @classmethod
    def of(cls, locale: Locale | str) -> str:
        """The ``regconfig`` name the projection stores for ``locale``."""
        return cls.CONFIGURATIONS.get(cls.primary(locale), cls.DEFAULT)

    @classmethod
    def is_cjk(cls, locale: Locale | str) -> bool:
        """Whether a document in this locale gets the bigram signal."""
        return cls.primary(locale) in cls.CJK_PRIMARIES

    @classmethod
    def for_locales(cls, locales: tuple[Locale, ...]) -> tuple[str, ...]:
        """The distinct configurations of a locale filter (all six when empty)."""
        if not locales:
            return cls.ALL
        resolved: list[str] = []
        for locale in locales:
            name = cls.of(locale)
            if name not in resolved:
                resolved.append(name)
        return tuple(resolved)


class CjkBigrams:
    """Character bigrams of Han, Kana and Hangul runs.

    The server has no CJK parser, so a clause stays one lexeme and a two
    character word cannot match it. A bigram of the same run is the smallest
    unit that can be indexed without one; the ranges are the design's measured
    set (Han U+4E00-U+9FFF, Kana U+3040-U+30FF, Hangul U+AC00-U+D7AF).
    """

    RUN: ClassVar[re.Pattern[str]] = re.compile("[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+")

    @classmethod
    def runs(cls, text: str) -> tuple[str, ...]:
        """Every CJK run of ``text``, in order."""
        return tuple(cls.RUN.findall(text))

    @classmethod
    def of_run(cls, run: str) -> tuple[str, ...]:
        """The bigrams of one run; a single character is kept as itself."""
        if len(run) < 2:
            return (run,)
        return tuple(run[index : index + 2] for index in range(len(run) - 1))

    @classmethod
    def of(cls, text: str) -> tuple[str, ...]:
        """Every bigram of every CJK run of ``text``."""
        grams: list[str] = []
        for run in cls.runs(text):
            grams.extend(cls.of_run(run))
        return tuple(grams)

    @classmethod
    def present(cls, text: str) -> bool:
        """Whether ``text`` contains at least one CJK character."""
        return bool(cls.RUN.search(text))


class SearchInlineText:
    """The searchable text of one inline AST.

    Same walk as the readable projection for prose, with one deliberate
    difference: reference and footnote markers are not prose (``@figure-one``
    must not become a term), so they contribute nothing. Containers
    (strong, emphasis, link) contribute their children in order.
    """

    @classmethod
    def of(cls, nodes: tuple[InlineNode, ...]) -> str:
        """Join the searchable text of ``nodes`` in document order."""
        parts: list[str] = []
        for node in nodes:
            text = cls.node_text(node)
            if text:
                parts.append(text)
        return " ".join(parts)

    @classmethod
    def node_text(cls, node: InlineNode) -> str:
        """One node's contribution: its literal text or its children's."""
        if isinstance(node, (TextNode, CodeNode)):
            return node.text
        if isinstance(node, MathNode):
            return node.source
        if isinstance(node, (StrongNode, EmphasisNode, LinkNode)):
            return cls.of(node.children)
        return ""


class SearchProjection(BaseModel):
    """What one version projects into the lexical index."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    body: str
    block_count: int = Field(ge=0)


#: The version of the projection recipe: the text extracted from a block tree
#: and the vectors built from it. It is row data, never schema identity; bump
#: it when either half changes, and the backfill derives the rows again.
SEARCH_EXTRACTOR_VERSION: int = 4


class SearchTextProjector:
    """Projects a block tree to the text a lexical index stores.

    One rule per block type, exactly the design's table: text-bearing blocks
    index their inline AST, media blocks index their prose fields, chemistry
    indexes its named fields (never the notation token), a card indexes its
    eyebrow and link label around two ASTs, a group is its children, and a
    divider is nothing. Block ids, aliases, ``meta`` namespaces, media ids,
    MIME types, URLs and layout hints are identifiers or presentation, never
    text.
    """

    #: The rank weight of each field of ``index_text``: title first, because
    #: a hit in the title is worth more than one in the body.
    FIELD_WEIGHTS: ClassVar[tuple[tuple[str, int], ...]] = (
        ("title", 5),
        ("tags", 4),
        ("headings", 3),
        ("diagram", 3),
        ("summary", 2),
        ("body", 1),
        ("formula", 3),
        ("chemistry", 3),
        ("code", 1),
    )

    @classmethod
    def project(cls, blocks: BlockList) -> SearchProjection:
        """Project one version: the body text and the top-level block count."""
        parts = (cls.block_text(block) for block in blocks.root)
        body = "\n\n".join(part for part in parts if part)
        return SearchProjection(body=body, block_count=len(blocks.root))

    @classmethod
    def text_of(cls, blocks: BlockList) -> str:
        """Only the projected body, for callers that keep their own count."""
        return cls.project(blocks).body

    @classmethod
    def block_text(cls, block: Block) -> str:
        """The searchable text of one block, without its children's container."""
        if isinstance(block, GroupBlock):
            return cls.group_text(block)
        if isinstance(block, MermaidBlock):
            return MermaidText.index_text(block)
        if isinstance(block, TextBlock):
            return SearchInlineText.of(block.content).strip()
        if isinstance(block, ListBlock):
            return cls.joined(*block.items)
        if isinstance(block, TableBlock):
            return cls.table_text(block)
        if isinstance(block, ImageBlock):
            return cls.joined(block.alt, block.caption)
        if isinstance(block, EmbedBlock):
            return block.title.strip()
        if isinstance(block, AudioBlock):
            return cls.joined(block.title, block.transcript)
        if isinstance(block, VideoBlock):
            # Captions are a label, not prose; the transcript belongs to audio.
            return block.title.strip()
        if isinstance(block, FileBlock):
            return cls.joined(block.display_name, block.description)
        if isinstance(block, DocumentBlock):
            return cls.joined(block.display_name, block.description)
        if isinstance(block, ChemistryBlock):
            return cls.chemistry_text(block)
        if isinstance(block, CardBlock):
            return cls.card_text(block)
        if isinstance(block, DividerBlock):
            return ""
        return ""

    @classmethod
    def group_text(cls, block: GroupBlock) -> str:
        """A group's children, depth-first, as one run of paragraphs."""
        parts = (cls.block_text(child) for child in block.blocks)
        return "\n\n".join(part for part in parts if part)

    @classmethod
    def table_text(cls, block: TableBlock) -> str:
        """Every header cell and every body cell, in reading order."""
        cells: list[str] = list(block.header)
        for row in block.rows:
            cells.extend(row)
        return cls.joined(*cells)

    @classmethod
    def chemistry_text(cls, block: ChemistryBlock) -> str:
        """The named fields of a chemistry block; the notation is a token."""
        return cls.joined(
            block.alt,
            block.caption,
            block.compound_name,
            block.source,
            block.conditions,
        )

    @classmethod
    def card_text(cls, block: CardBlock) -> str:
        """Eyebrow, title AST, body AST and link label, one run per line."""
        parts = (
            block.eyebrow,
            SearchInlineText.of(block.title),
            SearchInlineText.of(block.body),
            block.link_label,
        )
        return "\n".join(part for part in parts if part)

    @classmethod
    def joined(cls, *parts: str | None) -> str:
        """Non-empty parts joined by one space, in the order given."""
        return " ".join(part.strip() for part in parts if part and part.strip())

    @classmethod
    def weighted_index_text(cls, fields: Mapping[str, str]) -> str:
        """One text whose repetition of each field encodes its rank weight.

        A single pgroonga condition over one column can be scored on one index
        scan; carrying the field weights as repeated runs keeps the ranking
        weights without a multicolumn ``weights`` array (a named argument the
        expression layer cannot yet render). The fields absent from *fields*
        contribute nothing.
        """
        runs: list[str] = []
        for name, weight in cls.FIELD_WEIGHTS:
            value = (fields.get(name) or "").strip()
            if value:
                runs.extend([value] * weight)
        return "\n".join(runs)


class TechnicalProjection(BaseModel):
    """The typed technical text of one version, for the search projection."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    headings: str = ""
    diagram: str = ""
    formula: str = ""
    chemistry: str = ""
    code: str = ""
    code_languages: tuple[str, ...] = ()


class LatexText:
    """A deterministic, presentation-free form of one LaTeX formula.

    This is not a CAS: it strips layout commands, folds the common command
    spelling into its Unicode symbol, and drops braces/spacing. Two formulas
    that differ only in presentation therefore share one canonical string;
    formulas that differ mathematically do not.
    """

    SYMBOLS: ClassVar[dict[str, str]] = {
        "\\alpha": "α",
        "\\beta": "β",
        "\\gamma": "γ",
        "\\delta": "δ",
        "\\epsilon": "ε",
        "\\zeta": "ζ",
        "\\eta": "η",
        "\\theta": "θ",
        "\\iota": "ι",
        "\\kappa": "κ",
        "\\lambda": "λ",
        "\\mu": "μ",
        "\\nu": "ν",
        "\\xi": "ξ",
        "\\pi": "π",
        "\\rho": "ρ",
        "\\sigma": "σ",
        "\\tau": "τ",
        "\\upsilon": "υ",
        "\\phi": "φ",
        "\\chi": "χ",
        "\\psi": "ψ",
        "\\omega": "ω",
        "\\Gamma": "Γ",
        "\\Delta": "Δ",
        "\\Theta": "Θ",
        "\\Lambda": "Λ",
        "\\Xi": "Ξ",
        "\\Pi": "Π",
        "\\Sigma": "Σ",
        "\\Phi": "Φ",
        "\\Psi": "Ψ",
        "\\Omega": "Ω",
        "\\times": "×",
        "\\cdot": "·",
        "\\pm": "±",
        "\\mp": "∓",
        "\\le": "≤",
        "\\leq": "≤",
        "\\ge": "≥",
        "\\geq": "≥",
        "\\neq": "≠",
        "\\ne": "≠",
        "\\infty": "∞",
        "\\sqrt": "√",
        "\\sum": "∑",
        "\\prod": "∏",
        "\\int": "∫",
        "\\partial": "∂",
        "\\nabla": "∇",
        "\\to": "→",
        "\\rightarrow": "→",
        "\\leftarrow": "←",
        "\\mapsto": "↦",
        "\\in": "∈",
        "\\notin": "∉",
        "\\subset": "⊂",
        "\\supset": "⊃",
        "\\cup": "∪",
        "\\cap": "∩",
        "\\forall": "∀",
        "\\exists": "∃",
        "\\land": "∧",
        "\\lor": "∨",
        "\\neg": "¬",
        "\\frac": "/",
        "\\div": "÷",
    }

    PRESENTATION = re.compile(
        r"\\(?:left|right|big|Big|bigg|Bigg)(?=[.\[\]()])"
        r"|\\[,;!]|\\quad|\\qquad|\\displaystyle|\\textstyle"
    )

    @classmethod
    def canonical(cls, source: str) -> str:
        """The canonical string of one formula source."""
        text = source.strip()
        text = text.replace("$$", "").replace("$", "")
        text = cls.PRESENTATION.sub("", text)
        text = re.sub(r"\\(?:mathrm|text|operatorname)\{([^{}]*)\}", r"\1", text)
        for command, symbol in cls.SYMBOLS.items():
            text = text.replace(command, symbol)
        text = re.sub(r"\\[A-Za-z]+", " ", text)
        text = text.replace("{", "").replace("}", "")
        return " ".join(text.split())


class ChemistryText:
    """Canonical chemical text: mhchem wrappers, subscripts and arrows folded.

    Element case is significant (``Co`` is cobalt, ``CO`` is carbon monoxide),
    so the canonical string preserves it. Structures are kept as their source
    notation: canonicalising SMILES/InChI without a chemistry toolkit is not
    honest.
    """

    SUBSCRIPTS = str.maketrans("₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "01234567890123456789+-")

    @classmethod
    def canonical(cls, block: ChemistryBlock) -> str:
        """The searchable text of one chemistry block, source first.

        A structure is not formula text: SMILES/InChI/MOLFILE identity is the
        raw source (or a toolkit-derived InChIKey), so the generic chemistry
        field carries only its name and alt. Injecting a complex SMILES into
        the prose vector adds punctuation noise without making it canonical;
        structure search is a separate field and a separate decision.
        """
        if block.notation is not None:
            parts = [
                block.notation.value,
                (block.compound_name or "").strip(),
                (block.alt or "").strip(),
            ]
            return " ".join(part for part in parts if part)
        source = block.source.translate(cls.SUBSCRIPTS)
        source = re.sub(r"\\(?:ce|pu)\{([^{}]*)\}", r"\1", source)
        source = (
            source.replace("\\rightarrow", "->").replace("\\to", "->").replace("\\leftarrow", "<-")
        )
        source = re.sub(r"\\[A-Za-z]+", " ", source)
        source = source.replace("{", "").replace("}", "").replace("$", "")
        source = " ".join(source.split())
        name = (block.compound_name or "").strip()
        alt = (block.alt or "").strip()
        parts = [source]
        if name:
            parts.append(name)
        if alt and alt != name:
            parts.append(alt)
        return " ".join(part for part in parts if part)


class MermaidText:
    """The labels and prose of a Mermaid diagram, never its syntax.

    Mermaid is a diagram DSL: the searchable meaning is in node labels, edge
    labels, participants, messages, subgraph titles and the author's
    description. Arrows, keywords and punctuation are noise in a prose vector.
    Extraction is deliberately heuristic (there is no Mermaid parser in the
    process); labels it cannot see are still covered by the description.
    """

    KIND = re.compile(
        r"(?:flowchart|graph|sequenceDiagram|classDiagram|stateDiagram(?:-v2)?|"
        r"erDiagram|journey|gantt|pie|mindmap|timeline|quadrantChart|"
        r"xychart-beta|sankey-beta|block-beta|packet-beta|architecture-beta|gitGraph)"
    )
    EDGE = re.compile(r"\|([^|\n]+)\|")
    BRACKETS = (
        re.compile(r'\["([^"\n]+)"\]'),
        re.compile(r"\[([^\[\]\n]+)\]"),
        re.compile(r'\("([^"\n]+)"\)'),
        re.compile(r"\(\(([^()\n]+)\)\)"),
        re.compile(r"\{([^{}\n]+)\}"),
        re.compile(r'"([^"\n]+)"'),
    )
    MESSAGE = re.compile(r"(?m)^\s*[^\s:]+\s*(?:->>|-->>|-->|->|==>|--x|-x)\s*[^\s:]+:\s*(.+)$")
    ALIAS = re.compile(r"(?m)^\s*(?:participant|actor)\s+[^\s]+\s+as\s+(.+)$")
    SUBGRAPH = re.compile(r"(?m)^\s*subgraph\s+([^\n]+)")

    @classmethod
    def index_text(cls, block: MermaidBlock) -> str:
        """Description, diagram kind and visible labels as one text run."""
        raw = SearchInlineText.of(block.content)
        parts: list[str] = []
        kind = cls.KIND.search(raw)
        if kind:
            parts.append(kind.group(0))
        description = (block.description or "").strip()
        if description:
            parts.append(description)
        parts.extend(label.strip() for label in cls.EDGE.findall(raw) if label.strip())
        for pattern in cls.BRACKETS:
            parts.extend(label.strip() for label in pattern.findall(raw) if label.strip())
        parts.extend(label.strip() for label in cls.MESSAGE.findall(raw) if label.strip())
        parts.extend(label.strip() for label in cls.ALIAS.findall(raw) if label.strip())
        parts.extend(label.strip() for label in cls.SUBGRAPH.findall(raw) if label.strip())
        return " ".join(dict.fromkeys(parts))


class CodeText:
    """Language-aware tokens of a code/config block, with secret values masked.

    There is no SQL parser for source code: identifiers, flags and config keys
    are extracted here, and a value whose key looks secret is replaced before
    it can reach the projection -- the page never indexes a credential.
    """

    IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_.:$/-]*")
    FLAG = re.compile(r"--?[A-Za-z0-9][A-Za-z0-9_-]*")
    CONFIG_KEY = re.compile(r"^\s*[\"']?([A-Za-z_][A-Za-z0-9_.-]*)[\"']?\s*[:=]", re.MULTILINE)
    SECRET = re.compile(
        r"(?im)^(\s*[\"']?[A-Za-z0-9_.-]*(?:password|passwd|secret|token|"
        r"api[_-]?key|private[_-]?key)[A-Za-z0-9_.-]*[\"']?\s*[:=]\s*)(.*)$"
    )
    CONFIG_LANGUAGES: ClassVar[frozenset[str]] = frozenset(
        {"yaml", "yml", "json", "toml", "ini", "conf", "env", "properties", "hcl"}
    )

    @classmethod
    def redact(cls, text: str) -> str:
        """Mask a secret-looking assignment's value, keeping the key."""
        return cls.SECRET.sub(lambda match: match.group(1) + "[redacted]", text)

    @classmethod
    def index_text(cls, text: str, language: str | None) -> str:
        """Identifiers, flags and config keys as one space-separated token list."""
        text = cls.redact(text)
        tokens = cls.IDENTIFIER.findall(text) + cls.FLAG.findall(text)
        if language and language.lower() in cls.CONFIG_LANGUAGES:
            tokens.extend(cls.CONFIG_KEY.findall(text))
        return " ".join(
            sorted({token for token in tokens if len(token) > 1 and token != "[redacted]"})
        )


class TechnicalProjector:
    """Projects a block tree into the typed technical fields the index stores."""

    @classmethod
    def project(cls, blocks: BlockList) -> TechnicalProjection:
        """Headings, formulas, chemistry and code text of one version."""
        headings: list[str] = []
        diagrams: list[str] = []
        formulas: list[str] = []
        chemistry: list[str] = []
        code: list[str] = []
        languages: set[str] = set()
        for block in blocks.walk():
            if isinstance(block, HeadingBlock):
                heading = SearchTextProjector.block_text(block).strip()
                if heading:
                    headings.append(heading)
            if isinstance(block, MermaidBlock):
                diagrams.append(MermaidText.index_text(block))
            if isinstance(block, CodeBlock):
                if block.language:
                    languages.add(block.language.lower())
                code.append(
                    CodeText.index_text(SearchTextProjector.block_text(block), block.language)
                )
            elif isinstance(block, LatexBlock):
                formula = LatexText.canonical(SearchTextProjector.block_text(block))
                if formula:
                    formulas.append(formula)
            elif isinstance(block, ChemistryBlock):
                chemistry.append(ChemistryText.canonical(block))
            if isinstance(block, TextBlock):
                for node in cls.math_nodes(block.content):
                    formula = LatexText.canonical(node.source)
                    if formula:
                        formulas.append(formula)
        return TechnicalProjection(
            headings="\n".join(headings),
            diagram="\n".join(diagrams),
            formula="\n".join(formulas),
            chemistry="\n".join(chemistry),
            code="\n".join(code),
            code_languages=tuple(sorted(languages)),
        )

    @classmethod
    def math_nodes(cls, nodes: Iterable[InlineNode]) -> Iterable[MathNode]:
        """Every inline math node of one inline tree."""
        for node in nodes:
            if isinstance(node, MathNode):
                yield node
            children = getattr(node, "child_nodes", None)
            if children is not None:
                yield from cls.math_nodes(children())


class SearchPhrase(BaseModel):
    """One alternative of a clause: consecutive tokens that must co-occur."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tokens: tuple[str, ...] = Field(min_length=1)


class SearchClause(BaseModel):
    """One boolean unit: any alternative matches, or none may (negated)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    alternatives: tuple[SearchPhrase, ...] = Field(min_length=1)
    negated: bool = False

    def with_alternatives(self, *phrases: SearchPhrase) -> SearchClause:
        """A copy carrying the extra alternatives of an ``OR``."""
        return SearchClause(
            alternatives=(*self.alternatives, *phrases),
            negated=self.negated,
        )


class SearchTerms(BaseModel):
    """A parsed user query, in the shape ``websearch_to_tsquery`` accepts.

    The grammar is the subset the design relies on: whitespace-separated words
    are ANDed, a quoted run is one phrase, ``OR`` joins two alternatives and a
    leading ``-`` excludes. CJK runs are split into their bigrams (one ANDed
    clause each), mirroring ``search_cjk_query`` on the SQL side.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    raw: str
    clauses: tuple[SearchClause, ...] = ()

    @classmethod
    def parse(cls, text: str) -> SearchTerms:
        """Parse ``text`` into clauses; empty input yields no clauses."""
        clauses: list[SearchClause] = []
        join_next = False
        for segment in cls.segments(text):
            if not segment:
                continue
            if segment == "OR" and not join_next:
                join_next = True
                continue
            negated = len(segment) > 1 and segment.startswith("-")
            word = segment[1:] if negated else segment
            inner = cls.unquote(word)
            groups = cls.groups(inner, quoted=inner is not word)
            if not groups:
                continue
            if join_next and clauses and not negated:
                clauses[-1] = clauses[-1].with_alternatives(
                    *(SearchPhrase(tokens=group) for group in groups)
                )
            else:
                clauses.extend(
                    SearchClause(
                        alternatives=(SearchPhrase(tokens=group),),
                        negated=negated,
                    )
                    for group in groups
                )
            join_next = False
        return SearchTerms(raw=text, clauses=tuple(clauses))

    @classmethod
    def segments(cls, text: str) -> tuple[str, ...]:
        """Split on whitespace outside quotes, keeping quotes and ``-`` in place."""
        segments: list[str] = []
        current: list[str] = []
        quoted = False
        for character in text:
            if character == '"':
                quoted = not quoted
                current.append(character)
            elif character.isspace() and not quoted:
                if current:
                    segments.append("".join(current))
                    current = []
            else:
                current.append(character)
        if current:
            segments.append("".join(current))
        return tuple(segments)

    @staticmethod
    def unquote(word: str) -> str:
        """Drop one surrounding pair of double quotes."""
        if len(word) >= 2 and word.startswith('"') and word.endswith('"'):
            return word[1:-1]
        return word

    @classmethod
    def groups(cls, text: str, *, quoted: bool) -> tuple[tuple[str, ...], ...]:
        """Token groups: one phrase when quoted, one group per token otherwise.

        Quoted text keeps its tokens together; an unquoted run splits every
        token into its own group, which is the AND of the tsquery form.
        """
        tokens = QueryTokens.of(text)
        if not tokens:
            return ()
        if quoted:
            return (tokens,)
        return tuple((token,) for token in tokens)

    @classmethod
    def positive_tokens(cls, terms: SearchTerms) -> frozenset[str]:
        """Every token a non-negated clause may look for."""
        return frozenset(
            token
            for clause in terms.clauses
            if not clause.negated
            for phrase in clause.alternatives
            for token in phrase.tokens
        )


class QueryTokens:
    """Word and CJK-bigram tokens of one piece of text, in order."""

    PATTERN: ClassVar[re.Pattern[str]] = re.compile(
        "[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+|[^\\W_]+"
    )

    @classmethod
    def of(cls, text: str) -> tuple[str, ...]:
        """Tokenise lowercased text: words as-is, CJK runs as bigrams."""
        tokens: list[str] = []
        for match in cls.PATTERN.findall(text.lower()):
            if CjkBigrams.RUN.fullmatch(match):
                tokens.extend(CjkBigrams.of_run(match))
            else:
                tokens.append(match)
        return tuple(tokens)


class SearchMatcher:
    """Whether a token stream satisfies every parsed clause."""

    @classmethod
    def matches(cls, terms: SearchTerms, tokens: tuple[str, ...]) -> bool:
        """True when every positive clause occurs and no negative one does."""
        if not terms.clauses:
            return False
        positive = False
        for clause in terms.clauses:
            found = any(cls.contains(tokens, phrase.tokens) for phrase in clause.alternatives)
            if clause.negated:
                if found:
                    return False
            else:
                positive = True
                if not found:
                    return False
        return positive

    @classmethod
    def contains(cls, tokens: tuple[str, ...], phrase: tuple[str, ...]) -> bool:
        """Whether ``phrase`` occurs as a consecutive run of ``tokens``."""
        return cls.occurrences(tokens, phrase) > 0

    @classmethod
    def occurrences(cls, tokens: tuple[str, ...], phrase: tuple[str, ...]) -> int:
        """How many times ``phrase`` occurs as a consecutive run."""
        size = len(phrase)
        if size == 0 or size > len(tokens):
            return 0
        return sum(
            1 for index in range(len(tokens) - size + 1) if tokens[index : index + size] == phrase
        )


class LexicalRank(BaseModel):
    """One document's lexical score and the fields that produced it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    score: float = Field(ge=0.0, le=1.0)
    title_hits: int = Field(ge=0)
    summary_hits: int = Field(ge=0)
    body_hits: int = Field(ge=0)


class LexicalRanker:
    """The in-memory mirror of ``ts_rank_cd`` with the design's field weights.

    Title weighs most and body least, in the same ratio as the default
    ``ts_rank_cd`` weights the projection assigns (A title, B summary, C body).
    The score is bounded into ``(0, 1)`` like the flag-32 form, so it stays
    comparable with a future cosine signal even though this slice only uses
    lexical ranking.
    """

    TITLE: ClassVar[float] = 1.0
    SUMMARY: ClassVar[float] = 0.4
    BODY: ClassVar[float] = 0.2

    @classmethod
    def rank(
        cls,
        *,
        title: str,
        summary: str | None,
        body: str,
        terms: SearchTerms,
    ) -> LexicalRank:
        """Score one document, or return zero when it does not match."""
        fields = {
            "title": QueryTokens.of(title),
            "summary": QueryTokens.of(summary or ""),
            "body": QueryTokens.of(body),
        }
        combined = fields["title"] + fields["summary"] + fields["body"]
        if not SearchMatcher.matches(terms, combined):
            return LexicalRank(score=0.0, title_hits=0, summary_hits=0, body_hits=0)
        weights = {"title": cls.TITLE, "summary": cls.SUMMARY, "body": cls.BODY}
        hits = dict.fromkeys(weights, 0)
        weighted = 0.0
        for clause in terms.clauses:
            if clause.negated:
                continue
            for field, tokens in fields.items():
                for phrase in clause.alternatives:
                    count = SearchMatcher.occurrences(tokens, phrase.tokens)
                    hits[field] += count
                    weighted += count * weights[field]
        return LexicalRank(
            score=weighted / (1.0 + weighted) if weighted > 0.0 else 0.0,
            title_hits=hits["title"],
            summary_hits=hits["summary"],
            body_hits=hits["body"],
        )


class Headline:
    """A bounded snippet with ``<mark>`` around the matched words.

    The in-memory mirror of ``ts_headline``: one fragment, at most the given
    number of words, at least the given minimum when the text is long enough,
    centred on the first match. The source text is HTML-escaped first, so the
    markers are the only tags in the result.
    """

    START: ClassVar[str] = "<mark>"
    END: ClassVar[str] = "</mark>"
    WORDS: ClassVar[re.Pattern[str]] = re.compile(r"\S+")
    MAX_WORDS: ClassVar[int] = 25
    MIN_WORDS: ClassVar[int] = 8

    @classmethod
    def of(
        cls,
        text: str,
        terms: SearchTerms,
        *,
        max_words: int = MAX_WORDS,
        min_words: int = MIN_WORDS,
    ) -> str:
        """The headline of ``text`` for ``terms`` (a bounded prefix if none)."""
        spans = [(match.start(), match.end()) for match in cls.WORDS.finditer(text)]
        if not spans:
            return ""
        wanted = SearchTerms.positive_tokens(terms)
        matched = [
            index for index, (start, end) in enumerate(spans) if cls.marks(text[start:end], wanted)
        ]
        if matched:
            first = matched[0]
            start = max(0, first - min_words)
            end = min(len(spans), start + max_words)
            if end - start < max_words:
                start = max(0, end - max_words)
        else:
            start, end = 0, min(len(spans), max_words)
        parts: list[str] = []
        cursor = spans[start][0]
        for index in range(start, end):
            begin, finish = spans[index]
            if begin > cursor:
                parts.append(html.escape(text[cursor:begin], quote=False))
            parts.append(cls.mark_word(text[begin:finish], wanted))
            cursor = finish
        result = "".join(parts)
        if start > 0:
            result = "\u2026" + result
        if end < len(spans):
            result = result + "\u2026"
        return result

    @classmethod
    def marks(cls, word: str, wanted: frozenset[str]) -> list[tuple[int, int]]:
        """The character spans of ``word`` carrying a wanted token.

        A Latin token marks itself; a CJK run marks each matching bigram, so a
        two-character query highlights exactly the two characters it matched.
        Overlapping spans are merged, in order.
        """
        found: list[tuple[int, int]] = []
        for match in QueryTokens.PATTERN.finditer(word.lower()):
            piece = match.group(0)
            if CjkBigrams.RUN.fullmatch(piece):
                for index in range(max(len(piece) - 1, 1)):
                    gram = piece[index : index + 2] if len(piece) > 1 else piece
                    if gram in wanted:
                        found.append((match.start() + index, match.start() + index + len(gram)))
            elif piece in wanted:
                found.append((match.start(), match.end()))
        merged: list[tuple[int, int]] = []
        for start, end in sorted(found):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return merged

    @classmethod
    def mark_word(cls, word: str, wanted: frozenset[str]) -> str:
        """One word with its matched spans marked, the rest escaped."""
        spans = cls.marks(word, wanted)
        if not spans:
            return html.escape(word, quote=False)
        parts: list[str] = []
        cursor = 0
        for start, end in spans:
            if end <= cursor:
                continue
            start = max(start, cursor)
            parts.append(html.escape(word[cursor:start], quote=False))
            parts.append(f"{cls.START}{html.escape(word[start:end], quote=False)}{cls.END}")
            cursor = end
        parts.append(html.escape(word[cursor:], quote=False))
        return "".join(parts)


class FusedRank(BaseModel):
    """One entry of a fusion: a ranked key and the score that ordered it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    score: float = Field(ge=0.0)


class ReciprocalRankFusion:
    """Fuses several ranked lists into one order by reciprocal rank.

    ``score(key) = sum over the lists holding it of weight / (k + rank)`` with
    ranks starting at 1. Ranks, not scores, are fused because a lexical rank
    and a cosine distance are not on the same scale: the fused value only
    orders, it is not a probability. A key repeated in one list counts once, at
    its first position; a list that is empty contributes nothing; a key absent
    from a list simply misses that list's term.

    The order is deterministic: the score decides, then the best position per
    list in the order the lists were given (so an equal score prefers the
    lexical list, which callers pass first), then the key itself. Keys are
    stringified on input, so UUIDs and plain words fuse the same way.
    """

    DEFAULT_K: ClassVar[int] = 60

    @classmethod
    def fuse(
        cls,
        ranked_lists: Sequence[Sequence[str]],
        *,
        k: int = DEFAULT_K,
        weights: Sequence[float] | None = None,
    ) -> tuple[FusedRank, ...]:
        """Fuse the lists, best first; empty input yields an empty result."""
        if k < 0:
            raise ValueError("k must not be negative")
        if weights is not None and len(weights) != len(ranked_lists):
            raise ValueError("one weight per ranked list")
        factors = tuple(weights) if weights is not None else (1.0,) * len(ranked_lists)
        positions = cls.positions(ranked_lists)
        scores = {
            key: sum(
                factor / (k + slots[index])
                for index, factor in enumerate(factors)
                if index in slots
            )
            for key, slots in positions.items()
        }
        ordered = sorted(
            positions,
            key=lambda key: (
                -scores[key],
                tuple(
                    positions[key].get(index, float("inf")) for index in range(len(ranked_lists))
                ),
                key,
            ),
        )
        return tuple(FusedRank(key=key, score=scores[key]) for key in ordered)

    @classmethod
    def positions(
        cls,
        ranked_lists: Sequence[Sequence[str]],
    ) -> dict[str, dict[int, int]]:
        """The first position of every key in every list that holds it."""
        found: dict[str, dict[int, int]] = {}
        for index, ranked in enumerate(ranked_lists):
            for position, raw in enumerate(ranked, start=1):
                found.setdefault(str(raw), {}).setdefault(index, position)
        return found


class SearchFilters(BaseModel):
    """The structured narrowing of a query; every field is optional.

    All values are typed (a locale is a :class:`Locale`, an id a UUID) and the
    cross-field rule -- an inverted time window -- is enforced here, not in an
    action (project rule 13).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_IDS: ClassVar[int] = 32
    MAX_CHANNELS: ClassVar[int] = 5
    CHANNEL: ClassVar[re.Pattern[str]] = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

    locales: tuple[Locale, ...] = Field(default=(), max_length=MAX_IDS)
    collection_ids: tuple[UUID, ...] = Field(default=(), max_length=MAX_IDS)
    tag_ids: tuple[UUID, ...] = Field(default=(), max_length=MAX_IDS)
    block_types: tuple[BlockKind, ...] = ()
    status: tuple[DocumentStatus, ...] = ()
    updated_after: AwareDatetime | None = None
    updated_before: AwareDatetime | None = None
    channels: tuple[str, ...] = Field(default=(), max_length=MAX_CHANNELS)
    sort: SearchSort = SearchSort.RELEVANCE

    @field_validator("channels")
    @classmethod
    def validate_channels(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """A channel is the same lowercase token publication uses."""
        for value in values:
            if not cls.CHANNEL.fullmatch(value):
                raise ValueError(f"channel {value!r} is not a lowercase token")
        if len(set(values)) != len(values):
            raise ValueError("channels are unique")
        return values

    @model_validator(mode="after")
    def enforce_window(self) -> SearchFilters:
        """An inverted time window is a conflict, not an empty result."""
        if (
            self.updated_after is not None
            and self.updated_before is not None
            and self.updated_after > self.updated_before
        ):
            raise ValueError("updated_after must not be later than updated_before")
        return self

    def locales_as_tags(self) -> tuple[str, ...]:
        """The locale filter in the stored tag spelling."""
        return tuple(str(locale) for locale in self.locales)

    def statuses_as_values(self) -> tuple[str, ...]:
        """The status filter in the stored column spelling."""
        return tuple(status.value for status in self.status)

    def block_type_values(self) -> tuple[str, ...]:
        """The block filter in the stored discriminator spelling."""
        return tuple(kind.value for kind in self.block_types)


class FilterSlot(StrEnum):
    """Which part of an intent an issue is about."""

    LOCALE = "locale"
    COLLECTION = "collection"
    TAG = "tag"
    BLOCK_TYPE = "block_type"
    STATUS = "status"
    TIME = "time"


class FilterIssueReason(StrEnum):
    """Why a filter could not be compiled."""

    UNKNOWN = "unknown"
    AMBIGUOUS = "ambiguous"
    CONFLICTS = "conflicts"
    UNSUPPORTED = "unsupported"


class LabelCandidate(BaseModel):
    """One row a label may name: the id it resolves to and the label to show.

    Labels are what a caller sees and what an issue echoes back; the id stays
    on this side of the port, so an issue can never leak an id of a row the
    caller may not read.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    label: str = Field(min_length=1, max_length=200)


class LocaleLabels:
    """Locale labels without a table: tags canonicalised by :class:`Locale`.

    A label is either a BCP 47 tag (``fr``, ``zh-cn``, ``zh_CN``) or a language
    name, English or native (``French``, ``français``, ``中文``). A name maps to
    its primary subtag first, so ``French`` and ``fr`` resolve alike. Nothing
    here touches the database: a locale is a tag, not a row.
    """

    LIMIT: ClassVar[int] = 20
    NAMES: ClassVar[dict[str, str]] = {
        "english": "en",
        "french": "fr",
        "spanish": "es",
        "russian": "ru",
        "arabic": "ar",
        "chinese": "zh",
        "mandarin": "zh",
        "français": "fr",
        "español": "es",
        "русский": "ru",
        "العربية": "ar",
        "中文": "zh",
        "汉语": "zh",
    }

    @classmethod
    def resolve(cls, label: str) -> Locale | None:
        """The locale ``label`` names, or ``None`` when it names none."""
        text = label.strip().replace("_", "-")
        if not text:
            return None
        named = cls.NAMES.get(text.casefold())
        if named is not None:
            return Locale(named)
        try:
            return Locale(text)
        except ValidationError:
            return None

    @classmethod
    def suggest(cls, label: str) -> tuple[str, ...]:
        """Known language names starting with ``label``, in table order."""
        folded = label.strip().casefold()
        if not folded:
            return ()
        names = tuple(name for name in cls.NAMES if name.casefold().startswith(folded))
        return names[: cls.LIMIT]


class LabelResolver(Protocol):
    """A bounded lookup from a label to the rows it may name.

    Implementations query their vocabulary with a ``LIMIT`` and return exact
    matches first, then prefix matches. The compiler sees at most ``LIMIT``
    rows per label and never an id the lookup did not return.
    """

    LIMIT: ClassVar[int]

    def resolve(self, label: str) -> tuple[LabelCandidate, ...]:
        """Candidates for ``label``, exact matches first, at most ``LIMIT``."""
        ...


class TagLabels(LabelResolver, Protocol):
    """The tag vocabulary as a bounded label lookup."""


class CollectionLabels(LabelResolver, Protocol):
    """The collection vocabulary as a bounded label lookup."""


class LabelSource(Protocol):
    """An async label vocabulary: one bounded read, then a sync lookup.

    ``load`` is the only I/O: it queries the owning repository for exactly the
    labels one intent named, at most ``LIMIT`` rows per label, case-insensitively
    and with exact matches ordered before prefixes. The returned snapshot is
    what :class:`SearchIntentCompiler` reads, so the compiler stays
    deterministic while the repository keeps its async-only port and a shared
    planner keeps no per-request state.
    """

    LIMIT: ClassVar[int]

    async def load(self, labels: Sequence[str]) -> LabelSnapshot:
        """Read the candidates of ``labels`` and return their bounded lookup."""
        ...


class LabelSnapshot:
    """A bounded label lookup over the labels one intent named.

    It is the :class:`TagLabels` / :class:`CollectionLabels` shape without any
    I/O of its own: an entry is keyed by the case-folded label and already
    ordered by the source (exact matches first, then prefixes, at most
    ``LIMIT``). A label the source did not load resolves to nothing, which the
    compiler reports as ``unknown`` rather than silently dropping.
    """

    LIMIT: ClassVar[int] = 20

    def __init__(self, entries: Mapping[str, tuple[LabelCandidate, ...]]) -> None:
        self._entries = {
            key.casefold(): tuple(value[: self.LIMIT]) for key, value in entries.items()
        }

    def resolve(self, label: str) -> tuple[LabelCandidate, ...]:
        """Candidates for ``label``, exact matches first, at most ``LIMIT``."""
        return self._entries.get(label.strip().casefold(), ())


class SearchIntent(BaseModel):
    """What a question asked for, in labels only -- ids are resolved later.

    This is the model's only structured output: it names languages,
    collections, tags, block types, statuses and a time window, and it can
    name nothing else -- no table, no column, no statement. Every label is
    resolved by :class:`SearchIntentCompiler`; the intent carries no id.

    Unlike :class:`SearchFilters`, an inverted time window is accepted here:
    it is reported as a ``conflicts`` issue at compile time, not raised while
    parsing the model's reply.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_KEYWORDS: ClassVar[int] = 500
    MAX_LABELS: ClassVar[int] = SearchFilters.MAX_IDS

    keywords: str = Field(min_length=1, max_length=MAX_KEYWORDS)
    locale_labels: tuple[str, ...] = Field(default=(), max_length=MAX_LABELS)
    collection_labels: tuple[str, ...] = Field(default=(), max_length=MAX_LABELS)
    tag_labels: tuple[str, ...] = Field(default=(), max_length=MAX_LABELS)
    block_types: tuple[BlockKind, ...] = Field(default=(), max_length=MAX_LABELS)
    status: tuple[DocumentStatus, ...] = Field(default=(), max_length=MAX_LABELS)
    updated_after: AwareDatetime | None = None
    updated_before: AwareDatetime | None = None
    scope: SearchScope = SearchScope.HEAD
    granularity: SearchGranularity = SearchGranularity.DOCUMENT
    wants_answer: bool = True

    @field_validator("keywords")
    @classmethod
    def normalize_keywords(cls, value: str) -> str:
        """Collapse whitespace and refuse an all-whitespace question."""
        collapsed = " ".join(value.split())
        if not collapsed:
            raise ValueError("keywords must not be blank")
        return collapsed

    @field_validator("locale_labels", "collection_labels", "tag_labels")
    @classmethod
    def normalize_labels(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """Strip labels and drop empty ones, keeping order and duplicates."""
        return tuple(label.strip() for label in values if label.strip())


class FilterIssue(BaseModel):
    """One reason a filter did not compile.

    ``message`` is a gettext key (``search.filter.<slot>.<reason>``), never
    prose, so every surface renders it in the asker's language.
    ``candidates`` are labels to show back, never ids.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    PREFIX: ClassVar[str] = "search.filter"
    MAX_CANDIDATES: ClassVar[int] = 20
    BLOCKING: ClassVar[frozenset[FilterIssueReason]] = frozenset(
        {
            FilterIssueReason.UNKNOWN,
            FilterIssueReason.AMBIGUOUS,
            FilterIssueReason.CONFLICTS,
        }
    )

    slot: FilterSlot
    reason: FilterIssueReason
    candidates: tuple[str, ...] = Field(default=(), max_length=MAX_CANDIDATES)
    message: str = Field(pattern=r"^search\.filter\.[a-z_]+\.[a-z_]+$")

    @property
    def blocks(self) -> bool:
        """Whether this issue stops the search from running as asked."""
        return self.reason in self.BLOCKING

    @classmethod
    def of(
        cls,
        slot: FilterSlot,
        reason: FilterIssueReason,
        candidates: tuple[str, ...] = (),
    ) -> FilterIssue:
        """The issue of one slot and reason, with its canonical message key."""
        return cls(
            slot=slot,
            reason=reason,
            candidates=candidates[: cls.MAX_CANDIDATES],
            message=f"{cls.PREFIX}.{slot.value}.{reason.value}",
        )


class FilterCompilation(BaseModel):
    """What reading an intent produced: typed filters, or typed issues.

    ``filters`` is present exactly when nothing blocks; ``issues`` say what
    did not resolve (with candidate labels); ``assumptions`` records the
    defaults that were filled in, as message keys, so an answer can state
    them. The invariant is enforced here, not in a caller.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    ASSUMPTION: ClassVar[re.Pattern[str]] = re.compile(r"^search\.assume\.[a-z0-9_.]+$")

    filters: SearchFilters | None = None
    issues: tuple[FilterIssue, ...] = ()
    assumptions: tuple[str, ...] = ()

    @field_validator("assumptions")
    @classmethod
    def validate_assumptions(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """An assumption is a message key, not prose."""
        for value in values:
            if not cls.ASSUMPTION.fullmatch(value):
                raise ValueError(f"assumption {value!r} is not a message key")
        return values

    @model_validator(mode="after")
    def enforce_blocking(self) -> FilterCompilation:
        """Filters are present exactly when no issue blocks."""
        blocking = any(issue.blocks for issue in self.issues)
        if blocking == (self.filters is not None):
            raise ValueError("filters are present exactly when no issue blocks")
        return self

    @property
    def ready(self) -> bool:
        """Whether a search can run: the filters compiled."""
        return self.filters is not None


class SearchIntentCompiler:
    """Compiles an intent's labels into typed filters, deterministically.

    Label resolution is bounded and table-backed only through the injected
    ports: locales are canonicalised in Python, tags and collections are
    looked up by their vocabulary. A label resolves only on an exact
    (case-folded) match; several candidates are ``ambiguous``, a lone prefix
    candidate is ``unknown`` with that suggestion, and nothing is ``unknown``
    without one. The compiler's whole output is a typed filter object or
    issues about it -- it never assembles SQL.
    """

    ASSUME_LOCALE_ALL: ClassVar[str] = "search.assume.locale.all"
    ASSUME_SCOPE_HEAD: ClassVar[str] = "search.assume.scope.head"
    ASSUME_LIMIT_20: ClassVar[str] = "search.assume.limit.20"

    @classmethod
    def compile(
        cls,
        intent: SearchIntent,
        *,
        tags: TagLabels,
        collections: CollectionLabels,
    ) -> FilterCompilation:
        """Compile one intent, or report what stops it."""
        issues: list[FilterIssue] = []
        locales = cls.locales(intent, issues)
        tag_ids = cls.lookup(FilterSlot.TAG, intent.tag_labels, tags.resolve, issues)
        collection_ids = cls.lookup(
            FilterSlot.COLLECTION, intent.collection_labels, collections.resolve, issues
        )
        cls.check_window(intent, issues)
        assumptions = cls.assumptions(intent)
        if any(issue.blocks for issue in issues):
            return FilterCompilation(filters=None, issues=tuple(issues), assumptions=assumptions)
        return FilterCompilation(
            filters=SearchFilters(
                locales=locales,
                collection_ids=collection_ids,
                tag_ids=tag_ids,
                block_types=intent.block_types,
                status=intent.status,
                updated_after=intent.updated_after,
                updated_before=intent.updated_before,
            ),
            issues=tuple(issues),
            assumptions=assumptions,
        )

    @classmethod
    def locales(cls, intent: SearchIntent, issues: list[FilterIssue]) -> tuple[Locale, ...]:
        """Resolve locale labels to unique locales in label order."""
        resolved: list[Locale] = []
        for label in intent.locale_labels:
            locale = LocaleLabels.resolve(label)
            if locale is None:
                issues.append(
                    FilterIssue.of(
                        FilterSlot.LOCALE,
                        FilterIssueReason.UNKNOWN,
                        LocaleLabels.suggest(label),
                    )
                )
            elif locale not in resolved:
                resolved.append(locale)
        return tuple(resolved)

    @classmethod
    def lookup(
        cls,
        slot: FilterSlot,
        labels: tuple[str, ...],
        resolve: Callable[[str], tuple[LabelCandidate, ...]],
        issues: list[FilterIssue],
    ) -> tuple[UUID, ...]:
        """Resolve labels to unique ids in label order, recording issues."""
        resolved: list[UUID] = []
        for label in labels:
            identifier, issue = cls.choose(slot, label, resolve(label))
            if issue is not None:
                issues.append(issue)
            elif identifier is not None and identifier not in resolved:
                resolved.append(identifier)
        return tuple(resolved)

    @classmethod
    def choose(
        cls,
        slot: FilterSlot,
        label: str,
        candidates: tuple[LabelCandidate, ...],
    ) -> tuple[UUID | None, FilterIssue | None]:
        """Pick the one row a label names, or the issue that says why not."""
        folded = label.casefold()
        exact = tuple(c for c in candidates if c.label.casefold() == folded)
        if len(exact) == 1:
            return exact[0].id, None
        if len(exact) > 1:
            return None, FilterIssue.of(slot, FilterIssueReason.AMBIGUOUS, cls.labels_of(exact))
        if len(candidates) > 1:
            return None, FilterIssue.of(
                slot, FilterIssueReason.AMBIGUOUS, cls.labels_of(candidates)
            )
        if len(candidates) == 1:
            return None, FilterIssue.of(slot, FilterIssueReason.UNKNOWN, cls.labels_of(candidates))
        return None, FilterIssue.of(slot, FilterIssueReason.UNKNOWN)

    @classmethod
    def check_window(cls, intent: SearchIntent, issues: list[FilterIssue]) -> None:
        """An inverted time window is a conflict, not an empty result."""
        if (
            intent.updated_after is not None
            and intent.updated_before is not None
            and intent.updated_after > intent.updated_before
        ):
            issues.append(FilterIssue.of(FilterSlot.TIME, FilterIssueReason.CONFLICTS))

    @classmethod
    def assumptions(cls, intent: SearchIntent) -> tuple[str, ...]:
        """The defaults a compiled search applies, as message keys."""
        assumptions: list[str] = []
        if not intent.locale_labels:
            assumptions.append(cls.ASSUME_LOCALE_ALL)
        if intent.scope is SearchScope.HEAD and "scope" not in intent.model_fields_set:
            assumptions.append(cls.ASSUME_SCOPE_HEAD)
        assumptions.append(cls.ASSUME_LIMIT_20)
        return tuple(assumptions)

    @staticmethod
    def labels_of(candidates: tuple[LabelCandidate, ...]) -> tuple[str, ...]:
        """The display labels of candidates, deduplicated in order."""
        return tuple(dict.fromkeys(candidate.label for candidate in candidates))


class SearchDocument(BaseModel):
    """One indexed document as a search result names it.

    It is the metadata of the hit, not the content: the projection row already
    holds the text, and a caller that wants the article reads it by id.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    version_id: UUID
    slug: str
    locale: str
    title: str
    updated_at: AwareDatetime
    collection_id: UUID | None = None
    tags: tuple[str, ...] = ()
    status: DocumentStatus | None = None


class SearchCandidate(BaseModel):
    """One ranked hit before the service projects it into the envelope.

    ``score`` is the value that ordered the page (the lexical rank, or the
    fused rank once a vector list was fused in); ``lexical`` and ``vector`` are
    the raw signals kept for tuning. ``vector`` is ``None`` when the hit was not
    part of a vector list, which is every hit of a lexical-only run.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: SearchDocument
    score: float = Field(ge=0.0)
    lexical: float = Field(ge=0.0)
    vector: float | None = Field(default=None, ge=0.0, le=1.0)
    headline: str = ""


class SearchPage(BaseModel):
    """One bounded page of ranked hits."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[SearchCandidate, ...] = ()
    truncated: bool = False


class SearchRequest(BaseModel):
    """The repository-level query: text plus the narrowing it runs under."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = Field(min_length=1)
    filters: SearchFilters = Field(default_factory=SearchFilters)
    scope: SearchScope = SearchScope.HEAD
    version_id: UUID | None = None
    limit: int = Field(default=20, ge=1, le=50)
    offset: int = Field(
        default=0,
        ge=0,
        description="How many ranked hits of the same query to skip.",
    )

    @model_validator(mode="after")
    def enforce_version(self) -> SearchRequest:
        """A version-scoped request names its version."""
        if self.scope is SearchScope.VERSION and self.version_id is None:
            raise ValueError("scope=version requires version_id")
        return self

    @property
    def terms(self) -> SearchTerms:
        """The parsed query text."""
        return SearchTerms.parse(self.text)


class SearchSuggestRequest(BaseModel):
    """One completion request over the title and tag vocabulary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    prefix: str = Field(min_length=1, max_length=100)
    kinds: tuple[SearchSuggestionKind, ...] = ()
    limit: int = Field(default=10, ge=1, le=20)

    def wants(self, kind: SearchSuggestionKind) -> bool:
        """Whether this request asks for ``kind`` (empty means both)."""
        return not self.kinds or kind in self.kinds


class SearchSuggestion(BaseModel):
    """One completion: an id, a label, what it names and how well it matches."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    label: str
    kind: SearchSuggestionKind
    score: float = Field(ge=0.0, le=1.0)


class SearchPlanStatus(StrEnum):
    """What a planner actually produced for one question."""

    PLANNED = "planned"
    DEGRADED = "degraded"


class SearchPlan(BaseModel):
    """What a natural-language planner proposes for one question.

    The planner only proposes: the CMS still runs retrieval, applies
    visibility and fuses. A plan never carries SQL, a mode of its own or any
    identity -- those are the caller's and the server's.

    ``text`` is always runnable: the planned keywords when the intent parsed,
    the reader's own question when it did not. ``status`` says which happened,
    ``intent`` keeps the model's labels for display, and ``issues`` /
    ``assumptions`` are the compiler's typed report (unknown or ambiguous
    labels with candidates, conflicts, and the defaults that were filled in).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = Field(min_length=1, max_length=500)
    filters: SearchFilters | None = None
    intent: SearchIntent | None = None
    issues: tuple[FilterIssue, ...] = ()
    assumptions: tuple[str, ...] = ()
    status: SearchPlanStatus = SearchPlanStatus.PLANNED
    failure: str = Field(
        default="",
        max_length=40,
        description="The typed failure that degraded the plan, or empty.",
    )

    @property
    def planned(self) -> bool:
        """Whether the model's intent was understood and compiled."""
        return self.status is SearchPlanStatus.PLANNED


class SearchPlanner(Protocol):
    """The planning port (python-nlq or any other implementation).

    It sees the question and returns a plan; it never sees the database,
    the viewer or the results, so it cannot widen what a caller may read.
    """

    async def plan(self, question: str) -> SearchPlan: ...


class AnswerRefusal(StrEnum):
    """Why an answer was not produced; ``none`` is the only non-refusal.

    ``unavailable`` is the explicit capability answer (no completion client),
    ``failed`` a synthesis that could not be trusted, ``low_confidence`` a
    reply that cited nothing or declined, ``no_results`` an empty hit set and
    ``budget`` a call the deployment's limits stopped.
    """

    NONE = "none"
    NO_RESULTS = "no_results"
    LOW_CONFIDENCE = "low_confidence"
    BUDGET = "budget"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"


class SearchCitation(BaseModel):
    """One excerpt an answer cites: its marker number and the hit behind it.

    ``rank`` is the 1-based position of the cited hit in the page the answer
    was synthesised from -- the number the answer's ``[n]`` marker carries.
    The identity is the immutable (document, version, block) triple, so a
    citation points at content that cannot move under it, never at a slug.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    rank: int = Field(ge=1)
    document_id: UUID
    version_id: UUID
    block_id: str | None = None
    title: str = Field(min_length=1, max_length=500)


class SearchAnswer(BaseModel):
    """The synthesized answer half of a search envelope.

    The prose carries ``[n]`` markers and every marker is a citation. A
    refusal is a normal outcome -- no hits, low confidence, budget, no
    capability, a failed synthesis -- and then the answer carries neither
    text nor citations. The text is bounded, a rank is listed once, and a
    rank can only name a hit the search already returned: the synthesizer
    enforces that last part against the excerpts it offered, because only it
    knows how many there were.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_TEXT: ClassVar[int] = 4_000
    MAX_CITATIONS: ClassVar[int] = 50

    text: str = Field(default="", max_length=MAX_TEXT)
    citations: tuple[SearchCitation, ...] = Field(default=(), max_length=MAX_CITATIONS)
    refused: bool = False
    refusal: AnswerRefusal = AnswerRefusal.NONE
    assumptions: tuple[str, ...] = ()

    @field_validator("citations")
    @classmethod
    def unique_ranks(cls, values: tuple[SearchCitation, ...]) -> tuple[SearchCitation, ...]:
        """One citation per marker: a repeated rank would render twice."""
        ranks = [citation.rank for citation in values]
        if len(set(ranks)) != len(ranks):
            raise ValueError("a citation rank is listed once")
        return values

    @model_validator(mode="after")
    def enforce_refusal(self) -> SearchAnswer:
        """A refusal names itself and carries nothing; an answer carries text."""
        if self.refused == (self.refusal is AnswerRefusal.NONE):
            raise ValueError("refused is true exactly when a refusal reason is set")
        if self.refused and (self.text or self.citations):
            raise ValueError("a refused answer carries no text and no citations")
        if not self.refused and not self.text.strip():
            raise ValueError("an answer carries text")
        return self

    @classmethod
    def grounded(
        cls,
        text: str,
        citations: tuple[SearchCitation, ...],
        assumptions: tuple[str, ...] = (),
    ) -> SearchAnswer:
        """A cited answer, still validated by this model."""
        return cls(text=text, citations=citations, assumptions=assumptions)

    @classmethod
    def refuse(
        cls,
        reason: AnswerRefusal = AnswerRefusal.UNAVAILABLE,
        assumptions: tuple[str, ...] = (),
    ) -> SearchAnswer:
        """A refusal with no content; ``none`` would not be a refusal."""
        if reason is AnswerRefusal.NONE:
            raise ValueError("a refusal names a reason other than none")
        return cls(refused=True, refusal=reason, assumptions=assumptions)


class SearchAnswerer(Protocol):
    """The answer-synthesis port: a question and retrieved hits, one answer.

    It receives only the hits the search already returned for this caller, so
    it cannot widen what the reader may see; it never sees the viewer, the
    filters, the database or another document. Implementations degrade to a
    refusal instead of raising: a missing answer is an outcome, not an error.
    """

    async def answer(
        self,
        question: str,
        hits: Sequence[SearchCandidate],
    ) -> SearchAnswer: ...
