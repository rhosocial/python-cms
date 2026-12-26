# tests/test_web_editor_wysiwyg.py
"""The hybrid WYSIWYG canvas of the Web editor (M5, first slice).

Rendered and static checks only -- no browser and no login flow: the canvas is
the server-rendered block view, editor.js upgrades it in place, and the no-JS
form remains the fallback. Everything runs on SQLite and a fake browser
identity, like the rest of the Web tests.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_web_editor import Editor, Samples
from test_web_surface import Calls, WebShell, sqlite_shell

from rhosocial.cms.domain import BlockList, ParagraphBlock, TableBlock, TextNode

SCRIPT = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web/static/editor.js"
CSRF_FIELD = re.compile(r'name="csrf_token" value="([^"]+)"')
CONFLICT_TAG = re.compile(
    r'<p class="cms-error" role="alert" data-editor-conflict(?P<attrs>[^>]*)>'
)


class Canvas:
    """The parts of a rendered editor page a canvas test looks at."""

    @staticmethod
    def blocks(html: str) -> str:
        """The canvas block list, without the palette and templates after it."""
        return html[html.index("data-block-list") : html.index('id="block-palette"')]

    @staticmethod
    def main(html: str) -> str:
        """The canvas column, without the rail."""
        return html[
            html.index('<section class="editor-canvas"') : html.index('<aside class="editor-rail"')
        ]

    @staticmethod
    def inspector(html: str) -> str:
        """The inspector tab panel."""
        return html[html.index('id="panel-inspector"') : html.index('id="panel-meta"')]

    @staticmethod
    def mode(html: str, block_id: str) -> str:
        """The ``data-edit-mode`` a block shell declares."""
        match = re.search(rf'data-block-id="{block_id}"[^>]*data-edit-mode="(\w+)"', html)
        assert match is not None, block_id
        return match.group(1)

    @staticmethod
    def without_hidden_inputs(html: str) -> str:
        """The canvas with its hidden carriers removed (their values are data)."""
        return re.sub(r"<input[^>]*type=\"hidden\"[^>]*>", "", html)


class Pages:
    """Create a document and open one of its Web pages."""

    @staticmethod
    async def editor(
        shell: WebShell,
        client: httpx.AsyncClient,
        blocks: BlockList,
        *,
        cookies: dict[str, str] | None = None,
        query: str = "",
    ) -> tuple[dict[str, Any], str, str]:
        created = await Editor.create(shell, client, blocks)
        document_id = str(created["document"]["id"])
        response = await client.get(
            f"{shell.base}/edit/{document_id}{query}",
            cookies=cookies if cookies is not None else shell.cookies(),
        )
        assert response.status_code == 200
        return created, document_id, response.text


class TestCanvasView:
    """Every block is its rendered view first, wrapped in a shell."""

    async def test_every_block_renders_its_view_before_its_form(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=Samples.every_type())
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, _, html = await Pages.editor(shell, client, blocks)

        canvas = Canvas.blocks(html)
        assert canvas.index("data-block-view") < canvas.index("data-block-edit")
        # The same fragments the reading page renders.
        assert "<p>Prose with &lt;b&gt;raw HTML&lt;/b&gt;.</p>" in canvas
        assert (
            '<h3 id="block-h1"><span class="cms-section-number">1</span> A section</h3>' in canvas
        )
        assert "<ol><li>first</li><li>second</li></ol>" in canvas
        assert (
            '<table id="block-t1" class="cms-table"><caption>Table 1</caption>'
            '<thead><tr><th scope="col">Name</th>' in canvas
        )
        assert "<blockquote><p>Quoted.</p><footer>— Ada</footer></blockquote>" in canvas
        assert (
            '<code class="language-python"><span class="tok-builtin">print</span>'
            "(<span class=\"tok-string\">'hi'</span>)</code>" in canvas
        )
        assert "<strong>bold</strong>" in canvas
        assert (
            '<div class="cms-latex" data-display="true">'
            '<span class="cms-math cms-math-display" data-latex="E = mc^2">'
            '<math display="block"><mrow><mi>E</mi><mo>=</mo><mi>m</mi>'
            "<msup><mi>c</mi><mn>2</mn></msup></mrow></math></span></div>" in canvas
        )
        assert '<div class="cms-mermaid" data-mermaid-source="graph TD; A--&gt;B;">' in canvas
        assert '<pre><code class="language-mermaid">graph TD; A--&gt;B;</code></pre>' in canvas
        assert '<figure id="block-i1" class="cms-figure">' in canvas
        assert 'alt="A diagram"' in canvas
        assert '<hr class="cms-divider">' in canvas
        assert '<p class="cms-embed"><a href="https://example.com/lecture"' in canvas
        for block_id in ("p1", "h1", "l1", "t1", "q1", "c1", "m1", "x1", "g1", "i1", "d1", "e1"):
            assert f'id="block-{block_id}"' in canvas
            assert f'data-block-id="{block_id}"' in canvas
        for block_id, kind in (
            ("p1", "paragraph"),
            ("h1", "heading"),
            ("l1", "list"),
            ("t1", "table"),
            ("q1", "quote"),
            ("c1", "code"),
            ("m1", "markdown"),
            ("x1", "latex"),
            ("g1", "mermaid"),
            ("i1", "image"),
            ("d1", "divider"),
            ("e1", "embed"),
        ):
            assert f'data-block-type="{kind}"' in canvas
            assert f'data-block-id="{block_id}"' in canvas

    async def test_each_block_declares_how_the_canvas_edits_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=Samples.every_type())
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, _, html = await Pages.editor(shell, client, blocks)

        canvas = Canvas.blocks(html)
        # Prose edits in place on the view; source blocks keep their textarea;
        # structured blocks edit through their typed controls.
        for block_id in ("p1", "h1", "q1"):
            assert Canvas.mode(canvas, block_id) == "inline"
        for block_id in ("c1", "m1", "x1", "g1"):
            assert Canvas.mode(canvas, block_id) == "source"
        for block_id in ("l1", "t1", "i1", "d1", "e1"):
            assert Canvas.mode(canvas, block_id) == "fields"


class TestToolbarAndInserter:
    """The floating toolbar and the between-blocks inserter are rendered."""

    async def test_each_block_carries_its_toolbar_actions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=Samples.every_type())
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, _, html = await Pages.editor(shell, client, blocks)

        canvas = Canvas.blocks(html)
        assert "data-block-toolbar" in canvas
        # The type badge is the translated kind, not the raw discriminator.
        assert ">Paragraph<" in canvas
        for operation in ("move-up:", "move-down:", "duplicate:", "remove:"):
            assert f'name="operation" value="{operation}p1"' in canvas
        assert "data-block-inspect" in canvas
        assert 'href="?tab=inspector&amp;block=p1#panel-inspector"' in canvas
        assert "data-block-done" in canvas

    async def test_an_inserter_follows_every_block_and_opens_the_palette(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A", "B")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, _, html = await Pages.editor(shell, client, blocks)

        canvas = Canvas.blocks(html)
        assert canvas.count("data-block-row") == 2
        assert canvas.count("data-insert-open") == 2
        assert 'data-position="1"' in canvas
        assert 'data-position="2"' in canvas
        assert 'id="block-palette" data-block-palette' in html
        assert "data-palette-fallback" in html


class TestNoJavascript:
    """The same canvas submits an ordinary form when the script never runs."""

    async def test_the_form_keeps_every_field_the_autosave_parses(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(
            root=(
                ParagraphBlock(id="p1", content=(TextNode(text="A"),)),
                TableBlock(id="t1", header=("H",), rows=(("C",),)),
            )
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, document_id, html = await Pages.editor(shell, client, blocks)

        start = html.index('<form id="cms-editor-form"')
        form = html[start : html.index("</form>", start)]
        assert f'action="/edit/{document_id}/autosave"' in form
        assert 'method="post"' in form
        assert 'name="csrf_token"' in form
        assert 'name="draft_revision"' in form
        assert 'name="base_version_id"' in form
        assert 'name="block_id" value="p1"' in form
        assert 'name="block_type" value="paragraph"' in form
        assert 'name="block_extra"' in form
        assert '<textarea class="textarea cms-block-source" name="block_text"' in form
        assert 'name="block_table_header"' in form
        assert "data-palette-fallback" in form
        assert 'name="operation" value="insert"' in form
        # The canvas is only upgraded in the browser, never server-side.
        assert "data-enhanced" not in html

    async def test_the_rendered_csrf_token_is_accepted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, BlockList.empty())
                document_id = created["document"]["id"]
                page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())
                match = CSRF_FIELD.search(page.text)
                assert match is not None
                token = match.group(1)
                response = await client.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data=Calls.autosave_fields(csrf=token),
                    cookies=shell.cookies(),
                )
                draft = await Editor.draft(shell, document_id)

        assert response.status_code == 303
        assert draft is not None


class TestConflict:
    """A stale draft revision is refused and reported, never overwritten."""

    async def test_a_stale_revision_renders_a_conflict_notice(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("First")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, blocks)
                document_id = created["document"]["id"]
                await Editor.submit(shell, client, document_id, Samples.texts("Saved once"))
                response = await Editor.submit(
                    shell, client, document_id, Samples.texts("Stale edit"), revision=99
                )
                draft = await Editor.draft(shell, document_id)

        assert response.status_code == 409
        tag = CONFLICT_TAG.search(response.text)
        assert tag is not None
        assert "hidden" not in tag.group("attrs")
        # The typed conflict message, not a bare status code.
        assert "A newer autosave exists" in response.text
        assert "data-editor-error" not in response.text
        # The stored working copy is untouched and the stale payload is not echoed.
        assert draft is not None
        assert draft.blocks.root[0].text == "Saved once"
        assert "Stale edit" not in response.text

    def test_the_script_never_absorbs_the_revision_of_a_conflict(self) -> None:
        script = SCRIPT.read_text(encoding="utf-8")
        start = script.index("response.status === 409")
        branch = script[start : script.index("} else {", start)]
        assert "absorbRevision" not in branch
        assert "conflict.hidden = false" in branch
        assert "innerHTML = text" not in script


class TestCanvasMetadata:
    """Domain metadata lives in the inspector, never in the canvas."""

    async def test_the_canvas_shows_no_metadata_but_the_inspector_does(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(root=Samples.every_type())
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, _, html = await Pages.editor(shell, client, blocks)

        canvas = Canvas.without_hidden_inputs(Canvas.main(html))
        assert "x-legal" not in canvas
        assert "cms-block-meta" not in html
        assert "data-block-meta" not in html
        inspector = Canvas.inspector(html)
        assert "x-legal" in inspector
        assert "clause" in inspector


class TestLanguages:
    """The canvas is translated and mirrors for right-to-left languages."""

    async def test_the_arabic_canvas_is_right_to_left_and_translated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, _, html = await Pages.editor(
                    shell,
                    client,
                    blocks,
                    cookies={**shell.cookies(), "RHOSOCIAL_LOCALE": "ar"},
                )

        assert 'lang="ar" dir="rtl"' in html
        assert "لوحة المستند" in html
        assert "إجراءات الكتلة" in html
        assert "إعدادات الكتلة" in html
        assert "تحرير الكتلة" in html


class TestFloatingEditor:
    """The enhanced edit form overlays the canvas instead of reflowing it."""

    async def test_each_row_edit_region_has_its_own_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A", "B")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, _, html = await Pages.editor(shell, client, blocks)

        canvas = Canvas.blocks(html)
        ids = re.findall(r'<div class="cms-block-edit[^"]*" id="(block-edit-[^"]+)"', canvas)
        assert len(ids) == 2
        assert len(set(ids)) == 2

    async def test_every_language_renders_the_edit_layer(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = Samples.texts("A")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                _, document_id, _ = await Pages.editor(shell, client, blocks)
                for language in ("en", "zh_CN", "ar", "fr", "ru", "es"):
                    response = await client.get(
                        f"{shell.base}/edit/{document_id}",
                        cookies={**shell.cookies(), "RHOSOCIAL_LOCALE": language},
                    )
                    assert response.status_code == 200, language
                    assert 'id="block-edit-' in response.text, language
                    assert "data-enhanced" not in response.text, language
                    if language == "ar":
                        assert 'dir="rtl"' in response.text

    def test_the_edit_layer_is_anchored_capped_and_logical(self) -> None:
        css = (SCRIPT.parent / "cms.css").read_text(encoding="utf-8")
        rule = css[css.index('[data-enhanced="true"] .cms-block.is-editing > .cms-block-edit {') :]
        rule = rule[: rule.index("}")]

        assert "position: absolute" in rule
        assert "inset-block-start: calc(100% + 6px)" in rule
        assert "inset-inline-start: 0" in rule
        assert "z-index: 20" in rule
        assert "inline-size: min(40rem" in rule
        assert "max-block-size" in rule
        assert "overflow: auto" in rule
        for physical in ("top:", "left:", "right:", "bottom:"):
            assert physical not in rule, physical

    def test_closing_the_float_does_not_reopen_it_by_focusing(self) -> None:
        """Done and Escape return focus to the view without triggering begin()."""
        script = SCRIPT.read_text(encoding="utf-8")

        assert "focusView(row)" in script
        assert "if (canvas.isFocusing(row)) return;" in script
        # A raw view.focus() after finish would fire the focusin hook and reopen.
        done = script[script.index('const done = event.target.closest("[data-block-done]")') :]
        done = done[: done.index("});")]
        assert "focusView(row)" in done

    def test_the_no_script_form_is_never_taken_out_of_flow(self) -> None:
        css = (SCRIPT.parent / "cms.css").read_text(encoding="utf-8")
        for rule in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            selector, body = rule
            if ".cms-block-edit" not in selector or "position: absolute" not in body:
                continue
            assert '[data-enhanced="true"]' in selector, selector

    def test_clicking_outside_finishes_the_block_without_trapping_focus(self) -> None:
        script = SCRIPT.read_text(encoding="utf-8")

        assert '"pointerdown"' in script
        assert "dismissOutside(event.target)" in script
        dismissal = script[script.index("dismissOutside(target) {") :]
        dismissal = dismissal[: dismissal.index("\n    }")]
        assert "row.contains(target)" in dismissal
        assert "this.finish(row)" in dismissal
        # The keyboard path stays: Escape closes and returns focus to the view.
        assert 'event.key === "Escape"' in script
        assert "view.focus()" in script
        assert 'setAttribute("inert"' not in dismissal

    def test_an_opened_block_is_not_an_edit(self) -> None:
        """Opening and closing a block never autosaves an unchanged document."""
        script = SCRIPT.read_text(encoding="utf-8")

        finish = script[script.index("finish(row, options = {}) {") :]
        finish = finish[: finish.index("\n    }")]
        assert 'row.dataset.sourceDirty === "true"' in finish
        assert "return dirty" in finish
        done = script[script.index('const done = event.target.closest("[data-block-done]")') :]
        done = done[: done.index("});")]
        assert "if (canvas.finish(row)) canvas.changed();" in done
        focusout = script[script.index('list.addEventListener("focusout"') :]
        focusout = focusout[: focusout.index("}, 0);")]
        assert "if (canvas.finish(row)) canvas.changed();" in focusout

    def test_a_heading_preview_keeps_its_section_number(self) -> None:
        """The live preview must not drop the number the server assigned."""
        script = SCRIPT.read_text(encoding="utf-8")

        inline = script[script.index("renderInline(row, view, source) {") :]
        inline = inline[: inline.index("\n    }")]
        assert 'view.querySelector(".cms-section-number")' in inline
        assert "number.cloneNode(true)" in inline
        assert "heading.id = existing.id" in inline

    def test_only_one_autosave_request_is_in_flight(self) -> None:
        """A second save waits for the first, so it carries the new revision."""
        script = SCRIPT.read_text(encoding="utf-8")

        assert "pendingSave" in script
        assert "if (saving) {" in script
        assert "await autosave();" in script

    def test_a_control_change_refreshes_the_projection(self) -> None:
        """Every panel control shows its effect: one save returns the views."""
        script = SCRIPT.read_text(encoding="utf-8")

        assert 'headers: { "X-CMS-Views": "1" }' in script
        assert "const reply = JSON.parse(text);" in script
        assert "applyViews(reply);" in script
        assert "renderOutline(reply.outline)" in script
        assert "const panelEdited" in script
        # Alignment targets the styled wrapper, the element the CSS reads.
        mirror = script[script.index("const mirrorField") :]
        mirror = mirror[: mirror.index("\n  };")]
        assert 'view.querySelector(".cms-block--styled")' in mirror
        assert 'setAttribute("data-style-align", value)' in mirror

    def test_the_save_flushes_the_screen_before_committing(self) -> None:
        """The save button waits for the debounce and the in-flight autosave."""
        script = SCRIPT.read_text(encoding="utf-8")

        assert "const flushAutosave" in script
        assert 'saveForm.addEventListener("submit"' in script
        assert "const reply = await flushAutosave();" in script
        assert "saveForm.submit();" in script

    def test_the_editor_checks_whether_it_still_holds_the_session(self) -> None:
        """A focus check turns a takeover into a banner and a read-only form."""
        script = SCRIPT.read_text(encoding="utf-8")

        assert "const checkSession" in script
        assert 'window.addEventListener("focus"' in script
        assert "sessionBanner" in script
        assert "disableEditing" in script

    def test_a_one_button_group_toggles_itself_off(self) -> None:
        """The table's header command is a toggle, not a pressed radio."""
        script = SCRIPT.read_text(encoding="utf-8")

        assert 'segment.dataset.cmsToggle === "1"' in script
        assert (
            'const value = toggle && segment.getAttribute("aria-pressed") === "true" ? ""' in script
        )

    def test_a_refreshed_view_is_drawn_not_left_as_a_fallback(self) -> None:
        """A swapped-in projection re-runs the math, diagram and structure passes."""
        script = SCRIPT.read_text(encoding="utf-8")

        assert "const enhanceProjections" in script
        assert "module.renderDiagrams" in script
        assert "module.renderStructures" in script
        assert "module.typeset" in script
        swap = script[script.index("const applyViews") :]
        swap = swap[: swap.index("\n  };")]
        assert "enhanceProjections();" in swap
        # The enhancers are drawn once on load as well.
        assert "const canvas = new CanvasEditor(list);\n  enhanceProjections();" in script

    def test_each_enhancer_exports_its_pass(self) -> None:
        for name in ("math-init.js", "mermaid-init.js", "smiles-init.js"):
            text = (SCRIPT.parent / name).read_text(encoding="utf-8")
            assert "export function" in text or "export async function" in text, name
