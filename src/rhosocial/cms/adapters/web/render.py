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
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from html.parser import HTMLParser
from urllib.parse import urlsplit

from markupsafe import Markup

from ...domain import (
    Block,
    BlockList,
    CodeBlock,
    DividerBlock,
    EmbedBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    MarkdownBlock,
    MermaidBlock,
    ParagraphBlock,
    QuoteBlock,
    TableBlock,
)

__all__ = ["BlockRenderer", "HtmlAllowlist", "MarkdownProjection"]


class HtmlAllowlist(HTMLParser):
    """Rebuild an HTML fragment keeping only allowlisted tags and attributes.

    Disallowed elements are unwrapped (their text survives) except for the
    :attr:`SUPPRESSED` ones, whose content is dropped entirely. Text and
    attribute values are re-escaped on output, so the result is safe even
    when the input was not.
    """

    ALLOWED: frozenset[str] = frozenset(
        {
            "a",
            "blockquote",
            "br",
            "code",
            "del",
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
            "img",
            "li",
            "ol",
            "p",
            "pre",
            "span",
            "strong",
            "table",
            "tbody",
            "td",
            "th",
            "thead",
            "tr",
            "ul",
        }
    )
    SUPPRESSED: frozenset[str] = frozenset(
        {"script", "style", "iframe", "object", "embed", "template", "svg", "math", "form"}
    )
    VOID: frozenset[str] = frozenset({"br", "hr", "img"})
    GLOBAL_ATTRIBUTES: frozenset[str] = frozenset({"class"})
    ATTRIBUTES: Mapping[str, frozenset[str]] = {
        "a": frozenset({"href", "title", "rel"}),
        "img": frozenset({"src", "alt", "title", "loading", "width", "height"}),
        "td": frozenset({"colspan", "rowspan"}),
        "th": frozenset({"colspan", "rowspan", "scope"}),
        "div": frozenset({"data-display"}),
    }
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
        """A URL the allowlist accepts: absolute http(s), or a rooted path."""
        text = value.strip()
        if not text:
            return None
        parsed = urlsplit(text)
        if parsed.scheme:
            if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
                return text
            return None
        if image and text.startswith("/") and not text.startswith("//"):
            return text
        return None

    def _attributes_for(self, tag: str, attrs: list[tuple[str, str | None]]) -> str:
        allowed = self.GLOBAL_ATTRIBUTES | self.ATTRIBUTES.get(tag, frozenset())
        rendered: list[str] = []
        for name, value in attrs:
            if name not in allowed or value is None:
                continue
            if name == "class":
                tokens = [token for token in value.split() if self.CLASS_TOKEN.match(token)]
                if not tokens:
                    continue
                rendered.append(f'class="{html.escape(" ".join(tokens), quote=True)}"')
                continue
            if name in {"href", "src"}:
                safe = self.safe_url(value, image=(tag == "img"))
                if safe is None:
                    continue
                rendered.append(f'{name}="{html.escape(safe, quote=True)}"')
                continue
            rendered.append(f'{name}="{html.escape(value, quote=True)}"')
        return (" " + " ".join(rendered)) if rendered else ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SUPPRESSED:
            self._suppressed += 1
            return
        if self._suppressed or tag not in self.ALLOWED:
            return
        self._output.append(f"<{tag}{self._attributes_for(tag, attrs)}>")
        if tag not in self.VOID:
            self._open.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SUPPRESSED or self._suppressed or tag not in self.ALLOWED:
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


class BlockRenderer:
    """Render a block list to one allowlisted HTML fragment.

    Media URLs are resolved by the caller (a page controller knows the media
    registry) and handed in by media id, because template rendering is
    synchronous.
    """

    LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_+#.-]*$")

    def __init__(self, media_urls: Mapping[str, str] | None = None) -> None:
        self._media_urls: Mapping[str, str] = media_urls or {}
        self._markdown = MarkdownProjection()

    def render_blocks(self, blocks: BlockList) -> Markup:
        """Every block of the list, sanitised once as a whole."""
        fragment = "".join(self.render_block(block) for block in blocks.blocks())
        return HtmlAllowlist.sanitize(fragment)

    def render_block(self, block: Block) -> str:
        """One typed block as an escaped HTML fragment."""
        if isinstance(block, ParagraphBlock):
            return f"<p>{html.escape(block.text)}</p>"
        if isinstance(block, HeadingBlock):
            return f"<h{block.level}>{html.escape(block.text)}</h{block.level}>"
        if isinstance(block, ListBlock):
            tag = "ol" if block.ordered else "ul"
            items = "".join(f"<li>{html.escape(item)}</li>" for item in block.items)
            return f"<{tag}>{items}</{tag}>"
        if isinstance(block, TableBlock):
            return self.render_table(block)
        if isinstance(block, QuoteBlock):
            attribution = (
                f"<footer>— {html.escape(block.attribution)}</footer>" if block.attribution else ""
            )
            return f"<blockquote><p>{html.escape(block.text)}</p>{attribution}</blockquote>"
        if isinstance(block, CodeBlock):
            label = (
                f' class="language-{block.language}"'
                if block.language and self.LABEL.match(block.language)
                else ""
            )
            return f"<pre><code{label}>{html.escape(block.text)}</code></pre>"
        if isinstance(block, MarkdownBlock):
            return self._markdown.render(block.text)
        if isinstance(block, LatexBlock):
            display = ' data-display="true"' if block.display else ""
            return f'<div class="cms-latex"{display}><code>{html.escape(block.text)}</code></div>'
        if isinstance(block, MermaidBlock):
            return f'<pre class="cms-mermaid"><code>{html.escape(block.text)}</code></pre>'
        if isinstance(block, ImageBlock):
            return self.render_image(block)
        if isinstance(block, DividerBlock):
            return '<hr class="cms-divider">'
        if isinstance(block, EmbedBlock):
            title = block.title or str(block.url)
            return (
                '<p class="cms-embed"><a href="'
                f'{html.escape(str(block.url), quote=True)}" rel="noopener noreferrer">'
                f"{html.escape(title)}</a></p>"
            )
        return ""

    def render_table(self, block: TableBlock) -> str:
        """A table with escaped cells and an optional header row."""
        head = ""
        if block.header:
            cells = "".join(f"<th>{html.escape(cell)}</th>" for cell in block.header)
            head = f"<thead><tr>{cells}</tr></thead>"
        body = "".join(
            "<tr>" + "".join(f"<td>{html.escape(cell)}</td>" for cell in row) + "</tr>"
            for row in block.rows
        )
        return f'<table class="cms-table">{head}<tbody>{body}</tbody></table>'

    def render_image(self, block: ImageBlock) -> str:
        """An image through its resolved media URL, or an alt-text placeholder."""
        url = self._media_urls.get(str(block.media_id))
        caption = f"<figcaption>{html.escape(block.caption)}</figcaption>" if block.caption else ""
        if url is None:
            return (
                '<figure class="cms-figure"><div class="cms-image-placeholder">'
                f"{html.escape(block.alt)}</div>{caption}</figure>"
            )
        alt = "" if block.decorative else block.alt
        return (
            '<figure class="cms-figure">'
            f'<img src="{html.escape(url, quote=True)}" alt="{html.escape(alt, quote=True)}" '
            'loading="lazy">'
            f"{caption}</figure>"
        )
