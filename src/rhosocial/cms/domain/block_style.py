# src/rhosocial/cms/domain/block_style.py
"""Typed, role-based presentation a block may carry.

An author chooses intent, never appearance: every property names a palette
role (``accent``, ``surface``, ``pill``) that the reader's theme, scheme and
font resolve to a value. No field accepts a colour, a CSS declaration, a
length or a resource, so a block cannot repaint the page, fetch anything or
become unreadable in the other scheme -- the closed enums are the security
boundary, and the stylesheet owns every declaration.

The same module carries :class:`Contrast`, the WCAG primitive the palette
guard uses: a foreground/fill pair is only offered when its resolved colours
reach AA, and :class:`HexColour` is the one colour form that guard reads.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "BlockStyle",
    "BorderWeight",
    "Contrast",
    "Gradient",
    "GradientDirection",
    "HexColour",
    "RadiusRole",
    "StyleAlign",
    "StyleBorderRole",
    "StyleInk",
    "StyleRules",
    "StyleSurface",
]


class StyleInk(StrEnum):
    """A foreground role: what the text on a block means, not its hue."""

    INK = "ink"
    INK_MUTED = "ink-muted"
    ACCENT = "accent"
    OK = "ok"
    WARN = "warn"
    DANGER = "danger"
    ON_ACCENT = "on-accent"
    ON_DANGER = "on-danger"


class StyleSurface(StrEnum):
    """A background role, also used as a gradient stop."""

    CANVAS = "canvas"
    SURFACE = "surface"
    ACCENT = "accent"
    DANGER = "danger"


class StyleBorderRole(StrEnum):
    """A border colour role."""

    BORDER = "border"
    ACCENT = "accent"
    DANGER = "danger"


class BorderWeight(StrEnum):
    """How heavy a border is: one token width or twice it."""

    HAIRLINE = "hairline"
    THICK = "thick"


class RadiusRole(StrEnum):
    """A corner shape, from square to a fully rounded pill."""

    NONE = "none"
    SM = "sm"
    MD = "md"
    PILL = "pill"


class StyleAlign(StrEnum):
    """Logical text alignment; physical left/right is never a value."""

    START = "start"
    CENTER = "center"
    END = "end"


class GradientDirection(StrEnum):
    """Logical direction of a two-stop gradient."""

    TO_END = "to-end"
    TO_START = "to-start"
    TO_BOTTOM = "to-bottom"
    TO_TOP = "to-top"


class StyleRules:
    """Bounds and the permitted foreground/fill matrix of a block style.

    ``ON_FILL`` is the whole contrast policy at the role level: a foreground
    role is only offered on a fill it was proved readable against. The six
    ordinary inks read on the page and panel surfaces (and on no fill, where
    the block keeps its own surface); the two ``on-`` inks exist only on the
    fill they were designed for. A gradient runs between surfaces, so it takes
    the same ordinary inks as a surface.
    """

    GRADIENT_STOPS: ClassVar[frozenset[StyleSurface]] = frozenset(
        {StyleSurface.CANVAS, StyleSurface.SURFACE}
    )
    SURFACE_INKS: ClassVar[frozenset[StyleInk]] = frozenset(
        {
            StyleInk.INK,
            StyleInk.INK_MUTED,
            StyleInk.ACCENT,
            StyleInk.OK,
            StyleInk.WARN,
            StyleInk.DANGER,
        }
    )
    ON_FILL: ClassVar[Mapping[StyleSurface | None, frozenset[StyleInk]]] = {
        None: SURFACE_INKS,
        StyleSurface.CANVAS: SURFACE_INKS,
        StyleSurface.SURFACE: SURFACE_INKS,
        StyleSurface.ACCENT: frozenset({StyleInk.ON_ACCENT}),
        StyleSurface.DANGER: frozenset({StyleInk.ON_DANGER}),
    }

    @staticmethod
    def is_unset(value: object | None) -> bool:
        """Serialise an unset property as absent, keeping payloads stable."""
        return value is None

    @classmethod
    def inks_for(cls, fill: StyleSurface | None, *, gradient: bool = False) -> frozenset[StyleInk]:
        """The foreground roles permitted on one effective fill."""
        if gradient:
            return cls.ON_FILL[None]
        return cls.ON_FILL[fill]


class Gradient(BaseModel):
    """A two-stop logical gradient between two surface roles.

    A gradient keeps one foreground readable across the whole sweep, so it may
    only interpolate between surfaces: a stop on a fill would make some part of
    the block unreadable for any single ink.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    direction: GradientDirection = GradientDirection.TO_END
    start: StyleSurface
    end: StyleSurface

    @model_validator(mode="after")
    def enforce_stops(self) -> Self:
        """Both stops are surfaces, and a gradient needs two different ones."""
        for stop in (self.start, self.end):
            if stop not in StyleRules.GRADIENT_STOPS:
                raise ValueError(
                    f"a gradient stop is a surface role, not {stop.value!r}: "
                    f"{', '.join(sorted(item.value for item in StyleRules.GRADIENT_STOPS))}"
                )
        if self.start is self.end:
            raise ValueError("a gradient runs between two different stops")
        return self


class BlockStyle(BaseModel):
    """Presentational overrides one block carries, as role names only.

    A style always carries at least one property: an empty object would mean
    nothing and would only add a key to every payload that reached the form.
    ``background`` and ``gradient`` are exclusive; a border colour without a
    weight is a hairline, and a weight without a colour is refused.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    foreground: StyleInk | None = Field(default=None, exclude_if=StyleRules.is_unset)
    background: StyleSurface | None = Field(default=None, exclude_if=StyleRules.is_unset)
    gradient: Gradient | None = Field(default=None, exclude_if=StyleRules.is_unset)
    border_color: StyleBorderRole | None = Field(default=None, exclude_if=StyleRules.is_unset)
    border_weight: BorderWeight | None = Field(default=None, exclude_if=StyleRules.is_unset)
    radius: RadiusRole | None = Field(default=None, exclude_if=StyleRules.is_unset)
    text_align: StyleAlign | None = Field(default=None, exclude_if=StyleRules.is_unset)

    @model_validator(mode="after")
    def enforce_shape(self) -> Self:
        """Refuse the combinations the stylesheet could not render safely."""
        if not self.has_property():
            raise ValueError("a style carries at least one property")
        if self.background is not None and self.gradient is not None:
            raise ValueError("a style sets a background or a gradient, not both")
        if self.border_weight is not None and self.border_color is None:
            raise ValueError("a border weight needs a border colour")
        if self.foreground is not None:
            permitted = StyleRules.inks_for(self.background, gradient=self.gradient is not None)
            if self.foreground not in permitted:
                fill = (
                    "the block's own surface"
                    if self.background is None and self.gradient is None
                    else (
                        "a gradient"
                        if self.gradient is not None
                        else f"a {self.background.value!r} background"
                    )
                )
                offered = ", ".join(sorted(role.value for role in permitted))
                raise ValueError(
                    f"foreground {self.foreground.value!r} is not permitted on "
                    f"{fill}; choose one of: {offered}"
                )
        if self.border_color is not None and self.border_weight is None:
            return self.model_copy(update={"border_weight": BorderWeight.HAIRLINE})
        return self

    def has_property(self) -> bool:
        """Whether at least one presentational property is set."""
        return any(
            value is not None
            for value in (
                self.foreground,
                self.background,
                self.gradient,
                self.border_color,
                self.border_weight,
                self.radius,
                self.text_align,
            )
        )


@dataclass(frozen=True, slots=True)
class HexColour:
    """A 24-bit ``#RRGGBB`` colour: the only colour form the guard reads.

    A palette (collection or deployment level) is the one place a real
    colour enters the system, so it has exactly one spelling. Names,
    shorthand and functional notations are refused here rather than
    interpreted, because a colour expression is precisely what the block
    model never accepts.
    """

    value: str

    PATTERN: ClassVar[re.Pattern[str]] = re.compile(r"^#[0-9A-Fa-f]{6}$")

    def __post_init__(self) -> None:
        if not self.PATTERN.fullmatch(self.value):
            raise ValueError(f"{self.value!r} is not a #RRGGBB colour")

    def channels(self) -> tuple[int, int, int]:
        """The red, green and blue components, each 0-255."""
        digits = self.value[1:]
        return (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16))

    def __str__(self) -> str:
        return self.value


class Contrast:
    """WCAG 2.x relative luminance and contrast ratio over hex colours.

    Relative luminance is the WCAG definition: linearise each sRGB channel,
    then weight the channels 0.2126 (red), 0.7152 (green) and 0.0722 (blue).
    Linearisation is piecewise -- a channel at or below the 0.03928 knee is
    divided by 12.92 (the dark end is linear), above it the sRGB transfer
    function is undone with the 2.4 exponent. The ratio is
    ``(lighter + 0.05) / (darker + 0.05)``: symmetric, 1:1 for equal colours
    and 21:1 for black on white.

    This is the one primitive both the guard over the shipped palette and the
    future deployment-palette validator use. Nothing on the render path needs
    it: by the time a block renders, the pair is already a role pair that the
    model admitted.
    """

    AA: ClassVar[float] = 4.5
    AA_LARGE: ClassVar[float] = 3.0

    @staticmethod
    def channel(value: int) -> float:
        """One sRGB channel linearised the way WCAG defines it."""
        scaled = value / 255.0
        return scaled / 12.92 if scaled <= 0.03928 else ((scaled + 0.055) / 1.055) ** 2.4

    @classmethod
    def luminance(cls, colour: HexColour) -> float:
        """The relative luminance of a 24-bit colour."""
        red, green, blue = colour.channels()
        return 0.2126 * cls.channel(red) + 0.7152 * cls.channel(green) + 0.0722 * cls.channel(blue)

    @classmethod
    def ratio(cls, first: HexColour, second: HexColour) -> float:
        """The contrast ratio of two colours, brightest first."""
        high, low = sorted((cls.luminance(first), cls.luminance(second)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    @classmethod
    def passes(cls, ink: HexColour, surface: HexColour, *, large: bool = False) -> bool:
        """Whether a pair reaches the AA threshold the text size needs."""
        return cls.ratio(ink, surface) >= (cls.AA_LARGE if large else cls.AA)

    @classmethod
    def require(cls, ink: HexColour, surface: HexColour, *, large: bool = False) -> None:
        """Refuse a pair below AA: a palette that cannot be read is not loaded."""
        threshold = cls.AA_LARGE if large else cls.AA
        ratio = cls.ratio(ink, surface)
        if ratio < threshold:
            raise ValueError(
                f"{ink} on {surface} reaches only {ratio:.2f}:1, "
                f"below the {threshold:g}:1 AA threshold"
            )
