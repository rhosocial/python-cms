# tests/test_theme_contrast.py
"""Offline contrast check of the themes the interface menu offers.

The CMS never authors colour: every text colour is a webui token, so the only
honest contrast test is over the tokens themselves, per theme and per colour
scheme. The stylesheets are parsed as text -- no browser, no rendering -- and
the WCAG 2.x ratio is computed with the same formula the block-style guard
uses.

``KNOWN_BELOW`` is a snapshot of failures that already exist in the shared
webui themes. It is debt, not conformance: the test fails when a *new* pair
drops below AA, and it also fails when a listed pair is fixed, so the snapshot
cannot rot silently. Whether a failing theme is fixed in webui or dropped from
the menu is a product decision recorded in the accessibility design.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import rhosocial.webui

WEBUI = Path(next(iter(rhosocial.webui.__path__))) / "static"

#: The themes the CMS interface menu offers (base.html), by stylesheet stem.
OFFERED = (
    "default",
    "terminal",
    "synthwave",
    "paper",
    "nord",
    "solarized",
    "dracula",
    "high-contrast",
)

#: Foreground/background token pairs that carry text.
PAIRS = (
    ("text", "surface"),
    ("text", "bg"),
    ("muted", "surface"),
    ("accent", "surface"),
    ("danger", "surface"),
    ("ok", "surface"),
    ("warn", "surface"),
    ("on-accent", "accent"),
    ("on-danger", "danger"),
)

#: AA for body text.
MINIMUM = 4.5

#: Measured failures of the shared themes, as (theme, scheme, pair). Every
#: theme the menu offers now meets AA, so the snapshot is empty: a new failure
#: fails the test and must be fixed in rhosocial-webui, never added here.
KNOWN_BELOW: frozenset[tuple[str, str, str]] = frozenset()


class Css:
    """The small slice of CSS this check needs: blocks of hex custom properties."""

    DECLARATION = re.compile(r"(--[a-z0-9-]+)\s*:\s*(#[0-9A-Fa-f]{3,8})\s*;")
    BLOCK = re.compile(r"([^{}@]+)\{([^{}]*)\}")
    DARK_MEDIA = re.compile(r"@media[^{]*prefers-color-scheme:\s*dark[^{]*\{")

    @classmethod
    def blocks(cls, text: str) -> list[tuple[str, str | None, dict[str, str]]]:
        """Every block carrying hex declarations: selector, scheme, values.

        ``scheme`` is ``"dark"`` or ``"light"`` when the block is scoped to one
        (a dark media query or a ``data-scheme`` selector), otherwise ``None``
        for both.
        """
        dark_spans = [(match.start(), match.end()) for match in cls.DARK_MEDIA.finditer(text)]
        found: list[tuple[str, str | None, dict[str, str]]] = []
        for match in cls.BLOCK.finditer(text):
            selector = match.group(1).strip()
            values = {
                name.removeprefix("--"): value
                for name, value in cls.DECLARATION.findall(match.group(2))
            }
            if not values:
                continue
            if any(start <= match.start() <= end for start, end in dark_spans):
                scheme: str | None = "dark"
            elif 'data-scheme="dark"' in selector:
                scheme = "dark"
            elif 'data-scheme="light"' in selector:
                scheme = "light"
            else:
                scheme = None
            found.append((selector, scheme, values))
        return found

    @classmethod
    def resolved(cls, name: str) -> dict[str, dict[str, str]]:
        """The token values of one stylesheet per scheme.

        The base tokens are read first, then the theme's own blocks are laid
        over them per scheme: a block for both schemes applies to both, a
        dark-scoped one only to dark. This is the cascade the browser performs
        for ``:root[data-theme]``, reduced to the colour variables.
        """
        base: dict[str, dict[str, str]] = {"light": {}, "dark": {}}
        for _, scheme, values in cls.blocks((WEBUI / "tokens.css").read_text(encoding="utf-8")):
            for target in ("light", "dark") if scheme is None else (scheme,):
                base[target].update(values)
        stylesheet = WEBUI / "themes" / f"{name}.css"
        for _, scheme, values in cls.blocks(stylesheet.read_text(encoding="utf-8")):
            for target in ("light", "dark") if scheme is None else (scheme,):
                base[target].update(values)
        return base


class Contrast:
    """WCAG 2.x relative luminance and contrast ratio."""

    @staticmethod
    def channel(value: int) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    @classmethod
    def luminance(cls, colour: str) -> float:
        digits = colour.lstrip("#")
        if len(digits) == 3:
            digits = "".join(character * 2 for character in digits)
        r, g, b = (int(digits[index : index + 2], 16) for index in (0, 2, 4))
        return 0.2126 * cls.channel(r) + 0.7152 * cls.channel(g) + 0.0722 * cls.channel(b)

    @classmethod
    def ratio(cls, foreground: str, background: str) -> float:
        high, low = sorted((cls.luminance(foreground), cls.luminance(background)), reverse=True)
        return (high + 0.05) / (low + 0.05)


class TestThemeContrast:
    """Every offered theme, both schemes, over the text-bearing token pairs."""

    @staticmethod
    def measured() -> dict[tuple[str, str, str], float]:
        """The ratio of every pair the theme actually defines."""
        ratios: dict[tuple[str, str, str], float] = {}
        for theme in OFFERED:
            for scheme, values in Css.resolved(theme).items():
                for foreground, background in PAIRS:
                    if foreground not in values or background not in values:
                        continue
                    ratios[(theme, scheme, f"{foreground}/{background}")] = Contrast.ratio(
                        values[foreground], values[background]
                    )
        return ratios

    def test_every_offered_theme_resolves_its_text_colours(self) -> None:
        ratios = self.measured()
        for theme in OFFERED:
            pairs = {key[2] for key in ratios if key[0] == theme}
            assert pairs >= {"text/surface", "text/bg"}, theme

    def test_no_new_pair_falls_below_aa(self) -> None:
        ratios = self.measured()
        below = {key for key, value in ratios.items() if value < MINIMUM}
        assert below - KNOWN_BELOW == frozenset()

    def test_a_known_failure_that_is_fixed_must_leave_the_snapshot(self) -> None:
        ratios = self.measured()
        fixed = {key for key in KNOWN_BELOW if key in ratios and ratios[key] >= MINIMUM}
        assert fixed == frozenset()

    def test_the_black_and_white_extremes_are_the_wcag_extremes(self) -> None:
        assert Contrast.ratio("#000000", "#ffffff") == pytest.approx(21.0)
        assert Contrast.ratio("#ffffff", "#ffffff") == pytest.approx(1.0)
