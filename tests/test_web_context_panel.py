# tests/test_web_context_panel.py
"""The editor's copilot context panel and the busy-region contract.

Everything runs on SQLite and a fake browser identity, like the rest of the
Web tests. The context numbers are the CMS token estimate over the real prompt
parts, and the cache line is the completion client's own usage report -- shown
only when one is reported. Busy regions are the in-flight write state of the
editor; their markup, stylesheet and script hooks are asserted statically here,
because the browser pass is not part of this suite.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from rhosocial.agentplane.assist import UsageReport
from test_web_surface import CSRF_ALICE, WebShell, sqlite_shell

from rhosocial.cms.i18n import SUPPORTED_LOCALES, translations

PROJECT = Path(__file__).resolve().parent.parent
STATIC = PROJECT / "src/rhosocial/cms/adapters/web/static"
TEMPLATES = PROJECT / "src/rhosocial/cms/adapters/web/templates"
LOCALES = PROJECT / "src/rhosocial/cms/locales"

#: The keys this feature adds; every catalogue ships them.
CONTEXT_KEYS: tuple[str, ...] = (
    "web.context.title",
    "web.context.budget",
    "web.context.budget_model",
    "web.context.budget_deployment",
    "web.context.cache_hit",
    "web.context.cache_unavailable",
    "web.context.source.system",
    "web.context.source.document",
    "web.context.document_body",
    "web.context.document_truncated",
    "web.context.source.tool_catalogue",
    "web.context.source.summary",
    "web.context.source.recent_turns",
    "web.context.source.references",
    "web.context.source.current_message",
    "web.context.stable",
    "web.context.stable_tokens",
    "web.context.bar_label",
    "web.context.chart_label",
    "web.context.previous_turn",
    "web.context.current_turn",
    "web.context.delta",
    "web.context.delta_none",
    "web.context.estimate_hint",
    "web.context.empty",
    "web.busy.saving",
    "web.busy.editing_block",
)

#: One source name per row, in the panel's display order.
SOURCES: tuple[str, ...] = (
    "system",
    "document",
    "tool_catalogue",
    "summary",
    "recent_turns",
    "references",
    "current_message",
)

STABLE_SOURCES: frozenset[str] = frozenset({"system", "tool_catalogue", "summary"})


class Completion:
    """A completion backend with optional usage and context-window reporting.

    Both accounting members always exist, as a real client's would; returning
    ``None`` is "this backend knows nothing", which is what the panel must
    distinguish from a reported zero.
    """

    def __init__(
        self,
        answer: str = "The answer.",
        *,
        usage: UsageReport | None = None,
        window: int | None = None,
    ) -> None:
        self.answer = answer
        self.prompts: list[str] = []
        self._usage = usage
        self._window = window

    async def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answer

    @property
    def last_usage(self) -> UsageReport | None:
        return self._usage

    @property
    def context_window(self) -> int | None:
        return self._window


class Seeded:
    """REST creation of a document with a heading and two paragraphs."""

    @staticmethod
    async def create(shell: WebShell, client: httpx.AsyncClient) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/documents",
            json={
                "slug": f"ctx-{uuid4().hex[:8]}",
                "title": "Context notes",
                "visibility": {},
                "blocks": [
                    {"id": "h1", "type": "heading", "level": 2, "text": "A section"},
                    {"id": "b1", "type": "paragraph", "text": "First body text."},
                    {"id": "b2", "type": "paragraph", "text": "Second body text."},
                ],
            },
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return response.json()

    @staticmethod
    async def create_long(shell: WebShell, client: httpx.AsyncClient) -> dict[str, Any]:
        """A document whose body is longer than the prompt budget."""
        response = await client.post(
            f"{shell.base}/api/v1/documents",
            json={
                "slug": f"long-{uuid4().hex[:8]}",
                "title": "A very long article",
                "visibility": {},
                "blocks": [
                    {"id": "p1", "type": "paragraph", "text": "word " * 4_000},
                ],
            },
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return response.json()


class Turns:
    """One copilot turn posted like the no-JavaScript composer."""

    @staticmethod
    async def ask(
        shell: WebShell,
        client: httpx.AsyncClient,
        document_id: str,
        *,
        cookies: dict[str, str] | None = None,
        **fields: Any,
    ) -> httpx.Response:
        data = {"csrf_token": CSRF_ALICE, "message": "What is here?", **fields}
        return await client.post(
            f"{shell.base}/edit/{document_id}/assist",
            data=data,
            cookies=cookies if cookies is not None else shell.cookies(),
        )


class Rendered:
    """Small readers over one rendered editor page."""

    @staticmethod
    def source_tokens(text: str, source: str) -> int | None:
        match = re.search(rf'data-source="{source}"[^>]*data-tokens="(\d+)"', text)
        return int(match.group(1)) if match else None

    @staticmethod
    def previous_total(text: str) -> int | None:
        match = re.search(r'name="previous_total" value="(\d+)"', text)
        return int(match.group(1)) if match else None

    @staticmethod
    def details_open(text: str) -> bool:
        match = re.search(r"<details class=\"assist-context\"[^>]*>", text)
        assert match is not None
        return " open" in match.group(0)


class TestContextPanel:
    """The panel's sources, budget, cache line and per-turn increment."""

    async def test_every_source_is_rendered_with_tokens_and_shares(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = Completion()
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await Turns.ask(shell, client, created["document"]["id"], references="b1")

        assert page.status_code == 200
        assert "data-context-meter" in page.text
        for source in SOURCES:
            assert f'data-context-source data-source="{source}"' in page.text, source
            assert Rendered.source_tokens(page.text, source) is not None, source
        assert (Rendered.source_tokens(page.text, "references") or 0) > 0
        assert (Rendered.source_tokens(page.text, "current_message") or 0) > 0
        # Six legend rows, each with a percentage.
        percentages = re.findall(r"assist-context__percent numeric\">(\d+)%<", page.text)
        assert len(percentages) == len(SOURCES)
        assert sum(int(value) for value in percentages) in range(97, 104)

    async def test_the_document_source_carries_the_body_without_a_reference(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = Completion()
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await Turns.ask(shell, client, created["document"]["id"])

        assert (Rendered.source_tokens(page.text, "document") or 0) > 0
        # "Summarize the article" has no reference to point at: the body
        # reaches the model because the document context carries it.
        assert "Context notes" in completion.prompts[0]
        assert "First body text." in completion.prompts[0]
        assert "Second body text." in completion.prompts[0]

    async def test_the_panel_shows_the_document_context_without_a_turn(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}",
                    cookies=shell.cookies(),
                )

        assert page.status_code == 200
        assert "data-copilot-document" in page.text
        assert re.search(r"data-copilot-document-title>Context notes<", page.text)
        assert re.search(r"data-copilot-document-locale>en<", page.text)
        assert re.search(r"Body: [\d,]+ of [\d,]+ characters", page.text)
        assert "data-copilot-document-truncated" not in page.text
        assert 'data-source="schedule"' not in page.text
        assert 'data-source="contact"' not in page.text
        # The document is the context, so the "nothing gathered yet" line must
        # not contradict it before the first turn produces a meter.
        assert "assist-context__empty" not in page.text

    async def test_a_long_document_is_flagged_as_truncated_in_the_panel(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Seeded.create_long(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}",
                    cookies=shell.cookies(),
                )

        assert page.status_code == 200
        assert "data-copilot-document-truncated" in page.text
        assert "Truncated:" in page.text

    async def test_the_budget_is_the_model_window_when_one_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = Completion(window=128_000)
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await Turns.ask(shell, client, created["document"]["id"])

        assert "128,000" in page.text
        assert "from the current model" in page.text
        assert "deployment default" not in page.text

    async def test_without_a_model_window_the_deployment_default_is_named(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=Completion()) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await Turns.ask(shell, client, created["document"]["id"])

        assert "32,000" in page.text
        assert "deployment default" in page.text
        assert "from the current model" not in page.text

    async def test_without_usage_the_cache_line_says_unavailable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=Completion()) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await Turns.ask(shell, client, created["document"]["id"])

        assert 'data-cache="unavailable"' in page.text
        assert "Cache data unavailable" in page.text
        assert "% cached" not in page.text

    async def test_a_reported_usage_becomes_the_cache_hit_rate(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = Completion(usage=UsageReport(input_tokens=1_000, cached_tokens=680))
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await Turns.ask(shell, client, created["document"]["id"])

        assert 'data-cache="known"' in page.text
        assert "68% cached" in page.text
        assert "Cache data unavailable" not in page.text

    async def test_the_stable_prefix_is_marked_and_only_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=Completion()) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await Turns.ask(shell, client, created["document"]["id"], references="b1")

        for source in SOURCES:
            expected = "true" if source in STABLE_SOURCES else "false"
            match = re.search(
                rf'data-context-source data-source="{source}"[^>]*data-stable="(\w+)"',
                page.text,
            )
            assert match is not None, source
            assert match.group(1) == expected, source
        assert "Stable prefix:" in page.text
        assert "Tool catalogue" in page.text
        assert "Summary" in page.text

    async def test_the_increment_compares_with_the_round_tripped_previous_turn(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=Completion()) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                document_id = created["document"]["id"]
                first = await Turns.ask(shell, client, document_id)
                assert Rendered.previous_total(first.text) is not None
                previous = Rendered.previous_total(first.text)
                second = await Turns.ask(shell, client, document_id, previous_total=str(previous))

        assert "No previous turn to compare" in first.text
        assert "Change since the previous turn" in second.text
        assert "No previous turn to compare" not in second.text

    async def test_the_panel_is_collapsed_by_default_and_preferences_remember_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=Completion()) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}",
                    cookies=shell.cookies(),
                )
                script = await client.get(f"{shell.base}/web-assets/preferences.js")

        assert page.status_code == 200
        assert not Rendered.details_open(page.text)
        assert 'data-preference-toggle="context-panel"' in page.text
        assert "cms-context-panel" in script.text
        assert "RHOSOCIAL_CONTEXT_PANEL" in script.text
        assert "details[data-preference-toggle]" in script.text


class TestBusyRegions:
    """The in-flight write contract: target-only locks, released always."""

    async def test_every_block_and_template_carries_a_decorative_overlay(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}",
                    cookies=shell.cookies(),
                )

        overlays = page.text.count('data-busy-overlay aria-hidden="true" hidden')
        # Three blocks plus the palette templates (one per insertable kind).
        assert overlays > 3
        assert 'data-busy-status role="status" aria-live="polite"' in page.text
        assert "data-msg-busy-saving=" in page.text
        assert "data-msg-busy-block=" in page.text

    def test_the_stylesheet_locks_the_target_block_with_logical_geometry(self) -> None:
        css = (STATIC / "cms.css").read_text(encoding="utf-8")
        section = css.split("busy regions", 1)[1]
        assert '.cms-block[data-busy="true"] > .cms-busy-overlay' in section
        assert "inset-block: 0;" in section
        assert "inset-inline: 0;" in section
        for physical in ("left:", "right:", "margin-left:", "margin-right:", "padding-left:"):
            assert physical not in section, physical
        assert "prefers-reduced-motion: reduce" in section
        assert "animation: none;" in section

    def test_the_script_sets_inert_and_always_releases(self) -> None:
        script = (STATIC / "editor.js").read_text(encoding="utf-8")
        assert 'setAttribute("inert", "")' in script
        assert 'removeAttribute("inert")' in script
        assert 'setAttribute("data-busy", "true")' in script
        assert 'removeAttribute("data-busy")' in script
        # A failed or finished request releases at once; a lease and the
        # page lifecycle cover a request that never settles or a reload.
        assert "finally {" in script
        assert "setTimeout(() => this.release(id), this.leaseMs)" in script
        assert 'addEventListener("pageshow"' in script
        assert 'addEventListener("pagehide"' in script


class TestRtlAndLogicalProperties:
    """Arabic mirrors through logical properties, never an override."""

    async def test_the_arabic_editor_stays_rtl_and_renders_the_panel(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=Completion()) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await Turns.ask(
                    shell,
                    client,
                    created["document"]["id"],
                    cookies={**shell.cookies(), "RHOSOCIAL_LOCALE": "ar"},
                )

        assert 'lang="ar" dir="rtl"' in page.text
        assert "data-context-meter" in page.text
        assert "السياق" in page.text
        assert "data-context-source" in page.text

    def test_the_context_styles_are_logical(self) -> None:
        css = (STATIC / "cms.css").read_text(encoding="utf-8")
        section = css.split("copilot context meter", 1)[1]
        assert "padding-inline" in section or "margin-inline" in section
        assert "text-align: end;" in section
        for physical in ("margin-left:", "margin-right:", "padding-left:", "padding-right:"):
            assert physical not in section, physical


class TestCatalogues:
    """Every new interface string exists in all ten shipped languages."""

    def test_the_template_carries_every_key(self) -> None:
        template = (TEMPLATES / "editor.html").read_text(encoding="utf-8")
        for key in CONTEXT_KEYS:
            assert key in template, key

    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    def test_every_key_is_translated(self, locale: str) -> None:
        catalogue = translations("web", locale)
        for key in CONTEXT_KEYS:
            assert catalogue.gettext(key) != key, (locale, key)

    def test_the_pot_carries_every_key(self) -> None:
        template = (LOCALES / "web/messages.pot").read_text(encoding="utf-8")
        for key in CONTEXT_KEYS:
            assert f'msgid "{key}"' in template, key


class TestAccess:
    """The panel and the assist route follow the document's audience."""

    async def test_an_anonymous_reader_is_sent_to_login(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await client.get(f"{shell.base}/edit/{created['document']['id']}")
                turn = await client.post(
                    f"{shell.base}/edit/{created['document']['id']}/assist",
                    data={"message": "What is here?"},
                )

        assert page.status_code == 303
        assert page.headers["location"].startswith("/auth/login?")
        assert turn.status_code == 303
        assert turn.headers["location"].startswith("/auth/login?")
        assert "data-context-meter" not in page.text

    async def test_another_user_neither_reads_nor_asks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = Completion()
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                document_id = created["document"]["id"]
                page = await client.get(
                    f"{shell.base}/edit/{document_id}",
                    cookies=shell.cookies("bob"),
                )
                turn = await client.post(
                    f"{shell.base}/edit/{document_id}/assist",
                    data={"csrf_token": "csrf-token-bob", "message": "What is here?"},
                    cookies=shell.cookies("bob"),
                )

        assert page.status_code == 404
        assert turn.status_code == 404
        assert "data-context-meter" not in page.text
        assert "data-context-meter" not in turn.text
        assert completion.prompts == []
