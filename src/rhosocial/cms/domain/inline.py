# src/rhosocial/cms/domain/inline.py
"""Structured inline text: the AST a text-bearing block stores.

The AST is the only source of truth (plan decision D1). Plain text, Markdown
and HTML are projections computed from it, never written back over it. The
node vocabulary is deliberately small -- text, semantic emphasis, inline code,
links, in-document references, formulas and footnote markers -- because every
extra node is a promise the editor, the renderer and the diff must all keep.

The models are frozen, bounded and self-validating: a node knows its own
subtree size, depth and text length, so a hostile document cannot smuggle an
unbounded payload into a version row. HTML is a projection with its own
whitelist: text is escaped, only the tags the nodes themselves emit survive,
and link addresses are restricted to http(s), mailto and relative targets.
"""

from __future__ import annotations

import html
import re
import unicodedata
from typing import Annotated, ClassVar, Literal, Self
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "BlockContent",
    "CodeNode",
    "EmphasisNode",
    "FootnoteRefNode",
    "InlineNode",
    "InlineNodeBase",
    "InlineRules",
    "LinkNode",
    "MathNode",
    "ReferenceNode",
    "StrongNode",
    "TextNode",
]


class InlineRules:
    """Bounds and value rules shared by every inline node.

    The text bounds mirror the block text limit: one block's inline payload
    stays at most the size a plain-text block was allowed to be, so a version
    snapshot keeps its existing order of magnitude.
    """

    MAX_TEXT: ClassVar[int] = 20_000
    MAX_TOTAL_TEXT: ClassVar[int] = 20_000
    MAX_NODES: ClassVar[int] = 1_000
    MAX_DEPTH: ClassVar[int] = 8
    MAX_CHILDREN: ClassVar[int] = 100
    MAX_HREF: ClassVar[int] = 2_048
    MAX_TARGET: ClassVar[int] = 80
    BLOCK_ID: ClassVar[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    ALLOWED_SCHEMES: ClassVar[frozenset[str]] = frozenset({"http", "https", "mailto"})
    ALLOWED_CONTROL: ClassVar[frozenset[str]] = frozenset({"\n", "\t"})

    @classmethod
    def normalize(cls, value: str) -> str:
        """Canonicalise line endings to LF and reject control characters."""
        normalized = value.replace("\r\n", "\n").replace("\r", "\n")
        for character in normalized:
            if character in cls.ALLOWED_CONTROL:
                continue
            if unicodedata.category(character) == "Cc":
                raise ValueError(
                    f"inline text contains a disallowed control character U+{ord(character):04X}"
                )
        return normalized

    @classmethod
    def link(cls, value: str) -> str:
        """A link address: http(s), mailto or relative -- never a script scheme."""
        text = value.strip()
        if not text:
            raise ValueError("a link needs an address")
        if len(text) > cls.MAX_HREF:
            raise ValueError(f"a link address holds at most {cls.MAX_HREF} characters")
        for character in text:
            if unicodedata.category(character) == "Cc":
                raise ValueError("a link address contains a control character")
        parsed = urlsplit(text)
        scheme = parsed.scheme.lower()
        if scheme:
            if scheme not in cls.ALLOWED_SCHEMES:
                raise ValueError(f"link scheme {scheme!r} is not allowed")
            if scheme in {"http", "https"} and not parsed.netloc:
                raise ValueError("an http(s) link needs a host")
            if scheme == "mailto" and not parsed.path.strip():
                raise ValueError("a mailto link needs an address")
            return text
        if text.startswith(("//", "\\\\")) or "\\" in text:
            # A protocol-relative or backslash address would leave the site.
            raise ValueError("a relative link must not point at another host")
        return text

    @classmethod
    def target(cls, value: str) -> str:
        """A reference target: a block id or block name, bounded and clean."""
        text = value.strip()
        if not text:
            raise ValueError("a reference needs a target")
        if len(text) > cls.MAX_TARGET:
            raise ValueError(f"a reference target holds at most {cls.MAX_TARGET} characters")
        for character in text:
            if unicodedata.category(character) == "Cc":
                raise ValueError("a reference target contains a control character")
        if text.isdigit():
            raise ValueError("a pure-numeric reference would read like a section number")
        if cls.BLOCK_ID.fullmatch(text):
            return text
        for character in text:
            if character in "-_":
                continue
            if not (character.isalpha() or character.isdigit()):
                raise ValueError("a reference target is a block id or a block name")
        return text

    @classmethod
    def content(cls, nodes: tuple[InlineNode, ...]) -> tuple[InlineNode, ...]:
        """A block's whole inline payload: bounded, non-empty and visible.

        Individual nodes already bound their own subtree; this checks the
        sequence as a whole, which is the unit a block persists.
        """
        if not nodes:
            raise ValueError("a text-bearing block needs at least one inline node")
        total = sum(node.node_count() for node in nodes)
        if total > cls.MAX_NODES:
            raise ValueError(f"inline content holds at most {cls.MAX_NODES} nodes")
        if max(node.depth() for node in nodes) > cls.MAX_DEPTH:
            raise ValueError(f"inline content nests at most {cls.MAX_DEPTH} levels deep")
        text = "".join(node.plain_text() for node in nodes)
        if len(text) > cls.MAX_TOTAL_TEXT:
            raise ValueError(f"inline content holds at most {cls.MAX_TOTAL_TEXT} characters")
        if not text.strip():
            raise ValueError("inline content must contain visible text")
        return nodes


type InlineText = Annotated[
    str,
    Field(max_length=InlineRules.MAX_TEXT),
    AfterValidator(InlineRules.normalize),
]
type InlineHref = Annotated[
    str,
    Field(min_length=1, max_length=InlineRules.MAX_HREF),
    AfterValidator(InlineRules.link),
]
type InlineTarget = Annotated[
    str,
    Field(min_length=1, max_length=InlineRules.MAX_TARGET),
    AfterValidator(InlineRules.target),
]


class InlineNodeBase(BaseModel):
    """One node of the inline tree.

    A leaf overrides the projections; a container only declares its children,
    and the default methods walk them. Bounds are checked in the model itself
    (``enforce_bounds``), so an invalid tree cannot be constructed at all.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    def child_nodes(self) -> tuple[InlineNode, ...]:
        """The direct children of this node (none for a leaf)."""
        return ()

    def node_count(self) -> int:
        """This node plus every descendant."""
        return 1 + sum(child.node_count() for child in self.child_nodes())

    def depth(self) -> int:
        """How many levels this subtree spans (a leaf is one)."""
        return 1 + max((child.depth() for child in self.child_nodes()), default=0)

    def text_length(self) -> int:
        """Visible characters this subtree carries."""
        return sum(child.text_length() for child in self.child_nodes())

    def children_plain_text(self) -> str:
        """The plain-text projection of the children."""
        return "".join(child.plain_text() for child in self.child_nodes())

    def children_markdown(self) -> str:
        """The Markdown projection of the children."""
        return "".join(child.markdown() for child in self.child_nodes())

    def children_html(self) -> str:
        """The HTML projection of the children."""
        return "".join(child.html() for child in self.child_nodes())

    def plain_text(self) -> str:
        """The readable text, with every marker removed."""
        return self.children_plain_text()

    def markdown(self) -> str:
        """The Markdown projection."""
        return self.children_markdown()

    def html(self) -> str:
        """The escaped, whitelisted HTML projection."""
        return self.children_html()

    @model_validator(mode="after")
    def enforce_bounds(self) -> Self:
        """Every subtree stays inside the node, depth and text budgets."""
        if self.node_count() > InlineRules.MAX_NODES:
            raise ValueError(f"inline content holds at most {InlineRules.MAX_NODES} nodes")
        if self.depth() > InlineRules.MAX_DEPTH:
            raise ValueError(f"inline content nests at most {InlineRules.MAX_DEPTH} levels deep")
        if self.text_length() > InlineRules.MAX_TOTAL_TEXT:
            raise ValueError(
                f"inline content holds at most {InlineRules.MAX_TOTAL_TEXT} characters"
            )
        return self


class TextNode(InlineNodeBase):
    """A run of literal text."""

    kind: Literal["text"] = "text"
    text: InlineText

    def text_length(self) -> int:
        return len(self.text)

    def plain_text(self) -> str:
        return self.text

    def markdown(self) -> str:
        return self.text

    def html(self) -> str:
        return html.escape(self.text, quote=False)


class StrongNode(InlineNodeBase):
    """Semantic strong emphasis around child nodes."""

    kind: Literal["strong"] = "strong"
    children: tuple[InlineNode, ...] = Field(min_length=1, max_length=InlineRules.MAX_CHILDREN)

    def child_nodes(self) -> tuple[InlineNode, ...]:
        return self.children

    def markdown(self) -> str:
        return f"**{self.children_markdown()}**"

    def html(self) -> str:
        return f"<strong>{self.children_html()}</strong>"


class EmphasisNode(InlineNodeBase):
    """Semantic emphasis around child nodes."""

    kind: Literal["emphasis"] = "emphasis"
    children: tuple[InlineNode, ...] = Field(min_length=1, max_length=InlineRules.MAX_CHILDREN)

    def child_nodes(self) -> tuple[InlineNode, ...]:
        return self.children

    def markdown(self) -> str:
        return f"*{self.children_markdown()}*"

    def html(self) -> str:
        return f"<em>{self.children_html()}</em>"


class CodeNode(InlineNodeBase):
    """Inline code: literal text, never interpreted."""

    kind: Literal["code"] = "code"
    text: InlineText

    def text_length(self) -> int:
        return len(self.text)

    def longest_fence(self) -> int:
        """The longest backtick run in the text, for a safe Markdown span."""
        longest = current = 0
        for character in self.text:
            current = current + 1 if character == "`" else 0
            longest = max(longest, current)
        return longest

    def plain_text(self) -> str:
        return self.text

    def markdown(self) -> str:
        fence = "`" * (self.longest_fence() + 1)
        pad = " " if self.text[:1] in ("`", " ") or self.text[-1:] in ("`", " ") else ""
        return f"{fence}{pad}{self.text}{pad}{fence}"

    def html(self) -> str:
        return f"<code>{html.escape(self.text, quote=False)}</code>"


class LinkNode(InlineNodeBase):
    """A link with a validated address around child nodes."""

    kind: Literal["link"] = "link"
    href: InlineHref
    children: tuple[InlineNode, ...] = Field(min_length=1, max_length=InlineRules.MAX_CHILDREN)

    def child_nodes(self) -> tuple[InlineNode, ...]:
        return self.children

    def markdown(self) -> str:
        return f"[{self.children_markdown()}]({self.href})"

    def html(self) -> str:
        return (
            f'<a href="{html.escape(self.href, quote=True)}" '
            f'rel="noopener noreferrer">{self.children_html()}</a>'
        )


class ReferenceNode(InlineNodeBase):
    """A reference to another block by id or name, resolved at render time."""

    kind: Literal["reference"] = "reference"
    target: InlineTarget

    def plain_text(self) -> str:
        return f"@{self.target}"

    def markdown(self) -> str:
        return f"@{self.target}"

    def html(self) -> str:
        return f'<span class="cms-reference">@{html.escape(self.target)}</span>'


class MathNode(InlineNodeBase):
    """A formula's source plus whether it is displayed on its own line."""

    kind: Literal["math"] = "math"
    source: InlineText
    display: bool = False

    def text_length(self) -> int:
        return len(self.source)

    def plain_text(self) -> str:
        return self.source

    def markdown(self) -> str:
        return f"$${self.source}$$" if self.display else f"${self.source}$"

    def html(self) -> str:
        modifier = " cms-math-display" if self.display else ""
        return f'<span class="cms-math{modifier}">{html.escape(self.source, quote=False)}</span>'


class FootnoteRefNode(InlineNodeBase):
    """A marker pointing at a footnote block by id or name."""

    kind: Literal["footnote_ref"] = "footnote_ref"
    target: InlineTarget

    def plain_text(self) -> str:
        return f"[^{self.target}]"

    def markdown(self) -> str:
        return f"[^{self.target}]"

    def html(self) -> str:
        return f'<span class="cms-footnote-ref">[^{html.escape(self.target)}]</span>'


type InlineNode = Annotated[
    TextNode
    | StrongNode
    | EmphasisNode
    | CodeNode
    | LinkNode
    | ReferenceNode
    | MathNode
    | FootnoteRefNode,
    Field(discriminator="kind"),
]

type BlockContent = Annotated[tuple[InlineNode, ...], AfterValidator(InlineRules.content)]


class InlineNodes:
    """Finishes the recursive model wiring of the node vocabulary."""

    VOCABULARY: ClassVar[tuple[type[InlineNodeBase], ...]] = (
        TextNode,
        StrongNode,
        EmphasisNode,
        CodeNode,
        LinkNode,
        ReferenceNode,
        MathNode,
        FootnoteRefNode,
    )

    @classmethod
    def rebuild(cls) -> None:
        """Resolve the forward references now that the union alias exists."""
        for model in cls.VOCABULARY:
            model.model_rebuild()


InlineNodes.rebuild()
