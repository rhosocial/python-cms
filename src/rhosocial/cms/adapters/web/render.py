# src/rhosocial/cms/adapters/web/render.py
"""Whitelist rendering of document blocks to HTML fragments.

Block content is hostile input (project rule 5): nothing here trusts it.
Each block is turned into a small fragment built from escaped text and a
fixed vocabulary of tags, and the whole fragment then passes through
:class:`HtmlAllowlist`, which parses it again and keeps only the tags and
attributes on its list. A mistake in one renderer therefore cannot emit a
script, an event handler or a ``javascript:`` URL.

Markdown is a deliberately small projection -- paragraphs, headings, lists,
quotes, fenced code, emphasis, code spans and http(s) links -- not a general
Markdown engine. Raw HTML in any block is escaped, never passed through.

Three kinds of content need more than escaped text, and each has an explicit
no-JavaScript answer:

* **Formulas** (a ``latex`` block or an inline ``math`` node) are converted to
  MathML here, on the server, so the formula is readable with scripts off. The
  source travels in a ``data-latex`` attribute and the vendored KaTeX build
  typesets it in the browser when scripts are on; :class:`LatexMathML` covers a
  bounded TeX subset and falls back to the escaped source when a formula is
  outside it.
* **Diagrams** (a ``mermaid`` block) carry their source in a
  ``data-mermaid-source`` attribute and ship a labelled fallback -- the source
  in a ``pre`` -- that the vendored Mermaid bundle replaces in place. With
  scripts off the source stays visible, which is the degradation the plan
  requires (a backend cannot lay out a diagram without a renderer).
* **Code** (a ``code`` block) is highlighted here, on the server, by a small
  explicit lexer table keyed by the block's ``language``; an unknown language
  stays a plain ``pre``. A ``markdown`` block is never highlighted: its fenced
  code stays literal and its prose is the Markdown projection.

The sanitizer stays the last word for all of it: MathML elements and the
attribute carrying the source are on the allowlist (values restricted to fixed
vocabularies), so even a bug in a converter emits no script. What the browser
adds later -- KaTeX output, a Mermaid ``svg`` -- is inserted by our own module
scripts after the fragment was sanitised, never by widening the allowlist to
SVG. HTML also runs ``| safe`` nowhere: a fragment is a value, not a template.

A feed cannot run scripts, so the feed projection gets exactly these server
outputs (MathML for formulas, the labelled source for diagrams) while the
Markdown and plain-text projections keep returning the authored source.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Mapping, Sequence
from html.parser import HTMLParser
from typing import ClassVar, NamedTuple
from urllib.parse import urlsplit
from uuid import UUID

from markupsafe import Markup

from ...domain import (
    AudioBlock,
    Block,
    BlockList,
    CardBlock,
    ChemistryBlock,
    ChemistryKind,
    CodeBlock,
    DividerBlock,
    DocumentBlock,
    EmbedBlock,
    EmphasisNode,
    FileBlock,
    FootnoteRefNode,
    HeadingBlock,
    ImageBlock,
    InlineNode,
    LatexBlock,
    LinkNode,
    ListBlock,
    ListingBlock,
    MarkdownBlock,
    MathNode,
    MermaidBlock,
    ParagraphBlock,
    QuoteBlock,
    ReferenceNode,
    StrongNode,
    TableBlock,
    VideoBlock,
)
from ...domain.block_style import BlockStyle
from ...domain.blocks import GroupBlock
from ...domain.listings import ListingEntry
from ...domain.numbering import (
    NumberedEntry,
    NumberingPlan,
    NumberKind,
    NumberLabels,
    ReferenceResolution,
)
from ...domain.sections import SectionNode, SectionTree
from ...domain.structured_diff import TableSlice, TableSlicePartKind

__all__ = ["BlockRenderer", "CodeHighlighter", "HtmlAllowlist", "LatexMathML", "MarkdownProjection"]


class HtmlAllowlist(HTMLParser):
    """Rebuild an HTML fragment keeping only allowlisted tags and attributes.

    Disallowed elements are unwrapped (their text survives) except for the
    :attr:`SUPPRESSED` ones, whose content is dropped entirely. Text and
    attribute values are re-escaped on output, so the result is safe even
    when the input was not.
    """

    #: MathML elements the server-side formula converter may emit. MathML
    #: cannot run code; ``annotation-xml`` is deliberately absent because it
    #: may carry foreign markup.
    MATHML: frozenset[str] = frozenset(
        {
            "math",
            "mfrac",
            "mi",
            "mn",
            "mo",
            "mover",
            "mroot",
            "mrow",
            "msqrt",
            "mspace",
            "mstyle",
            "msub",
            "msubsup",
            "msup",
            "mtable",
            "mtd",
            "mtext",
            "mtr",
            "munder",
            "munderover",
            "menclose",
        }
    )
    ALLOWED: frozenset[str] = (
        frozenset(
            {
                "a",
                "audio",
                "blockquote",
                "br",
                "caption",
                "code",
                "del",
                "details",
                "div",
                "em",
                "figcaption",
                "figure",
                "footer",
                "h1",
                "h2",
                "h3",
                "h4",
                "h5",
                "h6",
                "hr",
                "iframe",
                "img",
                "li",
                "ol",
                "p",
                "pre",
                "source",
                "span",
                "strong",
                "summary",
                "table",
                "tbody",
                "td",
                "th",
                "thead",
                "track",
                "tr",
                "ul",
                "video",
            }
        )
        | MATHML
    )
    SUPPRESSED: frozenset[str] = frozenset(
        {"script", "style", "object", "embed", "template", "svg", "form"}
    )
    VOID: frozenset[str] = frozenset({"br", "hr", "img", "source", "track"})
    #: Attributes with no value: ``controls`` on a player, ``download`` on a
    #: link. They are emitted bare, never as ``controls=""``.
    BOOLEAN_ATTRIBUTES: frozenset[str] = frozenset(
        {"controls", "download", "default", "loop", "muted", "playsinline"}
    )
    GLOBAL_ATTRIBUTES: frozenset[str] = frozenset({"class"})
    #: Block wrappers may carry the natural language and direction of their
    #: own prose. They are not global: an inline span, a code element or a
    #: MathML node never takes a ``lang`` from authored content.
    LANGUAGE_WRAPPERS: frozenset[str] = frozenset(
        {
            "blockquote",
            "div",
            "figure",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "ol",
            "p",
            "table",
            "ul",
        }
    )
    ATTRIBUTES: Mapping[str, frozenset[str]] = {
        "a": frozenset({"href", "title", "rel", "download"}),
        "img": frozenset({"src", "alt", "title", "loading", "width", "height"}),
        "audio": frozenset(
            {"src", "controls", "preload", "type", "aria-label", "aria-describedby"}
        ),
        "video": frozenset(
            {"src", "controls", "poster", "preload", "aria-label", "aria-describedby"}
        ),
        "source": frozenset({"src", "type"}),
        "track": frozenset({"src", "kind", "srclang", "label", "default"}),
        "iframe": frozenset({"src", "title", "loading", "aria-describedby"}),
        "table": frozenset({"aria-describedby"}),
        "td": frozenset({"colspan", "rowspan"}),
        "th": frozenset({"colspan", "rowspan", "scope"}),
        "div": frozenset(
            {
                "data-display",
                "data-mermaid-source",
                "data-chem",
                "data-chem-kind",
                "data-chem-notation",
                "data-chem-source",
                "data-smiles-source",
                "data-msg-structure-failed",
                "data-style-fg",
                "data-style-bg",
                "data-style-gradient",
                "data-style-grad-start",
                "data-style-grad-end",
                "data-style-border",
                "data-style-weight",
                "data-style-radius",
                "data-style-align",
                "aria-label",
                "role",
                "style",
            }
        ),
        "figure": frozenset(
            {
                "data-chem",
                "data-chem-kind",
                "data-chem-notation",
                "data-chem-source",
                "aria-label",
            }
        ),
        "span": frozenset({"data-latex", "aria-label", "role"}),
        "math": frozenset({"display", "alttext"}),
        "mo": frozenset({"fence", "stretchy", "separator", "largeop", "movablelimits"}),
        "mi": frozenset({"mathvariant"}),
        "mn": frozenset({"mathvariant"}),
        "mtext": frozenset({"mathvariant"}),
        "mspace": frozenset({"width"}),
        "mstyle": frozenset({"mathvariant"}),
        "mover": frozenset({"accent"}),
        "munder": frozenset({"accent"}),
        "munderover": frozenset({"accent"}),
        "mfrac": frozenset({"linethickness"}),
        "mtable": frozenset({"columnalign", "columnlines", "rowlines", "rowspacing"}),
        "menclose": frozenset({"notation"}),
    }
    #: Attributes whose value must come from a fixed vocabulary: the allowlist
    #: then never passes an arbitrary string through, even for a tag it admits.
    ENUM_ATTRIBUTES: Mapping[str, frozenset[str]] = {
        "display": frozenset({"block", "inline"}),
        "fence": frozenset({"true", "false"}),
        "stretchy": frozenset({"true", "false"}),
        "separator": frozenset({"true", "false"}),
        "largeop": frozenset({"true", "false"}),
        "movablelimits": frozenset({"true", "false"}),
        "accent": frozenset({"true", "false"}),
        "mathvariant": frozenset(
            {
                "normal",
                "bold",
                "italic",
                "double-struck",
                "script",
                "fraktur",
                "sans-serif",
                "monospace",
                "bold-italic",
            }
        ),
        "linethickness": frozenset({"0", "1", "2", "thin", "medium", "thick"}),
        "kind": frozenset({"captions", "descriptions", "chapters", "metadata", "subtitles"}),
        "preload": frozenset({"none", "metadata", "auto"}),
        "loading": frozenset({"lazy", "eager"}),
        "scope": frozenset({"col", "row", "colgroup", "rowgroup"}),
        "dir": frozenset({"auto", "ltr", "rtl"}),
        # A block style is a set of role names; each attribute admits exactly
        # the roles its property can hold (BlockStyle is the first authority).
        "data-style-fg": frozenset(
            {"ink", "ink-muted", "accent", "ok", "warn", "danger", "on-accent", "on-danger"}
        ),
        "data-style-bg": frozenset({"canvas", "surface", "accent", "danger"}),
        "data-style-gradient": frozenset({"to-end", "to-start", "to-bottom", "to-top"}),
        "data-style-grad-start": frozenset({"canvas", "surface"}),
        "data-style-grad-end": frozenset({"canvas", "surface"}),
        "data-style-border": frozenset({"border", "accent", "danger"}),
        "data-style-weight": frozenset({"hairline", "thick"}),
        "data-style-radius": frozenset({"none", "sm", "md", "pill"}),
        "data-style-align": frozenset({"start", "center", "end"}),
    }
    #: A track's language tag and a media type are grammars, not free strings.
    LANGUAGE_TOKEN = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
    MIME_TOKEN = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$")
    #: ARIA roles the projection may add to a plain container.
    ROLES: frozenset[str] = frozenset({"img", "group", "note", "presentation", "math"})
    #: Attributes whose value is a space-separated list of vocabulary tokens
    #: (table alignment, rule styles, enclosure notations).
    LIST_ATTRIBUTES: Mapping[str, frozenset[str]] = {
        "columnalign": frozenset({"left", "center", "right"}),
        "columnlines": frozenset({"none", "solid", "dashed"}),
        "rowlines": frozenset({"none", "solid", "dashed"}),
        "notation": frozenset(
            {
                "box",
                "roundedbox",
                "circle",
                "left",
                "right",
                "top",
                "bottom",
                "updiagonalstrike",
                "downdiagonalstrike",
                "longdiv",
                "radical",
            }
        ),
    }
    #: The one attribute with a numeric grammar: MathML spacing and rule widths.
    LENGTH_ATTRIBUTES: frozenset[str] = frozenset({"width"})
    #: Attributes holding a space-separated list of lengths (table spacing).
    LENGTH_LIST_ATTRIBUTES: frozenset[str] = frozenset({"rowspacing"})
    LENGTH_TOKEN = re.compile(r"^-?[0-9]+(?:\.[0-9]+)?(?:em|ex|mu|pt|px|cm|mm|in|%)$")
    #: The only style the projection ever emits: container hints as CSS custom
    #: properties. A value can hold neither ``;`` nor ``)`` beyond the fixed
    #: separator and property grammar, so nothing can smuggle a declaration.
    STYLE_TOKEN = re.compile(
        r"^(?:--cms-[a-z-]+: [A-Za-z0-9.]+)(?:; --cms-[a-z-]+: [A-Za-z0-9.]+)*$"
    )

    #: Tags that may carry a stable ``block-<id>`` anchor, and only an id that
    #: matches :attr:`ID_TOKEN`: ids are never a global attribute.
    ID_TAGS: frozenset[str] = frozenset(
        {
            "blockquote",
            "div",
            "figure",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "hr",
            "ol",
            "p",
            "pre",
            "table",
            "ul",
        }
    )
    ID_TOKEN = re.compile(r"^block-[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    #: Ids a describing attribute may point at: a block anchor, or the
    #: transcript/description/summary nodes the projection itself emits. The
    #: fixed prefixes keep a describedby from naming an arbitrary page node.
    DESCRIBED_ID_TOKEN = re.compile(
        r"^(?:block|transcript|description|narration)-[A-Za-z0-9][A-Za-z0-9._-]{0,79}$"
    )
    #: Elements that are only meaningful inside one of the listed parents.
    CONTEXT: Mapping[str, frozenset[str]] = {"caption": frozenset({"table"})}
    CLASS_TOKEN = re.compile(r"^[A-Za-z0-9_-]+$")

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._output: list[str] = []
        self._open: list[str] = []
        self._suppressed = 0

    @classmethod
    def sanitize(cls, fragment: str) -> Markup:
        """Return ``fragment`` reduced to the allowlist."""
        parser = cls()
        parser.feed(fragment)
        parser.close()
        return Markup("".join(parser._output))

    @classmethod
    def safe_url(cls, value: str, *, image: bool = False) -> str | None:
        """A URL the allowlist accepts for an attribute value.

        An image only takes an absolute http(s) address or a rooted local path
        (media is served from this deployment). A link additionally takes
        ``mailto`` and relative addresses -- a fragment, a path, a query -- but
        never another scheme, and never a protocol-relative ``//host`` or a
        backslash address that the browser would resolve to another host.
        """
        text = value.strip()
        if not text:
            return None
        if any(unicodedata.category(character) == "Cc" for character in text):
            return None
        parsed = urlsplit(text)
        scheme = parsed.scheme.lower()
        if scheme:
            if scheme in {"http", "https"} and parsed.netloc:
                return text
            if not image and scheme == "mailto" and parsed.path.strip():
                return text
            return None
        if image:
            if text.startswith("/") and not text.startswith("//"):
                return text
            return None
        if text.startswith(("//", "\\\\")) or "\\" in text:
            return None
        return text

    @classmethod
    def same_origin_url(cls, value: str) -> str | None:
        """A URL an ``iframe`` may frame: this deployment's own origin only.

        Only a rooted path or a relative path is admitted: an absolute scheme,
        a protocol-relative ``//host`` or a backslash address would move the
        frame to another origin, and ``javascript:`` is excluded with them.
        """
        text = value.strip()
        if not text:
            return None
        if any(unicodedata.category(character) == "Cc" for character in text):
            return None
        parsed = urlsplit(text)
        if parsed.scheme or parsed.netloc:
            return None
        if text.startswith(("//", "\\\\")) or "\\" in text:
            return None
        return text

    def _attributes_for(self, tag: str, attrs: list[tuple[str, str | None]]) -> str:
        allowed = self.GLOBAL_ATTRIBUTES | self.ATTRIBUTES.get(tag, frozenset())
        if tag in self.LANGUAGE_WRAPPERS:
            allowed = allowed | frozenset({"lang", "dir"})
        rendered: list[str] = []
        for name, value in attrs:
            if name in self.BOOLEAN_ATTRIBUTES and name in allowed:
                rendered.append(name)
                continue
            if value is None:
                continue
            if name == "id":
                if tag in self.ID_TAGS and self.DESCRIBED_ID_TOKEN.fullmatch(value):
                    rendered.append(f'id="{html.escape(value, quote=True)}"')
                continue
            if name not in allowed:
                continue
            if name == "class":
                tokens = [token for token in value.split() if self.CLASS_TOKEN.match(token)]
                if not tokens:
                    continue
                rendered.append(f'class="{html.escape(" ".join(tokens), quote=True)}"')
                continue
            if name == "style":
                if not self.STYLE_TOKEN.fullmatch(value):
                    continue
                rendered.append(f'style="{html.escape(value, quote=True)}"')
                continue
            if name == "src" and tag == "iframe":
                safe = self.same_origin_url(value)
                if safe is None:
                    continue
                rendered.append(f'src="{html.escape(safe, quote=True)}"')
                continue
            if name in {"href", "src"}:
                safe = self.safe_url(
                    value, image=(tag == "img" or tag in {"audio", "video", "source", "track"})
                )
                if safe is None:
                    continue
                rendered.append(f'{name}="{html.escape(safe, quote=True)}"')
                continue
            if name == "poster":
                safe = self.safe_url(value, image=True)
                if safe is None:
                    continue
                rendered.append(f'poster="{html.escape(safe, quote=True)}"')
                continue
            vocabulary = self.ENUM_ATTRIBUTES.get(name)
            if vocabulary is not None and value not in vocabulary:
                continue
            vocabulary_tokens = self.LIST_ATTRIBUTES.get(name)
            if vocabulary_tokens is not None:
                parts = value.split()
                if not parts or any(part not in vocabulary_tokens for part in parts):
                    continue
            if name == "srclang" and not self.LANGUAGE_TOKEN.fullmatch(value):
                continue
            if name == "lang" and not self.LANGUAGE_TOKEN.fullmatch(value):
                continue
            if name == "type" and not self.MIME_TOKEN.fullmatch(value):
                continue
            if name == "role" and value not in self.ROLES:
                continue
            if name == "aria-describedby":
                parts = value.split()
                if not parts or any(not self.DESCRIBED_ID_TOKEN.fullmatch(part) for part in parts):
                    continue
            if tag in self.MATHML and name in self.LENGTH_ATTRIBUTES:
                if not self.LENGTH_TOKEN.fullmatch(value):
                    continue
            if tag in self.MATHML and name in self.LENGTH_LIST_ATTRIBUTES:
                parts = value.split()
                if not parts or any(not self.LENGTH_TOKEN.fullmatch(part) for part in parts):
                    continue
            rendered.append(f'{name}="{html.escape(value, quote=True)}"')
        return (" " + " ".join(rendered)) if rendered else ""

    def _admits(self, tag: str) -> bool:
        """Whether ``tag`` may open here: allowlisted, and in the right parent."""
        if tag not in self.ALLOWED:
            return False
        parents = self.CONTEXT.get(tag)
        return parents is None or bool(self._open and self._open[-1] in parents)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SUPPRESSED:
            self._suppressed += 1
            return
        if self._suppressed or not self._admits(tag):
            return
        self._output.append(f"<{tag}{self._attributes_for(tag, attrs)}>")
        if tag not in self.VOID:
            self._open.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SUPPRESSED or self._suppressed or not self._admits(tag):
            return
        self._output.append(f"<{tag}{self._attributes_for(tag, attrs)}>")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SUPPRESSED:
            if self._suppressed:
                self._suppressed -= 1
            return
        if self._suppressed or tag not in self._open:
            return
        while self._open:
            current = self._open.pop()
            self._output.append(f"</{current}>")
            if current == tag:
                break

    def handle_data(self, data: str) -> None:
        if self._suppressed:
            return
        self._output.append(html.escape(data, quote=False))

    def handle_entityref(self, name: str) -> None:
        self.handle_data(html.unescape(f"&{name};"))

    def handle_charref(self, name: str) -> None:
        self.handle_data(html.unescape(f"&#{name};"))

    def handle_comment(self, data: str) -> None:
        """Comments carry no content and could hide markup: drop them."""

    def handle_decl(self, decl: str) -> None:
        """A declaration is never part of a rendered block fragment."""

    def handle_pi(self, data: str) -> None:
        """Processing instructions are dropped like declarations."""

    def unknown_decl(self, data: str) -> None:
        """An unknown declaration (CDATA and friends) is dropped."""


class MarkdownProjection:
    """A small, safe Markdown subset rendered to allowlisted HTML.

    The projection is intentionally not CommonMark: it covers what an editor
    author needs (headings, paragraphs, lists, quotes, fenced code, emphasis,
    code spans, http(s) links) and never interprets embedded HTML.
    """

    FENCE = re.compile(r"^```\s*([A-Za-z0-9_+#.-]*)\s*$")
    HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
    QUOTE = re.compile(r"^>\s?(.*)$")
    BULLET = re.compile(r"^[-*+]\s+(.*)$")
    ORDERED = re.compile(r"^\d+[.)]\s+(.*)$")
    RULE = re.compile(r"^(?:---+|\*\*\*+|___+)$")
    LINK = re.compile(r"\[([^\]]*)\]\(([^)\s]+)\)")
    CODE_SPAN = re.compile(r"`([^`]+)`")
    BOLD = re.compile(r"\*\*([^*]+)\*\*")
    ITALIC = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")
    UNDERSCORE = re.compile(r"(?<!\w)_([^_]+)_(?!\w)")

    def render(self, text: str) -> str:
        """Render one Markdown source to an HTML fragment."""
        lines = text.splitlines()
        output: list[str] = []
        paragraph: list[str] = []
        index = 0

        def flush() -> None:
            if paragraph:
                output.append(f"<p>{self.inline(' '.join(paragraph))}</p>")
                paragraph.clear()

        while index < len(lines):
            line = lines[index]
            fence = self.FENCE.match(line)
            if fence:
                flush()
                language = fence.group(1)
                code: list[str] = []
                index += 1
                while index < len(lines) and not self.FENCE.match(lines[index]):
                    code.append(lines[index])
                    index += 1
                index += 1
                label = f' class="language-{language}"' if language else ""
                output.append(f"<pre><code{label}>{html.escape(chr(10).join(code))}</code></pre>")
                continue
            heading = self.HEADING.match(line)
            if heading:
                flush()
                level = len(heading.group(1))
                output.append(f"<h{level}>{self.inline(heading.group(2))}</h{level}>")
                index += 1
                continue
            quote = self.QUOTE.match(line)
            if quote:
                flush()
                quoted: list[str] = []
                while index < len(lines) and (match := self.QUOTE.match(lines[index])):
                    quoted.append(match.group(1))
                    index += 1
                output.append(f"<blockquote><p>{self.inline(' '.join(quoted))}</p></blockquote>")
                continue
            if self.RULE.match(line):
                flush()
                output.append("<hr>")
                index += 1
                continue
            if self.BULLET.match(line):
                flush()
                items, index = self.collect(lines, index, self.BULLET)
                output.append("<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>")
                continue
            if self.ORDERED.match(line):
                flush()
                items, index = self.collect(lines, index, self.ORDERED)
                output.append("<ol>" + "".join(f"<li>{item}</li>" for item in items) + "</ol>")
                continue
            if not line.strip():
                flush()
                index += 1
                continue
            paragraph.append(line.strip())
            index += 1
        flush()
        return "\n".join(output)

    def collect(
        self,
        lines: list[str],
        index: int,
        pattern: re.Pattern[str],
    ) -> tuple[list[str], int]:
        """Consecutive list items as inline HTML, and the next line index."""
        items: list[str] = []
        while index < len(lines) and (match := pattern.match(lines[index])):
            items.append(self.inline(match.group(1)))
            index += 1
        return items, index

    def inline(self, text: str) -> str:
        """Inline formatting on already-planned text, with raw HTML escaped."""
        placeholders: list[str] = []

        def stash(fragment: str) -> str:
            placeholders.append(fragment)
            return f"\x00{len(placeholders) - 1}\x00"

        def code(match: re.Match[str]) -> str:
            return stash(f"<code>{html.escape(match.group(1))}</code>")

        def link(match: re.Match[str]) -> str:
            url = HtmlAllowlist.safe_url(html.unescape(match.group(2)))
            if url is None:
                return match.group(0)
            label = html.escape(match.group(1))
            return stash(
                f'<a href="{html.escape(url, quote=True)}" rel="noopener noreferrer">{label}</a>'
            )

        working = self.CODE_SPAN.sub(code, text)
        working = self.LINK.sub(link, working)
        working = html.escape(working, quote=False)
        working = self.BOLD.sub(r"<strong>\1</strong>", working)
        working = self.ITALIC.sub(r"<em>\1</em>", working)
        working = self.UNDERSCORE.sub(r"<em>\1</em>", working)
        for position, fragment in enumerate(placeholders):
            working = working.replace(f"\x00{position}\x00", fragment)
        return working


class CodeHighlighter:
    """Server-side syntax highlighting over an explicit lexer table.

    Every language is a list of named patterns applied in order by one combined
    regular expression: text between matches is escaped, each match becomes a
    ``<span class="tok-name">``. The table is the whole vocabulary -- a
    language it does not know is not guessed at, it stays a plain ``pre``.

    Highlighting happens here, on the server, so it works on an isolated
    network, needs no browser and is identical for the reading page, the editor
    canvas and a feed. Only a ``code`` block is ever highlighted: a Markdown
    block is a formatting projection, never source to colour.
    """

    class Rule(NamedTuple):
        """One token class and the pattern that recognises it."""

        name: str
        pattern: str

    #: Flag set of every combined table: line anchors matter (YAML, CSS) and a
    #: quoted string may continue on the next line.
    FLAGS: ClassVar[int] = re.MULTILINE | re.DOTALL
    #: A double-quoted run; an unterminated one does not match, so it cannot
    #: swallow the rest of the block.
    DOUBLE: ClassVar[str] = '"' + r"(?:\\.|[^\"\\])*" + '"'
    SINGLE: ClassVar[str] = "'" + r"(?:\\.|[^'\\])*" + "'"
    BACKTICK: ClassVar[str] = "`" + r"(?:\\.|[^`\\])*" + "`"
    C_STRING: ClassVar[str] = DOUBLE + "|" + "'" + r"(?:\\.|[^'\\])*" + "'"
    NUMBER: ClassVar[str] = (
        r"\b(?:0[xX][0-9A-Fa-f]+|0[bB][01]+|0[oO][0-7]+" r"|\d[\d_]*(?:\.\d*)?(?:[eE][+-]?\d+)?)\b"
    )
    NAME_CALL: ClassVar[str] = r"[A-Za-z_][A-Za-z0-9_]*(?=\s*\()"

    #: Canonical names and their lexers, in priority order (a comment before a
    #: string, a string before a keyword).
    LANGUAGES: Mapping[str, tuple[Rule, ...]] = {
        "python": (
            Rule("comment", r"#[^\n]*"),
            Rule("string", r"[rRbBuUfF]{0,2}(?:" + DOUBLE + "|" + SINGLE + ")"),
            Rule("decorator", r"@[A-Za-z_][A-Za-z0-9_.]*"),
            Rule("number", NUMBER),
            Rule("literal", r"\b(?:True|False|None|Ellipsis|NotImplemented)\b"),
            Rule(
                "keyword",
                r"\b(?:and|as|assert|async|await|break|case|class|continue|def|del|elif|"
                r"else|except|finally|for|from|global|if|import|in|is|lambda|match|"
                r"nonlocal|not|or|pass|raise|return|try|while|with|yield)\b",
            ),
            Rule(
                "builtin",
                r"\b(?:abs|all|any|bytes|callable|chr|classmethod|dict|dir|enumerate|"
                r"filter|float|format|frozenset|getattr|hasattr|hash|id|input|int|"
                r"isinstance|issubclass|iter|len|list|map|max|min|next|object|open|ord|"
                r"print|property|range|repr|reversed|round|set|setattr|slice|sorted|"
                r"staticmethod|str|sum|super|tuple|type|vars|zip|BaseException|Exception|"
                r"KeyError|RuntimeError|StopIteration|TypeError|ValueError)\b",
            ),
            Rule("function", NAME_CALL),
        ),
        "javascript": (
            Rule("comment", r"//[^\n]*|/\*[\s\S]*?\*/"),
            Rule("string", BACKTICK + "|" + DOUBLE + "|" + SINGLE),
            Rule("number", r"\b(?:0[xX][0-9A-Fa-f]+|\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?)\b"),
            Rule("literal", r"\b(?:true|false|null|undefined|NaN|Infinity)\b"),
            Rule(
                "keyword",
                r"\b(?:as|async|await|break|case|catch|class|const|continue|debugger|"
                r"default|delete|do|else|export|extends|finally|for|from|function|get|"
                r"if|import|in|instanceof|let|new|of|return|set|static|super|switch|"
                r"this|throw|try|typeof|var|void|while|with|yield)\b",
            ),
            Rule(
                "builtin",
                r"\b(?:Array|Boolean|Date|Error|JSON|Map|Math|Number|Object|Promise|"
                r"RegExp|Set|String|Symbol|WeakMap|WeakSet|console|document|exports|"
                r"globalThis|module|process|require|window)\b",
            ),
            Rule("function", NAME_CALL),
        ),
        "typescript": (
            Rule("comment", r"//[^\n]*|/\*[\s\S]*?\*/"),
            Rule("string", BACKTICK + "|" + DOUBLE + "|" + SINGLE),
            Rule("number", r"\b(?:0[xX][0-9A-Fa-f]+|\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?)\b"),
            Rule("literal", r"\b(?:true|false|null|undefined|NaN|Infinity)\b"),
            Rule(
                "keyword",
                r"\b(?:abstract|any|as|asserts|async|await|bigint|boolean|break|case|"
                r"catch|class|const|constructor|continue|declare|default|delete|do|"
                r"else|enum|export|extends|finally|for|from|function|get|if|implements|"
                r"import|in|infer|instanceof|interface|is|keyof|let|namespace|never|"
                r"new|number|object|of|override|private|protected|public|readonly|"
                r"require|return|satisfies|set|static|string|super|switch|symbol|this|"
                r"throw|try|type|typeof|unique|unknown|var|void|while|yield)\b",
            ),
            Rule(
                "builtin",
                r"\b(?:Array|Boolean|Date|Error|JSON|Map|Math|Number|Object|Promise|"
                r"RegExp|Set|String|Symbol|WeakMap|WeakSet|console|document|exports|"
                r"globalThis|module|process|require|window)\b",
            ),
            Rule("function", NAME_CALL),
        ),
        "json": (
            Rule("key", DOUBLE + r"(?=\s*:)"),
            Rule("string", DOUBLE),
            Rule("number", r"-?\b\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?\b"),
            Rule("literal", r"\b(?:true|false|null)\b"),
        ),
        "yaml": (
            Rule("comment", r"#[^\n]*"),
            Rule("key", r"[A-Za-z_][A-Za-z0-9_.-]*(?=\s*:(?:\s|\n|$))"),
            Rule("string", DOUBLE + "|" + SINGLE),
            Rule("number", r"(?<![\w.-])[-+]?\d+(?:\.\d+)?(?![\w.-])"),
            Rule("variable", r"[&*][A-Za-z_][A-Za-z0-9_-]*"),
            Rule("literal", r"\b(?:true|false|null|yes|no|on|off|True|False|Null)\b"),
        ),
        "shell": (
            Rule("comment", r"#[^\n]*"),
            Rule("string", DOUBLE + "|" + r"'[^']*'"),
            Rule("variable", r"\$\{[^}\n]*\}|\$[A-Za-z_][A-Za-z0-9_]*|\$[0-9@*#?$!-]"),
            Rule(
                "keyword",
                r"\b(?:break|case|continue|declare|do|done|elif|else|esac|eval|exec|"
                r"export|fi|for|function|if|in|local|readonly|return|select|set|shift|"
                r"source|then|time|trap|typeset|unset|until|while)\b",
            ),
            Rule(
                "builtin",
                r"\b(?:awk|cat|cd|chmod|cp|curl|echo|exit|false|find|git|grep|ls|make|"
                r"mkdir|mv|pip|printf|pwd|python|read|rm|sed|sudo|test|true|wget|xargs)\b",
            ),
            Rule("number", r"\b\d+\b"),
        ),
        "sql": (
            Rule("comment", r"--[^\n]*|/\*[\s\S]*?\*/"),
            Rule("string", r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\""),
            Rule(
                "keyword",
                r"(?i:\b(?:add|all|alter|and|as|avg|begin|between|by|case|cast|check|"
                r"coalesce|column|commit|constraint|count|create|cross|default|delete|"
                r"distinct|drop|else|end|exists|foreign|from|full|group|having|ilike|"
                r"in|index|inner|insert|interval|into|is|join|key|left|like|limit|max|"
                r"merge|min|not|null|offset|on|or|order|outer|primary|references|"
                r"returning|right|rollback|schema|select|sequence|set|sum|table|then|"
                r"transaction|union|unique|update|using|values|view|when|where|with)\b)",
            ),
            Rule("number", r"\b\d+(?:\.\d+)?\b"),
            Rule(
                "builtin",
                r"\b(?:bool|date|decimal|float|int|integer|json|jsonb|"
                r"numeric|serial|text|timestamp|timestamptz|uuid|varchar)\b",
            ),
        ),
        "html": (
            Rule("comment", r"<!--[\s\S]*?-->"),
            Rule("doctype", r"<!DOCTYPE[^>]*>"),
            Rule("tag", r"</?[A-Za-z][A-Za-z0-9:-]*"),
            Rule("attribute", r"[A-Za-z_:][-A-Za-z0-9_:.]*(?=\s*=)"),
            Rule("string", DOUBLE + "|" + SINGLE),
        ),
        "css": (
            Rule("comment", r"/\*[\s\S]*?\*/"),
            Rule("string", DOUBLE + "|" + SINGLE),
            Rule("atrule", r"@[A-Za-z-]+"),
            Rule("property", r"[ \t]*[A-Za-z-]+(?=\s*:)"),
            Rule("color", r"#[0-9A-Fa-f]{3,8}\b"),
            Rule("number", r"\b\d+(?:\.\d+)?(?:px|em|rem|%|vh|vw|s|ms|deg|fr)?\b"),
            Rule("function", r"\b[a-zA-Z-]+(?=\()"),
        ),
        "clike": (
            Rule("comment", r"//[^\n]*|/\*[\s\S]*?\*/"),
            Rule("string", C_STRING),
            Rule("annotation", r"@[A-Za-z_][A-Za-z0-9_.]*"),
            Rule("number", NUMBER),
            Rule("literal", r"\b(?:true|false|null|NULL|nullptr|nil|None)\b"),
            Rule(
                "keyword",
                r"\b(?:abstract|alignas|alignof|as|assert|async|auto|await|bool|break|"
                r"byte|case|catch|char|class|const|constexpr|continue|default|defer|"
                r"delete|do|double|dyn|else|enum|export|extern|false|final|finally|"
                r"float|fn|for|foreach|friend|func|go|goto|if|impl|implements|import|"
                r"instanceof|int|interface|internal|is|let|lifetime|long|loop|match|"
                r"mod|move|mut|namespace|new|operator|package|private|protected|pub|"
                r"public|readonly|ref|register|return|sealed|short|sizeof|static|"
                r"struct|super|switch|template|throw|throws|trait|transient|try|type|"
                r"typedef|typename|union|unsafe|unsigned|use|using|var|virtual|void|"
                r"volatile|where|while|yield)\b",
            ),
            Rule(
                "builtin",
                r"\b(?:String|System|Object|Integer|Long|Double|Boolean|"
                r"List|Map|Set|Vec|Option|Result|Box|Rc|Arc|Self|self|this|"
                r"std|fmt|io|str)\b",
            ),
            Rule("function", NAME_CALL),
        ),
    }
    ALIASES: Mapping[str, str] = {
        "py": "python",
        "py3": "python",
        "python3": "python",
        "js": "javascript",
        "jsx": "javascript",
        "mjs": "javascript",
        "cjs": "javascript",
        "node": "javascript",
        "ts": "typescript",
        "tsx": "typescript",
        "yml": "yaml",
        "sh": "shell",
        "bash": "shell",
        "zsh": "shell",
        "shellscript": "shell",
        "psql": "sql",
        "postgres": "sql",
        "postgresql": "sql",
        "mysql": "sql",
        "sqlite": "sql",
        "htm": "html",
        "xhtml": "html",
        "xml": "html",
        "svg": "html",
        "html5": "html",
        "c": "clike",
        "h": "clike",
        "cpp": "clike",
        "c++": "clike",
        "hpp": "clike",
        "cs": "clike",
        "c#": "clike",
        "csharp": "clike",
        "java": "clike",
        "go": "clike",
        "golang": "clike",
        "rust": "clike",
        "rs": "clike",
        "kotlin": "clike",
        "kt": "clike",
        "swift": "clike",
    }

    def __init__(self) -> None:
        self._patterns: Mapping[str, re.Pattern[str]] = {
            language: self.combine(rules) for language, rules in self.LANGUAGES.items()
        }

    @classmethod
    def combine(cls, rules: tuple[Rule, ...]) -> re.Pattern[str]:
        """One pattern with a named group per token class, in priority order."""
        alternatives = "|".join(f"(?P<{rule.name}>{rule.pattern})" for rule in rules)
        return re.compile(alternatives, cls.FLAGS)

    @classmethod
    def canonical(cls, language: str | None) -> str | None:
        """The table name behind a block's ``language`` token, if any."""
        if not language:
            return None
        probe = language.strip().lower()
        candidate = cls.ALIASES.get(probe, probe)
        return candidate if candidate in cls.LANGUAGES else None

    @classmethod
    def supports(cls, language: str | None) -> bool:
        """Whether this table can highlight ``language``."""
        return cls.canonical(language) is not None

    def highlight(self, language: str | None, source: str) -> str:
        """``source`` as escaped HTML, with a span per recognised token."""
        canonical = self.canonical(language)
        pattern = self._patterns.get(canonical) if canonical is not None else None
        if pattern is None:
            return html.escape(source, quote=False)
        output: list[str] = []
        cursor = 0
        for match in pattern.finditer(source):
            start, end = match.span()
            if start == end:
                continue
            if start > cursor:
                output.append(html.escape(source[cursor:start], quote=False))
            token = match.lastgroup or ""
            output.append(
                f'<span class="tok-{token}">{html.escape(match.group(0), quote=False)}</span>'
            )
            cursor = end
        if cursor < len(source):
            output.append(html.escape(source[cursor:], quote=False))
        return "".join(output)


class MathSyntaxError(ValueError):
    """A formula outside the TeX subset :class:`LatexMathML` converts."""


class LatexMathML:
    """Convert a bounded LaTeX subset into MathML, or refuse politely.

    MathML is what makes a formula readable without JavaScript: a browser lays
    it out natively, and the vendored KaTeX build later replaces it with exact
    typesetting when scripts are on. The subset covers what formal work and
    linear algebra actually write -- turnstiles and relations, quantifiers and
    modal operators, big operators with limits, matrices/arrays/cases and proof
    chains, binomials and generalized fractions, enclosures and colours, fonts,
    primes and spacing -- and anything outside it raises
    :class:`MathSyntaxError`. The renderer never loses that formula: it keeps
    the source in ``data-latex`` so KaTeX (which knows far more TeX) still gets
    its chance in the browser, while a reader without scripts sees the escaped
    source. Nothing here trusts the input: every emitted text node is escaped,
    and the only attribute values come from the tables below.
    """

    #: Longer formulas are not converted (a runaway parse is not worth a page).
    MAX_LENGTH: ClassVar[int] = 64_000
    MAX_DEPTH: ClassVar[int] = 48

    #: Command name to (MathML tag, character). Letters are identifiers,
    #: relations and operators are operators, ``lim``-like names are normal.
    SYMBOLS: Mapping[str, tuple[str, str]] = {
        "alpha": ("mi", "α"),
        "beta": ("mi", "β"),
        "gamma": ("mi", "γ"),
        "delta": ("mi", "δ"),
        "epsilon": ("mi", "ε"),
        "varepsilon": ("mi", "ε"),
        "zeta": ("mi", "ζ"),
        "eta": ("mi", "η"),
        "theta": ("mi", "θ"),
        "vartheta": ("mi", "ϑ"),
        "iota": ("mi", "ι"),
        "kappa": ("mi", "κ"),
        "lambda": ("mi", "λ"),
        "mu": ("mi", "μ"),
        "nu": ("mi", "ν"),
        "xi": ("mi", "ξ"),
        "omicron": ("mi", "ο"),
        "pi": ("mi", "π"),
        "varpi": ("mi", "ϖ"),
        "rho": ("mi", "ρ"),
        "varrho": ("mi", "ϱ"),
        "sigma": ("mi", "σ"),
        "varsigma": ("mi", "ς"),
        "tau": ("mi", "τ"),
        "upsilon": ("mi", "υ"),
        "phi": ("mi", "φ"),
        "varphi": ("mi", "ϕ"),
        "chi": ("mi", "χ"),
        "psi": ("mi", "ψ"),
        "omega": ("mi", "ω"),
        "Gamma": ("mi", "Γ"),
        "Delta": ("mi", "Δ"),
        "Theta": ("mi", "Θ"),
        "Lambda": ("mi", "Λ"),
        "Xi": ("mi", "Ξ"),
        "Pi": ("mi", "Π"),
        "Sigma": ("mi", "Σ"),
        "Upsilon": ("mi", "Υ"),
        "Phi": ("mi", "Φ"),
        "Psi": ("mi", "Ψ"),
        "Omega": ("mi", "Ω"),
        "pm": ("mo", "±"),
        "mp": ("mo", "∓"),
        "times": ("mo", "×"),
        "div": ("mo", "÷"),
        "cdot": ("mo", "·"),
        "cdotp": ("mo", "·"),
        "cdots": ("mo", "⋯"),
        "ldots": ("mo", "…"),
        "dots": ("mo", "…"),
        "vdots": ("mo", "⋮"),
        "ddots": ("mo", "⋱"),
        "ast": ("mo", "∗"),
        "star": ("mo", "⋆"),
        "circ": ("mo", "∘"),
        "bullet": ("mo", "•"),
        "leq": ("mo", "≤"),
        "le": ("mo", "≤"),
        "geq": ("mo", "≥"),
        "ge": ("mo", "≥"),
        "neq": ("mo", "≠"),
        "ne": ("mo", "≠"),
        "approx": ("mo", "≈"),
        "sim": ("mo", "∼"),
        "simeq": ("mo", "≃"),
        "cong": ("mo", "≅"),
        "equiv": ("mo", "≡"),
        "propto": ("mo", "∝"),
        "ll": ("mo", "≪"),
        "gg": ("mo", "≫"),
        "subset": ("mo", "⊂"),
        "supset": ("mo", "⊃"),
        "subseteq": ("mo", "⊆"),
        "supseteq": ("mo", "⊇"),
        "in": ("mo", "∈"),
        "notin": ("mo", "∉"),
        "ni": ("mo", "∋"),
        "cup": ("mo", "∪"),
        "cap": ("mo", "∩"),
        "setminus": ("mo", "∖"),
        "emptyset": ("mo", "∅"),
        "varnothing": ("mo", "∅"),
        "forall": ("mo", "∀"),
        "exists": ("mo", "∃"),
        "nexists": ("mo", "∄"),
        "neg": ("mo", "¬"),
        "lnot": ("mo", "¬"),
        "land": ("mo", "∧"),
        "lor": ("mo", "∨"),
        "wedge": ("mo", "∧"),
        "vee": ("mo", "∨"),
        "implies": ("mo", "⇒"),
        "iff": ("mo", "⇔"),
        "Rightarrow": ("mo", "⇒"),
        "Leftarrow": ("mo", "⇐"),
        "leftrightarrow": ("mo", "↔"),
        "Leftrightarrow": ("mo", "⇔"),
        "to": ("mo", "→"),
        "rightarrow": ("mo", "→"),
        "leftarrow": ("mo", "←"),
        "longrightarrow": ("mo", "⟶"),
        "longleftarrow": ("mo", "⟵"),
        "Longrightarrow": ("mo", "⟹"),
        "hookrightarrow": ("mo", "↪"),
        "hookleftarrow": ("mo", "↩"),
        "rightleftharpoons": ("mo", "⇌"),
        "mapsto": ("mo", "↦"),
        "gets": ("mo", "←"),
        "uparrow": ("mo", "↑"),
        "downarrow": ("mo", "↓"),
        "perp": ("mo", "⊥"),
        "parallel": ("mo", "∥"),
        "mid": ("mo", "∣"),
        "nmid": ("mo", "∤"),
        "models": ("mo", "⊨"),
        "vdash": ("mo", "⊢"),
        "dashv": ("mo", "⊣"),
        "vDash": ("mo", "⊨"),
        "Vdash": ("mo", "⊩"),
        "nvdash": ("mo", "⊬"),
        "prec": ("mo", "≺"),
        "succ": ("mo", "≻"),
        "preceq": ("mo", "⪯"),
        "succeq": ("mo", "⪰"),
        "top": ("mo", "⊤"),
        "bot": ("mo", "⊥"),
        "square": ("mo", "□"),
        "Box": ("mo", "□"),
        "Diamond": ("mo", "◇"),
        "diamond": ("mo", "⋄"),
        "blacksquare": ("mo", "■"),
        "lozenge": ("mo", "◊"),
        "langle": ("mo", "⟨"),
        "rangle": ("mo", "⟩"),
        "lvert": ("mo", "|"),
        "rvert": ("mo", "|"),
        "lVert": ("mo", "‖"),
        "rVert": ("mo", "‖"),
        "lbrace": ("mo", "{"),
        "rbrace": ("mo", "}"),
        "longmapsto": ("mo", "⟼"),
        "nearrow": ("mo", "↗"),
        "searrow": ("mo", "↘"),
        "swarrow": ("mo", "↙"),
        "nwarrow": ("mo", "↖"),
        "leadsto": ("mo", "⤳"),
        "triangleq": ("mo", "≜"),
        "infty": ("mo", "∞"),
        "partial": ("mo", "∂"),
        "nabla": ("mo", "∇"),
        "aleph": ("mi", "ℵ"),
        "hbar": ("mi", "ℏ"),
        "ell": ("mi", "ℓ"),
        "Re": ("mi", "ℜ"),
        "Im": ("mi", "ℑ"),
        "wp": ("mi", "℘"),
        "angle": ("mo", "∠"),
        "triangle": ("mo", "△"),
        "degree": ("mo", "°"),
        "prime": ("mo", "′"),
        "dprime": ("mo", "″"),
        "dagger": ("mo", "†"),
        "ddagger": ("mo", "‡"),
        "therefore": ("mo", "∴"),
        "because": ("mo", "∵"),
        "checkmark": ("mo", "✓"),
        "oplus": ("mo", "⊕"),
        "otimes": ("mo", "⊗"),
        "odot": ("mo", "⊙"),
        "sqcup": ("mo", "⊔"),
        "sqcap": ("mo", "⊓"),
        "sum": ("mo", "∑"),
        "prod": ("mo", "∏"),
        "coprod": ("mo", "∐"),
        "int": ("mo", "∫"),
        "iint": ("mo", "∬"),
        "iiint": ("mo", "∭"),
        "oint": ("mo", "∮"),
        "bigcup": ("mo", "⋃"),
        "bigcap": ("mo", "⋂"),
        "bigvee": ("mo", "⋁"),
        "bigwedge": ("mo", "⋀"),
        "bigoplus": ("mo", "⨁"),
        "bigotimes": ("mo", "⨂"),
        "bigodot": ("mo", "⨀"),
        "bigsqcup": ("mo", "⨆"),
        "sin": ("mi", "sin"),
        "cos": ("mi", "cos"),
        "tan": ("mi", "tan"),
        "cot": ("mi", "cot"),
        "sec": ("mi", "sec"),
        "csc": ("mi", "csc"),
        "arcsin": ("mi", "arcsin"),
        "arccos": ("mi", "arccos"),
        "arctan": ("mi", "arctan"),
        "sinh": ("mi", "sinh"),
        "cosh": ("mi", "cosh"),
        "tanh": ("mi", "tanh"),
        "coth": ("mi", "coth"),
        "log": ("mi", "log"),
        "ln": ("mi", "ln"),
        "lg": ("mi", "lg"),
        "exp": ("mi", "exp"),
        "lim": ("mi", "lim"),
        "limsup": ("mi", "lim sup"),
        "liminf": ("mi", "lim inf"),
        "max": ("mi", "max"),
        "min": ("mi", "min"),
        "sup": ("mi", "sup"),
        "inf": ("mi", "inf"),
        "det": ("mi", "det"),
        "gcd": ("mi", "gcd"),
        "deg": ("mi", "deg"),
        "dim": ("mi", "dim"),
        "ker": ("mi", "ker"),
        "hom": ("mi", "hom"),
        "arg": ("mi", "arg"),
        "mod": ("mi", "mod"),
        "bmod": ("mi", "bmod"),
        "Pr": ("mi", "Pr"),
    }
    #: Big operators take limits under/over themselves instead of as scripts.
    LARGE: frozenset[str] = frozenset(
        {
            "sum",
            "prod",
            "coprod",
            "int",
            "iint",
            "iiint",
            "oint",
            "bigcup",
            "bigcap",
            "bigvee",
            "bigwedge",
            "bigoplus",
            "bigotimes",
            "bigodot",
            "bigsqcup",
        }
    )
    #: Names whose scripts are limits (``munder``/``mover``) rather than
    #: subscripts and superscripts.
    LIMITS: frozenset[str] = LARGE | frozenset(
        {
            "lim",
            "limsup",
            "liminf",
            "max",
            "min",
            "sup",
            "inf",
            "det",
            "dim",
            "ker",
            "hom",
            "arg",
            "gcd",
            "Pr",
        }
    )
    ACCENTS: Mapping[str, str] = {
        "hat": "^",
        "widehat": "^",
        "bar": "¯",
        "overline": "‾",
        "vec": "→",
        "tilde": "~",
        "widetilde": "~",
        "dot": "˙",
        "ddot": "¨",
        "acute": "´",
        "grave": "`",
    }
    VARIANTS: Mapping[str, str] = {
        "mathrm": "normal",
        "mathbf": "bold",
        "mathit": "italic",
        "mathsf": "sans-serif",
        "mathtt": "monospace",
        "mathbb": "double-struck",
        "mathcal": "script",
        "mathscr": "script",
        "mathfrak": "fraktur",
        "bm": "bold-italic",
        "boldsymbol": "bold-italic",
    }
    SPACES: Mapping[str, str] = {
        ",": "0.1667em",
        "thinspace": "0.1667em",
        ":": "0.2222em",
        ">": "0.2222em",
        ";": "0.2778em",
        "medspace": "0.2222em",
        "thickspace": "0.2778em",
        "enspace": "0.5em",
        "quad": "1em",
        "qquad": "2em",
        " ": "0.25em",
        "!": "",
        "nobreakspace": "0.25em",
    }
    ESCAPES: Mapping[str, str] = {
        "{": "{",
        "}": "}",
        "%": "%",
        "_": "_",
        "&": "&",
        "#": "#",
        "$": "$",
        "\\": "\\",
    }
    DELIMITERS: Mapping[str, str] = {
        "(": "(",
        ")": ")",
        "[": "[",
        "]": "]",
        "|": "|",
        "/": "/",
        ".": "",
        "<": "⟨",
        ">": "⟩",
        "{": "{",
        "}": "}",
        "langle": "⟨",
        "rangle": "⟩",
        "vert": "|",
        "Vert": "‖",
        "lvert": "|",
        "rvert": "|",
        "lceil": "⌈",
        "rceil": "⌉",
        "lfloor": "⌊",
        "rfloor": "⌋",
        "lbrack": "[",
        "rbrack": "]",
        "lbrace": "{",
        "rbrace": "}",
        "lVert": "‖",
        "rVert": "‖",
        "backslash": "\\",
        "uparrow": "↑",
        "downarrow": "↓",
    }
    ENVIRONMENTS: Mapping[str, tuple[str, str]] = {
        "matrix": ("", ""),
        "pmatrix": ("(", ")"),
        "bmatrix": ("[", "]"),
        "Bmatrix": ("{", "}"),
        "vmatrix": ("|", "|"),
        "Vmatrix": ("‖", "‖"),
        "cases": ("{", ""),
        "aligned": ("", ""),
        "align": ("", ""),
        "split": ("", ""),
        "gathered": ("", ""),
    }
    TEXT_COMMANDS: frozenset[str] = frozenset({"text", "mbox", "hbox", "textnormal"})
    FENCE_COMMANDS: frozenset[str] = frozenset(
        {
            "left",
            "right",
            "middle",
            "big",
            "Big",
            "bigg",
            "Bigg",
            "bigl",
            "bigr",
            "bigm",
            "Bigl",
            "Bigr",
            "biggl",
            "biggr",
            "Biggl",
            "Biggr",
        }
    )
    STYLE_COMMANDS: frozenset[str] = frozenset(
        {"displaystyle", "textstyle", "scriptstyle", "scriptscriptstyle"}
    )
    FRACTIONS: frozenset[str] = frozenset({"frac", "dfrac", "tfrac", "cfrac"})
    #: Commands that place one argument above/under another.
    STACKING: Mapping[str, str] = {
        "overset": "mover",
        "stackrel": "mover",
        "underset": "munder",
    }
    #: Stretchy brace marks above/under an argument.
    BRACES: Mapping[str, str] = {"overbrace": "⏞", "underbrace": "⏟"}
    #: Enclosures; ``menclose`` notations are a fixed MathML vocabulary.
    ENCLOSURES: Mapping[str, str] = {
        "boxed": "box",
        "cancel": "updiagonalstrike",
        "bcancel": "downdiagonalstrike",
        "xcancel": "updiagonalstrike",
        "underline": "bottom",
    }
    #: Colour commands are read and dropped: the theme owns colour, and an
    #: authored hex cannot be checked against a theme it does not know.
    UNCOLOURED_COMMANDS: frozenset[str] = frozenset({"color", "textcolor"})
    #: Cross-reference and numbering commands carry no MathML content: they are
    #: read and dropped so a formula pasted from a paper still converts.
    LABEL_COMMANDS: frozenset[str] = frozenset({"label", "nonumber", "notag"})
    #: Counted primes as one mark, so ``x'''`` is a triple prime.
    PRIMES: tuple[str, ...] = ("", "′", "″", "‴", "⁗")
    ARRAY_ALIGNMENTS: Mapping[str, str] = {
        "l": "left",
        "c": "center",
        "r": "right",
    }
    #: Environments whose rows are proof lines rather than a compact matrix.
    SPACED_ENVIRONMENTS: frozenset[str] = frozenset(
        {"array", "aligned", "align", "split", "gathered", "cases"}
    )
    ROW_SPACING: ClassVar[str] = "0.6em"
    #: ``\genfrac``/``\binom`` thickness arguments that mean "no rule at all".
    ZERO_RULE: frozenset[str] = frozenset({"0", "0pt", "0.0pt", "0.00pt", "0em"})
    #: Delimiter glyphs a raw ``\genfrac`` argument may name.
    FENCE_TEXT: frozenset[str] = frozenset(
        {"(", ")", "[", "]", "{", "}", "|", "‖", "⟨", "⟩", "⌈", "⌉", "⌊", "⌋"}
    )
    OPERATORS: Mapping[str, str] = {"-": "−", "'": "′"}

    def __init__(self, source: str) -> None:
        if len(source) > self.MAX_LENGTH:
            raise MathSyntaxError("the formula is too long to convert")
        self._tokens: tuple[tuple[str, str], ...] = self.tokenize(source)
        self._index = 0
        self._depth = 0
        self._hline = False

    @classmethod
    def mathml(cls, source: str, *, display: bool, alttext: str | None = None) -> str | None:
        """The MathML for ``source``, or ``None`` when it is outside the subset.

        ``alttext`` is the spoken text an author wrote for the block: it rides
        on ``<math>`` as the accessible name, because a screen reader that
        understands MathML reads it instead of the token stream.
        """
        try:
            body = cls(cls.strip_delimiters(source)).translate()
        except (MathSyntaxError, RecursionError):
            return None
        if not body:
            return None
        mode = "block" if display else "inline"
        spoken = (
            f' alttext="{html.escape(alttext, quote=True)}"'
            if alttext is not None and alttext.strip()
            else ""
        )
        return f'<math display="{mode}"{spoken}><mrow>{body}</mrow></math>'

    @classmethod
    def strip_delimiters(cls, source: str) -> str:
        """Remove the ``$...$``/``\\(...\\)`` framing an author may have typed."""
        text = source.strip()
        for opening, closing in (("$$", "$$"), ("\\[", "\\]"), ("\\(", "\\)"), ("$", "$")):
            if text.startswith(opening) and text.endswith(closing):
                if len(text) >= len(opening) + len(closing):
                    return text[len(opening) : len(text) - len(closing)].strip()
        return text

    @classmethod
    def tokenize(cls, text: str) -> tuple[tuple[str, str], ...]:
        """Split the source into command, brace, script and character tokens."""
        tokens: list[tuple[str, str]] = []
        index = 0
        while index < len(text):
            character = text[index]
            if character == "\\":
                index += 1
                if index >= len(text):
                    raise MathSyntaxError("a formula may not end with a backslash")
                following = text[index]
                if following.isalpha():
                    start = index
                    while index < len(text) and text[index].isalpha():
                        index += 1
                    tokens.append(("cmd", text[start:index]))
                else:
                    tokens.append(("cmd", following))
                    index += 1
                continue
            if character == "%":
                while index < len(text) and text[index] != "\n":
                    index += 1
                continue
            if character == "{":
                tokens.append(("open", character))
            elif character == "}":
                tokens.append(("close", character))
            elif character == "^":
                tokens.append(("sup", character))
            elif character == "_":
                tokens.append(("sub", character))
            elif character == "&":
                tokens.append(("align", character))
            elif character == "$":
                raise MathSyntaxError("an unexpected math shift")
            elif character == "~":
                tokens.append(("cmd", "nobreakspace"))
            else:
                tokens.append(("space", character) if character.isspace() else ("char", character))
            index += 1
        return tuple(tokens)

    def peek(self) -> tuple[str, str] | None:
        """The next token, without consuming it."""
        return self._tokens[self._index] if self._index < len(self._tokens) else None

    def skip_spaces(self) -> None:
        """Drop whitespace tokens: MathML spacing comes from ``mspace``/``mtext``."""
        while (token := self.peek()) is not None and token[0] == "space":
            self._index += 1

    def take(self) -> tuple[str, str]:
        """The next token; a missing one is a syntax error."""
        token = self.peek()
        if token is None:
            raise MathSyntaxError("the formula ends early")
        self._index += 1
        return token

    def translate(self) -> str:
        """The whole formula body, refusing anything left unconsumed."""
        body, terminator = self.sequence()
        if terminator is not None:
            raise MathSyntaxError(f"unexpected {terminator}")
        return body

    def sequence(self) -> tuple[str, str | None]:
        """Atoms until a closing brace, alignment mark or environment end."""
        if self._depth >= self.MAX_DEPTH:
            raise MathSyntaxError("the formula nests too deeply")
        self._depth += 1
        try:
            atoms: list[str] = []
            while True:
                self.skip_spaces()
                token = self.peek()
                if token is None:
                    return "".join(atoms), None
                kind, value = token
                if kind in {"close", "align"}:
                    return "".join(atoms), kind
                if kind == "cmd" and value in {"\\", "end"}:
                    return "".join(atoms), value
                atoms.append(self.atom())
        finally:
            self._depth -= 1

    def atom(self) -> str:
        """One base element, then primes and any sub/superscripts attached."""
        self.skip_spaces()
        base, limitable = self.base()
        subscripts: str | None = None
        superscripts: str | None = None
        primes = ""
        while True:
            self.skip_spaces()
            token = self.peek()
            if token == ("char", "'"):
                primes += self.take_primes()
                continue
            if token is None or token[0] not in {"sub", "sup"}:
                break
            self.take()
            argument = self.argument()
            if token[0] == "sub":
                subscripts = argument
            else:
                superscripts = argument
        if primes:
            marks = primes if superscripts is None else f"<mrow>{primes}{superscripts}</mrow>"
            superscripts = marks
        return self.attach(base, limitable, subscripts, superscripts)

    def take_primes(self) -> str:
        """A run of apostrophes as one prime mark (``x''`` is a double prime)."""
        count = 0
        while self.peek() == ("char", "'"):
            self.take()
            count += 1
        return f"<mo>{self.PRIMES[min(count, 4)]}</mo>" if count else ""

    def base(self) -> tuple[str, bool]:
        """One element that scripts can attach to, and its limit flag."""
        kind, value = self.take()
        if kind == "open":
            return f"<mrow>{self.group()}</mrow>", False
        if kind == "cmd":
            return self.command(value)
        if kind == "char":
            return self.characters(value)
        raise MathSyntaxError(f"unexpected {kind}")

    def group(self) -> str:
        """The atoms of a braced group, consuming its closing brace."""
        inner, terminator = self.sequence()
        if terminator != "close":
            raise MathSyntaxError("a brace is unbalanced")
        self.take()
        return inner

    def argument(self) -> str:
        """One braced group or single element, the way TeX reads an argument."""
        self.skip_spaces()
        token = self.peek()
        if token is None:
            raise MathSyntaxError("an argument is missing")
        if token[0] == "open":
            self.take()
            return f"<mrow>{self.group()}</mrow>"
        base, _ = self.base()
        return base

    @staticmethod
    def attach(
        base: str,
        limitable: bool,
        subscripts: str | None,
        superscripts: str | None,
    ) -> str:
        """Wrap ``base`` in the script element its position calls for."""
        if subscripts is None and superscripts is None:
            return base
        if subscripts is not None and superscripts is not None:
            tag = "munderover" if limitable else "msubsup"
            return f"<{tag}>{base}{subscripts}{superscripts}</{tag}>"
        if subscripts is not None:
            tag = "munder" if limitable else "msub"
            return f"<{tag}>{base}{subscripts}</{tag}>"
        tag = "mover" if limitable else "msup"
        return f"<{tag}>{base}{superscripts}</{tag}>"

    @staticmethod
    def classify(character: str) -> str:
        """The MathML element a bare character belongs in."""
        category = unicodedata.category(character)
        if category.startswith("Nd"):
            return "mn"
        if category in {"Sm", "Pd", "Po", "Ps", "Pe", "Pi", "Pf"}:
            return "mo"
        return "mi"

    def characters(self, first: str) -> tuple[str, bool]:
        """One character, plus the digits that continue a number."""
        kind = self.classify(first)
        run = [first]
        while kind == "mn":
            token = self.peek()
            if token is None or token[0] != "char":
                break
            following = token[1]
            if following.isdigit() or following == ".":
                run.append(following)
            else:
                break
            self.take()
        text = "".join(run)
        if kind == "mo":
            text = self.OPERATORS.get(text, text)
        return f"<{kind}>{html.escape(text, quote=False)}</{kind}>", False

    def command(self, name: str) -> tuple[str, bool]:
        """One command, dispatched by the tables and structure handlers."""
        symbol = self.SYMBOLS.get(name)
        if symbol is not None:
            tag, text = symbol
            limitable = name in self.LIMITS
            if name in self.LARGE:
                glyph = html.escape(text, quote=False)
                return (
                    f'<mo largeop="true" movablelimits="true">{glyph}</mo>',
                    limitable,
                )
            return f"<{tag}>{html.escape(text, quote=False)}</{tag}>", limitable
        if name in self.FRACTIONS:
            return self.fraction()
        if name == "binom":
            return self.binomial()
        if name == "genfrac":
            return self.generalized_fraction()
        if name == "sqrt":
            return self.root()
        if name == "substack":
            return self.substack()
        if name in self.STACKING:
            return self.stacked(name)
        if name in self.BRACES:
            return self.braced(name)
        if name in self.ENCLOSURES:
            return self.enclosed(name)
        if name in self.UNCOLOURED_COMMANDS:
            return self.uncoloured(switch=name == "color")
        if name == "tag":
            return self.tagged()
        if name in self.LABEL_COMMANDS:
            return self.labelled(name)
        if name == "hline":
            return self.horizontal_rule()
        if name in self.VARIANTS:
            return self.variant(name)
        if name in self.ACCENTS:
            return self.accent(name)
        if name in self.TEXT_COMMANDS:
            return (
                f"<mtext>{self.text_markup(self.read_group())}</mtext>",
                False,
            )
        if name == "operatorname":
            text = self.text_markup(self.read_group())
            return f'<mi mathvariant="normal">{text}</mi>', False
        if name in self.SPACES:
            width = self.SPACES[name]
            return (f'<mspace width="{width}"></mspace>', False) if width else ("", False)
        if name in self.FENCE_COMMANDS:
            return self.fence(name)
        if name == "begin":
            return self.environment()
        if name in self.STYLE_COMMANDS:
            return "", False
        escaped = self.ESCAPES.get(name)
        if escaped is not None:
            tag = "mo" if escaped in "{}%_&#$\\" else "mi"
            return f"<{tag}>{html.escape(escaped, quote=False)}</{tag}>", False
        raise MathSyntaxError(f"unsupported command \\{name}")

    def fraction(self) -> tuple[str, bool]:
        """``\\frac`` and its variants: numerator over denominator."""
        numerator = self.argument()
        denominator = self.argument()
        return f"<mfrac>{numerator}{denominator}</mfrac>", False

    def binomial(self) -> tuple[str, bool]:
        """``\\binom``: a stacked pair without a fraction rule, in parentheses."""
        top = self.argument()
        bottom = self.argument()
        return (
            '<mrow><mo fence="true" stretchy="true">(</mo>'
            f'<mfrac linethickness="0">{top}{bottom}</mfrac>'
            '<mo fence="true" stretchy="true">)</mo></mrow>',
            False,
        )

    def generalized_fraction(self) -> tuple[str, bool]:
        """``\\genfrac{ldelim}{rdelim}{thickness}{style}{num}{den}``.

        The delimiters are raw glyphs (empty means none), the thickness selects
        the rule, and the style argument only picks a TeX font -- it has no
        MathML meaning, so it is read and dropped.
        """
        left = self.fence_mark(self.read_group())
        right = self.fence_mark(self.read_group())
        thickness = self.read_group().strip().replace(" ", "")
        self.read_group()
        numerator = self.argument()
        denominator = self.argument()
        rule = ' linethickness="0"' if thickness in self.ZERO_RULE else ""
        fraction = f"<mfrac{rule}>{numerator}{denominator}</mfrac>"
        if not left and not right:
            return fraction, False
        opening = (
            f'<mo fence="true" stretchy="true">{html.escape(left, quote=False)}</mo>'
            if left
            else ""
        )
        closing = (
            f'<mo fence="true" stretchy="true">{html.escape(right, quote=False)}</mo>'
            if right
            else ""
        )
        return f"<mrow>{opening}{fraction}{closing}</mrow>", False

    @classmethod
    def fence_mark(cls, text: str) -> str:
        """One delimiter glyph from a raw argument, or nothing when unknown."""
        return text if text in cls.FENCE_TEXT else ""

    def stacked(self, name: str) -> tuple[str, bool]:
        """``\\overset``/``\\underset``/``\\stackrel``: one argument on another."""
        tag = self.STACKING[name]
        annotation = self.argument()
        base = self.argument()
        return f'<{tag} accent="false">{base}{annotation}</{tag}>', False

    def braced(self, name: str) -> tuple[str, bool]:
        """``\\overbrace``/``\\underbrace``: a stretchy brace over the argument."""
        mark = html.escape(self.BRACES[name], quote=False)
        tag = "mover" if name == "overbrace" else "munder"
        return (
            f'<{tag} accent="true">{self.argument()}' f'<mo stretchy="true">{mark}</mo></{tag}>',
            False,
        )

    def enclosed(self, name: str) -> tuple[str, bool]:
        """``\\boxed``/``\\cancel``/``\\underline`` as a ``menclose`` notation."""
        notation = self.ENCLOSURES[name]
        return f'<menclose notation="{notation}">{self.argument()}</menclose>', False

    def uncoloured(self, *, switch: bool) -> tuple[str, bool]:
        """``\\color``/``\\textcolor``: keep the content, drop the colour.

        The theme owns colour and the converter cannot know it, so an authored
        hex is not emitted at all. The content still converts -- dropping the
        whole formula instead would lose more than the colour.
        """
        self.read_group()
        if switch:
            body, _ = self.sequence()
        else:
            body = self.argument()
        return body, False

    def tagged(self) -> tuple[str, bool]:
        """``\\tag``/``\\tag*``: the label's text, visible beside the formula."""
        self.skip_spaces()
        if self.peek() == ("char", "*"):
            self.take()
        return f"<mtext>({self.text_markup(self.read_group())})</mtext>", False

    def labelled(self, name: str) -> tuple[str, bool]:
        """``\\label``/``\\nonumber``/``\\notag``: read and dropped."""
        if name == "label":
            self.read_group()
        return "", False

    def horizontal_rule(self) -> tuple[str, bool]:
        """``\\hline``: recorded so the enclosing table can draw row lines."""
        self._hline = True
        return "", False

    def substack(self) -> tuple[str, bool]:
        """``\\substack{a \\\\ b}``: stacked lines in one limit slot."""
        kind, _ = self.take()
        if kind != "open":
            raise MathSyntaxError("\\substack expects a braced group")
        lines: list[str] = []
        current: list[str] = []
        while True:
            inner, terminator = self.sequence()
            current.append(inner)
            if terminator == "align":
                self.take()
                continue
            lines.append("".join(current))
            current = []
            if terminator == "\\":
                self.take()
                continue
            if terminator != "close":
                raise MathSyntaxError("\\substack is unbalanced")
            self.take()
            return self.table([[line] for line in lines], ' columnalign="center"'), False

    @staticmethod
    def table(rows: list[list[str]], attributes: str = "") -> str:
        """A MathML table from rows of already-rendered cells."""
        return (
            f"<mtable{attributes}>"
            + "".join(
                "<mtr>" + "".join(f"<mtd>{cell}</mtd>" for cell in row) + "</mtr>" for row in rows
            )
            + "</mtable>"
        )

    def root(self) -> tuple[str, bool]:
        """``\\sqrt`` with an optional index."""
        index = self.optional_argument()
        radicand = self.argument()
        if index is None:
            return f"<msqrt>{radicand}</msqrt>", False
        return f"<mroot>{radicand}{index}</mroot>", False

    def optional_argument(self) -> str | None:
        """The bracket-delimited optional argument, when one follows."""
        self.skip_spaces()
        token = self.peek()
        if token != ("char", "["):
            return None
        self.take()
        atoms: list[str] = []
        while True:
            self.skip_spaces()
            token = self.peek()
            if token is None:
                raise MathSyntaxError("a bracket is unbalanced")
            if token == ("char", "]"):
                self.take()
                return f"<mrow>{''.join(atoms)}</mrow>"
            atoms.append(self.atom())

    def variant(self, name: str) -> tuple[str, bool]:
        """``\\mathrm`` and friends: an argument in another typeface."""
        variant = self.VARIANTS[name]
        return f'<mstyle mathvariant="{variant}">{self.argument()}</mstyle>', False

    def accent(self, name: str) -> tuple[str, bool]:
        """An accent above the argument (``\\hat``, ``\\vec``, ...)."""
        mark = html.escape(self.ACCENTS[name], quote=False)
        return f'<mover accent="true">{self.argument()}<mo>{mark}</mo></mover>', False

    def fence(self, name: str) -> tuple[str, bool]:
        """``\\left``/``\\right``/``\\big``: a stretchy delimiter."""
        delimiter = self.delimiter()
        if not delimiter:
            return "", False
        fence = "false" if name == "middle" else "true"
        return (
            f'<mo fence="{fence}" stretchy="true">{html.escape(delimiter, quote=False)}</mo>',
            False,
        )

    def delimiter(self) -> str:
        """The delimiter token that follows a fence command."""
        self.skip_spaces()
        kind, value = self.take()
        if kind not in {"char", "cmd"}:
            raise MathSyntaxError(f"\\{value} is not a delimiter")
        delimiter = self.DELIMITERS.get(value)
        if delimiter is None:
            raise MathSyntaxError(f"unsupported delimiter {value}")
        return delimiter

    def environment(self) -> tuple[str, bool]:
        """A matrix/cases/aligned/array block as a MathML table."""
        name = self.read_group().strip()
        if name != "array" and name not in self.ENVIRONMENTS:
            raise MathSyntaxError(f"unsupported environment {name}")
        attributes = self.array_columns() if name == "array" else []
        rows, ruled = self.environment_rows(name)
        attributes += self.environment_layout(name, rows, ruled)
        table = self.table(rows, self.attribute_text(attributes))
        opening, closing = self.ENVIRONMENTS.get(name, ("", ""))
        if not opening and not closing:
            return table, False
        left = (
            f'<mo fence="true" stretchy="true">{html.escape(opening, quote=False)}</mo>'
            if opening
            else ""
        )
        right = (
            f'<mo fence="true" stretchy="true">{html.escape(closing, quote=False)}</mo>'
            if closing
            else ""
        )
        return f"<mrow>{left}{table}{right}</mrow>", False

    def array_columns(self) -> list[str]:
        """``array``'s column specification as table attributes.

        ``{lcr}`` becomes ``columnalign="left center right"``; a ``|`` between
        columns becomes a solid column line. Any other specifier (a ``p{..}``
        width, an ``@{}`` prefix) is outside the subset and refuses the whole
        formula, so the browser-side renderer gets its chance instead.
        """
        spec = self.read_group()
        alignments: list[str] = []
        separators: list[bool] = []
        pending = False
        for character in spec:
            if character in self.ARRAY_ALIGNMENTS:
                if alignments:
                    separators.append(pending)
                pending = False
                alignments.append(self.ARRAY_ALIGNMENTS[character])
            elif character == "|":
                if alignments:
                    pending = True
            elif not character.isspace():
                raise MathSyntaxError(f"unsupported array column specifier {character}")
        if not alignments:
            raise MathSyntaxError("an array needs at least one column")
        attributes = [f'columnalign="{" ".join(alignments)}"']
        if any(separators):
            lines = " ".join("solid" if separator else "none" for separator in separators)
            attributes.append(f'columnlines="{lines}"')
        return attributes

    def environment_rows(self, name: str) -> tuple[list[list[str]], bool]:
        """The rows of one environment, and whether a ``\\hline`` appeared."""
        saved = self._hline
        self._hline = False
        try:
            rows = self.rows(name)
        finally:
            ruled = self._hline
            self._hline = saved
        return rows, ruled

    def rows(self, name: str) -> list[list[str]]:
        """Cells grouped into rows; ``&`` starts a cell and ``\\\\`` a row."""
        rows: list[list[str]] = []
        cells: list[str] = []
        while True:
            inner, terminator = self.sequence()
            cells.append(inner)
            if terminator == "align":
                self.take()
                continue
            rows.append(cells)
            cells = []
            if terminator == "\\":
                self.take()
                continue
            if terminator != "end":
                raise MathSyntaxError(f"the {name} environment is unbalanced")
            self.take()
            if self.read_group().strip() != name:
                raise MathSyntaxError(f"the {name} environment is mismatched")
            return rows

    def environment_layout(self, name: str, rows: list[list[str]], ruled: bool) -> list[str]:
        """The attributes this environment's own semantics add to its table."""
        attributes: list[str] = []
        if name in {"aligned", "align", "split"} and rows:
            width = max(len(row) for row in rows)
            alignment = " ".join("right" if index % 2 == 0 else "left" for index in range(width))
            attributes.append(f'columnalign="{alignment}"')
        if ruled:
            attributes.append('rowlines="solid"')
        if name in self.SPACED_ENVIRONMENTS:
            attributes.append(f'rowspacing="{self.ROW_SPACING}"')
        return attributes

    @staticmethod
    def attribute_text(attributes: list[str]) -> str:
        """One attribute string for an element, or nothing."""
        return (" " + " ".join(attributes)) if attributes else ""

    def read_group(self) -> str:
        """The literal text of one braced group (``\\text`` and ``\\begin``)."""
        kind, _ = self.take()
        if kind != "open":
            raise MathSyntaxError("a group is expected")
        depth = 1
        parts: list[str] = []
        while True:
            kind, value = self.take()
            if kind == "open":
                depth += 1
                parts.append("{")
            elif kind == "close":
                depth -= 1
                if depth == 0:
                    return "".join(parts)
                parts.append("}")
            elif kind == "cmd":
                parts.append(self.text_of(value))
            else:
                parts.append(value)

    @staticmethod
    def text_markup(text: str) -> str:
        """Escaped literal text whose spaces survive MathML layout."""
        collapsed = re.sub(r"\s+", " ", text).replace(" ", "\u00a0")
        return html.escape(collapsed, quote=False)

    def text_of(self, name: str) -> str:
        """The literal text a command stands for inside ``\\text{...}``."""
        escaped = self.ESCAPES.get(name)
        if escaped is not None:
            return escaped
        symbol = self.SYMBOLS.get(name)
        if symbol is not None:
            return symbol[1]
        if name in self.SPACES:
            return " "
        raise MathSyntaxError(f"unsupported text command \\{name}")


class BlockRenderer:
    """Render a block list to one allowlisted HTML fragment.

    Media URLs are resolved by the caller (a page controller knows the media
    registry) and handed in by media id, because template rendering is
    synchronous.

    Numbering is optional and comes from the two-pass plan: give the renderer
    a :class:`NumberingPlan` and its :class:`ReferenceResolution` and
    headings, figures, tables and formulas gain display numbers and stable
    ``block-<id>`` anchors, while references and footnote markers become
    links. Without them the output is exactly the unnumbered projection.
    """

    LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_+#.-]*$")
    #: Presentation modes: a reader page may embed players and a same-origin
    #: frame; a feed may not, because a reader never runs code for content.
    PAGE: ClassVar[str] = "page"
    FEED: ClassVar[str] = "feed"
    PRESENTATIONS: ClassVar[tuple[str, ...]] = (PAGE, FEED)
    #: Anchor modes: ``numbered`` (the default) gives an id only to numbered
    #: blocks, which is what a reference links to; ``every`` gives every block
    #: wrapper one, which is what a narration highlight needs. The default
    #: keeps the output byte-identical for every existing caller.
    ANCHORS: ClassVar[tuple[str, ...]] = ("numbered", "every")

    def __init__(
        self,
        media_urls: Mapping[str, str] | None = None,
        listings: Mapping[str, Sequence[ListingEntry]] | None = None,
        numbering: NumberingPlan | None = None,
        references: ReferenceResolution | None = None,
        labels: NumberLabels | None = None,
        caption_urls: Mapping[str, str] | None = None,
        presentation: str = PAGE,
        article_language: str | None = None,
        transcript_label: str = "Transcript",
        anchors: str = "numbered",
    ) -> None:
        if numbering is None and references is not None:
            raise ValueError("references need a numbering plan")
        if presentation not in self.PRESENTATIONS:
            raise ValueError(f"unknown presentation {presentation!r}")
        if anchors not in self.ANCHORS:
            raise ValueError(f"unknown anchor mode {anchors!r}")
        self._presentation = presentation
        self._article_language = article_language
        self._transcript_label = transcript_label
        self._anchors = anchors
        self._media_urls: Mapping[str, str] = media_urls or {}
        self._listings: Mapping[str, Sequence[ListingEntry]] = listings or {}
        self._caption_urls: Mapping[str, str] = caption_urls or {}
        self._markdown = MarkdownProjection()
        self._highlighter = CodeHighlighter()
        self._numbering = numbering
        self._references = references or ReferenceResolution()
        self._labels = labels or NumberLabels()
        self._entries: Mapping[str, NumberedEntry] = (
            {entry.block_id: entry for entry in numbering.entries} if numbering else {}
        )

    def render_blocks(self, blocks: BlockList) -> Markup:
        """Every block of the list, sanitised once as a whole."""
        fragment = "".join(self.render_block(block) for block in blocks.blocks())
        return HtmlAllowlist.sanitize(fragment)

    def render_section(
        self,
        blocks: BlockList,
        tree: SectionTree,
        section: SectionNode | str,
    ) -> Markup:
        """One section's half-open block range, with this renderer's settings.

        ``tree`` is the section tree of ``blocks`` (computed once and reused,
        plan section 2.4) and ``section`` is a node or a section name. The
        heading that opens the section is included; a nested section renders
        inside its parent's range.
        """
        if tree.block_ids != blocks.ids():
            raise ValueError("the section tree does not belong to these blocks")
        node = tree.by_name(section) if isinstance(section, str) else section
        return self.render_blocks(blocks.range(node.start, node.end))

    def render_inline(self, content: tuple[InlineNode, ...]) -> str:
        """One inline AST as an escaped HTML fragment.

        Formulas become MathML here (see :class:`LatexMathML`). With numbering,
        references and footnote markers become links (or a marked placeholder);
        every other node keeps its own projection, and containers keep nesting.
        """
        return "".join(self._render_node(node) for node in content)

    def _render_node(self, node: InlineNode) -> str:
        """One inline node, with the formula and reference semantics."""
        if isinstance(node, MathNode):
            return self._render_math(node.source, display=node.display)
        if self._numbering is not None:
            if isinstance(node, ReferenceNode):
                return self._render_reference(node)
            if isinstance(node, FootnoteRefNode):
                return self._render_footnote(node)
        children = node.child_nodes()
        if not children:
            return node.html()
        inner = "".join(self._render_node(child) for child in children)
        if isinstance(node, StrongNode):
            return f"<strong>{inner}</strong>"
        if isinstance(node, EmphasisNode):
            return f"<em>{inner}</em>"
        if isinstance(node, LinkNode):
            href = html.escape(node.href, quote=True)
            return f'<a href="{href}" rel="noopener noreferrer">{inner}</a>'
        return node.html()

    def _render_math(
        self,
        source: str,
        *,
        display: bool,
        alttext: str | None = None,
    ) -> str:
        """A formula as server-rendered MathML, with its source in an attribute.

        The MathML is what a reader sees with JavaScript off. ``data-latex``
        carries the authored source for the vendored KaTeX build, which typesets
        it exactly when scripts are on. A formula the server converter cannot
        express keeps the same attribute and the same span -- only its visible
        content changes to the escaped, dollar-delimited source -- so KaTeX
        still gets its chance instead of losing the formula outright.

        ``alttext`` is the authored spoken text: it becomes the ``alttext`` of
        ``<math>`` and the accessible name of the span, and KaTeX output copies
        it (the ``aria-label`` survives the rewrite).
        """
        stripped = LatexMathML.strip_delimiters(source)
        source_attribute = html.escape(stripped, quote=True)
        mathml = LatexMathML.mathml(stripped, display=display, alttext=alttext)
        spoken = (
            f' role="math" aria-label="{html.escape(alttext, quote=True)}"'
            if alttext is not None and alttext.strip()
            else ""
        )
        # `cms-math-display` is the class the inline editor already reads to
        # recover the node's display flag, so the projection keeps it.
        if mathml is None:
            classes = "cms-math cms-math--source" + (" cms-math-display" if display else "")
            delimited = html.escape(f"$${stripped}$$" if display else f"${stripped}$")
            return (
                f'<span class="{classes}" data-latex="{source_attribute}"{spoken}>'
                f"<code>{delimited}</code></span>"
            )
        modifier = "cms-math cms-math-display" if display else "cms-math"
        return (
            f'<span class="{modifier}" data-latex="{source_attribute}"{spoken}>' f"{mathml}</span>"
        )

    def _render_reference(self, node: ReferenceNode) -> str:
        """A reference as a link to its target's anchor, or a marked span."""
        entry = self._references.resolved.get(node.target)
        if entry is None:
            return (
                '<span class="cms-reference cms-reference--unresolved">'
                f"@{html.escape(node.target)}</span>"
            )
        anchor = html.escape(entry.block_id, quote=True)
        label = html.escape(entry.displayed(self._labels))
        return f'<a class="cms-reference" href="#block-{anchor}">{label}</a>'

    def _render_footnote(self, node: FootnoteRefNode) -> str:
        """A footnote marker linking to its block when the target resolved."""
        entry = self._references.resolved.get(node.target)
        if entry is None or entry.kind is not NumberKind.FOOTNOTE:
            return node.html()
        anchor = html.escape(entry.block_id, quote=True)
        return (
            f'<a class="cms-footnote-ref" href="#block-{anchor}">'
            f"[^{html.escape(entry.number)}]</a>"
        )

    def _entry(self, block: Block, kind: NumberKind) -> NumberedEntry | None:
        """The plan entry of ``block`` when it exists and is of ``kind``."""
        entry = self._entries.get(block.id)
        return entry if entry is not None and entry.kind is kind else None

    def _anchor(self, block: Block) -> str:
        """The stable ``block-<id>`` anchor attribute of a block wrapper.

        In the default ``numbered`` mode only numbered blocks carry one, so a
        reference always has a target and nothing else changes. ``every``
        anchors every block, which is what a narration player follows while it
        speaks; it is used only by the reading page.
        """
        if self._anchors == "numbered" and block.id not in self._entries:
            return ""
        return f' id="block-{html.escape(block.id, quote=True)}"'

    def _language(self, block: Block) -> str:
        """The wrapper language attribute when it differs from the article language.

        A block language equal to the article language is redundant, so it is
        not emitted; an article language that is unknown at render time keeps
        the block's own tag. ``dir="auto"`` lets the browser pick the run
        direction from the first strong character, which is the only sound
        choice for a fragment whose direction the author did not state.
        """
        if block.lang is None:
            return ""
        article = (self._article_language or "").casefold()
        if block.lang.casefold() == article:
            return ""
        return f' lang="{html.escape(block.lang, quote=True)}" dir="auto"'

    def _guidance(self, block: Block) -> str:
        """The authored long description, as the visible paragraph after a block.

        It is ordinary prose in the document flow, not a tooltip and not a
        ``longdesc`` URL: one authored, versioned field, always reachable.
        """
        description = block.readable_description
        if not description:
            return ""
        return (
            f'<p id="description-{html.escape(block.id, quote=True)}" '
            f'class="cms-block-description">{html.escape(description)}</p>'
        )

    def _alternative(self, block: Block) -> str:
        """A link to the block that carries the equivalent of this one.

        Resolved against the numbered entries of this render, because those are
        the blocks that carry a ``block-<id>`` anchor. An id that does not
        resolve degrades to a marked span, exactly like an unresolved
        reference; a dangling link would be worse than no link.
        """
        target = block.alternative_block_id
        if target is None:
            return ""
        entry = self._entries.get(target)
        if entry is None:
            return (
                '<p class="cms-alternative">'
                f'<span class="cms-reference cms-reference--unresolved">'
                f"@{html.escape(target)}</span></p>"
            )
        return (
            '<p class="cms-alternative">'
            f'<a class="cms-reference" href="#block-{html.escape(target, quote=True)}">'
            f"{html.escape(entry.displayed(self._labels))}</a></p>"
        )

    def _spoken_summary(self, block: Block) -> str:
        """The authored ``speech``, as a visually hidden description node.

        A table's spoken summary is not a caption: it is read when the reader
        reaches the table, so the table points at it with ``aria-describedby``
        and the text stays out of the visual layout.
        """
        speech = block.spoken_summary
        if not speech:
            return ""
        return (
            f'<p id="narration-{html.escape(block.id, quote=True)}" class="sr-only">'
            f"{html.escape(speech)}</p>"
        )

    def _described_by(self, block: Block, prefix: str) -> str:
        """The ``aria-describedby`` attribute for a node ``prefix``-<id>."""
        return f' aria-describedby="{prefix}-{html.escape(block.id, quote=True)}"'

    def _section_number(self, block: HeadingBlock) -> str:
        """The visible section number span, or nothing when unnumbered."""
        entry = self._entry(block, NumberKind.SECTION)
        if entry is None:
            return ""
        return f'<span class="cms-section-number">{html.escape(entry.number)}</span> '

    def _formula_number(self, block: LatexBlock) -> str:
        """The formula number span, or nothing when the formula is unnumbered."""
        entry = self._entry(block, NumberKind.FORMULA)
        if entry is None:
            return ""
        return f'<span class="cms-formula-number">({html.escape(entry.number)})</span>'

    def render_block(self, block: Block, *, in_container: bool = False) -> str:
        """One typed block as an escaped HTML fragment.

        ``in_container`` only changes presentation of a card: inside a group a
        card is a bordered tile, while a top-level card stays a plain section.
        A block that carries a style gets one wrapper box around its fragment
        (page presentation only); every other block keeps its historical
        fragment byte for byte.
        """
        return self._styled(block, self._render_payload(block, in_container=in_container))

    def _render_payload(self, block: Block, *, in_container: bool = False) -> str:
        """The block's own fragment, before the style wrapper."""
        if isinstance(block, ParagraphBlock):
            return (
                f"<p{self._anchor(block)}{self._language(block)}>"
                f"{self.render_inline(block.content)}</p>"
            )
        if isinstance(block, HeadingBlock):
            return (
                f"<h{block.level}{self._anchor(block)}{self._language(block)}>"
                f"{self._section_number(block)}"
                f"{self.render_inline(block.content)}"
                f"</h{block.level}>"
            )
        if isinstance(block, ListBlock):
            tag = "ol" if block.ordered else "ul"
            items = "".join(f"<li>{html.escape(item)}</li>" for item in block.items)
            return f"<{tag}{self._anchor(block)}{self._language(block)}>{items}</{tag}>"
        if isinstance(block, TableBlock):
            return self.render_table(block)
        if isinstance(block, QuoteBlock):
            attribution = (
                f"<footer>— {html.escape(block.attribution)}</footer>" if block.attribution else ""
            )
            return (
                f"<blockquote{self._anchor(block)}{self._language(block)}>"
                f"<p>{self.render_inline(block.content)}</p>"
                f"{attribution}</blockquote>"
            )
        if isinstance(block, CodeBlock):
            return self.render_code(block)
        if isinstance(block, MarkdownBlock):
            return self._markdown.render(block.markdown())
        if isinstance(block, LatexBlock):
            return self.render_latex(block)
        if isinstance(block, MermaidBlock):
            return self.render_mermaid(block)
        if isinstance(block, ImageBlock):
            return self.render_image(block)
        if isinstance(block, AudioBlock):
            return self.render_audio(block)
        if isinstance(block, VideoBlock):
            return self.render_video(block)
        if isinstance(block, FileBlock):
            return self.render_file(block)
        if isinstance(block, DocumentBlock):
            return self.render_document(block)
        if isinstance(block, ChemistryBlock):
            return self.render_chemistry(block)
        if isinstance(block, CardBlock):
            return self.render_card(block, in_container=in_container)
        if isinstance(block, ListingBlock):
            return self.render_listing(block)
        if isinstance(block, DividerBlock):
            return f'<hr{self._anchor(block)} class="cms-divider">'
        if isinstance(block, EmbedBlock):
            title = block.title or str(block.url)
            return (
                f'<p{self._anchor(block)} class="cms-embed"><a href="'
                f'{html.escape(str(block.url), quote=True)}" rel="noopener noreferrer">'
                f"{html.escape(title)}</a></p>"
            )
        if isinstance(block, GroupBlock):
            return self.render_group(block)
        return ""

    def render_code(self, block: CodeBlock) -> str:
        """Highlighted code for a known language, a plain ``pre`` otherwise.

        The language token only picks a lexer; it never reaches the markup
        unvalidated, and an unknown language means "no colouring", not "guess".
        Every highlighted text node is escaped before its ``span`` is built.
        """
        label = (
            f' class="language-{html.escape(block.language, quote=True)}"'
            if block.language and self.LABEL.match(block.language)
            else ""
        )
        if CodeHighlighter.supports(block.language):
            body = self._highlighter.highlight(block.language, block.plain_text)
        else:
            body = html.escape(block.plain_text)
        return f"<pre{self._anchor(block)}><code{label}>{body}</code></pre>"

    def render_latex(self, block: LatexBlock) -> str:
        """A formula block: server-rendered math plus its optional number."""
        display = ' data-display="true"' if block.display else ""
        return (
            f'<div{self._anchor(block)} class="cms-latex"{display}>'
            f"{self._render_math(block.plain_text, display=block.display, alttext=block.speech)}"
            f"{self._formula_number(block)}</div>"
        )

    def render_mermaid(self, block: MermaidBlock) -> str:
        """A diagram block: a labelled source fallback the browser replaces.

        The source travels in ``data-mermaid-source`` for the vendored Mermaid
        bundle, and the visible fallback is the same escaped source in a
        ``pre``. With scripts off a reader keeps the source, which is the
        degradation the plan requires: a CMS cannot lay out a diagram without a
        renderer, so it must not pretend to.
        """
        attribute = html.escape(block.plain_text, quote=True)
        text = html.escape(block.plain_text)
        return (
            f'<div{self._anchor(block)} class="cms-mermaid" data-mermaid-source="{attribute}">'
            '<div class="cms-mermaid-fallback">'
            '<p class="cms-mermaid-label">Mermaid diagram — source view: rendered diagrams '
            "need JavaScript</p>"
            f'<pre><code class="language-mermaid">{text}</code></pre>'
            "</div></div>"
            f"{self._guidance(block)}{self._alternative(block)}"
        )

    def _table_caption(self, block: TableBlock) -> str:
        """The caption: the display number first, then the authored text.

        A numbered table keeps the number a reader follows ("Table 1"); an
        authored caption is appended after it, never instead of it. An
        unnumbered table shows only the authored caption, and a table without
        either renders no ``<caption>`` at all.
        """
        entry = self._entry(block, NumberKind.TABLE)
        text = html.escape(entry.displayed(self._labels)) if entry is not None else ""
        if block.caption:
            authored = html.escape(block.caption)
            text = f"{text}: {authored}" if text else authored
        return f"<caption>{text}</caption>" if text else ""

    def render_table(self, block: TableBlock) -> str:
        """A table with escaped cells, header, alignment and emphasis rows."""
        caption = self._table_caption(block)
        aligns = tuple(align.value for align in block.column_align)
        head = ""
        if block.header:
            cells = "".join(
                f'<th scope="col"{self._cell_class(aligns, index)}>{html.escape(cell)}</th>'
                for index, cell in enumerate(block.header)
            )
            head = f"<thead><tr>{cells}</tr></thead>"
        body = "".join(
            self._table_row(block, row, index, aligns) for index, row in enumerate(block.rows)
        )
        described = self._described_by(block, "narration") if block.speech else ""
        return (
            f"<table{self._anchor(block)}{self._language(block)}{described} "
            f'class="cms-table">'
            f"{caption}{head}<tbody>{body}</tbody></table>"
            f"{self._spoken_summary(block)}{self._guidance(block)}{self._alternative(block)}"
        )

    def render_table_slice(
        self,
        block: TableBlock,
        selection: TableSlice,
        *,
        gap_template: str,
        expand_label: str,
        expand_href: str | None = None,
    ) -> Markup:
        """One table rendered from typed row parts, gap markers included.

        The browser never assembles this table: the caller has already decided
        which rows are shown (:class:`TableSlice`) and this method only emits
        those rows, with one marker per unchanged run. The marker carries a
        translated template (``%(count)s unchanged rows``) and, when the caller
        supplies an address, one link that asks the server for more context.
        A gap is never a second copy of the full table.
        """
        caption = self._table_caption(block)
        aligns = tuple(align.value for align in block.column_align)
        head = ""
        if block.header:
            cells = "".join(
                f'<th scope="col"{self._cell_class(aligns, index)}>{html.escape(cell)}</th>'
                for index, cell in enumerate(block.header)
            )
            head = f"<thead><tr>{cells}</tr></thead>"
        span = max(1, selection.columns)
        body: list[str] = []
        for part in selection.parts:
            if part.kind is TableSlicePartKind.GAP:
                label = html.escape(gap_template % {"count": part.gap})
                link = ""
                if expand_href is not None:
                    link = (
                        f' <a class="cms-table-gap-expand" href="'
                        f'{html.escape(expand_href, quote=True)}">'
                        f"{html.escape(expand_label)}</a>"
                    )
                body.append(
                    '<tr class="cms-table-gap"><td class="cms-table-gap-cell" '
                    f'colspan="{span}"><span class="cms-table-gap-label">{label}</span>'
                    f"{link}</td></tr>"
                )
                continue
            for offset, row in enumerate(part.rows):
                body.append(self._table_row(block, row, part.start + offset, aligns))
        fragment = (
            f"<table{self._anchor(block)}{self._language(block)} "
            f'class="cms-table cms-table--slice">'
            f"{caption}{head}<tbody>{''.join(body)}</tbody></table>"
        )
        return HtmlAllowlist.sanitize(fragment)

    @staticmethod
    def _cell_class(aligns: tuple[str, ...], index: int) -> str:
        """The alignment class of one column, or nothing when it is default."""
        if index >= len(aligns):
            return ""
        return f' class="cms-align cms-align--{aligns[index]}"'

    def _table_row(
        self,
        block: TableBlock,
        row: tuple[str, ...],
        index: int,
        aligns: tuple[str, ...],
    ) -> str:
        """One data row, marked when emphasis is meaningful in this projection.

        Column alignment stays as inert class tokens in a feed; emphasis row
        styling would need our stylesheet, which a subscriber may not load, so
        the feed projection drops it rather than shipping dead presentation.
        """
        emphasise = self._presentation == self.PAGE and index in block.emphasis_rows
        emphasis = ' class="cms-row cms-row--emphasis"' if emphasise else ""
        cells = "".join(
            f"<td{self._cell_class(aligns, column)}>{html.escape(cell)}</td>"
            for column, cell in enumerate(row)
        )
        return f"<tr{emphasis}>{cells}</tr>"

    def render_image(self, block: ImageBlock) -> str:
        """An image through its resolved media URL, or an alt-text placeholder."""
        url = self._media_urls.get(str(block.media_id))
        caption = self._figure_caption(block)
        if url is None:
            return (
                f'<figure{self._anchor(block)} class="cms-figure">'
                f'<div class="cms-image-placeholder">{html.escape(block.alt)}</div>'
                f"{caption}</figure>"
                f"{self._guidance(block)}{self._alternative(block)}"
            )
        alt = "" if block.decorative else block.alt
        return (
            f'<figure{self._anchor(block)} class="cms-figure">'
            f'<img src="{html.escape(url, quote=True)}" alt="{html.escape(alt, quote=True)}" '
            'loading="lazy">'
            f"{caption}</figure>"
            f"{self._guidance(block)}{self._alternative(block)}"
        )

    def _figure_caption(self, block: ImageBlock) -> str:
        """The figure caption, numbered first and keeping the authored text."""
        entry = self._entry(block, NumberKind.FIGURE)
        if entry is None:
            if not block.caption:
                return ""
            return f"<figcaption>{html.escape(block.caption)}</figcaption>"
        text = html.escape(entry.displayed(self._labels))
        if block.caption:
            text = f"{text}: {html.escape(block.caption)}"
        return f"<figcaption>{text}</figcaption>"

    # --- media blocks ------------------------------------------------------

    def _media_url(self, media_id: UUID | None) -> str | None:
        """The resolved delivery URL of one media id, or ``None``."""
        if media_id is None:
            return None
        return self._media_urls.get(str(media_id))

    @staticmethod
    def _format_bytes(value: int | None) -> str:
        """A byte count in the shortest unit a reader recognises."""
        if value is None:
            return ""
        units = ("bytes", "KB", "MB", "GB", "TB")
        amount = float(value)
        unit = units[0]
        for candidate in units[1:]:
            if amount < 1024:
                break
            amount /= 1024
            unit = candidate
        if unit == "bytes":
            return f"{int(amount)} {unit}"
        return f"{amount:.1f} {unit}"

    def render_audio(self, block: AudioBlock) -> str:
        """A native player with its title, transcript and optional duration."""
        if self._presentation == self.FEED:
            return self._render_audio_feed(block)
        url = self._media_url(block.media_id)
        title = html.escape(block.title)
        if url is None:
            return (
                f'<figure{self._anchor(block)} class="cms-media cms-media--audio '
                'cms-media--placeholder">'
                f'<div class="cms-media-placeholder"><span class="cms-media-title">{title}'
                "</span></div></figure>"
            )
        duration = (
            f'<span class="cms-media-duration">{block.duration} s</span>'
            if block.duration is not None
            else ""
        )
        transcript = (
            f'<p id="transcript-{html.escape(block.id, quote=True)}" '
            f'class="cms-media-transcript">{html.escape(block.transcript)}</p>'
            if block.transcript
            else ""
        )
        described = self._described_by(block, "transcript") if transcript else ""
        return (
            f'<figure{self._anchor(block)} class="cms-media cms-media--audio">'
            f'<audio controls preload="metadata" src="{html.escape(url, quote=True)}"'
            f' aria-label="{title}"{described}></audio>'
            f'<figcaption class="cms-media-caption"><span class="cms-media-title">{title}</span>'
            f"{duration}</figcaption>{transcript}</figure>"
        )

    def _render_audio_feed(self, block: AudioBlock) -> str:
        """A feed links the audio; a reader never runs a player."""
        title = html.escape(block.title)
        url = self._media_url(block.media_id)
        return self._feed_media_line(url, title, "cms-media-link")

    def _feed_media_line(self, url: str | None, label: str, kind: str) -> str:
        """One feed line: a plain link when a URL resolves, else the label.

        ``label`` is already escaped by the caller; a feed never embeds a
        player, so this is all an audio or video block becomes.
        """
        safe = HtmlAllowlist.safe_url(url) if url is not None else None
        if safe is None:
            return f'<p class="{kind}">{label}</p>'
        return (
            f'<p class="{kind}"><a href="{html.escape(safe, quote=True)}"'
            f' rel="noopener noreferrer">{label}</a></p>'
        )

    def render_video(self, block: VideoBlock) -> str:
        """A native player with poster, captions track, transcript and its title."""
        if self._presentation == self.FEED:
            return self._render_video_feed(block)
        url = self._media_url(block.media_id)
        title = html.escape(block.title)
        if url is None:
            return (
                f'<figure{self._anchor(block)} class="cms-media cms-media--video '
                'cms-media--placeholder">'
                f'<div class="cms-media-placeholder"><span class="cms-media-title">{title}'
                "</span></div></figure>"
            )
        poster = self._media_url(block.poster_media_id)
        poster_attribute = (
            f' poster="{html.escape(poster, quote=True)}"' if poster is not None else ""
        )
        track = self._render_caption_track(block)
        transcript = self._media_transcript(block, has_track=bool(track))
        described = self._described_by(block, "transcript") if transcript else ""
        duration = (
            f'<span class="cms-media-duration">{block.duration} s</span>'
            if block.duration is not None
            else ""
        )
        return (
            f'<figure{self._anchor(block)} class="cms-media cms-media--video">'
            f'<video controls preload="metadata" src="{html.escape(url, quote=True)}"'
            f'{poster_attribute} aria-label="{title}"{described}>{track}</video>'
            f'<figcaption class="cms-media-caption"><span class="cms-media-title">{title}</span>'
            f"{duration}</figcaption>{transcript}</figure>"
        )

    def _media_transcript(self, block: VideoBlock, *, has_track: bool) -> str:
        """The authored transcript as the text alternative when no track exists.

        A captions track is a timed file, not text a screen reader can read; the
        transcript is what a reader can actually access. When a captions track
        resolves, the timed captions remain the alternative and the transcript
        is not duplicated; without one, the transcript is shown as a disclosure
        so it stays visible to assistive technology and available to everyone.
        The disclosure carries an id, so the player can describe itself with it.
        """
        if has_track or not block.transcript:
            return ""
        return (
            f'<details class="cms-media-transcript" '
            f'id="transcript-{html.escape(block.id, quote=True)}">'
            f"<summary>{html.escape(self._transcript_label)}</summary>"
            f"<p>{html.escape(block.transcript)}</p></details>"
        )

    def _render_video_feed(self, block: VideoBlock) -> str:
        """A feed links the video and may show its poster as a plain image."""
        title = html.escape(block.title)
        url = self._media_url(block.media_id)
        poster = self._media_url(block.poster_media_id)
        parts = [self._feed_media_line(url, title, "cms-media-link")]
        safe_poster = HtmlAllowlist.safe_url(poster, image=True) if poster is not None else None
        if safe_poster is not None:
            parts.append(
                f'<img class="cms-media-poster" src="{html.escape(safe_poster, quote=True)}"'
                f' alt="{title}" loading="lazy">'
            )
        return "".join(parts)

    def _render_caption_track(self, block: VideoBlock) -> str:
        """A captions ``track`` when its file resolves, never a broken one.

        The captions file is a media reference like any other, so its id is
        resolved first. ``caption_urls`` (keyed by language) stays only as the
        test and embedding seam for versions written before the id existed.
        """
        if block.captions is None:
            return ""
        language = block.captions.language
        url = (
            self._media_url(block.captions.media_id)
            or self._caption_urls.get(language.lower())
            or self._caption_urls.get(language)
        )
        if url is None:
            return ""
        safe = HtmlAllowlist.safe_url(url, image=True)
        if safe is None:
            return ""
        return (
            '<track kind="captions" default'
            f' srclang="{html.escape(language, quote=True)}"'
            f' label="{html.escape(block.captions.label, quote=True)}"'
            f' src="{html.escape(safe, quote=True)}">'
        )

    def _format_pages(self, pages: int | None) -> str:
        """A page count, or nothing when the block does not state one."""
        if pages is None:
            return ""
        return f"{pages} pages" if pages != 1 else "1 page"

    def render_file(self, block: FileBlock) -> str:
        """A download card with the display name, media type and byte size."""
        if self._presentation == self.FEED:
            return self._feed_media_line(
                self._media_url(block.media_id), html.escape(block.display_name), "cms-file-link"
            )
        url = self._media_url(block.media_id)
        name = html.escape(block.display_name)
        meta = " · ".join(
            part
            for part in (html.escape(block.mime_type or ""), self._format_bytes(block.byte_size))
            if part
        )
        if url is None:
            return (
                f'<figure{self._anchor(block)} class="cms-file cms-file--placeholder">'
                f'<div class="cms-media-placeholder"><span class="cms-media-title">{name}'
                "</span></div></figure>"
            )
        description = (
            f'<p class="cms-file-description">{html.escape(block.description)}</p>'
            if block.description
            else ""
        )
        return (
            f'<div{self._anchor(block)} class="cms-file-card" role="group"'
            f' aria-label="{name}">'
            f'<a class="cms-file-download" href="{html.escape(url, quote=True)}" download>'
            f"{name}</a>"
            f'<p class="cms-file-meta">{meta}</p>{description}</div>'
        )

    def render_document(self, block: DocumentBlock) -> str:
        """A same-origin PDF viewer plus a download link, or a placeholder."""
        if self._presentation == self.FEED:
            return self._feed_media_line(
                self._media_url(block.media_id),
                html.escape(block.display_name),
                "cms-document-link",
            )
        url = self._media_url(block.media_id)
        name = html.escape(block.display_name)
        if url is None:
            return (
                f'<figure{self._anchor(block)} class="cms-document cms-document--placeholder">'
                f'<div class="cms-media-placeholder"><span class="cms-media-title">{name}'
                "</span></div></figure>"
            )
        pages = self._format_pages(block.page_count)
        meta = f'<span class="cms-file-meta">{pages}</span>' if pages else ""
        description = self._guidance(block)
        described = self._described_by(block, "description") if description else ""
        title = f"{name} — {pages}" if pages else name
        return (
            f'<figure{self._anchor(block)} class="cms-document">'
            '<iframe class="cms-pdf" loading="lazy"'
            f' src="{html.escape(url, quote=True)}" title="{title}"{described}></iframe>'
            f'<figcaption><a class="cms-document-download" href="{html.escape(url, quote=True)}"'
            f" download>{name}</a> {meta}</figcaption>{description}</figure>"
        )

    # --- chemistry --------------------------------------------------------

    def render_chemistry(self, block: ChemistryBlock) -> str:
        """A reaction/formula through mhchem, a structure through its source."""
        if block.kind is ChemistryKind.STRUCTURE:
            return self.render_structure(block)
        return self.render_chemical_expression(block)

    def render_chemical_expression(self, block: ChemistryBlock) -> str:
        """mhchem source with its escaped fallback, notes and an accessible name."""
        if self._presentation == self.FEED:
            return self._render_chemical_expression_feed(block)
        source = block.source
        source_attribute = html.escape(source, quote=True)
        latex = "\\ce{" + source + "}"
        latex_attribute = html.escape(latex, quote=True)
        kinds = "cms-chemistry cms-chemistry--" + block.kind.value
        display = "cms-math cms-math--chem cms-math-display"
        label = html.escape(block.speech or self._chemical_label(block), quote=True)
        conditions = (
            f'<p class="cms-chemistry-conditions">{html.escape(block.conditions)}</p>'
            if block.conditions
            else ""
        )
        caption = (
            f'<p class="cms-chemistry-caption">{html.escape(block.caption)}</p>'
            if block.caption
            else ""
        )
        return (
            f'<div{self._anchor(block)} class="{kinds}" data-chem="{source_attribute}"'
            f' data-chem-kind="{block.kind.value}">'
            f'<span class="{display}" data-latex="{latex_attribute}"'
            f' role="math" aria-label="{label}">'
            f"<code>{html.escape(source)}</code></span>"
            f"{conditions}{caption}</div>"
            f"{self._guidance(block)}{self._alternative(block)}"
        )

    @staticmethod
    def _chemical_label(block: ChemistryBlock) -> str:
        """The accessible name of a reaction or formula.

        A compound name is the best name when the author gave one; otherwise
        the conditions (a reaction) or the source itself must stand in, because
        an unlabelled mhchem span is unreadable to a screen reader.
        """
        kind = "Chemical reaction" if block.kind is ChemistryKind.REACTION else "Chemical formula"
        if block.compound_name:
            return block.compound_name
        if block.conditions:
            return f"{kind}: {block.conditions}"
        return f"{kind}: {block.source}" if block.source.strip() else kind

    def _render_chemical_expression_feed(self, block: ChemistryBlock) -> str:
        """The authored mhchem source, readable without a client-side renderer.

        A feed carries no JavaScript and a subscriber may run none of our
        modules, so KaTeX/mhchem cannot typeset here: the reader sees the
        escaped source itself, with the conditions and caption as lines.
        """
        kinds = "cms-chemistry cms-chemistry--" + block.kind.value
        source = f"<code>{html.escape(block.source)}</code>"
        conditions = (
            f' <span class="cms-chemistry-conditions">{html.escape(block.conditions)}</span>'
            if block.conditions
            else ""
        )
        caption = (
            f' <span class="cms-chemistry-caption">{html.escape(block.caption)}</span>'
            if block.caption
            else ""
        )
        return f'<p class="{kinds}">{source}{conditions}{caption}</p>'

    def render_structure(self, block: ChemistryBlock) -> str:
        """A structure figure: alt text plus the source, drawn by the browser."""
        if self._presentation == self.FEED:
            return self._render_structure_feed(block)
        notation = block.notation.value if block.notation is not None else ""
        source = block.source
        alt = block.alt or ""
        spoken = block.speech or alt
        written = f"{notation}: {source}"
        name = (
            f'<span class="cms-chem-name">{html.escape(block.compound_name)}</span>'
            if block.compound_name
            else ""
        )
        caption = (
            f"<figcaption>{html.escape(block.compound_name or '')}"
            + (f" — {html.escape(block.caption)}" if block.caption else "")
            + "</figcaption>"
            if block.compound_name or block.caption
            else ""
        )
        fallback = (
            f'<p class="cms-chem-fallback">{name}'
            f'<span class="cms-chem-alt">{html.escape(alt)}</span>'
            f"<code>{html.escape(written)}</code></p>"
        )
        return (
            f'<figure{self._anchor(block)} class="cms-chemistry cms-chemistry--structure"'
            f' data-chem="{html.escape(written, quote=True)}"'
            f' data-chem-kind="structure"'
            f' data-chem-notation="{html.escape(notation, quote=True)}"'
            f' data-chem-source="{html.escape(source, quote=True)}">'
            '<div class="cms-chem-drawing" role="img"'
            f' aria-label="{html.escape(spoken, quote=True)}"'
            f' data-chem-notation="{html.escape(notation, quote=True)}"'
            f' data-smiles-source="{html.escape(source, quote=True)}"'
            ' data-msg-structure-failed="Structure could not be drawn; showing its source.">'
            f"{fallback}</div>{caption}</figure>"
            f"{self._guidance(block)}{self._alternative(block)}"
        )

    def _render_structure_feed(self, block: ChemistryBlock) -> str:
        """The name, the notation and the source, never a drawing.

        A feed cannot run SmilesDrawer, so ``<svg>`` and ``data-smiles-source``
        never appear here; the required alt text stays as plain readable text.
        """
        notation = block.notation.value if block.notation is not None else ""
        written = f"{notation}: {block.source}"
        name = (
            f'<span class="cms-chem-name">{html.escape(block.compound_name)}</span> '
            if block.compound_name
            else ""
        )
        alt = f' <span class="cms-chem-alt">{html.escape(block.alt)}</span>' if block.alt else ""
        caption = (
            f' <span class="cms-chemistry-caption">{html.escape(block.caption)}</span>'
            if block.caption
            else ""
        )
        return (
            '<p class="cms-chemistry cms-chemistry--structure">'
            f"{name}<code>{html.escape(written)}</code>{alt}{caption}</p>"
        )

    # --- card and container layout ----------------------------------------

    def render_card(self, block: CardBlock, *, in_container: bool = False) -> str:
        """A card as a bordered tile inside a group, a plain section at the top."""
        if self._presentation == self.FEED:
            return self._render_card_feed(block)
        variant = "cms-card--bordered" if in_container else "cms-card--plain"
        eyebrow = (
            f'<p class="cms-card-eyebrow">{html.escape(block.eyebrow)}</p>' if block.eyebrow else ""
        )
        image = self._render_card_image(block)
        title = f'<h3 class="cms-card-title">{self.render_inline(block.title)}</h3>'
        body = f'<p class="cms-card-body">{self.render_inline(block.body)}</p>'
        link = (
            f'<p class="cms-card-action"><a href="{html.escape(str(block.link_url), quote=True)}"'
            f' rel="noopener noreferrer">{html.escape(block.link_label or "")}</a></p>'
            if block.link_url is not None
            else ""
        )
        return (
            f'<div{self._anchor(block)}{self._language(block)} class="cms-card {variant}">'
            f"{eyebrow}{image}{title}{body}{link}</div>"
        )

    def _render_card_feed(self, block: CardBlock) -> str:
        """A card linearised to its title, body and link; no card chrome."""
        title = f'<p class="cms-card-title">{self.render_inline(block.title)}</p>'
        body = f'<p class="cms-card-body">{self.render_inline(block.body)}</p>'
        link = (
            f'<p class="cms-card-action"><a href="{html.escape(str(block.link_url), quote=True)}"'
            f' rel="noopener noreferrer">{html.escape(block.link_label or "")}</a></p>'
            if block.link_url is not None
            else ""
        )
        return title + body + link

    def _render_card_image(self, block: CardBlock) -> str:
        """The card image through its media id, or an alt-text placeholder."""
        if block.image_media_id is None:
            return ""
        url = self._media_url(block.image_media_id)
        alt = block.image_alt or ""
        if url is None:
            return f'<div class="cms-card-placeholder">{html.escape(alt)}</div>'
        return (
            f'<img class="cms-card-image" src="{html.escape(url, quote=True)}"'
            f' alt="{html.escape(alt, quote=True)}" loading="lazy">'
        )

    def render_listing(self, block: ListingBlock) -> str:
        """A resolved listing: the page hands in the rows it admitted."""
        entries = self._listings.get(str(block.id), ())
        if not entries:
            return ""
        rows = "".join(
            f'<li class="cms-listing-item"><a class="cms-listing-link" '
            f'href="{html.escape(entry.url, quote=True)}">{html.escape(entry.title)}</a>'
            + (
                f'<span class="cms-listing-summary">{html.escape(entry.summary)}</span>'
                if entry.summary
                else ""
            )
            + "</li>"
            for entry in entries
        )
        return (
            f'<section{self._anchor(block)} class="cms-listing '
            f'cms-listing--{block.spec.layout.value}">'
            f"<ul>{rows}</ul></section>"
        )

    def render_group(self, block: GroupBlock) -> str:
        """A group with per-child width and alignment hints honoured."""
        if self._presentation == self.FEED:
            return "".join(self.render_block(child) for child in block.blocks)
        children = "".join(self._group_child(child) for child in block.blocks)
        return (
            f"<div{self._anchor(block)}{self._language(block)} "
            f'class="cms-group cms-group--{block.layout.value}">'
            f"{children}</div>"
        )

    def _group_child(self, child: Block) -> str:
        """One child of a group, wrapped only when it carries layout hints."""
        fragment = self.render_block(child, in_container=True)
        styles: list[str] = []
        if child.width is not None:
            styles.append(f"--cms-child-width: {child.width:g}")
            span = max(1, min(12, round(child.width)))
            styles.append(f"--cms-child-span: {span}")
        if child.align is not None:
            styles.append(f"--cms-child-align: {child.align.value}")
        if not styles:
            return fragment
        return (
            f'<div class="cms-group-item" style="{html.escape("; ".join(styles), quote=True)}">'
            f"{fragment}</div>"
        )

    # --- block style -------------------------------------------------------

    def _styled(self, block: Block, fragment: str) -> str:
        """Wrap a fragment in the style box, or leave it untouched.

        The wrapper exists only on a page (a feed may not load our stylesheet,
        so a role would be a dead attribute there) and only when the block
        actually carries a style. It holds no inline declaration: the
        ``data-style-*`` attributes are role names the stylesheet maps to
        theme-token variables.
        """
        if self._presentation != self.PAGE or block.style is None:
            return fragment
        return (
            f'<div class="cms-block--styled"{self._style_attributes(block.style)}>'
            f"{fragment}</div>"
        )

    @staticmethod
    def _style_attributes(style: BlockStyle) -> str:
        """The enumerated data attributes of one style, in a fixed order.

        Every value is an enum member the domain model accepted -- never an
        author string -- and the order is fixed so two renders of the same
        payload are byte-identical.
        """
        pairs: list[tuple[str, str]] = []
        if style.foreground is not None:
            pairs.append(("data-style-fg", style.foreground.value))
        if style.background is not None:
            pairs.append(("data-style-bg", style.background.value))
        if style.gradient is not None:
            pairs.append(("data-style-gradient", style.gradient.direction.value))
            pairs.append(("data-style-grad-start", style.gradient.start.value))
            pairs.append(("data-style-grad-end", style.gradient.end.value))
        if style.border_color is not None:
            pairs.append(("data-style-border", style.border_color.value))
        if style.border_weight is not None:
            pairs.append(("data-style-weight", style.border_weight.value))
        if style.radius is not None:
            pairs.append(("data-style-radius", style.radius.value))
        if style.text_align is not None:
            pairs.append(("data-style-align", style.text_align.value))
        return "".join(f' {name}="{value}"' for name, value in pairs)
