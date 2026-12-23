# src/rhosocial/cms/clock.py
"""The one place code reads the current instant, and its fixed test twin.

Both the application services and the persistence adapters take a clock, so
the type lives in a neutral module instead of inside the service package (a
repository importing a service module would close an import cycle).
"""

from __future__ import annotations

from datetime import UTC, datetime


class Clock:
    """The current aware UTC instant."""

    def now(self) -> datetime:
        """Read the clock."""
        return datetime.now(UTC)


class FixedClock(Clock):
    """A clock pinned to one instant, for deterministic tests and replays."""

    def __init__(self, instant: datetime) -> None:
        self._instant = instant

    def now(self) -> datetime:
        """The pinned instant."""
        return self._instant


__all__ = ["Clock", "FixedClock"]
