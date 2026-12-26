# src/rhosocial/cms/domain/inline_markup.py

"""The source markup of an inline block, and its round trip to the AST.

Choosing "source text is authoritative" only works if the text and the stored
AST are the same thing seen twice. This codec is that pair: ``encode`` turns a
node tree into the markers an author types, ``decode`` parses them back. The
markers are deliberately the ones every author already knows:

    **strong**   *emphasis*   `code`   [text](href)   $math$

A backslash escapes the next character, so a literal ``*`` or ``$`` survives.
Coin-like nodes the CMS keeps outside prose (references, footnote markers)
carry no marker here and raise instead of being silently dropped: a codec that
guesses is worse than one that refuses.
"""

from __future__ import annotations

from .inline import (
    CodeNode,
    EmphasisNode,
    InlineNode,
    InlineRules,
    LinkNode,
    MathNode,
    StrongNode,
    TextNode,
)


class InlineMarkupError(Exception):
    """A node, or a span of text, cannot be represented by the markup."""


class InlineMarkupSyntaxError(InlineMarkupError):
    """The source markup is malformed."""


class InlineMarkupCodec:
    """Encode an inline AST to source markup and parse it back."""

    STRONG = "**"
    EMPHASIS = "*"
    CODE = "`"
    MATH = "$"

    @classmethod
    def encode(cls, nodes: tuple[InlineNode, ...]) -> str:
        return "".join(cls._one(node) for node in nodes)

    @classmethod
    def _one(cls, node: InlineNode) -> str:
        if isinstance(node, TextNode):
            return cls._escape(node.text)
        if isinstance(node, StrongNode):
            return f"{cls.STRONG}{cls.encode(node.children)}{cls.STRONG}"
        if isinstance(node, EmphasisNode):
            return f"{cls.EMPHASIS}{cls.encode(node.children)}{cls.EMPHASIS}"
        if isinstance(node, CodeNode):
            return f"{cls.CODE}{node.text}{cls.CODE}"
        if isinstance(node, LinkNode):
            return f"[{cls.encode(node.children)}]({node.href})"
        if isinstance(node, MathNode):
            return f"{cls.MATH}{node.source}{cls.MATH}"
        raise InlineMarkupError(f"no markup for {type(node).__name__}")

    @classmethod
    def _escape(cls, text: str) -> str:
        return "".join(
            f"\\{character}" if character in "\\*`$[]" else character for character in text
        )

    @classmethod
    def decode(cls, text: str) -> tuple[InlineNode, ...]:
        nodes, cursor = cls._parse(text, 0, None)
        if cursor != len(text):
            raise InlineMarkupSyntaxError("unexpected closing marker")
        return tuple(InlineRules.content(nodes))

    @classmethod
    def _parse(cls, text: str, start: int, closing: str | None) -> tuple[list[InlineNode], int]:
        nodes: list[InlineNode] = []
        buffer = ""
        index = start
        while index < len(text):
            if closing and text.startswith(closing, index):
                if buffer:
                    nodes.append(TextNode(text=buffer))
                return nodes, index + len(closing)
            character = text[index]
            if character == "\\" and index + 1 < len(text):
                buffer += text[index + 1]
                index += 2
                continue
            if character == "$":
                end = text.find("$", index + 1)
                if end <= index:
                    raise InlineMarkupSyntaxError("unclosed maths")
                if buffer:
                    nodes.append(TextNode(text=buffer))
                    buffer = ""
                nodes.append(MathNode(source=text[index + 1 : end]))
                index = end + 1
                continue
            if character == "`":
                end = text.find("`", index + 1)
                if end <= index:
                    raise InlineMarkupSyntaxError("unclosed code")
                if buffer:
                    nodes.append(TextNode(text=buffer))
                    buffer = ""
                nodes.append(CodeNode(text=text[index + 1 : end]))
                index = end + 1
                continue
            if character == "[":
                if buffer:
                    nodes.append(TextNode(text=buffer))
                    buffer = ""
                link, index = cls._link(text, index)
                nodes.append(link)
                continue
            for marker in (cls.STRONG, cls.EMPHASIS):
                if text.startswith(marker, index):
                    if buffer:
                        nodes.append(TextNode(text=buffer))
                        buffer = ""
                    children, index = cls._parse(text, index + len(marker), marker)
                    nodes.append(
                        StrongNode(children=tuple(children))
                        if marker == cls.STRONG
                        else EmphasisNode(children=tuple(children))
                    )
                    break
            else:
                buffer += character
                index += 1
        if closing:
            raise InlineMarkupSyntaxError("unclosed marker")
        if buffer:
            nodes.append(TextNode(text=buffer))
        return nodes, index

    @classmethod
    def _link(cls, text: str, start: int) -> tuple[InlineNode, int]:
        label_end = text.find("]", start + 1)
        if label_end == -1 or label_end + 1 >= len(text) or text[label_end + 1] != "(":
            raise InlineMarkupSyntaxError("malformed link")
        href_end = text.find(")", label_end + 2)
        if href_end == -1:
            raise InlineMarkupSyntaxError("malformed link")
        label = text[start + 1 : label_end]
        children, _ = cls._parse(label, 0, None)
        return LinkNode(href=text[label_end + 2 : href_end], children=tuple(children)), href_end + 1
