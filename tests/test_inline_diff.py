# tests/test_inline_diff.py
"""The inline diff value object: granularity, bounds, merging and escaping.

Pure domain tests -- no database, no Web surface, no browser. The cases pin
the two granularities (words for spaced scripts, characters for CJK), the edge
inputs (identical, empty, fully replaced), the safe HTML projection, and the
bounds an adversarial block cannot exceed.
"""

from __future__ import annotations

import re

import pytest
from pydantic import ValidationError

from rhosocial.cms.domain.inline import TextNode
from rhosocial.cms.domain.inline_diff import InlineDiff, InlineDiffKind, InlineSegment

#: A start or end tag the HTML projection is allowed to emit, nothing else.
ALLOWED_TAG = re.compile(
    r"<(?:ins|del|span) class=\"cms-diff-(?:ins|del|keep)\">|</(?:ins|del|span)>"
)
ANY_TAG = re.compile(r"<(\w+)(?: class=\"([^\"]*)\")?>")


class TestGranularity:
    """The tokeniser follows the script: words where spaces delimit, chars in CJK."""

    def test_english_changes_are_word_level(self) -> None:
        diff = InlineDiff.between("The quick brown fox", "The quick red fox")

        assert [(segment.kind, segment.text) for segment in diff.segments] == [
            (InlineDiffKind.KEEP, "The quick "),
            (InlineDiffKind.DELETED, "brown"),
            (InlineDiffKind.INSERTED, "red"),
            (InlineDiffKind.KEEP, " fox"),
        ]

    def test_chinese_changes_are_character_level(self) -> None:
        diff = InlineDiff.between("今天天气很好", "今天天气不错")

        assert [(segment.kind, segment.text) for segment in diff.segments] == [
            (InlineDiffKind.KEEP, "今天天气"),
            (InlineDiffKind.DELETED, "很好"),
            (InlineDiffKind.INSERTED, "不错"),
        ]

    def test_mixed_scripts_keep_words_and_split_cjk(self) -> None:
        diff = InlineDiff.between("Mixed 中文 text", "Mixed 中文 words")

        assert diff.before_text == "Mixed 中文 text"
        assert diff.after_text == "Mixed 中文 words"
        assert (InlineDiffKind.DELETED, "text") in [
            (segment.kind, segment.text) for segment in diff.segments
        ]
        # The CJK run is untouched, so it stays one kept segment.
        assert "中文" in "".join(
            segment.text for segment in diff.segments if segment.kind is InlineDiffKind.KEEP
        )

    def test_words_treats_whitespace_as_tokens(self) -> None:
        diff = InlineDiff.words("a b c", "a c")

        assert [(segment.kind, segment.text) for segment in diff.segments] == [
            (InlineDiffKind.KEEP, "a "),
            (InlineDiffKind.DELETED, "b "),
            (InlineDiffKind.KEEP, "c"),
        ]

    def test_characters_splits_every_character(self) -> None:
        diff = InlineDiff.characters("abc", "axc")

        assert [(segment.kind, segment.text) for segment in diff.segments] == [
            (InlineDiffKind.KEEP, "a"),
            (InlineDiffKind.DELETED, "b"),
            (InlineDiffKind.INSERTED, "x"),
            (InlineDiffKind.KEEP, "c"),
        ]

    def test_inline_nodes_compare_by_their_plain_text(self) -> None:
        diff = InlineDiff.of_nodes(
            (TextNode(text="Hello "), TextNode(text="world")),
            (TextNode(text="Hello "), TextNode(text="there")),
        )

        assert diff.before_text == "Hello world"
        assert diff.after_text == "Hello there"


class TestEdges:
    """Identical, empty and fully replaced sides stay well formed."""

    def test_identical_sides_are_one_kept_segment(self) -> None:
        diff = InlineDiff.between("same text", "same text")

        assert diff.segments == (InlineSegment(kind=InlineDiffKind.KEEP, text="same text"),)
        assert not diff.truncated
        assert not diff.empty

    def test_two_empty_sides_are_empty(self) -> None:
        diff = InlineDiff.between("", "")

        assert diff.segments == ()
        assert diff.empty
        assert diff.html() == ""
        assert diff.before_text == diff.after_text == ""

    def test_an_empty_before_side_is_all_inserted(self) -> None:
        diff = InlineDiff.between("", "added")

        assert [(segment.kind, segment.text) for segment in diff.segments] == [
            (InlineDiffKind.INSERTED, "added")
        ]
        assert diff.html() == '<ins class="cms-diff-ins">added</ins>'

    def test_an_empty_after_side_is_all_deleted(self) -> None:
        diff = InlineDiff.between("gone", "")

        assert [(segment.kind, segment.text) for segment in diff.segments] == [
            (InlineDiffKind.DELETED, "gone")
        ]

    def test_a_full_replacement_is_deleted_then_inserted(self) -> None:
        diff = InlineDiff.between("old", "new")

        assert [(segment.kind, segment.text) for segment in diff.segments] == [
            (InlineDiffKind.DELETED, "old"),
            (InlineDiffKind.INSERTED, "new"),
        ]

    @pytest.mark.parametrize(
        "before,after",
        [
            ("", ""),
            ("", "x"),
            ("x", ""),
            ("x", "x"),
            ("one two", "one three"),
            ("今天天气", "天气很好"),
            ("a  b", "a b"),
            ("word", "words around"),
        ],
    )
    def test_segments_reconstruct_both_sides(self, before: str, after: str) -> None:
        diff = InlineDiff.between(before, after)

        assert diff.before_text == before
        assert diff.after_text == after

    @pytest.mark.parametrize(
        "before,after",
        [
            ("one two three", "one X three Y"),
            ("ababab", "bababa"),
            ("今天天气很好", "今天天气不错"),
            ("abc", "xyz"),
        ],
    )
    def test_adjacent_segments_of_one_kind_are_merged(self, before: str, after: str) -> None:
        kinds = [segment.kind for segment in InlineDiff.between(before, after).segments]

        assert all(left is not right for left, right in zip(kinds, kinds[1:], strict=False))


class TestHtmlProjection:
    """The projection emits only fixed tags and classes around escaped text."""

    def test_the_markup_is_only_ins_del_span_with_fixed_classes(self) -> None:
        rendered = InlineDiff.between("Hello world", "Hello brave world").html()
        tags = ANY_TAG.findall(rendered)

        assert tags
        assert {tag for tag, _ in tags} <= {"ins", "del", "span"}
        assert {name for _, name in tags} <= {
            "cms-diff-ins",
            "cms-diff-del",
            "cms-diff-keep",
        }

    def test_hostile_text_cannot_escape_the_projection(self) -> None:
        rendered = InlineDiff.between(
            '<script>alert("x")</script>',
            '<img src=x onerror="alert(1)">',
        ).html()

        assert "<script" not in rendered
        assert "<img" not in rendered
        assert "&lt;" in rendered
        residue = ALLOWED_TAG.sub("", rendered)
        assert "<" not in residue and ">" not in residue

    def test_quotes_and_ampersands_are_escaped(self) -> None:
        rendered = InlineDiff.between("a & b", 'a "b"').html()
        residue = ALLOWED_TAG.sub("", rendered)

        assert "&amp;" in residue
        assert "&quot;" in residue
        assert '"' not in residue
        assert "&" not in residue.replace("&amp;", "").replace("&quot;", "")


class TestBounds:
    """Hostile or huge input stays inside the value object's budgets."""

    def test_an_over_long_input_is_cut_and_flagged(self) -> None:
        before = "a" * (InlineDiff.MAX_INPUT + 50)

        diff = InlineDiff.between(before, "b" * 20)

        assert diff.truncated
        assert len(diff.before_text) == InlineDiff.MAX_INPUT
        assert diff.after_text == "b" * 20

    def test_a_huge_token_product_falls_back_to_the_coarse_diff(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(InlineDiff, "MAX_WORK", 4)

        diff = InlineDiff.between("one two three", "one X three")

        assert diff.truncated
        assert len(diff.segments) <= 4
        assert diff.before_text == "one two three"
        assert diff.after_text == "one X three"

    def test_too_many_segments_collapse_to_the_coarse_diff(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(InlineDiff, "MAX_SEGMENTS", 4)

        diff = InlineDiff.between("one two three four", "one X three Y")

        assert diff.truncated
        assert len(diff.segments) <= 4
        assert [(segment.kind, segment.text) for segment in diff.segments] == [
            (InlineDiffKind.KEEP, "one "),
            (InlineDiffKind.DELETED, "two three four"),
            (InlineDiffKind.INSERTED, "X three Y"),
        ]


class TestModelValidation:
    """The model itself rejects shapes the algorithm would never build."""

    def test_adjacent_segments_of_one_kind_are_refused(self) -> None:
        with pytest.raises(ValidationError):
            InlineDiff(
                segments=(
                    InlineSegment(kind=InlineDiffKind.KEEP, text="a"),
                    InlineSegment(kind=InlineDiffKind.KEEP, text="b"),
                )
            )

    def test_an_empty_segment_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            InlineSegment(kind=InlineDiffKind.KEEP, text="")

    def test_the_segment_cap_is_part_of_the_model(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(InlineDiff, "MAX_SEGMENTS", 2)

        with pytest.raises(ValidationError):
            InlineDiff(
                segments=(
                    InlineSegment(kind=InlineDiffKind.KEEP, text="a"),
                    InlineSegment(kind=InlineDiffKind.DELETED, text="b"),
                    InlineSegment(kind=InlineDiffKind.KEEP, text="c"),
                )
            )

    def test_the_diff_is_frozen(self) -> None:
        diff = InlineDiff.between("a", "b")

        with pytest.raises(ValidationError):
            diff.truncated = True
