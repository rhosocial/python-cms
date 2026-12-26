# tests/test_inline_markup.py

"""Source markup and the AST are the same content; the codec proves it."""

from __future__ import annotations

import pytest

from rhosocial.cms.domain.inline import (
    CodeNode,
    EmphasisNode,
    InlineRules,
    LinkNode,
    MathNode,
    StrongNode,
    TextNode,
)
from rhosocial.cms.domain.inline_markup import InlineMarkupCodec, InlineMarkupSyntaxError


def round_trip(nodes):
    return InlineMarkupCodec.decode(InlineMarkupCodec.encode(InlineRules.content(nodes)))


def test_plain_text_round_trips() -> None:
    nodes = (TextNode(text="plain words"),)
    assert round_trip(nodes) == nodes


def test_markers_round_trip() -> None:
    nodes = (
        TextNode(text="a "),
        StrongNode(children=(TextNode(text="bold"),)),
        TextNode(text=" and "),
        EmphasisNode(children=(TextNode(text="italic"),)),
        TextNode(text=" and "),
        CodeNode(text="x = 1"),
        TextNode(text=" plus "),
        MathNode(source="x^2"),
        TextNode(text=" and "),
        LinkNode(href="https://example.com", children=(TextNode(text="link"),)),
    )
    assert round_trip(nodes) == nodes


def test_nesting_survives() -> None:
    nodes = (StrongNode(children=(EmphasisNode(children=(TextNode(text="both"),)),)),)
    assert round_trip(nodes) == nodes


def test_the_encode_is_what_an_author_types() -> None:
    nodes = InlineRules.content(
        (
            TextNode(text="a "),
            StrongNode(children=(TextNode(text="bold"),)),
            TextNode(text=" "),
            MathNode(source="E=mc^2"),
        )
    )
    assert InlineMarkupCodec.encode(nodes) == "a **bold** $E=mc^2$"


def test_escaped_markers_stay_literal() -> None:
    nodes = (TextNode(text="a * b $ c ` d"),)
    text = InlineMarkupCodec.encode(nodes)
    assert round_trip(nodes) == nodes
    assert InlineMarkupCodec.decode(text) == nodes


def test_a_broken_marker_is_refused() -> None:
    with pytest.raises(InlineMarkupSyntaxError):
        InlineMarkupCodec.decode("unclosed **strong")
