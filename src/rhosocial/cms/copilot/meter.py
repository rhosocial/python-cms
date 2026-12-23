# src/rhosocial/cms/copilot/meter.py
"""Context accounting of one copilot turn, as the editor panel renders it.

The vocabulary is the shared assist contract -- :class:`ContextSegment`,
:class:`ContextUsage`, :class:`TurnUsage` and :class:`ContextBudget` -- and
this module is the CMS projection on top of it: one attributable row per
source, each row's share of the turn, the budget of the current model (or the
deployment default) and the cache accounting the completion client did or did
not report.

Token counts are estimates from :class:`CopilotTokenCounter` -- a fixed
characters-per-token ratio, no tokenizer and no model call -- so every number
is deterministic and the panel labels it as an estimate. Nothing here is a
second source of truth: the completion client's own usage report, when it
exists, is the only cache figure shown; without one the panel says the cache
data is unavailable instead of printing a zero it did not measure.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from rhosocial.agentplane.assist import (
    ContextBudget,
    ContextSegment,
    ContextUsage,
    UsageReport,
)

from ..domain.copilot import CopilotTokenCounter

__all__ = [
    "ContextBudgetSource",
    "ContextMeter",
    "ContextRow",
    "ContextSource",
]


class ContextSource(StrEnum):
    """One attributable source of a copilot turn, in display order.

    ``stable`` is the cacheable prefix: the system instruction, the tool
    catalogue and the compressed summary must be byte-for-byte reproducible so
    a provider's prompt cache can hit them. Everything else is the variable
    tail of this turn.
    """

    SYSTEM = "system"
    DOCUMENT = "document"
    TOOL_CATALOGUE = "tool_catalogue"
    SUMMARY = "summary"
    RECENT_TURNS = "recent_turns"
    REFERENCES = "references"
    CURRENT_MESSAGE = "current_message"

    @property
    def stable(self) -> bool:
        """Whether this source belongs to the cacheable stable prefix."""
        return self in (
            ContextSource.SYSTEM,
            ContextSource.TOOL_CATALOGUE,
            ContextSource.SUMMARY,
        )

    @property
    def tone(self) -> str:
        """The assist-context tone of this source (a small semantic set)."""
        return {
            ContextSource.SYSTEM: "muted",
            ContextSource.DOCUMENT: "text",
            ContextSource.TOOL_CATALOGUE: "text",
            ContextSource.SUMMARY: "ok",
            ContextSource.RECENT_TURNS: "accent",
            ContextSource.REFERENCES: "warn",
            ContextSource.CURRENT_MESSAGE: "accent",
        }[self]


class ContextBudgetSource(StrEnum):
    """Where the budget of a turn came from."""

    MODEL = "model"
    """The current model's context window, reported by the completion client."""

    DEPLOYMENT = "deployment"
    """The deployment's configured default window (no model reported one)."""


@dataclass(frozen=True)
class ContextRow:
    """One source's line in the meter: estimated tokens and their share."""

    source: ContextSource
    tokens: int
    share: float

    @property
    def percent(self) -> int:
        """The share as a whole percentage."""
        return round(self.share * 100)

    @property
    def stable(self) -> bool:
        """Whether the row belongs to the cacheable stable prefix."""
        return self.source.stable

    @property
    def tone(self) -> str:
        """The row's assist-context tone."""
        return self.source.tone


@dataclass(frozen=True)
class ContextMeter:
    """One turn's context accounting, as the editor panel renders it.

    ``usage`` is the shared assist contract (segments, budget and cached
    tokens); ``cache_hit_rate`` is ``None`` when the completion client reported
    no usage; ``previous_total`` is the previous turn's estimated total, when
    the page round-tripped it, so an increment can be shown.
    """

    usage: ContextUsage
    cache_hit_rate: float | None = None
    previous_total: int | None = None
    budget_source: ContextBudgetSource = ContextBudgetSource.DEPLOYMENT

    @classmethod
    def measure(
        cls,
        *,
        parts: Sequence[tuple[ContextSource, str]],
        budget: int,
        budget_source: ContextBudgetSource = ContextBudgetSource.DEPLOYMENT,
        usage: UsageReport | None = None,
        previous_total: int | None = None,
        counter: CopilotTokenCounter | None = None,
    ) -> ContextMeter:
        """Estimate one turn from its text parts, one segment per source.

        A source that contributed no text keeps its row at zero, so the panel
        always explains the full composition instead of silently omitting a
        part the reader expects. The cached figure is the client's report,
        clamped to the estimated prompt length (the estimate, not the provider,
        is the shorter measure); the hit rate stays the client's own ratio.
        """
        counted = counter if counter is not None else CopilotTokenCounter()
        totals: dict[ContextSource, int] = dict.fromkeys(ContextSource, 0)
        for source, text in parts:
            totals[source] += counted.count(text)
        segments = tuple(
            ContextSegment(
                kind=source.value,
                source_id=source.value,
                tokens=totals[source],
                stable=source.stable,
            )
            for source in ContextSource
        )
        validated = ContextBudget(max_tokens=budget)
        used = sum(totals.values())
        cached = min(usage.cached_tokens, used) if usage is not None else 0
        return cls(
            usage=ContextUsage(
                segments=segments,
                budget=validated.max_tokens,
                cached_tokens=cached,
            ),
            cache_hit_rate=(
                usage.cache_hit_rate if usage is not None and usage.input_tokens else None
            ),
            previous_total=previous_total,
            budget_source=budget_source,
        )

    @property
    def used_tokens(self) -> int:
        """The estimated prompt size of this turn."""
        return self.usage.used_tokens

    @property
    def budget(self) -> int:
        """The prompt budget this turn was measured against."""
        return self.usage.budget

    @property
    def stable_tokens(self) -> int:
        """The estimated size of the cacheable stable prefix."""
        return self.usage.stable_tokens

    @property
    def rows(self) -> tuple[ContextRow, ...]:
        """One row per source, in display order, shares of the turn."""
        totals: Mapping[ContextSource, int] = {
            source: sum(
                segment.tokens for segment in self.usage.segments if segment.kind == source.value
            )
            for source in ContextSource
        }
        used = self.used_tokens
        return tuple(
            ContextRow(
                source=source,
                tokens=totals[source],
                share=(totals[source] / used if used else 0.0),
            )
            for source in ContextSource
        )

    @property
    def cache_known(self) -> bool:
        """Whether the completion client reported cache usage at all."""
        return self.cache_hit_rate is not None

    @property
    def cache_percent(self) -> int:
        """The reported cache hit rate as a whole percentage (zero if none)."""
        return round((self.cache_hit_rate or 0.0) * 100)

    @property
    def utilization_percent(self) -> int:
        """How much of the budget this turn uses, as a whole percentage."""
        return round(self.usage.utilization * 100)

    @property
    def chart_max(self) -> int:
        """The largest turn the chart draws, at least one token."""
        turns = [self.used_tokens]
        if self.previous_total is not None:
            turns.append(self.previous_total)
        return max(max(turns), 1)

    @property
    def chart_percent(self) -> int:
        """This turn's height in the chart, relative to the largest turn."""
        return round(self.used_tokens / self.chart_max * 100)

    @property
    def previous_percent(self) -> int | None:
        """The previous turn's height in the chart, relative to the largest."""
        if self.previous_total is None:
            return None
        return round(self.previous_total / self.chart_max * 100)

    @property
    def delta(self) -> int | None:
        """Estimated tokens gained (or lost) since the previous turn."""
        if self.previous_total is None:
            return None
        return self.used_tokens - self.previous_total

    @property
    def delta_percent(self) -> int | None:
        """The change relative to the previous turn, as a whole percentage."""
        if self.delta is None or not self.previous_total:
            return None
        return round(self.delta / self.previous_total * 100)
