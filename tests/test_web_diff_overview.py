# tests/test_web_diff_overview.py
"""Document order, context gaps, the glance band and the overview strip (M6).

No login flow and no browser: one document is rendered through the Web surface
on SQLite and inspected as HTML, and the domain diff is checked directly. The
contract pinned here is:

* the change rows follow the document order of the two versions instead of
  being grouped by kind;
* between two changes sit collapsed context gaps that count the unchanged
  blocks left out, and the same gap appears before the first change and after
  the last one; without the script each gap is a details that lists its blocks;
* the overview strip only appears when the diff earns it (many changes or a
  long document), and the glance band inside it is the native scrollbar's twin:
  ``clientHeight / scrollHeight`` for its height, ``scrollTop / scrollHeight``
  for its position, both measured on ``document.scrollingElement``.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_web_review import ReviewCalls
from test_web_surface import WebShell, sqlite_shell

from rhosocial.cms.domain.blocks import BlockList
from rhosocial.cms.domain.diff import BlockDiff, DiffKind
from rhosocial.cms.i18n import LOCALE_COOKIE

PROJECT = Path(__file__).resolve().parent.parent
STATIC = PROJECT / "src/rhosocial/cms/adapters/web/static"
TEMPLATES = PROJECT / "src/rhosocial/cms/adapters/web/templates"

#: The pair this module pins. ``b2`` changes in the middle, ``ins`` is
#: inserted before ``b3``, ``b5`` disappears and ``b6`` is appended; the two
#: versions therefore have different lengths (5 and 6 blocks).
OLD_BLOCKS: tuple[tuple[str, str], ...] = (
    ("b1", "One"),
    ("b2", "Two"),
    ("b3", "Three"),
    ("b4", "Four"),
    ("b5", "Five"),
)
NEW_BLOCKS: tuple[tuple[str, str], ...] = (
    ("b1", "One"),
    ("b2", "Two edited"),
    ("ins", "Inserted"),
    ("b3", "Three"),
    ("b4", "Four"),
    ("b6", "Six"),
)

#: Document order of the changes: the target position first, then the source
#: position of a removed block. A per-kind grouping would read
#: added / changed / removed and is exactly what this list rules out.
CHANGE_ORDER: tuple[str, ...] = ("b2", "ins", "b5", "b6")

#: The gaps of that pair, keyed by the change they precede: one unchanged
#: block before ``b2`` (b1), none before ``ins``, one before ``b5`` (b3) and
#: one before ``b6`` (b4). There is no trailing gap: ``b6`` ends the target.
MIXED_GAPS: tuple[tuple[str, str], ...] = (
    ("before-1", "1"),
    ("before-3", "1"),
    ("before-4", "1"),
)

TICK = re.compile(
    r'<(?:a|span) class="cms-diff-tick cms-diff-tick-(?P<kind>[a-z-]+)"'
    r'(?P<attributes>[^>]*)style="--cms-tick-start: (?P<start>[\d.]+)%; '
    r'--cms-tick-end: (?P<end>[\d.]+)%"'
)
GAP = re.compile(r'data-diff-gap="([\w-]+)" data-diff-gap-count="(\d+)"')
BAND_MARKERS = ("// >> pure-band-math", "// << pure-band-math")


def blocks_of(pair: tuple[tuple[str, str], ...]) -> BlockList:
    """A paragraph-only snapshot from ``(id, text)`` pairs."""
    return BlockList.model_validate(
        [{"id": block_id, "type": "paragraph", "text": text} for block_id, text in pair]
    )


async def commit_pair(
    shell: WebShell,
    client: Any,
    before: tuple[tuple[str, str], ...],
    after: tuple[tuple[str, str], ...],
) -> str:
    """Two versions of one document; the second is committed over the first."""
    document = await ReviewCalls.create(
        shell,
        client,
        blocks=[{"id": block_id, "type": "paragraph", "text": text} for block_id, text in before],
    )
    document_id = document["document"]["id"]
    await ReviewCalls.commit(shell, client, document_id, list(after), expected_revision=1)
    return str(document_id)


async def mixed_pair(shell: WebShell, client: Any) -> str:
    """The document of :data:`OLD_BLOCKS` committed as version 2."""
    return await commit_pair(shell, client, OLD_BLOCKS, NEW_BLOCKS)


async def render_diff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    locale: str = "en",
) -> str:
    """The diff page of :func:`mixed_pair`, version 1 against version 2."""
    return await render_pair(tmp_path, monkeypatch, mixed_pair, locale=locale)


async def render_pair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    build: Any,
    *,
    locale: str = "en",
) -> str:
    """The diff page of one pair-builder, version 1 against version 2."""
    async with sqlite_shell(tmp_path, monkeypatch) as shell:
        async with shell.client() as client:
            document_id = await build(shell, client)
            cookies = {**shell.cookies(), LOCALE_COOKIE: locale}
            page = await client.get(
                f"{shell.base}/edit/{document_id}/versions/diff" "?from_version=1&to_version=2",
                cookies=cookies,
            )

    assert page.status_code == 200, page.text
    return str(page.text)


def minimap_html(text: str) -> str:
    """The overview aside of the rendered page."""
    match = re.search(r'<aside class="cms-diff-minimap".*?</aside>', text, re.S)
    assert match is not None
    return match.group(0)


COLUMN = re.compile(
    r'data-diff-minimap-column="(?P<name>[a-z]+)">(?P<body>.*?)</div>',
    re.S,
)


def column_html(minimap: str, name: str) -> str:
    """One minimap column (``union``, ``old`` or ``new``)."""
    for match in COLUMN.finditer(minimap):
        if match.group("name") == name:
            return match.group("body")
    raise AssertionError(name)


def ticks_of(minimap: str, column: str = "union") -> list[dict[str, Any]]:
    """Every tick of one column, in the order the template emitted it."""
    found: list[dict[str, Any]] = []
    for match in TICK.finditer(column_html(minimap, column)):
        attributes = match.group("attributes")
        jump = re.search(r'data-diff-jump="(\d+)"', attributes)
        target = re.search(r'href="#change-([\w-]+)"', attributes)
        found.append(
            {
                "kind": match.group("kind"),
                "start": float(match.group("start")),
                "end": float(match.group("end")),
                "jump": int(jump.group(1)) if jump else None,
                "target": target.group(1) if target else None,
            }
        )
    return found


def gap_rows(text: str) -> list[tuple[str, str]]:
    """The context gaps of the rendered list, as ``(key, count)``."""
    return [(key, count) for key, count in GAP.findall(text)]


def gap_html(text: str, key: str) -> str:
    """One gap row, with its nested block list, from its ``li`` to its close."""
    start = text.index(f'<li class="cms-diff-gap" data-diff-gap="{key}"')
    depth = 1
    position = start + 3
    while depth:
        open_at = text.find("<li", position)
        close_at = text.find("</li>", position)
        if close_at == -1:
            raise AssertionError(key)
        if open_at != -1 and open_at < close_at:
            depth += 1
            position = open_at + 3
        else:
            depth -= 1
            position = close_at + len("</li>")
    return text[start:position]


def row_order(text: str) -> list[tuple[str, int]]:
    """The block ids and change numbers of the rows, in page order."""
    block_ids = re.findall(r'id="change-([\w-]+)" data-diff-change="\d+"', text)
    numbers = re.findall(r'id="change-[\w-]+" data-diff-change="(\d+)"', text)
    return [(block_id, int(number)) for block_id, number in zip(block_ids, numbers, strict=True)]


class TestDocumentOrder:
    """Changes are read top-to-bottom in document order, not by kind."""

    def test_the_service_orders_changes_by_document_position(self) -> None:
        diff = BlockDiff.between(blocks_of(OLD_BLOCKS), blocks_of(NEW_BLOCKS))

        assert tuple(change.block_id for change in diff.changes) == CHANGE_ORDER
        assert tuple(change.kind for change in diff.changes) == (
            DiffKind.CHANGED,
            DiffKind.ADDED,
            DiffKind.REMOVED,
            DiffKind.ADDED,
        )
        # A kind grouping would have put both additions first.
        assert diff.changes[0].block_id == "b2"
        assert diff.changes[0].after_index == 1
        assert diff.changes[1].after_index == 2

    async def test_the_rows_keep_the_document_order(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await render_diff(tmp_path, monkeypatch)
        found = row_order(text)

        assert [block_id for block_id, _ in found] == list(CHANGE_ORDER)
        assert [number for _, number in found] == [1, 2, 3, 4]
        # The middle change (b2) comes before the earlier insertion (ins),
        # which is the ordering a per-kind grouping gets wrong.
        assert text.index('id="change-b2"') < text.index('id="change-ins"')

    async def test_the_chip_strip_and_the_overview_share_the_order(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await render_diff(tmp_path, monkeypatch)

        index = re.search(r'<nav class="cms-diff-index".*?</nav>', text, re.S)
        assert index is not None
        strip = index.group(0)
        chip_ids = re.findall(r'href="#change-([\w-]+)" data-diff-jump="\d+"', strip)
        chip_numbers = re.findall(r'href="#change-[\w-]+" data-diff-jump="(\d+)"', strip)
        assert chip_ids == list(CHANGE_ORDER)
        assert chip_numbers == ["1", "2", "3", "4"]

        changed_ticks = sorted(
            (tick for tick in ticks_of(minimap_html(text)) if tick["jump"]),
            key=lambda tick: tick["jump"],
        )
        assert [(tick["jump"], tick["target"]) for tick in changed_ticks] == [
            (1, "b2"),
            (2, "ins"),
            (3, "b5"),
            (4, "b6"),
        ]
        # The rows, the chips and the ticks share one numbering, so the prev /
        # next counter and a minimap click always mean the same change.
        assert {tick["target"]: tick["jump"] for tick in changed_ticks} == dict(row_order(text))


class TestContextGaps:
    """Gaps count the unchanged blocks and sit between the changes."""

    async def test_the_gaps_count_the_blocks_between_changes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await render_diff(tmp_path, monkeypatch)

        assert gap_rows(text) == list(MIXED_GAPS)
        # The gaps tile the target: b1, b3 and b4 are the three unchanged
        # blocks of the newer version, each in exactly one gap.
        assert sum(int(count) for _, count in gap_rows(text)) == 3
        assert "One" in gap_html(text, "before-1")
        assert "Three" in gap_html(text, "before-3")
        assert "Four" in gap_html(text, "before-4")

    async def test_a_gap_precedes_the_first_change_and_follows_the_last(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = tuple((f"b{index}", f"Block {index}") for index in range(1, 7))
        after = (
            ("b1", "Block 1"),
            ("b2", "Block 2"),
            ("b3", "Block 3 edited"),
            ("b4", "Block 4"),
            ("b5", "Block 5"),
            ("b6", "Block 6"),
        )
        text = await render_pair(
            tmp_path,
            monkeypatch,
            lambda shell, client: commit_pair(shell, client, before, after),
        )

        # The single change in the middle leaves two blocks above it and three
        # below it: the reader sees how far the change is from both ends.
        assert gap_rows(text) == [("before-1", "2"), ("after", "3")]
        assert "Block 1" in gap_html(text, "before-1")
        assert "Block 6" in gap_html(text, "after")

    async def test_the_gaps_replace_the_trailing_unchanged_section(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await render_diff(tmp_path, monkeypatch)

        # The old "unchanged blocks (N)" list is gone: its blocks live in the
        # gaps, in document order.
        assert "data-diff-unchanged" not in text
        assert "cms-diff-unchanged" not in text
        assert text.index('data-diff-gap="before-1"') < text.index('id="change-b2"')
        assert text.index('id="change-ins"') < text.index('data-diff-gap="before-3"')
        assert text.index('data-diff-gap="before-3"') < text.index('id="change-b5"')
        assert text.index('id="change-b5"') < text.index('data-diff-gap="before-4"')
        assert text.index('data-diff-gap="before-4"') < text.index('id="change-b6"')

    async def test_without_the_script_a_gap_is_a_closed_details_of_blocks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await render_diff(tmp_path, monkeypatch)
        gap = gap_html(text, "before-1")

        # The no-JS reading: a plain details, closed, listing the blocks.
        assert "<details" in gap
        assert "data-diff-gap-details" in gap
        assert " open" not in gap.split("</summary>")[0]
        assert "data-diff-gap-blocks" in gap
        assert "cms-diff-gap-block" in gap
        assert "<p>One</p>" in gap
        # The script's affordance is rendered but hidden: without it the
        # details above is what the reader gets.
        assert "data-diff-gap-controls" in gap
        assert re.search(r"data-diff-gap-controls hidden", gap)

    async def test_a_gap_carries_the_count_and_both_directions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await render_diff(tmp_path, monkeypatch)
        gap = gap_html(text, "before-3")

        # The count is an sr-only label; the visible bar is a small mark and a
        # number, never the sentence "Unchanged blocks".
        assert 'class="sr-only">Unchanged blocks (1)</span>' in gap
        assert 'data-gap-template="%(count)s"' in gap
        assert 'data-gap-label-template="Unchanged blocks (%(count)s)"' in gap
        summary = gap.split("</summary>")[0]
        visible = re.sub(r'<span class="[^"]*sr-only[^"]*">.*?</span>', "", summary, flags=re.S)
        assert "Unchanged" not in re.sub(r"<[^>]+>", "", visible)
        for hook in ("data-diff-gap-up", "data-diff-gap-down", "data-diff-gap-all"):
            assert hook in gap, hook
        # Real buttons: keyboard operable by default, no preventDefault dance.
        buttons = re.findall(r"<button[^>]*>", gap)
        assert len(buttons) == 3
        assert all('type="button"' in button for button in buttons), buttons
        assert "Expand up" in gap and "Expand down" in gap and "Show all" in gap


class TestUnionLengthModel:
    """One tick per block of the union, placed by each version's length."""

    async def test_every_block_of_both_versions_has_a_tick(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ticks = ticks_of(minimap_html(await render_diff(tmp_path, monkeypatch)))

        # |old| = 5, |new| = 6, four blocks are shared: seven ticks, no more.
        assert len(ticks) == 7
        assert [tick["kind"] for tick in ticks] == [
            "same",  # b1
            "changed",  # b2
            "added",  # ins
            "same",  # b3
            "same",  # b4
            "added",  # b6
            "removed",  # b5, emitted after the target's own blocks
        ]
        assert [tick["target"] for tick in ticks] == [
            None,
            "b2",
            "ins",
            None,
            None,
            "b6",
            "b5",
        ]

    async def test_a_length_only_in_one_version_still_has_a_tick(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ticks = ticks_of(minimap_html(await render_diff(tmp_path, monkeypatch)))

        added = next(tick for tick in ticks if tick["target"] == "ins")
        removed = next(tick for tick in ticks if tick["target"] == "b5")
        # Inserted before b3: it exists only in the target and is drawn there.
        assert added["start"] == pytest.approx(2 / 6 * 100, abs=0.01)
        assert added["end"] == pytest.approx(3 / 6 * 100, abs=0.01)
        # Removed after b4: it exists only in the source and is drawn there.
        assert removed["start"] == pytest.approx(4 / 5 * 100, abs=0.01)
        assert removed["end"] == pytest.approx(5 / 5 * 100, abs=0.01)

    async def test_a_changed_block_spans_its_old_and_new_positions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ticks = ticks_of(minimap_html(await render_diff(tmp_path, monkeypatch)))

        changed = next(tick for tick in ticks if tick["target"] == "b2")
        # Old index 1 of 5, new index 1 of 6: the union of both spans, which
        # is how the strip represents two versions of unequal length.
        assert changed["start"] == pytest.approx(1 / 6 * 100, abs=0.01)
        assert changed["end"] == pytest.approx(2 / 5 * 100, abs=0.01)

        same = next(tick for tick in ticks if tick["kind"] == "same")
        assert same["start"] == pytest.approx(0.0, abs=0.01)
        assert same["end"] == pytest.approx(1 / 5 * 100, abs=0.01)

    async def test_every_tick_stays_inside_the_strip(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ticks = ticks_of(minimap_html(await render_diff(tmp_path, monkeypatch)))

        for tick in ticks:
            assert 0.0 <= tick["start"] < tick["end"] <= 100.0, tick

    async def test_the_band_is_empty_until_the_script_measures_the_scroller(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        minimap = minimap_html(await render_diff(tmp_path, monkeypatch))

        assert "data-diff-minimap-track" in minimap
        assert "data-diff-minimap-viewport" in minimap
        assert "data-diff-minimap-grip" in minimap
        # The band has no server position: the script owns it, and the
        # stylesheet only shows it once the strip is marked ready.
        assert "data-diff-ready" not in minimap
        assert "--cms-viewport-start" not in minimap


class TestTwoColumnOverview:
    """Side-by-side gives the minimap two aligned series and one shared band."""

    async def test_the_old_and_new_series_each_use_their_own_length(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        minimap = minimap_html(await render_diff(tmp_path, monkeypatch))
        old = ticks_of(minimap, "old")
        new = ticks_of(minimap, "new")
        union = ticks_of(minimap, "union")

        assert len(old) == 5
        assert len(new) == 6
        assert len(union) == 7
        # A removed block appears only in the source column; an inserted one
        # only in the target column.
        assert [tick["target"] for tick in old if tick["target"]] == ["b2", "b5"]
        assert [tick["target"] for tick in new if tick["target"]] == ["b2", "ins", "b6"]
        # A change that exists on both sides is emphasised in both columns.
        old_changed = next(tick for tick in old if tick["target"] == "b2")
        new_changed = next(tick for tick in new if tick["target"] == "b2")
        assert old_changed["kind"] == "changed"
        assert new_changed["kind"] == "changed"
        assert old_changed["jump"] == new_changed["jump"] == 1
        # Each series is scaled by its own block count: 1/5 and 1/6.
        assert old_changed["start"] == pytest.approx(1 / 5 * 100, abs=0.01)
        assert old_changed["end"] == pytest.approx(2 / 5 * 100, abs=0.01)
        assert new_changed["start"] == pytest.approx(1 / 6 * 100, abs=0.01)
        assert new_changed["end"] == pytest.approx(2 / 6 * 100, abs=0.01)
        for tick in (*old, *new):
            assert 0.0 <= tick["start"] < tick["end"] <= 100.0, tick

    async def test_one_shared_band_spans_both_columns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        minimap = minimap_html(await render_diff(tmp_path, monkeypatch))

        assert minimap.count("data-diff-minimap-viewport") == 1
        track = minimap.index("data-diff-minimap-track")
        columns = minimap.index("cms-diff-minimap-columns")
        viewport = minimap.index("data-diff-minimap-viewport")
        assert track < columns < viewport
        # The columns share one geometry; the viewport is not nested in a
        # column, so one band covers the two series.
        for name in ("union", "old", "new"):
            assert column_html(minimap, name)

    async def test_the_shell_carries_the_view_that_switches_the_series(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await render_diff(tmp_path, monkeypatch)
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        assert '<div class="cms-diff-shell" data-diff-view="inline">' in text
        # The panes and the overview read the same state, set on the shell too.
        assert 'shell.setAttribute(VIEW_ATTRIBUTE, nextView)' in script
        assert re.search(
            r'\[data-diff-view="side-by-side"\] \.cms-diff-minimap-columns\s*\{'
            r'[^}]*grid-template-columns: repeat\(2, minmax\(0, 1fr\)\)',
            sheet,
            re.S,
        )
        assert re.search(
            r'\[data-diff-view="side-by-side"\] \.cms-diff-minimap-column-union\s*\{'
            r"[^}]*display: none",
            sheet,
            re.S,
        )
        for column in ("old", "new"):
            assert re.search(
                rf'\[data-diff-view="side-by-side"\] \.cms-diff-minimap-column-{column}',
                sheet,
            )
        assert re.search(
            r'\[data-diff-view="side-by-side"\] \.cms-diff-minimap-column-old,'
            r'\s*\[data-diff-view="side-by-side"\] \.cms-diff-minimap-column-new\s*\{'
            r"[^}]*display: block",
            sheet,
            re.S,
        )

    async def test_arabic_rtl_puts_the_old_column_at_the_inline_start(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await render_diff(tmp_path, monkeypatch, locale="ar")

        assert 'lang="ar" dir="rtl"' in text
        minimap = minimap_html(text)
        # DOM order is inline-start first; the grid lays columns out in the
        # inline direction, so in RTL the old column is the right-hand one.
        assert minimap.index('data-diff-minimap-column="old"') < minimap.index(
            'data-diff-minimap-column="new"'
        )
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")
        assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in sheet
        for physical in ("margin-left", "margin-right", "padding-left", "padding-right"):
            assert physical not in sheet, physical


class TestOverviewThreshold:
    """The strip only appears when the diff earns its column."""

    async def test_a_small_diff_carries_the_strip_but_hides_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = (("b1", "One"), ("b2", "Two"), ("b3", "Three"), ("b4", "Four"), ("b5", "Five"))
        after = (
            ("b1", "One edited"),
            ("b2", "Two"),
            ("b3", "Three edited"),
            ("b4", "Four"),
            ("b5", "Five"),
        )
        text = await render_pair(
            tmp_path,
            monkeypatch,
            lambda shell, client: commit_pair(shell, client, before, after),
        )

        # Two changes in five blocks: the diff fits on one screen, and the
        # strip would only take space from the rows.
        assert re.findall(r'data-diff-change="(\d+)"', text) == ["1", "2"]
        assert re.search(
            r'<aside class="cms-diff-minimap" data-diff-minimap ' r'data-diff-overview="small"',
            text,
        )
        assert 'data-diff-overview="rich"' not in text

    async def test_a_large_diff_marks_the_strip_rich(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = tuple((f"b{index}", f"Paragraph {index}") for index in range(1, 31))
        edited = {2, 5, 9, 13, 17, 21, 25, 29}
        after = tuple(
            (block_id, text + " edited") if index in edited else (block_id, text)
            for index, (block_id, text) in enumerate(before, start=1)
        )
        text = await render_pair(
            tmp_path,
            monkeypatch,
            lambda shell, client: commit_pair(shell, client, before, after),
        )

        # Eight changes in thirty blocks: the reader cannot hold the diff in
        # one screen, so the strip earns its column from the server already.
        assert len(re.findall(r'data-diff-change="(\d+)"', text)) == 8
        assert 'data-diff-overview="rich"' in text
        assert 'data-diff-overview="small"' not in text

    async def test_the_script_promotes_a_short_diff_once_expansion_grows_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")

        # The server decides from counts; the reader's expansion can promote a
        # short diff when the page becomes much taller than one screen.
        assert 'minimap.setAttribute(OVERVIEW_ATTRIBUTE, "rich")' in script
        assert "scroller.scrollHeight > scroller.clientHeight * OVERVIEW_TALL" in script
        # The promotion runs after a gap opens and on every follow-up pass.
        expand = re.search(r"const expand = \(mutate\) => \{(.*?)\n      \};", script, re.S)
        assert expand is not None
        assert "promoteBand()" in expand.group(1)
        assert re.search(r"const follow = \(\) => \{.*?promoteBand\(\)", script, re.S)


class TestGlanceBand:
    """The band is the native scrollbar's twin, computed from the scroller."""

    def test_the_pure_computation_matches_the_scrollbar(self) -> None:
        node = shutil.which("node")
        if node is None:
            pytest.skip("node is not installed")
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")
        start = script.index(BAND_MARKERS[0]) + len(BAND_MARKERS[0])
        source = script[start : script.index(BAND_MARKERS[1])]

        cases = [
            # (clientHeight, scrollHeight, scrollTop, minBandPercent)
            (800, 800, 0, 0),  # everything fits
            (800, 1600, 0, 0),  # two screens: half the strip, at the top
            (800, 1600, 800, 0),  # scrolled to the end: the band ends the strip
            (800, 1600, 99999, 0),  # over-scrolled input clamps
            (800, 1600, -50, 0),  # negative input clamps
            (800, 1600, 400, 0),  # half way down
            (800, 16000, 0, 10),  # the minimum band keeps it grabbable
            (800, 16000, 15200, 10),  # the minimum band still ends the strip
            (0, 1600, 0, 0),  # no viewport yet
            (800, 0, 0, 0),  # no content yet
        ]
        program = (
            source
            + "\nconst cases = "
            + json.dumps(cases)
            + ";\n"
            + "console.log(JSON.stringify(cases.map((item) => "
            + "glanceBand(item[0], item[1], item[2], item[3]))));\n"
        )
        result = subprocess.run([node, "-e", program], capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        bands = json.loads(result.stdout)

        expected = [
            (0, 100, True),
            (0, 50, False),
            (50, 50, False),
            (50, 50, False),
            (0, 50, False),
            (25, 50, False),
            (0, 10, False),
            (90, 10, False),
            (0, 100, True),
            (0, 100, True),
        ]
        for band, (want_start, want_size, want_fits) in zip(bands, expected, strict=True):
            assert band["fits"] is want_fits, band
            assert band["start"] == pytest.approx(want_start, abs=1e-9), band
            assert band["size"] == pytest.approx(want_size, abs=1e-9), band
            assert band["start"] + band["size"] <= 100, band

    def test_the_script_measures_the_document_scroller(self) -> None:
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")

        assert "document.scrollingElement" in script
        for measure in ("scroller.clientHeight", "scroller.scrollHeight", "scroller.scrollTop"):
            assert measure in script, measure
        # The window's inner height is not the reading surface: the scroller's
        # clientHeight is.
        assert "innerHeight" not in script
        # Percentages land on the stylesheet's own custom properties.
        assert 'viewport.style.setProperty("--cms-viewport-start"' in script
        assert 'viewport.style.setProperty("--cms-viewport-size"' in script

    def test_the_band_is_recomputed_from_every_source_of_change(self) -> None:
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")

        # Native scroll, window resize, container/content resize and row
        # toggles all land in the same follow-up pass.
        assert 'window.addEventListener("scroll", follow, { passive: true })' in script
        assert 'window.addEventListener("resize", () => {' in script
        assert "new window.ResizeObserver(() => {" in script
        assert "observer.observe(list)" in script
        assert 'list.addEventListener("toggle", follow, true)' in script
        # A gap step recomputes too, and keeps the bottom edge still.
        assert "window.scrollBy(0, after - before)" in script
        assert "syncBand()" in script

    def test_dragging_is_disabled_when_the_content_fits(self) -> None:
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        # The band fills the strip when nothing scrolls, and the drag says so.
        assert 'minimap.toggleAttribute("data-diff-static", band.fits)' in script
        assert 'minimap.hasAttribute("data-diff-static")' in script
        assert re.search(
            r"\.cms-diff-minimap\[data-diff-static\] \.cms-diff-minimap-grip\s*\{[^}]*"
            r"display: none;",
            sheet,
            re.S,
        )

    def test_dragging_scrolls_the_page_so_the_native_bar_follows(self) -> None:
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")

        drag = re.search(r"const dropTo = \(clientY\) => \{(.*?)\n    \};", script, re.S)
        assert drag is not None
        # Same state, two views: the drag moves the one native scroll offset.
        assert "window.scrollTo({ top:" in drag.group(1)
        # ... and the native scroll (and every other source) feeds it back.
        assert "follow()" in drag.group(1)


class TestMatchModel:
    """The diff search counts each row once, by the side(s) that matched."""

    MARKERS = ("// >> pure-match-math", "// << pure-match-math")

    def test_the_pure_computation_is_literal_case_insensitive_and_side_aware(self) -> None:
        node = shutil.which("node")
        if node is None:
            pytest.skip("node is not installed")
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")
        start = script.index(self.MARKERS[0]) + len(self.MARKERS[0])
        source = script[start : script.index(self.MARKERS[1])]

        cases = {
            "queries": ["  Foo   BAR  ", "   ", "EDITED"],
            "texts": ["A\n\nB", "  x  "],
            # (before matched, after matched) for: changed both, changed only
            # newer, changed only older, changed neither, added, removed.
            "hits": [
                [True, True],
                [False, True],
                [True, False],
                [False, False],
                [False, True],
                [True, False],
            ],
            "needles": ["a.b", "edit", "EDITED"],
        }
        program = (
            source
            + "\nconst cases = "
            + json.dumps(cases)
            + ";\n"
            + 'const literal = (needle) => "axb".includes(normaliseQuery(needle));\n'
            + 'const found = (needle) => "the edited text".includes(normaliseQuery(needle));\n'
            + "console.log(JSON.stringify({\n"
            + "  queries: cases.queries.map((value) => normaliseQuery(value)),\n"
            + "  texts: cases.texts.map((value) => normaliseText(value)),\n"
            + "  hits: cases.hits.map((pair) => classifyHit(pair[0], pair[1])),\n"
            + "  literal: cases.needles.map(literal),\n"
            + "  found: cases.needles.map(found),\n"
            + "}));\n"
        )
        result = subprocess.run([node, "-e", program], capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        found = json.loads(result.stdout)

        # Trimmed and whitespace-collapsed, so a phrase that wraps a line hits.
        assert found["queries"] == ["foo bar", "", "edited"]
        assert found["texts"] == ["a b", " x "]
        # A row is one hit: both sides is "both", one side is "new" or "old",
        # no side is no hit at all.
        assert found["hits"] == ["both", "new", "old", None, "new", "old"]
        # Literal substring: a dot is a dot, never a wildcard.
        assert found["literal"] == [False, False, False]
        assert found["found"] == [False, True, True]

    async def test_the_script_reads_the_rendered_sides_and_counts_them(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")
        text = await render_diff(tmp_path, monkeypatch)

        # The counting reads the rendered panes, not the markup or a regex.
        assert 'sideText(row, ".cms-diff-before")' in script
        assert 'sideText(row, ".cms-diff-after")' in script
        assert "textOf(pane)" in script
        assert 'normaliseQuery(query ? query.value : "")' in script
        assert "before.includes(needle)" in script
        assert "after.includes(needle)" in script
        assert "counts[hit] += 1" in script
        # Both sides are rendered wherever both exist; a one-sided row renders
        # exactly the side it has.
        changed = re.search(r'id="change-b2".*?</details>', text, re.S)
        assert changed is not None
        assert "cms-diff-before" in changed.group(0) and "cms-diff-after" in changed.group(0)
        added = re.search(r'id="change-b6".*?</details>', text, re.S)
        assert added is not None
        assert "cms-diff-after" in added.group(0) and "cms-diff-before" not in added.group(0)
        removed = re.search(r'id="change-b5".*?</details>', text, re.S)
        assert removed is not None
        assert "cms-diff-before" in removed.group(0) and "cms-diff-after" not in removed.group(0)


class TestOverviewStylesheet:
    """The strip is shown only where pointing is precise and the diff is long."""

    def sheet(self) -> str:
        return (STATIC / "version-diff.css").read_text(encoding="utf-8")

    def test_the_strip_needs_the_reveal_rule_and_the_pointer_rule(self) -> None:
        sheet = re.sub(r"/\*.*?\*/", "", self.sheet(), flags=re.S)

        hidden = re.search(r"\.cms-diff-minimap\s*\{([^}]*)\}", sheet)
        assert hidden is not None
        assert "display: none" in hidden.group(1)
        wide = re.search(
            r"@media \(min-width: (\d+)px\) and \(pointer: fine\)\s*\{([^}]*)\}",
            sheet,
            re.S,
        )
        assert wide is not None
        assert int(wide.group(1)) == 1100
        assert '.cms-diff-minimap[data-diff-overview="rich"]' in wide.group(2)
        assert "display: block" in wide.group(2)
        coarse = re.search(r"@media \(pointer: coarse\)\s*\{([^}]*)\}", sheet, re.S)
        assert coarse is not None
        assert '.cms-diff-minimap[data-diff-overview="rich"]' in coarse.group(1)
        assert "display: none" in coarse.group(1)
        # A short viewport (a landscape phone, a squat window) hides it too.
        short = re.search(r"@media \(max-height: (\d+)px\)\s*\{([^}]*)\}", sheet, re.S)
        assert short is not None
        assert int(short.group(1)) == 600
        assert '.cms-diff-minimap[data-diff-overview="rich"]' in short.group(2)
        assert "display: none" in short.group(2)

    def test_the_strip_is_a_narrow_sticky_column_without_physical_sides(self) -> None:
        sheet = self.sheet()

        assert re.search(r"inline-size: 2\.75rem", sheet)
        assert "position: sticky" in sheet
        assert "inset-block-start" in sheet
        assert "block-size: 70vh" in sheet
        for physical in ("left:", "right:", "margin-left", "margin-right"):
            assert physical not in sheet, physical
        # A tick is a hairline, not a card.
        assert re.search(r"\.cms-diff-tick\s*\{[^}]*border: 0;", sheet, re.S)
        assert re.search(r"\.cms-diff-tick\s*\{[^}]*padding: 0;", sheet, re.S)
        # The band takes no pointer input (the ticks under it stay clickable);
        # only the grip on its edge is dragged.
        assert re.search(r"\.cms-diff-minimap-viewport\s*\{[^}]*pointer-events: none;", sheet, re.S)
        assert re.search(r"\.cms-diff-minimap-grip\s*\{[^}]*pointer-events: auto;", sheet, re.S)
        # An unchanged tick is decorative: it must not intercept a click aimed
        # at the change tick underneath it.
        assert re.search(r"\.cms-diff-tick-same\s*\{[^}]*pointer-events: none;", sheet, re.S)

    def test_the_band_uses_the_computed_percentages(self) -> None:
        sheet = self.sheet()

        assert "inset-block-start: var(--cms-viewport-start, 0%)" in sheet
        assert "block-size: var(--cms-viewport-size, 100%)" in sheet

    def test_nothing_suppresses_the_native_scrollbar(self) -> None:
        sheet = self.sheet()

        # The page keeps its own scrolling: the strip is a second view of the
        # same scroll offset, never a replacement for the scrollbar. The chip
        # strip may scroll inline with a thin bar of its own; the page's bar
        # is never hidden, narrowed away or re-painted.
        for forbidden in (
            "overflow: hidden",
            "overflow-x: hidden",
            "overflow-y: hidden",
            "scrollbar-width: none",
            "::-webkit-scrollbar",
            "position: fixed",
        ):
            assert forbidden not in sheet, forbidden

    def test_the_script_never_locks_or_hides_the_scroll_container(self) -> None:
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")

        # No overflow juggling, no scrollbar hiding, no scroll hijack: the
        # only scroll call is the drag's window.scrollTo.
        assert "overflow" not in script
        assert "scrollbarWidth" not in script
        assert 'addEventListener("wheel"' in script
        assert "passive: true" in script
        # Home / End are the diff's own shortcuts now; Space and the page keys
        # keep scrolling the page themselves.
        keys = re.search(
            r'\} else if \(\[" ", "PageDown", "PageUp"\]\.includes'
            r"\(event\.key\)\) \{(.*?)\n      \}",
            script,
            re.S,
        )
        assert keys is not None
        assert "preventDefault" not in keys.group(1)

    def test_the_script_owns_the_band_and_reads_the_server_ticks(self) -> None:
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")
        template = (TEMPLATES / "version_diff.html").read_text(encoding="utf-8")

        for hook in (
            "data-diff-minimap",
            "data-diff-minimap-track",
            "data-diff-minimap-viewport",
            "data-diff-minimap-grip",
            "data-diff-overview",
        ):
            assert hook in script, hook
        # Pointer events serve mouse and pen alike; a coarse pointer never
        # reaches the strip because the stylesheet keeps it hidden.
        for event in ("pointerdown", "pointermove", "pointerup", "pointercancel"):
            assert event in script, event
        # The band takes no pointer input (the ticks under it stay clickable);
        # the grip on its edge is what is dragged.
        assert re.search(r'grip\.addEventListener\("pointerdown"', script)
        assert "grip.setPointerCapture" in script
        assert "requestAnimationFrame" in script
        # The band drives the counter, and so do the ticks and the buttons.
        assert "currentRow" in script
        assert re.search(r"jumps\.forEach", script)
        # Both strips carry the same jump hook, and the script collects every
        # one of them instead of scoping to a single strip.
        assert template.count("data-diff-jump=") >= 2
        assert 'document.querySelectorAll("[data-diff-jump]")' in script
        assert "data-diff-ready" in script


class TestOverviewTranslations:
    """The strip has one label, translated, and the page mirrors in Arabic."""

    async def test_the_arabic_page_is_rtl_with_translated_labels(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await render_diff(tmp_path, monkeypatch, locale="ar")

        assert 'lang="ar" dir="rtl"' in text
        # The gap controls are translated too, not glyphs in a Latin order.
        assert "توسيع لأعلى" in text
        assert "توسيع لأسفل" in text
        assert "عرض الكل" in text
        assert "الكتل غير المتغيرة" in text

    async def test_the_minimap_is_hidden_from_assistive_technology(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await render_diff(tmp_path, monkeypatch)

        minimap = minimap_html(text)
        opening = minimap.split(">", 1)[0]
        assert 'aria-hidden="true"' in opening
        assert "aria-label" not in opening
