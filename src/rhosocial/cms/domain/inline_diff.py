# src/rhosocial/cms/domain/inline_diff.py
"""Inline differences inside one changed block: word- and character-level.

A block-level diff (``domain.diff``) only says *which* block changed; this
module says *where inside it*. Two plain texts -- or the plain-text projections
of two inline ASTs -- are tokenised, aligned with a real LCS
(:class:`difflib.SequenceMatcher`) and projected to bounded runs of kept,
inserted and deleted text.

Granularity follows the script, not a configuration knob:

- space-separated scripts compare whole words, so an English edit reads
  ``The quick <del>brown</del> <ins>red</ins> fox`` instead of a soup of
  letters;
- scripts written without spaces (CJK and other East Asian wide forms)
  compare single characters, because a "word" there is not delimited by
  whitespace and a whole-run replacement would hide the edit;
- whitespace and punctuation are their own tokens so spacing always survives
  the reconstruction ``before_text`` / ``after_text``.

Everything is bounded because block content is hostile input: each side is cut
at :attr:`InlineDiff.MAX_INPUT`, the LCS only runs while the token product
stays below :attr:`InlineDiff.MAX_WORK` (an adversarial pair falls back to a
common prefix/suffix comparison), and the result never exceeds
:attr:`InlineDiff.MAX_SEGMENTS` merged segments.

The HTML projection is deliberately tiny: every text run is escaped and the
only tags it can emit are ``ins``, ``del`` and ``span`` with the fixed classes
``cms-diff-ins``, ``cms-diff-del`` and ``cms-diff-keep``. No attribute value
ever comes from the diffed text.
"""

from __future__ import annotations

import html
import unicodedata
from collections.abc import Callable, Iterable
from difflib import SequenceMatcher
from enum import StrEnum
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .inline import InlineNode

__all__ = ["InlineDiff", "InlineDiffKind", "InlineSegment"]


class InlineDiffKind(StrEnum):
    """How one run of text relates the two sides of the comparison."""

    KEEP = "keep"
    INSERTED = "inserted"
    DELETED = "deleted"


class InlineSegment(BaseModel):
    """One bounded run of text of a single kind.

    ``text`` is never empty -- adjacent runs of one kind are merged before the
    segment is built -- and the HTML projection is the only rendering this
    value knows: a fixed tag and class per kind around escaped text.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    TAGS: ClassVar[dict[InlineDiffKind, str]] = {
        InlineDiffKind.KEEP: "span",
        InlineDiffKind.INSERTED: "ins",
        InlineDiffKind.DELETED: "del",
    }
    CLASSES: ClassVar[dict[InlineDiffKind, str]] = {
        InlineDiffKind.KEEP: "cms-diff-keep",
        InlineDiffKind.INSERTED: "cms-diff-ins",
        InlineDiffKind.DELETED: "cms-diff-del",
    }

    kind: InlineDiffKind
    text: str = Field(min_length=1)

    def html(self) -> str:
        """This run as escaped HTML: only ``ins``, ``del`` or ``span``."""
        tag = self.TAGS[self.kind]
        name = self.CLASSES[self.kind]
        return f'<{tag} class="{name}">{html.escape(self.text)}</{tag}>'


class InlineDiff(BaseModel):
    """A bounded, merged inline comparison of two texts.

    Build it through a classmethod (``between``, ``words``, ``characters`` or
    ``of_nodes``); the model validates its own invariants: at most
    :attr:`MAX_SEGMENTS` segments and no two adjacent segments of one kind.

    ``truncated`` records that something was cut to stay bounded -- an input
    longer than :attr:`MAX_INPUT`, an LCS too large for :attr:`MAX_WORK`, or a
    segment list collapsed to the coarse prefix/suffix form. The segments
    always reconstruct the (possibly cut) inputs: ``before_text`` is the older
    side, ``after_text`` the newer one.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_INPUT: ClassVar[int] = 20_000
    MAX_WORK: ClassVar[int] = 1_000_000
    MAX_SEGMENTS: ClassVar[int] = 2_000

    segments: tuple[InlineSegment, ...] = ()
    truncated: bool = False

    @model_validator(mode="after")
    def enforce_bounds(self) -> Self:
        """The segment list is capped and already merged."""
        if len(self.segments) > self.MAX_SEGMENTS:
            raise ValueError(f"an inline diff holds at most {self.MAX_SEGMENTS} segments")
        previous: InlineDiffKind | None = None
        for segment in self.segments:
            if segment.kind is previous:
                raise ValueError("adjacent inline segments of one kind must be merged")
            previous = segment.kind
        return self

    # --- construction -----------------------------------------------------

    @classmethod
    def between(cls, before: str, after: str) -> Self:
        """Compare two texts with script-aware granularity.

        Words for space-separated scripts, single characters for CJK and other
        East Asian wide forms, whitespace and punctuation as their own tokens.
        """
        return cls._compare(before, after, cls._tokens)

    @classmethod
    def words(cls, before: str, after: str) -> Self:
        """Compare two texts as whitespace-delimited words.

        Whitespace runs are tokens too, so the reconstruction is exact; CJK
        runs become whole words, which is the coarse choice this method makes
        when the caller explicitly wants word granularity.
        """
        return cls._compare(before, after, cls._word_tokens)

    @classmethod
    def characters(cls, before: str, after: str) -> Self:
        """Compare two texts one character at a time."""
        return cls._compare(before, after, lambda text: tuple(text))

    @classmethod
    def of_nodes(cls, before: Iterable[InlineNode], after: Iterable[InlineNode]) -> Self:
        """Compare the plain-text projections of two inline ASTs."""
        return cls.between(
            "".join(node.plain_text() for node in before),
            "".join(node.plain_text() for node in after),
        )

    # --- projections ------------------------------------------------------

    @property
    def empty(self) -> bool:
        """Whether the comparison holds no text at all."""
        return not self.segments

    @property
    def before_text(self) -> str:
        """The older side, reconstructed from kept and deleted segments."""
        return "".join(
            segment.text for segment in self.segments if segment.kind is not InlineDiffKind.INSERTED
        )

    @property
    def after_text(self) -> str:
        """The newer side, reconstructed from kept and inserted segments."""
        return "".join(
            segment.text for segment in self.segments if segment.kind is not InlineDiffKind.DELETED
        )

    def html(self) -> str:
        """The safe HTML projection of every segment, in order."""
        return "".join(segment.html() for segment in self.segments)

    # --- algorithm --------------------------------------------------------

    @classmethod
    def _compare(
        cls,
        before: str,
        after: str,
        tokenizer: Callable[[str], tuple[str, ...]],
    ) -> Self:
        """Bound the inputs, diff the tokens and cap the segment list."""
        before_text, before_cut = cls._bounded(before)
        after_text, after_cut = cls._bounded(after)
        truncated = before_cut or after_cut
        before_tokens = tokenizer(before_text)
        after_tokens = tokenizer(after_text)
        if len(before_tokens) * len(after_tokens) > cls.MAX_WORK:
            runs = cls._coarse(before_tokens, after_tokens)
            truncated = True
        else:
            runs = cls._lcs(before_tokens, after_tokens)
            if len(runs) > cls.MAX_SEGMENTS:
                runs = cls._coarse(before_tokens, after_tokens)
                truncated = True
        return cls(segments=cls._segments(runs), truncated=truncated)

    @classmethod
    def _bounded(cls, text: str) -> tuple[str, bool]:
        """The text cut to the input budget, and whether it was cut."""
        if len(text) > cls.MAX_INPUT:
            return text[: cls.MAX_INPUT], True
        return text, False

    @classmethod
    def _segments(cls, runs: Iterable[tuple[InlineDiffKind, str]]) -> tuple[InlineSegment, ...]:
        """Runs as validated segments, dropping the empty ones."""
        return tuple(InlineSegment(kind=kind, text=text) for kind, text in runs if text)

    @classmethod
    def _merge(cls, runs: Iterable[tuple[InlineDiffKind, str]]) -> list[tuple[InlineDiffKind, str]]:
        """Fold adjacent runs of one kind and drop empty runs."""
        merged: list[tuple[InlineDiffKind, str]] = []
        for kind, text in runs:
            if not text:
                continue
            if merged and merged[-1][0] is kind:
                merged[-1] = (kind, merged[-1][1] + text)
            else:
                merged.append((kind, text))
        return merged

    @classmethod
    def _lcs(
        cls, before: tuple[str, ...], after: tuple[str, ...]
    ) -> list[tuple[InlineDiffKind, str]]:
        """Token-level LCS runs, merged."""
        matcher = SequenceMatcher(None, before, after, autojunk=False)
        runs: list[tuple[InlineDiffKind, str]] = []
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                runs.append((InlineDiffKind.KEEP, "".join(before[i1:i2])))
            elif tag == "delete":
                runs.append((InlineDiffKind.DELETED, "".join(before[i1:i2])))
            elif tag == "insert":
                runs.append((InlineDiffKind.INSERTED, "".join(after[j1:j2])))
            else:
                runs.append((InlineDiffKind.DELETED, "".join(before[i1:i2])))
                runs.append((InlineDiffKind.INSERTED, "".join(after[j1:j2])))
        return cls._merge(runs)

    @classmethod
    def _coarse(
        cls, before: tuple[str, ...], after: tuple[str, ...]
    ) -> list[tuple[InlineDiffKind, str]]:
        """The bounded fallback: common token prefix and suffix, middle replaced."""
        limit = min(len(before), len(after))
        prefix = 0
        while prefix < limit and before[prefix] == after[prefix]:
            prefix += 1
        suffix = 0
        while suffix < limit - prefix and before[-1 - suffix] == after[-1 - suffix]:
            suffix += 1
        runs = (
            (InlineDiffKind.KEEP, "".join(before[:prefix])),
            (InlineDiffKind.DELETED, "".join(before[prefix : len(before) - suffix])),
            (InlineDiffKind.INSERTED, "".join(after[prefix : len(after) - suffix])),
            (InlineDiffKind.KEEP, "".join(before[len(before) - suffix :])),
        )
        return cls._merge(runs)

    # --- tokenisation -----------------------------------------------------

    @classmethod
    def _wide(cls, character: str) -> bool:
        """Whether the character belongs to a script written without spaces."""
        return unicodedata.east_asian_width(character) in {"W", "F"}

    @classmethod
    def _tokens(cls, text: str) -> tuple[str, ...]:
        """Mixed tokens: wide characters alone, words, whitespace, punctuation.

        Concatenating the tokens gives back the text exactly, which is what
        lets the segments reconstruct both sides.
        """
        tokens: list[str] = []
        index = 0
        while index < len(text):
            character = text[index]
            if unicodedata.combining(character) and tokens:
                tokens[-1] += character
                index += 1
            elif cls._wide(character):
                tokens.append(character)
                index += 1
            elif character.isspace():
                end = index + 1
                while end < len(text) and text[end].isspace():
                    end += 1
                tokens.append(text[index:end])
                index = end
            elif character.isalnum() or character == "_":
                end = index + 1
                while (
                    end < len(text)
                    and (text[end].isalnum() or text[end] == "_")
                    and not cls._wide(text[end])
                    and not unicodedata.combining(text[end])
                ):
                    end += 1
                tokens.append(text[index:end])
                index = end
            else:
                tokens.append(character)
                index += 1
        return tuple(tokens)

    @classmethod
    def _word_tokens(cls, text: str) -> tuple[str, ...]:
        """Whitespace-delimited words, with the whitespace runs kept as tokens."""
        tokens: list[str] = []
        index = 0
        while index < len(text):
            end = index + 1
            spaced = text[index].isspace()
            while end < len(text) and text[end].isspace() == spaced:
                end += 1
            tokens.append(text[index:end])
            index = end
        return tuple(tokens)
