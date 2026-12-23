# tests/test_web_diff_interaction.py
"""Static checks of the multi-version comparison interaction (M6).

No login flow and no browser: the two pages are rendered through the Web
surface on SQLite and inspected as HTML. The checks pin the progressive
enhancement contract -- the no-JS timeline form stays intact, the diff page
exposes the client-side hooks, both pages are right-to-left in Arabic, and
every new string is a key in all six catalogues and the pot.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from test_i18n import PLACEHOLDER, Catalogue
from test_web_review import ReviewCalls
from test_web_surface import WebShell, sqlite_shell

from rhosocial.cms.i18n import LOCALE_COOKIE, LOCALES_DIR, SUPPORTED_LOCALES

PROJECT = Path(__file__).resolve().parent.parent
TEMPLATES = PROJECT / "src/rhosocial/cms/adapters/web/templates"
STATIC = PROJECT / "src/rhosocial/cms/adapters/web/static"

#: The keys this milestone adds to the web catalogue.
NEW_KEYS: tuple[str, ...] = (
    "web.versions.selection_hint",
    "web.diff.view",
    "web.diff.view_inline",
    "web.diff.view_side_by_side",
    "web.diff.navigation",
    "web.diff.previous_change",
    "web.diff.next_change",
    "web.diff.counter",
    "web.diff.jump_list",
    "web.diff.jump_to",
    "web.diff.unchanged",
    "web.diff.swap",
    "web.diff.overview",
    "web.diff.expand_up",
    "web.diff.expand_down",
    "web.diff.expand_all",
    "web.diff.search_label",
    "web.diff.search_placeholder",
    "web.diff.search_counter",
    "web.diff.search_none",
    "web.diff.search_wrap",
    "web.diff.match_previous",
    "web.diff.match_next",
    "web.diff.shortcuts_open",
    "web.diff.shortcuts_title",
    "web.diff.shortcut_first_last",
    "web.diff.shortcut_matches",
    "web.diff.shortcut_escape",
    "web.diff.shortcut_sheet",
    "web.diff.shortcuts_native_find",
    "web.diff.shortcuts_counters",
    "web.diff.shortcuts_close",
)


async def history(shell: WebShell, client: Any) -> str:
    """One document with three immutable versions and differing blocks."""
    document = await ReviewCalls.create(
        shell,
        client,
        blocks=[
            {"id": "b1", "type": "paragraph", "text": "One"},
            {"id": "b2", "type": "paragraph", "text": "Kept"},
            {"id": "b3", "type": "paragraph", "text": "Three"},
        ],
    )
    document_id = document["document"]["id"]
    await ReviewCalls.commit(
        shell,
        client,
        document_id,
        [("b1", "One edited"), ("b2", "Kept"), ("b4", "Four")],
        expected_revision=1,
    )
    await ReviewCalls.commit(
        shell,
        client,
        document_id,
        [("b1", "One edited"), ("b2", "Kept"), ("b4", "Four again")],
        expected_revision=2,
    )
    return str(document["document"]["id"])


class TestTimelineSelection:
    """Cards select a start and a target; the GET form stays the fallback."""

    async def test_every_version_card_is_selectable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await history(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{document_id}/versions", cookies=shell.cookies()
                )

        assert page.status_code == 200
        numbers = re.findall(r'data-version-card data-version-no="(\d+)"', page.text)
        assert numbers == ["3", "2", "1"]
        assert re.findall(
            r'name="from_version" value="(\d+)" data-version-pick="from"', page.text
        ) == [
            "3",
            "2",
            "1",
        ]
        assert re.findall(r'name="to_version" value="(\d+)" data-version-pick="to"', page.text) == [
            "3",
            "2",
            "1",
        ]
        # The oldest version starts the comparison and the newest is its target.
        assert re.search(r'value="1" data-version-pick="from" checked', page.text)
        assert re.search(r'value="3" data-version-pick="to" checked', page.text)

    async def test_each_card_keeps_its_restore_action(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await history(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{document_id}/versions", cookies=shell.cookies()
                )

        assert page.text.count(f'action="{shell.base}/edit/{document_id}/versions/restore"') == 3
        assert page.text.count('name="version_id"') == 3

    async def test_the_compare_form_still_works_without_javascript(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await history(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{document_id}/versions", cookies=shell.cookies()
                )
                compared = await client.get(
                    f"{shell.base}/edit/{document_id}/versions/diff" "?from_version=1&to_version=2",
                    cookies=shell.cookies(),
                )

        assert page.status_code == 200
        assert 'method="get"' in page.text
        assert f'action="{shell.base}/edit/{document_id}/versions/diff"' in page.text
        assert "data-version-compare" in page.text
        assert 'data-version-select="from"' in page.text
        assert 'data-version-select="to"' in page.text
        assert page.text.count("<option") >= 6
        assert "Show difference" in page.text
        # The GET form really is the no-JS path.
        assert compared.status_code == 200
        heading = re.search(r"<h1>(.*?)</h1>", compared.text, re.S)
        assert heading is not None
        assert "Difference from version 1 to 2" in heading.group(1), heading.group(1)


class TestDiffInteraction:
    """The diff page carries the view, navigation, jump and collapse hooks."""

    async def test_the_diff_page_renders_the_interaction_hooks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await history(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{document_id}/versions/diff" "?from_version=1&to_version=2",
                    cookies=shell.cookies(),
                )

        text = page.text
        assert page.status_code == 200
        assert "data-diff-controls" in text
        # Controls are additive: hidden until the script reveals them.
        assert re.search(r"data-diff-controls hidden", text)
        assert 'data-diff-view-button="inline"' in text
        assert 'data-diff-view-button="side-by-side"' in text
        assert "data-diff-prev" in text
        assert "data-diff-next" in text
        counter = re.search(r'data-diff-counter[^>]*data-counter-template="([^"]*)"', text)
        assert counter is not None
        assert "%(current)s" in counter.group(1) and "%(total)s" in counter.group(1)
        assert re.findall(r'data-diff-change="(\d+)"', text) == ["1", "2", "3"]
        index = re.search(r'<nav class="cms-diff-index".*?</nav>', text, re.S)
        assert index is not None
        # The chip strip carries one jump hook per change; the overview strip
        # carries the same hooks again, so this round is the chips only.
        assert re.findall(r'data-diff-jump="(\d+)"', index.group(0)) == ["1", "2", "3"]
        for block_id in ("b1", "b3", "b4"):
            assert f'id="change-{block_id}"' in text
        # The unchanged block is a collapsed context gap between the changes,
        # not a trailing list of blocks.
        assert "data-diff-unchanged" not in text
        assert re.findall(r'data-diff-gap="([\w-]+)" data-diff-gap-count="(\d+)"', text) == [
            ("before-2", "1")
        ]
        assert "<p>Kept</p>" in text
        assert "data-diff-gap-details" in text
        assert "data-diff-gap-up" in text
        assert "data-diff-gap-down" in text
        assert "data-diff-gap-all" in text

    async def test_the_diff_page_links_back_to_the_timeline_and_the_editor(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await history(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{document_id}/versions/diff" "?from_version=1&to_version=2",
                    cookies=shell.cookies(),
                )

        assert f'href="{shell.base}/edit/{document_id}/versions"' in page.text
        assert f'href="{shell.base}/edit/{document_id}"' in page.text

    async def test_changed_blocks_expose_the_inline_diff_hooks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await history(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{document_id}/versions/diff" "?from_version=1&to_version=2",
                    cookies=shell.cookies(),
                )

        text = page.text
        assert page.status_code == 200
        # Only the changed block (b1) has two rendered sides to compare inline;
        # added and removed blocks keep their whole-block rendering.
        assert text.count('data-inline-diff="before"') == 1
        assert text.count('data-inline-diff="after"') == 1
        row = re.search(r'id="change-b1".*?</details>', text, re.S)
        assert row is not None
        assert 'data-inline-diff="before"' in row.group(0)
        assert 'data-inline-diff="after"' in row.group(0)

    async def test_the_from_and_to_versions_stay_in_the_url(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await history(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{document_id}/versions/diff" "?from_version=1&to_version=2",
                    cookies=shell.cookies(),
                )

        # The swap link is a plain GET URL: the pair is shareable.
        assert "from_version=2&amp;to_version=1" in page.text

    def test_the_script_handles_every_hook_the_templates_emit(self) -> None:
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")
        for hook in (
            "data-version-card",
            "data-version-pick",
            "data-version-compare",
            "data-version-select",
            "data-diff-list",
            "data-diff-change",
            "data-diff-controls",
            "data-diff-counter",
            "data-diff-prev",
            "data-diff-next",
            "data-diff-view-button",
            "data-diff-jump",
            "data-diff-minimap",
            "data-diff-minimap-track",
            "data-diff-minimap-viewport",
            "data-diff-minimap-grip",
            "data-diff-overview",
            "data-diff-static",
            "data-diff-gap",
            "data-diff-gap-details",
            "data-diff-gap-blocks",
            "data-diff-gap-controls",
            "data-diff-gap-count",
            "data-diff-gap-up",
            "data-diff-gap-down",
            "data-diff-gap-all",
            "data-diff-search",
            "data-diff-query",
            "data-diff-match-prev",
            "data-diff-match-next",
            "data-diff-match-position",
            "data-diff-match-counter",
            "data-diff-match-notice",
            "data-diff-sheet",
            "data-diff-sheet-open",
            "data-diff-sheet-close",
            "data-inline-diff",
        ):
            assert hook in script, hook
        assert "cms-diff-ins" in script
        assert "cms-diff-del" in script
        # The compact index strip marks the current chip.
        assert "is-current" in script
        assert "aria-current" in script
        # One jump hook serves the chips and the overview ticks: the script
        # collects every [data-diff-jump] instead of scoping to one strip.
        assert 'document.querySelectorAll("[data-diff-jump]")' in script

    def test_the_stylesheet_styles_the_inline_marks(self) -> None:
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        assert ".cms-diff-ins" in sheet
        assert ".cms-diff-del" in sheet
        assert ".cms-diff-keep" in sheet


class TestViewToggle:
    """Inline / side-by-side is one attribute, named alike on all three sides.

    The toggle is a progressive enhancement: without the script the list keeps
    rendering the inline form, and the toolbar stays hidden. With it, both
    buttons write the same attribute the stylesheet keys off, through one
    code path, and the startup state is read back from that attribute.
    """

    async def test_without_javascript_the_page_is_inline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await history(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{document_id}/versions/diff" "?from_version=1&to_version=2",
                    cookies=shell.cookies(),
                )

        text = page.text
        assert page.status_code == 200
        assert 'data-diff-list data-diff-view="inline"' in text
        # Inline is the server's only view state: the list and the shell both
        # carry it, so the panes and the overview switch from one value.
        assert text.count("data-diff-view=") == 2
        assert '<div class="cms-diff-shell" data-diff-view="inline">' in text
        assert 'data-diff-view="side-by-side"' not in text
        assert re.search(r"data-diff-controls hidden", text)

    def test_the_stylesheet_and_the_script_name_the_same_attribute(self) -> None:
        template = (TEMPLATES / "version_diff.html").read_text(encoding="utf-8")
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        keyed = re.findall(
            r'\[(data-[\w-]+)="([\w-]+)"\]\s*\.(?:cms-diff-panes|cms-diff-word-diff)',
            sheet,
        )
        assert keyed, "the two views state no attribute"
        names = {name for name, _ in keyed}
        values = {value for _, value in keyed}
        assert len(names) == 1
        attribute = names.pop()
        assert values == {"inline", "side-by-side"}
        # Every value a button can name is a value the stylesheet states.
        buttons = re.findall(r'data-diff-view-button="([\w-]+)"', template)
        assert buttons == ["inline", "side-by-side"]
        assert set(buttons) <= values
        # The list carries that attribute, and inline is what it starts with.
        assert re.search(rf'{attribute}="inline"', template)
        # The script writes that very attribute; it does not invent a second
        # state (which is what leaves a toggle with no visible effect).
        assert f'const VIEW_ATTRIBUTE = "{attribute}";' in script
        assert "list.setAttribute(VIEW_ATTRIBUTE, nextView)" in script
        assert "shell.setAttribute(VIEW_ATTRIBUTE, nextView)" in script

    def test_the_toggle_uses_one_path_for_both_directions(self) -> None:
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")

        assert re.search(
            r'button\.addEventListener\("click", \(\) => '
            r"applyView\(button\.dataset\.diffViewButton\)\)",
            script,
        )
        # The state is read back at startup, so aria-pressed and the rendered
        # view cannot disagree.
        assert "applyView(list.getAttribute(VIEW_ATTRIBUTE)" in script
        assert re.search(r"viewButtons\.forEach", script)


class TestDiffSearch:
    """The diff's own search reads the rendered sides; the browser's find stays.

    The counting model: a hit is a change row with the literal, case-insensitive
    query in one or both of its rendered panes. Both panes hit is "both", a
    single pane is "new" or "old"; the row is counted once either way.
    """

    async def diff_page(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, locale: str = "en"
    ) -> str:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await history(shell, client)
                cookies = {**shell.cookies(), LOCALE_COOKIE: locale}
                page = await client.get(
                    f"{shell.base}/edit/{document_id}/versions/diff" "?from_version=1&to_version=2",
                    cookies=cookies,
                )

        assert page.status_code == 200, page.text
        return str(page.text)

    async def test_a_changed_an_added_and_a_removed_row_render_their_sides(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await self.diff_page(tmp_path, monkeypatch)

        # The fixture has one row of each kind: the search can only be
        # side-aware because the markup renders the side(s) each row has.
        changed = re.search(r'id="change-b1".*?</details>', text, re.S)
        assert changed is not None
        assert changed.group(0).count("cms-diff-before") == 1
        assert changed.group(0).count("cms-diff-after") == 1
        assert "<p>One</p>" in changed.group(0) and "<p>One edited</p>" in changed.group(0)

        added = re.search(r'id="change-b4".*?</details>', text, re.S)
        assert added is not None
        assert "cms-diff-after" in added.group(0)
        assert "cms-diff-before" not in added.group(0)

        removed = re.search(r'id="change-b3".*?</details>', text, re.S)
        assert removed is not None
        assert "cms-diff-before" in removed.group(0)
        assert "cms-diff-after" not in removed.group(0)

    async def test_the_search_box_is_inert_without_the_script(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await self.diff_page(tmp_path, monkeypatch)
        toolbar = re.search(r'<div class="cms-diff-toolbar".*?</dialog>', text, re.S)
        assert toolbar is not None

        # The whole toolbar, search included, is hidden until the script runs;
        # the input is form-free, so there is nothing to submit without it.
        assert re.search(r"data-diff-controls hidden", text)
        assert "data-diff-search" in toolbar.group(0)
        search = re.search(r'<div class="cms-diff-search".*?</div>', toolbar.group(0), re.S)
        assert search is not None
        assert "<form" not in search.group(0)
        assert 'type="search"' in search.group(0)
        # The sheet is a closed native dialog: rendered, never shown by itself.
        sheet = re.search(r"<dialog class=\"cms-diff-sheet\".*?</dialog>", text, re.S)
        assert sheet is not None
        assert "<dialog" in sheet.group(0)
        assert " open" not in sheet.group(0).split(">")[0]

    async def test_the_search_box_carries_its_labels_and_counters(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await self.diff_page(tmp_path, monkeypatch)

        assert 'role="search"' in text
        assert 'aria-label="Search the changes"' in text
        assert 'placeholder="Search this diff"' in text
        assert "data-diff-match-prev" in text
        assert "data-diff-match-next" in text
        # The summary line is the live region; "no matches" and the wrap notice
        # are the status line.
        counter = re.search(r'data-diff-match-counter[^>]*aria-live="polite"', text)
        assert counter is not None
        notice = re.search(r'data-diff-match-notice[^>]*role="status"', text)
        assert notice is not None
        assert 'data-match-template="%(total)s: both %(both)s · new %(new)s · old %(old)s"' in text
        assert 'data-match-none="No matches"' in text
        assert 'data-match-wrap="Wrapped around"' in text
        # The match position reuses the change counter's own template.
        assert 'data-position-template="%(current)s / %(total)s"' in text

    async def test_the_shortcut_sheet_states_both_counters_and_the_native_find(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await self.diff_page(tmp_path, monkeypatch)
        sheet = re.search(r"<dialog class=\"cms-diff-sheet\".*?</dialog>", text, re.S)
        assert sheet is not None
        body = sheet.group(0)

        assert "Keyboard shortcuts" in body
        # Every key the page owns is listed, including both match directions.
        for key in ("j", "k", "Home", "End", "Enter", "Shift+Enter", "Esc", "?"):
            assert f"<kbd>{key}</kbd>" in body, key
        assert "First change / last change" in body
        assert "Next match / previous match" in body
        assert "Next change" in body and "Previous change" in body
        # The two counters are stated apart, and the native find is pointed at.
        assert "“Change N” and “match N” are two different counters." in body
        assert "Ctrl/⌘+F" in body
        assert "Search this diff" in body

    def test_the_script_counts_by_side_and_walks_the_hits(self) -> None:
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")

        # Literal, case-insensitive, side-aware counting.
        assert 'normaliseQuery(query ? query.value : "")' in script
        assert '"%(both)s"' in script and '"%(new)s"' in script and '"%(old)s"' in script
        assert "classifyHit(" in script
        # Jumps open the row, mark it current and flash it; the ends wrap.
        assert "show(matches[index], { scroll: true })" in script
        assert "flash(rows[matches[index]])" in script
        assert "index = total - 1;" in script and "index = 0;" in script
        assert 'notice = wrapped ? wrapLabel : ""' in script
        # An empty query clears everything, and an empty result says so.
        assert "const clearSearch = () => {" in script
        assert "notice = noneLabel;" in script

    def test_the_keys_and_their_guards(self) -> None:
        script = (STATIC / "version-diff.js").read_text(encoding="utf-8")

        # "/" focuses the search only from outside fields; "?" opens the sheet;
        # Esc clears the search or closes the sheet.
        assert 'event.key === "/"' in script
        assert "if (query) query.focus();" in script
        assert 'event.key === "?"' in script
        assert "openSheet();" in script
        assert 'event.key === "Escape"' in script
        assert "clearSearch();" in script
        # IME composition and text fields keep every key to themselves.
        assert "event.isComposing" in script
        assert "target.isContentEditable" in script
        assert 'target.closest("input, select, textarea, [contenteditable]")' in script
        # The change keys stay: j/k and the arrows, plus Home/End.
        assert "show(current + 1, { scroll: true, focus: true })" in script
        assert "show(current - 1, { scroll: true, focus: true })" in script
        assert 'event.key === "Home" || event.key === "End"' in script
        # Enter walks matches from inside the search field, wrapping with Shift.
        assert "selectMatch(event.shiftKey ? -1 : 1)" in script
        assert "showModal" in script and "sheet.close()" in script

    async def test_the_arabic_search_and_sheet_are_translated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = await self.diff_page(tmp_path, monkeypatch, locale="ar")

        assert 'lang="ar" dir="rtl"' in text
        assert 'placeholder="ابحث في هذا الاختلاف"' in text
        assert "اختصارات لوحة المفاتيح" in text
        assert "المطابقة السابقة" in text and "المطابقة التالية" in text
        assert "لا مطابقات" in text
        assert "Ctrl/⌘+F" in text


class TestRightToLeft:
    """Arabic renders both pages right-to-left through logical CSS."""

    async def test_arabic_versions_and_diff_pages_are_rtl(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document_id = await history(shell, client)
                cookies = {**shell.cookies(), LOCALE_COOKIE: "ar"}
                versions = await client.get(
                    f"{shell.base}/edit/{document_id}/versions", cookies=cookies
                )
                diff = await client.get(
                    f"{shell.base}/edit/{document_id}/versions/diff" "?from_version=1&to_version=2",
                    cookies=cookies,
                )

        assert versions.status_code == 200
        assert 'lang="ar" dir="rtl"' in versions.text
        assert "اختر نسخة البداية" in versions.text
        assert diff.status_code == 200
        assert 'lang="ar" dir="rtl"' in diff.text
        assert "جنبًا إلى جنب" in diff.text
        # The gap bar is translated too: its count label and both directions.
        assert "الكتل غير المتغيرة" in diff.text
        assert "توسيع لأعلى" in diff.text
        assert "توسيع لأسفل" in diff.text
        assert "عرض الكل" in diff.text

    def test_the_new_stylesheet_uses_logical_properties_only(self) -> None:
        sheet = (STATIC / "version-diff.css").read_text(encoding="utf-8")

        for physical in (
            "margin-left",
            "margin-right",
            "padding-left",
            "padding-right",
            "float: left",
            "float: right",
            "text-align: left",
            "text-align: right",
        ):
            assert physical not in sheet, physical
        assert "margin-inline" in sheet
        assert "border-inline-start" in sheet


class TestNewCatalogueKeys:
    """Every string the interaction adds exists in all six catalogues."""

    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    def test_every_new_key_is_translated_with_its_placeholders(self, locale: str) -> None:
        catalogue = Catalogue.read(LOCALES_DIR / "web" / locale / "LC_MESSAGES" / "messages.po")
        english = Catalogue.english("web")
        for key in NEW_KEYS:
            message = catalogue.catalog.get(key)
            assert message is not None, (locale, key)
            assert isinstance(message.string, str) and message.string, (locale, key)
            source = english.catalog.get(key)
            assert source is not None and isinstance(source.string, str) and source.string, key
            assert set(PLACEHOLDER.findall(message.string)) == set(
                PLACEHOLDER.findall(source.string)
            ), (locale, key)

    def test_the_pot_carries_every_new_key(self) -> None:
        template = Catalogue.read(LOCALES_DIR / "web" / "messages.pot")
        for key in NEW_KEYS:
            assert key in template.ids(), key
