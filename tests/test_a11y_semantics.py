# tests/test_a11y_semantics.py
"""Accessible names and hidden-control semantics, without a browser.

G18: the enhanced editor toolbar and inserter leave the tab order and the
accessibility tree at rest, and still appear for keyboard users.
G19: block views, toolbars and inserters are named by block type and position
(never a bare "Edit block" / "Insert block here"), and the names follow a
reorder.
G20: the document title keeps the shared focus ring.
G21: repeated links, forms and buttons carry the document or member they act
on.

The page assertions go through the existing SQLite/ASGI fixtures; the CSS and
script assertions read the files the browser would receive.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from babel.messages.pofile import read_po
from test_web_surface import CSRF_ALICE, Calls, sqlite_shell

from rhosocial.cms.i18n import LOCALES_DIR, SUPPORTED_LOCALES

WEB = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web"
STATIC = WEB / "static"
TEMPLATES = WEB / "templates"
WEB_LOCALES = LOCALES_DIR / "web"

#: The contextual collection-action names added for G21.
MEMBER_KEYS = (
    "web.collections.member_move_up",
    "web.collections.member_move_down",
    "web.collections.member_save_role",
    "web.collections.member_save_pin",
    "web.collections.member_save_exclusion",
    "web.collections.member_remove",
)

PLACEHOLDER = re.compile(r"%\((\w+)\)s")


class Node:
    """One element of a parsed page, with its children."""

    def __init__(self, tag: str, attrs: dict[str, str]) -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[Node] = []

    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").split())

    def walk(self) -> list[Node]:
        found = [self]
        for child in self.children:
            found.extend(child.walk())
        return found

    def find(self, tag: str, *, contains: str = "") -> list[Node]:
        return [
            node
            for node in self.walk()
            if node.tag == tag and (not contains or contains in node.classes)
        ]


class Tree(HTMLParser):
    """A small element tree: enough to follow one member row's controls."""

    VOID = frozenset(
        {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("document", {})
        self.stack = [self.root]

    @classmethod
    def of(cls, text: str) -> Node:
        parser = cls()
        parser.feed(text)
        parser.close()
        return parser.root

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(tag, {name: value or "" for name, value in attrs})
        self.stack[-1].children.append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return


async def create_document(
    shell: Any, client: Any, *, title: str, blocks: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Create one document through the REST input a client posts."""
    response = await client.post(
        f"{shell.base}/api/v1/documents",
        json={
            "slug": f"a11y-{uuid4().hex[:8]}",
            "locale": "en",
            "title": title,
            "visibility": {},
            "blocks": blocks or [{"id": "p1", "type": "paragraph", "text": "Body."}],
        },
        headers=shell.bearer,
    )
    assert response.status_code == 201, response.text
    return response.json()


class TestEditorNames:
    """G18/G19: hidden at rest, but named and reachable per block."""

    async def test_every_block_view_toolbar_and_inserter_is_named_by_position(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = [
            {"id": "p1", "type": "paragraph", "text": "One."},
            {"id": "h1", "type": "heading", "level": 2, "text": "Two."},
            {"id": "c1", "type": "code", "language": "python", "text": "print(1)"},
        ]
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await create_document(shell, client, title="Named blocks", blocks=blocks)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}",
                    cookies=shell.cookies(),
                )

        assert page.status_code == 200
        html = page.text
        canvas = html[html.index("data-block-list") : html.index('id="block-palette"')]
        tree = Tree.of(canvas)

        views = tree.find("div", contains="cms-block-view")
        assert len(views) == len(blocks)
        names = [view.attrs["aria-label"] for view in views]
        assert len(set(names)) == len(names)
        for position, (name, kind) in enumerate(
            zip(names, ("Paragraph", "Heading", "Code"), strict=True)
        ):
            assert name.startswith(kind), name
            assert f"block {position + 1} of {len(blocks)}" in name, name
        assert not any(name in ("Edit block", "View block") for name in names)

        toolbars = tree.find("div", contains="cms-block-toolbar")
        toolbar_names = [toolbar.attrs["aria-label"] for toolbar in toolbars]
        assert len(set(toolbar_names)) == len(toolbar_names) == len(blocks)
        assert all(
            f"block {position + 1} of {len(blocks)}" in name
            for position, name in enumerate(toolbar_names)
        )

        inserters = tree.find("button", contains="cms-inserter-button")
        inserter_names = [button.attrs["aria-label"] for button in inserters]
        assert len(inserter_names) == len(blocks)
        assert len(set(inserter_names)) == len(inserter_names)
        assert all(name != "Insert block here" for name in inserter_names)
        for position, name in enumerate(inserter_names):
            assert f"block {position + 1}" in name, name

    def test_the_inserter_rows_are_not_counted_as_list_items(self) -> None:
        template = (TEMPLATES / "editor.html").read_text(encoding="utf-8")
        script = (STATIC / "editor.js").read_text(encoding="utf-8")

        assert 'class="cms-block-inserter" data-inserter' in template
        inserter = template[template.index('class="cms-block-inserter"') :]
        inserter = inserter[: inserter.index(">")]
        assert 'role="presentation"' in inserter
        assert 'inserter.setAttribute("role", "presentation")' in script

    def test_the_inserter_name_is_rebuilt_from_the_template_messages(self) -> None:
        script = (STATIC / "editor.js").read_text(encoding="utf-8")

        # The name comes from data-* attributes, never from a hardcoded label.
        assert "messages.insertAfter" in script
        assert 'opener.textContent = "＋"' in script
        assert "Insert block here" not in script
        # A reorder changes every position, so the labels are rebuilt.
        dragend = script[script.index('list.addEventListener("dragend"') :]
        dragend = dragend[: dragend.index("});")]
        assert "canvas.relabelAll()" in dragend

    def test_the_hover_only_controls_are_hidden_then_revealed_on_focus(self) -> None:
        sheet = (STATIC / "cms.css").read_text(encoding="utf-8")

        toolbar = sheet[sheet.index('[data-enhanced="true"] .cms-block-toolbar {') :]
        toolbar = toolbar[: toolbar.index("}")]
        assert "visibility: hidden" in toolbar
        assert "pointer-events: none" in toolbar
        assert "opacity: 0" in toolbar

        inserter = sheet[sheet.index(".cms-inserter-button {") :]
        inserter = inserter[: inserter.index("}")]
        assert "visibility: hidden" in inserter

        reveal = sheet[sheet.index('[data-enhanced="true"] .cms-block:focus-within') :]
        assert "visibility: visible" in reveal[: reveal.index("}")]
        assert '[data-enhanced="true"] .cms-block:focus-within + .cms-block-inserter' in sheet


class TestTitleFocus:
    """G20: the title input keeps the shared ring, the tint is an addition."""

    def test_the_document_title_does_not_suppress_its_outline(self) -> None:
        sheet = (STATIC / "cms.css").read_text(encoding="utf-8")

        rule = sheet[sheet.index(".doc-title:focus-visible {") :]
        rule = rule[: rule.index("}")]
        assert "outline: 2px solid var(--accent)" in rule
        assert "outline-offset" in rule
        assert "background: color-mix" in rule
        assert "outline: none" not in rule


class TestDocumentLinks:
    """G21: a repeated "Edit" names the document it edits."""

    async def test_each_edit_link_carries_its_document_title(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                first = await create_document(shell, client, title="Alpha draft")
                second = await create_document(shell, client, title="Beta draft")
                page = await client.get(f"{shell.base}/documents", cookies=shell.cookies())

        assert page.status_code == 200
        tree = Tree.of(page.text)
        links = tree.find("a", contains="cms-action")
        assert len(links) == 2
        names = [link.attrs["aria-label"] for link in links]
        assert len(set(names)) == len(names)
        assert any(first["document"]["title"] in name for name in names)
        assert any(second["document"]["title"] in name for name in names)
        assert all(name != "Edit" for name in names)


class TestCollectionMemberActions:
    """G21: every repeated member form and button names its member."""

    async def test_forms_and_buttons_carry_the_member_title(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                response = await client.post(
                    f"{shell.base}/api/v1/collections",
                    json={"slug": "handbook", "name": "Handbook"},
                    headers=shell.bearer,
                )
                assert response.status_code == 201, response.text
                collection = response.json()
                titles = ["First member", "Second member"]
                for title in titles:
                    created = await Calls.create_document(shell, client, title=title)
                    added = await client.post(
                        f"{shell.base}/collections/{collection['id']}/members",
                        data={
                            "csrf_token": CSRF_ALICE,
                            "document": created["document"]["id"],
                            "role": "chapter",
                        },
                        cookies=shell.cookies(),
                    )
                    assert added.status_code == 303, added.text
                page = await client.get(
                    f"{shell.base}/collections/{collection['id']}", cookies=shell.cookies()
                )

        assert page.status_code == 200
        tree = Tree.of(page.text)
        members = tree.find("li", contains="cms-member")
        assert len(members) == 2
        form_names: list[str] = []
        button_names: list[str] = []
        for member, title in zip(members, titles, strict=True):
            forms = [node for node in member.walk() if node.tag == "form"]
            assert len(forms) == 6
            names = [form.attrs.get("aria-label", "") for form in forms]
            assert all(title in name for name in names), (title, names)
            form_names.extend(names)
            buttons = [node for node in member.walk() if node.tag == "button"]
            assert buttons
            names = [button.attrs.get("aria-label", "") for button in buttons]
            assert all(title in name for name in names), (title, names)
            button_names.extend(names)
            # No button repeats a bare verb across members.
            assert not {
                "Move up",
                "Move down",
                "Save",
                "Remove",
                "Set role",
            } & set(names)
        assert len(set(form_names)) == len(form_names)
        assert len(set(button_names)) == len(button_names)


class TestCatalogue:
    """The new contextual names exist in all ten catalogues, placeholders kept."""

    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    def test_every_member_key_is_translated(self, locale: str) -> None:
        path = WEB_LOCALES / locale / "LC_MESSAGES" / "messages.po"
        with path.open("rb") as stream:
            catalogue = read_po(stream)

        for key in MEMBER_KEYS:
            message = catalogue.get(key)
            assert message is not None and message.string, (locale, key)
            assert set(PLACEHOLDER.findall(message.string)) == {"title"}, (locale, key)

    def test_the_template_carries_every_member_key(self) -> None:
        with (WEB_LOCALES / "messages.pot").open("rb") as stream:
            template = read_po(stream)

        for key in MEMBER_KEYS:
            assert template.get(key) is not None, key
