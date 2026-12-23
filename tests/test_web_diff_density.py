# tests/test_web_diff_density.py
"""Content-first, low-density rendering of the version pages (M6).

Static checks over rendered HTML and the stylesheet: no browser, no login
flow. The contract pinned here is that every change row shows the rendered
content it refers to -- both sides for a changed block, the block itself for
an added or removed one -- and that the change index is a compact strip, not
the dominant list of labels. Density is asserted as CSS declarations: rows
carry no fill, no full border and no nested card, only a hairline separator
and a thin inline-start accent rule.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from test_web_diff_interaction import history
from test_web_surface import sqlite_shell

from rhosocial.cms.i18n import LOCALE_COOKIE

PROJECT = Path(__file__).resolve().parent.parent
STATIC = PROJECT / "src/rhosocial/cms/adapters/web/static"

CARD_CLASSES = (
    "cms-panel",
    "cms-version-card",
    "cms-timeline-entry",
    "cms-card",
    "cms-surface",
)


def rule_bodies(sheet: str, selector: str) -> list[str]:
    """Declarations of every rule whose selector list holds ``selector``."""
    bodies: list[str] = []
    sheet = re.sub(r"/\*.*?\*/", "", sheet, flags=re.S)
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", sheet):
        parts = [part.strip() for part in selectors.split(",")]
        if selector in parts:
            bodies.append(body)
    return bodies


def declarations(sheet: str, selector: str) -> list[str]:
    """Every declaration of ``selector``, normalised to ``property: value``."""
    found: list[str] = []
    for body in rule_bodies(sheet, selector):
        for declaration in body.split(";"):
            if declaration.strip():
                found.append(" ".join(declaration.split()))
    return found


def declarations_starting(sheet: str, selector: str, prop: str) -> list[str]:
    """Values of one property for ``selector``."""
    return [
        declaration.split(":", 1)[1].strip()
        for declaration in declarations(sheet, selector)
        if declaration.startswith(f"{prop}:")
    ]


def row_html(text: str, block_id: str) -> str:
    """One change row, from its opening tag to its closing ``li``."""
    match = re.search(
        rf'<li class="cms-diff-row[^"]*" id="change-{block_id}".*?</li>',
        text,
        re.S,
    )
    assert match is not None, block_id
    return match.group(0)


def visible_text(html: str) -> str:
    """The text a sighted reader sees: sr-only labels and tags removed."""
    stripped = re.sub(r'<span class="[^"]*sr-only[^"]*">.*?</span>', "", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", stripped)


def index_html(text: str) -> str:
    """The change index strip."""
    match = re.search(r'<nav class="cms-diff-index".*?</nav>', text, re.S)
    assert match is not None
    return match.group(0)


async def render_diff_and_timeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, locale: str = "en"
) -> tuple[str, str]:
    """Both pages of one three-version document, optionally in a locale."""
    async with sqlite_shell(tmp_path, monkeypatch) as shell:
        async with shell.client() as client:
            document_id = await history(shell, client)
            cookies = {**shell.cookies(), LOCALE_COOKIE: locale}
            diff = await client.get(
                f"{shell.base}/edit/{document_id}/versions/diff?from_version=1&to_version=2",
                cookies=cookies,
            )
            timeline = await client.get(
                f"{shell.base}/edit/{document_id}/versions",
                cookies=cookies,
            )

    assert diff.status_code == 200
    assert timeline.status_code == 200
    return str(diff.text), str(timeline.text)


class TestRowsShowContent:
    """A row is content under a one-line meta, never a badge and a block id."""

    async def test_a_changed_row_shows_both_sides_and_the_word_diff(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        diff, _ = await render_diff_and_timeline(tmp_path, monkeypatch)
        row = row_html(diff, "b1")

        # Both rendered sides are in the row, and so is the server word diff.
        assert 'data-inline-diff="before"' in row
        assert 'data-inline-diff="after"' in row
        assert "<p>One</p>" in row, row
        assert "<p>One edited</p>" in row, row
        assert "cms-diff-words" in row
        assert "data-diff-word" in row
        # The merged word line carries the server marks: "One" is kept and
        # " edited" is the inserted run. The kind word is only an sr-only label.
        assert "cms-diff-keep" in row and "cms-diff-ins" in row
        assert 'class="cms-diff-marker cms-diff-marker-changed sr-only"' in row
        assert "Changed" not in visible_text(row)
        assert "Before" in row and "After" in row

    async def test_an_added_row_shows_its_rendered_content(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        diff, _ = await render_diff_and_timeline(tmp_path, monkeypatch)
        row = row_html(diff, "b4")

        assert "Changed" not in visible_text(row)
        assert "Added" not in visible_text(row)
        assert 'class="cms-diff-marker cms-diff-marker-added sr-only"' in row
        assert "<p>Four</p>" in row, row
        # One-sided rows keep the block rendering with no empty counterpart.
        assert "Before" not in row
        assert "<p>One" not in row

    async def test_a_removed_row_shows_the_removed_content(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        diff, _ = await render_diff_and_timeline(tmp_path, monkeypatch)
        row = row_html(diff, "b3")

        assert "Removed" not in visible_text(row)
        assert 'class="cms-diff-marker cms-diff-marker-removed sr-only"' in row
        assert "<p>Three</p>" in row, row
        assert "After" not in row

    async def test_the_inline_view_is_the_default_and_keeps_the_panes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        diff, _ = await render_diff_and_timeline(tmp_path, monkeypatch)
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        assert 'data-diff-view="inline"' in diff
        # Both views are stated, not left to defaults: the inline view keeps
        # one column and the merged word line, side by side opens two columns
        # and drops that line. Declarations, not just selector text, so a
        # state with no effect would fail here.
        assert declarations_starting(
            sheet, '[data-diff-view="inline"] .cms-diff-panes', "grid-template-columns"
        ) == ["minmax(0, 1fr)"]
        assert declarations_starting(
            sheet, '[data-diff-view="inline"] .cms-diff-word-diff', "display"
        ) == ["block"]
        assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in declarations(
            sheet, '[data-diff-view="side-by-side"] .cms-diff-panes'
        )
        assert declarations_starting(
            sheet, '[data-diff-view="side-by-side"] .cms-diff-word-diff', "display"
        ) == ["none"]


class TestCompactIndex:
    """The jump list is a compact sticky strip of numbered type chips."""

    async def test_the_index_is_a_single_chip_strip(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        diff, _ = await render_diff_and_timeline(tmp_path, monkeypatch)
        index = index_html(diff)

        assert "data-diff-index" in index
        assert "cms-diff-index-list" in index
        assert diff.count('class="cms-diff-index"') == 1
        # No heading: the strip is secondary navigation.
        assert "<h2" not in index
        assert "cms-diff-jump-title" not in index
        assert re.findall(r'data-diff-jump="(\d+)"', index) == ["1", "2", "3"]
        assert index.count("cms-diff-chip") >= 3
        # A chip carries a number and the block type only.
        chips = re.findall(r'<a class="cms-diff-chip[^"]*".*?</a>', index, re.S)
        assert len(chips) == 3
        for chip in chips:
            inner = re.sub(r"<[^>]+>", "", chip)
            assert re.sub(r"\s+", " ", inner).strip() in {
                "1 Paragraph",
                "2 Paragraph",
                "3 Paragraph",
            }, inner
        # Rows come after the strip: content first.
        assert diff.index('class="cms-diff-index"') < diff.index("data-diff-list")

    async def test_the_index_styles_make_it_compact_and_sticky(self) -> None:
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        assert declarations_starting(sheet, ".cms-diff-index", "position") == ["sticky"]
        assert declarations_starting(sheet, ".cms-diff-index", "overflow-x") == ["auto"]
        assert "display: flex" in declarations(sheet, ".cms-diff-index-list")
        # The chips are separated by hairlines, not boxed cards: the rows list
        # itself has no gap, so one separator per row remains.
        assert "gap: 0" in declarations(sheet, ".cms-diff")

    def test_the_chips_keep_numbers_without_kind_colours(self) -> None:
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        # The strip is navigation. A kind-coloured number would repeat the row
        # hierarchy as a legend, so the numbers stay neutral.
        for selector in (
            ".cms-diff-chip-added .cms-diff-chip-number",
            ".cms-diff-chip-removed .cms-diff-chip-number",
        ):
            assert declarations_starting(sheet, selector, "color") == [], selector
        assert declarations_starting(sheet, ".cms-diff-chip-number", "color") == ["var(--muted)"]

    async def test_rows_carry_no_card_class(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        diff, _ = await render_diff_and_timeline(tmp_path, monkeypatch)
        rows = re.findall(r'<li class="([^"]*)" id="change-[^"]*" data-diff-change', diff)

        assert len(rows) == 3
        for classes in rows:
            names = classes.split()
            assert "cms-diff-row" in names, classes
            for card in CARD_CLASSES:
                assert card not in names, (classes, card)


class TestDensity:
    """Density is CSS: hairlines, no fills, no nested border, small padding."""

    def test_a_row_declares_no_fill_and_no_full_border(self) -> None:
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")
        row = declarations(sheet, ".cms-diff-row")

        backgrounds = declarations_starting(sheet, ".cms-diff-row", "background")
        assert backgrounds and all(value == "none" for value in backgrounds), row
        assert declarations_starting(sheet, ".cms-diff-row", "border") == ["0"]
        assert "0" in declarations_starting(sheet, ".cms-diff-row", "border-radius")
        # One hairline between rows, and no box padding.
        assert "var(--border-width) solid var(--border)" in declarations_starting(
            sheet, ".cms-diff-row", "border-block-end"
        )
        paddings = declarations_starting(sheet, ".cms-diff-row", "padding-block") + (
            declarations_starting(sheet, ".cms-diff-row", "padding-inline")
        )
        assert paddings == ["var(--space-2)", "0"], paddings
        assert "padding: var(--space-3)" not in sheet
        assert "padding: var(--space-4)" not in sheet

    def test_a_changed_row_uses_a_thin_inline_start_accent(self) -> None:
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        assert "2px solid var(--accent, var(--border))" in declarations_starting(
            sheet, ".cms-diff-row.cms-diff-changed", "border-inline-start"
        )
        # An addition is quieter than a change: a 1px ok rule and air above and
        # below, not a badge.
        assert "1px solid var(--ok)" in declarations_starting(
            sheet, ".cms-diff-row.cms-diff-added", "border-inline-start"
        )
        assert "2px solid var(--danger)" in declarations_starting(
            sheet, ".cms-diff-row.cms-diff-removed", "border-inline-start"
        )
        # Changed and added rows breathe; removed and context are tighter.
        assert declarations_starting(sheet, ".cms-diff-row.cms-diff-changed", "padding-block") == [
            "var(--space-3)"
        ]
        assert declarations_starting(sheet, ".cms-diff-row.cms-diff-added", "padding-block") == [
            "var(--space-3)"
        ]
        assert declarations_starting(sheet, ".cms-diff-row.cms-diff-removed", "padding-block") == [
            "var(--space-2)"
        ]

    def test_panes_and_word_diff_are_bare_text(self) -> None:
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        # The panes are no cards: the shared reset applies to all side wrappers.
        for selector in (".cms-diff-side", ".cms-diff-before", ".cms-diff-after"):
            assert declarations_starting(sheet, selector, "border") == ["0"], selector
            assert declarations_starting(sheet, selector, "background") == ["none"], selector
            assert declarations_starting(sheet, selector, "padding") == ["0"], selector
        assert declarations_starting(sheet, ".cms-diff-words", "background") == ["none"]
        assert declarations_starting(sheet, ".cms-diff-words", "border") == ["0"]
        assert declarations_starting(sheet, ".cms-diff-words", "padding") == ["0"]

    def test_a_context_gap_is_a_hairline_with_compact_bars(self) -> None:
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        # A gap is subordinate context: no rule, no fill, no card. Its count is
        # an sr-only label and its only visible affordance is the small mark.
        assert declarations_starting(sheet, ".cms-diff-gap", "background") == ["none"]
        assert declarations_starting(sheet, ".cms-diff-gap", "border") == ["0"]
        assert declarations_starting(sheet, ".cms-diff-gap-block", "background") == ["none"]
        assert declarations_starting(sheet, ".cms-diff-gap-block", "border") == ["0"]
        assert declarations_starting(sheet, ".cms-diff-gap-block", "padding-block") == [
            "var(--space-1)"
        ]
        assert declarations_starting(sheet, ".cms-diff-gap-block", "opacity") == ["0.75"]
        # The collapsed bar is small, muted text on one line, never a panel.
        for selector in (".cms-diff-gap-details > summary", ".cms-diff-gap-controls"):
            assert "0.72rem" in declarations_starting(sheet, selector, "font-size"), selector
            assert declarations_starting(sheet, selector, "padding-block") == [
                "var(--space-1)"
            ], selector
            assert declarations_starting(sheet, selector, "background") == ["none"], selector
            assert declarations_starting(sheet, selector, "border") == ["0"], selector

    def test_the_current_change_uses_a_widened_inline_start_rule(self) -> None:
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        # The current row is marked by a wider accent rule, not by a frame.
        assert declarations_starting(
            sheet, ".cms-diff-row.is-current", "border-inline-start-width"
        ) == ["4px"]
        assert declarations_starting(
            sheet, ".cms-diff-row.is-current", "border-inline-start-color"
        ) == ["var(--accent, var(--border))"]

    def test_the_timeline_cards_are_lighter(self) -> None:
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        assert declarations_starting(sheet, ".cms-version-card", "background") == ["none"]
        assert declarations_starting(sheet, ".cms-version-card", "border") == ["0"]
        assert declarations_starting(sheet, ".cms-version-card", "border-radius") == ["0"]
        assert "var(--border-width) solid var(--border)" in declarations_starting(
            sheet, ".cms-version-card", "border-block-end"
        )
        assert "var(--border-width) solid var(--border)" in declarations_starting(
            sheet, ".cms-version-compare", "border-block-start"
        )


class TestTimelineControls:
    """The selection and restore controls survive the lighter timeline."""

    async def test_the_timeline_keeps_selection_and_restore(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, timeline = await render_diff_and_timeline(tmp_path, monkeypatch)

        assert timeline.count('data-version-pick="from"') == 3
        assert timeline.count('data-version-pick="to"') == 3
        assert timeline.count("versions/restore") == 3
        assert timeline.count('name="version_id"') == 3
        assert "data-version-compare" in timeline
        assert 'data-version-select="from"' in timeline
        assert 'data-version-select="to"' in timeline
        assert "cms-version-compare" in timeline
        assert "cms-panel" not in timeline
        # One card class per version, no filled panel.
        assert timeline.count("cms-version-card") >= 3

    async def test_the_toolbar_is_still_hidden_until_the_script(self) -> None:
        assets = (STATIC / "version-diff.css").read_text(encoding="utf-8") + (
            STATIC / "version-diff.js"
        ).read_text(encoding="utf-8")
        assert ".cms-diff-toolbar[hidden]" in assets
        assert "controls.hidden = rows.length === 0" in assets


class TestRightToLeft:
    """Arabic diff rows mirror through logical properties."""

    async def test_the_arabic_diff_page_is_rtl_with_content_rows(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        diff, timeline = await render_diff_and_timeline(tmp_path, monkeypatch, locale="ar")

        assert 'lang="ar" dir="rtl"' in diff
        assert "<p>One edited</p>" in row_html(diff, "b1")
        assert 'lang="ar" dir="rtl"' in timeline
        assert "cms-diff-chip" in diff
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")
        assert "border-inline-start: 2px solid" in sheet
        assert "inset-block-start" in sheet
        for physical in ("margin-left", "margin-right", "padding-left", "padding-right"):
            assert physical not in sheet, physical


class TestNarrowScreens:
    """The side-by-side choice degrades instead of squeezing two columns."""

    def test_a_narrow_screen_stacks_the_panes(self) -> None:
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        assert "@media (max-width: 48rem)" in sheet
        narrow = sheet[sheet.index("@media (max-width: 48rem)") :]
        assert '[data-diff-view="side-by-side"] .cms-diff-panes' in narrow
        assert "grid-template-columns: minmax(0, 1fr)" in narrow
