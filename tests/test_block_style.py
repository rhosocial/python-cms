# tests/test_block_style.py
"""The role-based block style: its vocabulary, its guard and its projection.

A style is presentation the author chooses by intent: every property is a
closed role enum, the model refuses the combinations the stylesheet could not
render safely, and the renderer emits enumerated ``data-style-*`` attributes --
never a colour, never a declaration. Three claims are checked here:

* the payload stays canonical: an unstyled block serialises without the key and
  renders byte for byte as before, so old snapshots and golden renders hold;
* the vocabulary is the boundary: unknown roles, arbitrary hex, empty styles and
  gradients into a fill are refused by the model, and the allowlist drops any
  value outside the same vocabulary a second time;
* the stylesheet maps roles to theme tokens with logical properties, and the
  WCAG primitive refuses a foreground/surface pair below AA.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from rhosocial.cms.adapters.web.render import BlockRenderer, HtmlAllowlist
from rhosocial.cms.domain.block_style import (
    BlockStyle,
    BorderWeight,
    Contrast,
    GradientDirection,
    HexColour,
    RadiusRole,
    StyleAlign,
    StyleBorderRole,
    StyleInk,
    StyleRules,
    StyleSurface,
)
from rhosocial.cms.domain.blocks import (
    BlockList,
    DividerBlock,
    GroupBlock,
    HeadingBlock,
    ListBlock,
    ParagraphBlock,
)
from rhosocial.cms.domain.inline import TextNode

CONTENT_CSS = (
    Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web/static/content.css"
)


class Sample:
    """Deterministic styles and blocks for one claim at a time."""

    @staticmethod
    def style(**updates: object) -> BlockStyle:
        return BlockStyle.model_validate(updates)

    @staticmethod
    def paragraph(**updates: object) -> ParagraphBlock:
        values: dict[str, object] = {"id": "p1", "content": (TextNode(text="Plain."),)}
        return ParagraphBlock.model_validate(values | updates)


def render(blocks: BlockList, **kwargs: object) -> str:
    return str(BlockRenderer(**kwargs).render_blocks(blocks))


class TestStyleModel:
    """The typed object: role vocabulary, canonical shape, refused combinations."""

    def test_a_block_without_a_style_has_no_key(self) -> None:
        dumped = Sample.paragraph().model_dump(mode="json")

        assert "style" not in dumped
        assert set(dumped) == {"id", "name", "meta", "type", "content"}

    def test_a_style_serialises_only_its_set_properties(self) -> None:
        dumped = Sample.style(foreground="danger").model_dump(mode="json")

        assert dumped == {"foreground": "danger"}

    def test_an_empty_style_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="at least one property"):
            Sample.style()

    @pytest.mark.parametrize(
        "payload",
        [
            {"background": "#fff"},
            {"background": "#ffffff"},
            {"foreground": "red"},
            {"background": "url(x)"},
            {"radius": "8px"},
            {"border_color": "1px solid red"},
            {"text_align": "left"},
        ],
    )
    def test_an_unknown_role_is_refused(self, payload: dict[str, object]) -> None:
        with pytest.raises(ValidationError):
            BlockStyle.model_validate(payload)

    def test_background_and_gradient_are_exclusive(self) -> None:
        with pytest.raises(ValidationError, match="not both"):
            Sample.style(background="canvas", gradient={"start": "surface", "end": "canvas"})

    @pytest.mark.parametrize(
        "stops",
        [
            {"start": "accent", "end": "canvas"},
            {"start": "canvas", "end": "danger"},
            {"start": "canvas", "end": "canvas"},
        ],
    )
    def test_a_gradient_runs_between_surfaces(self, stops: dict[str, str]) -> None:
        with pytest.raises(ValidationError):
            Sample.style(gradient=stops)

    def test_a_valid_gradient_is_accepted(self) -> None:
        style = Sample.style(
            gradient={"direction": "to-start", "start": "surface", "end": "canvas"}
        )

        assert style.gradient is not None
        assert style.gradient.direction is GradientDirection.TO_START
        assert style.gradient.start is StyleSurface.SURFACE
        assert style.gradient.end is StyleSurface.CANVAS

    def test_a_fill_only_ink_needs_its_fill(self) -> None:
        with pytest.raises(ValidationError, match="not permitted"):
            Sample.style(foreground="on-accent")
        with pytest.raises(ValidationError, match="not permitted"):
            Sample.style(foreground="on-accent", background="danger")
        with pytest.raises(ValidationError, match="not permitted"):
            Sample.style(foreground="on-danger", gradient={"start": "surface", "end": "canvas"})

        style = Sample.style(foreground="on-accent", background="accent")

        assert style.background is StyleSurface.ACCENT

    def test_an_ordinary_ink_reads_on_a_surface_fill(self) -> None:
        style = Sample.style(foreground="ink-muted", background="surface")

        assert style.foreground is StyleInk.INK_MUTED

    def test_a_border_colour_defaults_to_hairline(self) -> None:
        style = Sample.style(border_color="accent")

        assert style.border_weight is BorderWeight.HAIRLINE
        assert style.model_dump(mode="json") == {
            "border_color": "accent",
            "border_weight": "hairline",
        }

    def test_a_border_weight_needs_a_colour(self) -> None:
        with pytest.raises(ValidationError, match="border colour"):
            Sample.style(border_weight="thick")

    def test_a_style_is_frozen(self) -> None:
        style = Sample.style(radius="md")

        with pytest.raises(ValidationError):
            style.radius = RadiusRole.PILL

    def test_a_divider_refuses_text_alignment(self) -> None:
        with pytest.raises(ValidationError, match="no text"):
            DividerBlock(id="d1", style={"text_align": "center"})

        assert DividerBlock(id="d1", style={"radius": "md"}).style is not None

    def test_a_style_round_trips_through_a_block_list(self) -> None:
        blocks = BlockList(
            root=(
                Sample.paragraph(style={"foreground": "danger", "radius": "md"}),
                GroupBlock(
                    id="g1",
                    blocks=(Sample.paragraph(id="p2", style={"border_color": "border"}),),
                ),
            )
        )

        restored = BlockList.model_validate_json(blocks.model_dump_json())

        assert restored == blocks


class TestContrast:
    """The WCAG primitive: sRGB luminance, a symmetric ratio, an AA refusal."""

    WHITE = HexColour("#ffffff")
    BLACK = HexColour("#000000")

    def test_black_on_white_is_the_maximum_ratio(self) -> None:
        assert Contrast.ratio(self.BLACK, self.WHITE) == pytest.approx(21.0, abs=0.01)
        assert Contrast.ratio(self.WHITE, self.BLACK) == pytest.approx(21.0, abs=0.01)

    def test_a_pair_at_or_above_aa_passes(self) -> None:
        # #767676 on white is the canonical 4.54:1 boundary pair.
        assert Contrast.ratio(HexColour("#767676"), self.WHITE) >= Contrast.AA
        assert Contrast.passes(HexColour("#767676"), self.WHITE)
        Contrast.require(HexColour("#767676"), self.WHITE)

    def test_a_pair_below_aa_is_refused(self) -> None:
        # #777777 on white is 4.48:1: just below the threshold.
        assert not Contrast.passes(HexColour("#777777"), self.WHITE)
        with pytest.raises(ValueError, match="AA"):
            Contrast.require(HexColour("#777777"), self.WHITE)

    def test_a_large_text_pair_uses_the_lower_threshold(self) -> None:
        # #949494 on white is 3.03:1: below AA, at or above AA for large text.
        assert not Contrast.passes(HexColour("#949494"), self.WHITE)
        assert Contrast.passes(HexColour("#949494"), self.WHITE, large=True)
        Contrast.require(HexColour("#949494"), self.WHITE, large=True)

    def test_channels_are_linearised_like_wcag(self) -> None:
        assert Contrast.channel(0) == 0.0
        assert Contrast.channel(255) == pytest.approx(1.0)
        # Below the 0.03928 knee the sRGB curve is linear.
        assert Contrast.channel(10) == pytest.approx(10 / 255 / 12.92)
        # Above it the transfer function is undone with the 2.4 exponent.
        assert Contrast.channel(11) == pytest.approx(((11 / 255 + 0.055) / 1.055) ** 2.4)

    @pytest.mark.parametrize(
        "value",
        ["#fff", "#ffffff0", "ffffff", "red", "rgb(0, 0, 0)", "url(#x)"],
    )
    def test_a_hex_colour_accepts_only_six_digits(self, value: str) -> None:
        with pytest.raises(ValueError):
            HexColour(value)

    def test_a_hex_colour_exposes_its_channels(self) -> None:
        assert HexColour("#A1b2C3").channels() == (0xA1, 0xB2, 0xC3)
        assert str(HexColour("#000000")) == "#000000"


class TestRenderProjection:
    """The wrapper is additive: enumerated attributes, or the old fragment."""

    def test_an_unstyled_block_renders_byte_identically(self) -> None:
        blocks = BlockList(
            root=(
                Sample.paragraph(),
                HeadingBlock(id="h1", level=2, content=(TextNode(text="Title"),)),
                ListBlock(id="l1", items=("One",)),
                DividerBlock(id="d1"),
            )
        )

        assert render(blocks) == (
            '<p>Plain.</p><h2>Title</h2><ul><li>One</li></ul><hr class="cms-divider">'
        )
        assert "cms-block--styled" not in render(blocks)
        assert "data-style" not in render(blocks)

    def test_a_styled_paragraph_is_one_wrapper_with_attributes(self) -> None:
        markup = render(BlockList(root=(Sample.paragraph(style={"foreground": "danger"}),)))

        assert markup == (
            '<div class="cms-block--styled" data-style-fg="danger"><p>Plain.</p></div>'
        )

    def test_style_attributes_are_emitted_in_a_fixed_order(self) -> None:
        markup = render(
            BlockList(
                root=(
                    Sample.paragraph(
                        style={
                            "text_align": "center",
                            "radius": "pill",
                            "border_weight": "thick",
                            "border_color": "accent",
                            "gradient": {
                                "direction": "to-start",
                                "start": "surface",
                                "end": "canvas",
                            },
                            "foreground": "ink-muted",
                        }
                    ),
                )
            )
        )

        assert markup == (
            '<div class="cms-block--styled" data-style-fg="ink-muted"'
            ' data-style-gradient="to-start" data-style-grad-start="surface"'
            ' data-style-grad-end="canvas" data-style-border="accent"'
            ' data-style-weight="thick" data-style-radius="pill"'
            ' data-style-align="center"><p>Plain.</p></div>'
        )
        assert "style=" not in markup
        assert "<style" not in markup

    def test_a_fill_and_its_ink_render_together(self) -> None:
        markup = render(
            BlockList(
                root=(Sample.paragraph(style={"background": "accent", "foreground": "on-accent"}),)
            )
        )

        assert 'data-style-fg="on-accent" data-style-bg="accent"' in markup

    def test_two_renders_of_the_same_payload_are_identical(self) -> None:
        blocks = BlockList(root=(Sample.paragraph(style={"radius": "sm"}),))

        assert render(blocks) == render(blocks)

    def test_a_feed_drops_the_style_wrapper(self) -> None:
        blocks = BlockList(root=(Sample.paragraph(style={"foreground": "danger"}),))

        feed = render(blocks, presentation=BlockRenderer.FEED)

        assert feed == "<p>Plain.</p>"
        assert "data-style" not in feed
        assert "cms-block--styled" not in feed

    def test_a_styled_group_child_keeps_its_layout_hint(self) -> None:
        group = GroupBlock(
            id="g1",
            blocks=(Sample.paragraph(id="p1", width=2.0, style={"radius": "md"}),),
        )

        markup = render(BlockList(root=(group,)))

        assert 'class="cms-group-item" style="--cms-child-width: 2; --cms-child-span: 2"' in markup
        assert '<div class="cms-block--styled" data-style-radius="md"><p>Plain.</p></div>' in markup


class TestAllowlist:
    """The sanitizer is the second belt: the same vocabulary, div only."""

    def test_every_enumerated_attribute_survives_its_vocabulary(self) -> None:
        fragment = (
            '<div data-style-fg="on-accent" data-style-bg="accent"'
            ' data-style-gradient="to-end" data-style-grad-start="surface"'
            ' data-style-grad-end="canvas" data-style-border="danger"'
            ' data-style-weight="thick" data-style-radius="pill"'
            ' data-style-align="end">x</div>'
        )

        assert HtmlAllowlist.sanitize(fragment) == fragment

    @pytest.mark.parametrize(
        "value",
        [
            "url(javascript:alert(1))",
            "#fff",
            "#ffffff",
            "red",
            "on-accent; background: red",
            "expression(alert(1))",
        ],
    )
    def test_a_value_outside_the_vocabulary_is_dropped(self, value: str) -> None:
        sanitized = HtmlAllowlist.sanitize(f'<div data-style-bg="{value}">x</div>')

        assert sanitized == "<div>x</div>"

    def test_style_attributes_are_div_only(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<p data-style-fg="ink">prose</p>'
            '<span data-style-align="center">inline</span>'
            '<div data-style-fg="ink">box</div>'
        )

        assert sanitized == ("<p>prose</p><span>inline</span>" '<div data-style-fg="ink">box</div>')

    def test_the_inline_style_grammar_is_unchanged(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<div style="--cms-child-width: 2">ok</div>' '<div style="background: red">bad</div>'
        )

        assert 'style="--cms-child-width: 2"' in sanitized
        assert "background" not in sanitized


class TestStylesheet:
    """One rule per role, tokens only, logical properties everywhere."""

    MARKER = "--- block style roles"

    @classmethod
    def sheet(cls) -> str:
        return CONTENT_CSS.read_text(encoding="utf-8")

    @classmethod
    def section(cls) -> str:
        sheet = cls.sheet()
        return sheet[sheet.index(cls.MARKER) :]

    def test_each_attribute_maps_exactly_its_vocabulary(self) -> None:
        expected: dict[str, set[str]] = {
            "data-style-fg": {role.value for role in StyleInk},
            "data-style-bg": {role.value for role in StyleSurface},
            "data-style-gradient": {direction.value for direction in GradientDirection},
            "data-style-grad-start": {stop.value for stop in StyleRules.GRADIENT_STOPS},
            "data-style-grad-end": {stop.value for stop in StyleRules.GRADIENT_STOPS},
            "data-style-border": {role.value for role in StyleBorderRole},
            "data-style-weight": {role.value for role in BorderWeight},
            "data-style-radius": {role.value for role in RadiusRole},
            "data-style-align": {role.value for role in StyleAlign},
        }

        for attribute, values in expected.items():
            found = set(re.findall(rf'\[{attribute}="([^"]+)"\]', self.section()))
            assert found == values, attribute

    def test_every_style_variable_is_consumed(self) -> None:
        section = self.section()

        assigned = set(re.findall(r"(--cms-style-[a-z-]+):", section))
        consumed = set(re.findall(r"var\((--cms-style-[a-z-]+)", section))

        assert assigned
        assert assigned <= consumed

    def test_the_wrapper_resets_its_margins(self) -> None:
        section = self.section()

        assert "margin-block: 0" in section
        assert "margin-inline: 0" in section

    def test_alignment_is_logical(self) -> None:
        section = self.section()

        assert 'data-style-align="start"] {\n  text-align: start;' in section
        assert 'data-style-align="end"] {\n  text-align: end;' in section
        assert "text-align: left" not in section
        assert "text-align: right" not in section

    def test_the_gradient_has_an_rtl_override(self) -> None:
        section = self.section()

        assert '[dir="rtl"] .cms-block--styled[data-style-gradient="to-end"]' in section
        assert '[dir="rtl"] .cms-block--styled[data-style-gradient="to-start"]' in section
        assert "--cms-style-angle: to left" in section

    def test_the_style_rules_use_no_physical_property(self) -> None:
        section = self.section()

        for physical in (
            "margin-left",
            "margin-right",
            "padding-left",
            "padding-right",
            "border-left",
            "border-right",
        ):
            assert physical not in section, physical

    def test_the_style_rules_carry_no_colour_literal(self) -> None:
        assert not re.search(r"#[0-9A-Fa-f]{3,8}\b", self.section())
