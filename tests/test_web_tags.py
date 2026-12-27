# tests/test_web_tags.py
"""The tag surfaces of the Web shell, rendered on SQLite and a fake browser.

Static rendering and one write round trip: the tag index, a tag page, the
documents filter, the editor's tag form, the autocomplete JSON, the reading
page strip, Arabic right-to-left and the feed categories. No PostgreSQL and no
Keycloak, like every other Web shell test.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from test_web_surface import CSRF_ALICE, WebShell, sqlite_shell

WEB = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web"
STATIC = WEB / "static"
TEMPLATES = WEB / "templates"
TAGS_CSS = STATIC / "tags.css"


class Tagged:
    """Create documents carrying tags through the REST surface."""

    @staticmethod
    async def create(
        shell: WebShell,
        client: httpx.AsyncClient,
        *,
        tags: tuple[str, ...],
        title: str = "Notes",
        visibility: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/documents",
            json={
                "slug": f"doc-{uuid4().hex[:8]}",
                "title": title,
                "tags": list(tags),
                "visibility": visibility or {},
                "blocks": [{"id": "b1", "type": "paragraph", "text": "Body."}],
            },
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return response.json()

    @staticmethod
    async def publish(
        shell: WebShell,
        client: httpx.AsyncClient,
        document: dict[str, Any],
    ) -> None:
        response = await client.post(
            f"{shell.base}/api/v1/documents/{document['document']['id']}/publications",
            json={"version_id": document["head"]["id"]},
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text

    @staticmethod
    async def tag_id(
        shell: WebShell,
        client: httpx.AsyncClient,
        prefix: str,
    ) -> str:
        response = await client.get(
            f"{shell.base}/tags/autocomplete",
            params={"q": prefix},
            cookies=shell.cookies(),
        )
        assert response.status_code == 200, response.text
        items = response.json()["items"]
        assert items, response.text
        return items[0]["id"]


class TestTagIndex:
    """The tag index shows only the viewers' admitted counts."""

    async def test_counts_are_viewer_admitted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                public = await Tagged.create(
                    shell,
                    client,
                    tags=("shared", "public-only"),
                    title="Public",
                    visibility={"audience": "public"},
                )
                await Tagged.publish(shell, client, public)
                await Tagged.create(
                    shell,
                    client,
                    tags=("shared", "internal"),
                    title="Private",
                )
                alice = await client.get(f"{shell.base}/tags", cookies=shell.cookies())
                bob = await client.get(f"{shell.base}/tags", cookies=shell.cookies("bob"))
                anonymous = await client.get(f"{shell.base}/tags")

        assert "shared" in alice.text and "internal" in alice.text
        assert "public-only" in alice.text
        assert "internal" not in bob.text
        assert "internal" not in anonymous.text
        assert "shared" in anonymous.text
        # Alice owns the private document; the other viewers do not count it.
        assert "2 documents" in alice.text
        assert "1 document" in anonymous.text

    async def test_empty_vocabulary_renders_its_empty_state(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                response = await client.get(f"{shell.base}/tags", cookies=shell.cookies())
        assert response.status_code == 200
        assert "No tags yet." in response.text


class TestTagPage:
    """One tag page lists admitted documents and never widens visibility."""

    async def test_the_page_lists_public_documents_for_anonymous(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                public = await Tagged.create(
                    shell,
                    client,
                    tags=("architecture",),
                    title="Public architecture",
                    visibility={"audience": "public"},
                )
                await Tagged.publish(shell, client, public)
                await Tagged.create(
                    shell,
                    client,
                    tags=("architecture",),
                    title="Private architecture",
                )
                tag_id = await Tagged.tag_id(shell, client, "architecture")
                anonymous = await client.get(f"{shell.base}/tags/{tag_id}")
                owner = await client.get(f"{shell.base}/tags/{tag_id}", cookies=shell.cookies())

        assert anonymous.status_code == 200
        assert "Public architecture" in anonymous.text
        assert "Private architecture" not in anonymous.text
        assert "Private architecture" in owner.text
        assert 'data-tag-name="architecture"' in anonymous.text

    async def test_an_unknown_tag_is_a_not_found(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                response = await client.get(f"{shell.base}/tags/{uuid4()}", cookies=shell.cookies())
        assert response.status_code == 404
        assert "domain.tag.not_found" not in response.text
        assert "The tag was not found." in response.text


class TestDocumentsFilter:
    """``/documents?tag=<name>`` narrows the list, never the audience."""

    async def test_the_filter_shows_only_admitted_documents(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                await Tagged.create(
                    shell,
                    client,
                    tags=("filtered",),
                    title="Alice filtered",
                )
                await Tagged.create(
                    shell,
                    client,
                    tags=("filtered",),
                    title="Public filtered",
                    visibility={"audience": "public"},
                )
                alice = await client.get(
                    f"{shell.base}/documents",
                    params={"tag": "filtered"},
                    cookies=shell.cookies(),
                )
                bob = await client.get(
                    f"{shell.base}/documents",
                    params={"tag": "filtered"},
                    cookies=shell.cookies("bob"),
                )
                clear = await client.get(f"{shell.base}/documents", cookies=shell.cookies())

        assert "Alice filtered" in alice.text
        assert "Public filtered" in alice.text
        assert "Alice filtered" not in bob.text
        assert "Public filtered" in bob.text
        assert "Documents tagged" in alice.text
        assert "Clear filter" in alice.text
        # Without the filter the clear link is not offered.
        assert "Clear filter" not in clear.text


class TestEditorForm:
    """The Meta rail edits tags through a plain, CSRF-protected form."""

    async def test_the_editor_renders_the_form_and_the_chips(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Tagged.create(shell, client, tags=("Rust", "cms"))
                document_id = document["document"]["id"]
                page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())

        assert page.status_code == 200
        assert f'action="/edit/{document_id}/tags"' in page.text
        assert 'name="tags"' in page.text
        assert "cms, Rust" in page.text
        assert "data-tag-form" in page.text
        assert "data-tag-input" in page.text
        assert "tag-suggestions" in page.text
        assert "tags.js" in page.text
        assert CSRF_ALICE in page.text

    async def test_the_primary_tag_is_stored_and_preselected(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Tagged.create(shell, client, tags=("Rust", "cms"))
                document_id = document["document"]["id"]
                submitted = await client.post(
                    f"{shell.base}/edit/{document_id}/tags",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "tags": "Rust, cms",
                        "primary": "Rust",
                    },
                    cookies=shell.cookies(),
                )
                primary = await shell.container.services.tags.primary_name(UUID(document_id))
                editor = await client.get(
                    f"{shell.base}/edit/{document_id}", cookies=shell.cookies()
                )
        assert submitted.status_code == 303
        assert primary == "Rust"
        assert 'name="primary"' in editor.text
        assert '<option value="Rust" selected>' in editor.text

    async def test_the_no_javascript_form_replaces_the_set(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Tagged.create(shell, client, tags=("Rust",))
                document_id = document["document"]["id"]
                revision = document["document"]["revision"]
                submitted = await client.post(
                    f"{shell.base}/edit/{document_id}/tags",
                    data={"csrf_token": CSRF_ALICE, "tags": "Rust, #Go\ncms & more"},
                    cookies=shell.cookies(),
                )
                detail = await client.get(
                    f"{shell.base}/api/v1/documents/{document_id}",
                    headers=shell.bearer,
                )
                reading = await client.get(
                    f"{shell.base}/documents/{document_id}", cookies=shell.cookies()
                )

        assert submitted.status_code == 303
        assert submitted.headers["location"].endswith(
            f"/edit/{document_id}?tab=meta&tags_changed=1"
        )
        payload = detail.json()
        assert payload["document"]["tags"] == ["cms & more", "Go", "Rust"]
        assert payload["document"]["revision"] == revision
        assert "cms-tag-strip" in reading.text
        for name in ("cms &amp; more", "Go", "Rust"):
            assert name in reading.text

    async def test_a_post_without_csrf_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Tagged.create(shell, client, tags=("Rust",))
                response = await client.post(
                    f"{shell.base}/edit/{document['document']['id']}/tags",
                    data={"tags": "Go"},
                    cookies=shell.cookies(),
                )
        assert response.status_code == 403

    async def test_too_many_names_are_refused_with_the_editor(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Tagged.create(shell, client, tags=("Rust",))
                response = await client.post(
                    f"{shell.base}/edit/{document['document']['id']}/tags",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "tags": ",".join(f"tag-{index}" for index in range(33)),
                    },
                    cookies=shell.cookies(),
                )
        assert response.status_code == 422
        assert "at most 32 names" in response.text


class TestRestAction:
    """The same ActionSpec is reachable as ``PUT /api/v1/documents/{id}/tags``."""

    async def test_the_rest_action_replaces_the_set_without_a_version(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Tagged.create(shell, client, tags=("old",))
                document_id = document["document"]["id"]
                revision = document["document"]["revision"]
                response = await client.put(
                    f"{shell.base}/api/v1/documents/{document_id}/tags",
                    json={"tags": ["#Go", "old"], "expected_revision": revision},
                    headers=shell.bearer,
                )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["document"]["tags"] == ["Go", "old"]
        assert payload["document"]["revision"] == revision
        assert [item["name"] for item in payload["tags"]] == ["Go", "old"]


class TestAutocomplete:
    """The autocomplete is a bounded, prefix-matched JSON list."""

    async def test_prefix_matching_and_the_bound(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                await Tagged.create(
                    shell,
                    client,
                    tags=tuple(f"rust-{index}" for index in range(12)),
                )
                await Tagged.create(shell, client, tags=("python",))
                response = await client.get(
                    f"{shell.base}/tags/autocomplete",
                    params={"q": "rus"},
                    cookies=shell.cookies(),
                )
        assert response.status_code == 200
        items = response.json()["items"]
        assert 0 < len(items) <= 10
        for item in items:
            assert set(item) == {"id", "name"}
            assert item["name"].lower().startswith("rust-")
        assert "python" not in [item["name"] for item in items]

    async def test_an_unknown_prefix_is_an_empty_list(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                response = await client.get(
                    f"{shell.base}/tags/autocomplete",
                    params={"q": "nothing-matches"},
                    cookies=shell.cookies(),
                )
        assert response.json() == {"items": []}


class TestReadingPage:
    """The reading page carries the tag strip and schema.org keywords."""

    async def test_public_reading_page_shows_chips_and_keywords(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Tagged.create(
                    shell,
                    client,
                    tags=("Rust", "指南"),
                    title="Public tagged",
                    visibility={"audience": "public"},
                )
                await Tagged.publish(shell, client, document)
                page = await client.get(f"{shell.base}/documents/{document['document']['id']}")
                tag_id = await Tagged.tag_id(shell, client, "Rust")
        assert "cms-tag-strip" in page.text
        assert f"/tags/{tag_id}" in page.text
        assert "Rust" in page.text and "指南" in page.text
        assert '"keywords"' in page.text

    async def test_a_private_reading_page_hides_its_tags_from_anonymous(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Tagged.create(shell, client, tags=("internal",), title="Private")
                response = await client.get(f"{shell.base}/documents/{document['document']['id']}")
        assert response.status_code == 404
        assert "internal" not in response.text


class TestFeedCategories:
    """A public feed entry carries its categories; a private tag never leaks."""

    async def test_the_site_feed_carries_public_categories_only(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                public = await Tagged.create(
                    shell,
                    client,
                    tags=("feed-public",),
                    title="Feed public",
                    visibility={"audience": "public"},
                )
                await Tagged.publish(shell, client, public)
                await Tagged.create(shell, client, tags=("feed-private",), title="Feed private")
                feed = await client.get(f"{shell.base}/feed")
        assert feed.status_code == 200
        assert "<category>feed-public</category>" in feed.text
        assert "feed-private" not in feed.text


class TestTagChips:
    """The chip is one component shared by the index, the tag page and reading."""

    def test_the_chip_rule_lives_where_every_page_can_load_it(self) -> None:
        sheet = TAGS_CSS.read_text(encoding="utf-8")
        assert ".cms-chip {" in sheet
        article = (STATIC / "article.css").read_text(encoding="utf-8")
        assert ".cms-chip {" not in article

    def test_the_tag_templates_link_the_sheet_that_styles_chips(self) -> None:
        for name in ("tags.html", "document.html"):
            template = (TEMPLATES / name).read_text(encoding="utf-8")
            assert "/web-assets/tags.css" in template
            assert "cms-chip" in template


class TestRightToLeft:
    """Arabic renders right to left and the stylesheet names no physical side."""

    async def test_the_tag_index_is_right_to_left_in_arabic(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                await Tagged.create(shell, client, tags=("Rust",))
                response = await client.get(
                    f"{shell.base}/tags",
                    cookies={**shell.cookies(), "RHOSOCIAL_LOCALE": "ar"},
                )
        assert response.status_code == 200
        assert 'lang="ar" dir="rtl"' in response.text
        assert "كل الوسوم" in response.text
        assert "Rust" in response.text

    async def test_the_tag_stylesheet_uses_logical_properties(self) -> None:
        css = TAGS_CSS.read_text(encoding="utf-8")
        for physical in ("left:", "right:", "margin-left", "margin-right"):
            assert physical not in css
        assert "margin-inline" in css or "margin-block" in css


class TestAdminTags:
    """The management page edits, renames and merges the vocabulary."""

    async def test_anonymous_management_is_a_login_redirect(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                page = await client.get(f"{shell.base}/admin/tags")
        assert page.status_code == 303
        assert "/auth/login" in page.headers["location"]

    async def test_the_page_lists_every_tag_with_its_archive_fields(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                await Tagged.create(shell, client, tags=("Rust", "cms"))
                page = await client.get(f"{shell.base}/admin/tags", cookies=shell.cookies())
        assert page.status_code == 200
        assert "data-tag-admin" in page.text
        assert "Rust" in page.text and "cms" in page.text
        assert 'name="slug"' in page.text
        assert 'name="operation" value="rename"' in page.text
        assert 'name="operation" value="merge"' in page.text
        assert 'name="operation" value="cleanup"' in page.text
        assert CSRF_ALICE in page.text

    async def test_an_update_sets_the_archive_and_the_slug_answers(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                await Tagged.create(shell, client, tags=("Rust",))
                management = await client.get(f"{shell.base}/admin/tags", cookies=shell.cookies())
                found = re.search(r'data-tag-id="([^"]+)">\s*<h2>Rust', management.text)
                assert found is not None
                submitted = await client.post(
                    f"{shell.base}/admin/tags",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "operation": "update",
                        "tag_id": found.group(1),
                        "slug": "rust-lang",
                        "description": "Systems language",
                        "seo_title": "Rust notes",
                        "seo_description": "Everything about Rust",
                        "noindex": "1",
                    },
                    cookies=shell.cookies(),
                )
                archive = await client.get(f"{shell.base}/tags/rust-lang", cookies=shell.cookies())
        assert submitted.status_code == 303
        assert "saved=1" in submitted.headers["location"]
        assert archive.status_code == 200
        assert "Systems language" in archive.text
        assert 'name="robots" content="noindex"' in archive.text
        assert 'property="og:title" content="Rust notes"' in archive.text
        assert 'rel="canonical" href="https://cms.example.com/tags/rust-lang"' in archive.text

    async def test_a_rename_changes_the_display_name_but_not_the_slug(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                await Tagged.create(shell, client, tags=("Rust",))
                management = await client.get(f"{shell.base}/admin/tags", cookies=shell.cookies())
                found = re.search(r'data-tag-id="([^"]+)">\s*<h2>Rust', management.text)
                assert found is not None
                submitted = await client.post(
                    f"{shell.base}/admin/tags",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "operation": "rename",
                        "tag_id": found.group(1),
                        "name": "Rustlang",
                    },
                    cookies=shell.cookies(),
                )
                index = await client.get(f"{shell.base}/tags", cookies=shell.cookies())
                archive = await client.get(f"{shell.base}/tags/rust", cookies=shell.cookies())
        assert submitted.status_code == 303
        assert "Rustlang" in index.text
        assert archive.status_code == 200
        assert "Rustlang" in archive.text

    async def test_a_merge_leaves_the_source_out_of_the_index(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                await Tagged.create(shell, client, tags=("old", "new"))
                management = await client.get(f"{shell.base}/admin/tags", cookies=shell.cookies())
                source = re.search(r'data-tag-id="([^"]+)">\s*<h2>old', management.text)
                target = re.search(r'data-tag-id="([^"]+)">\s*<h2>new', management.text)
                assert source is not None and target is not None
                submitted = await client.post(
                    f"{shell.base}/admin/tags",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "operation": "merge",
                        "tag_id": source.group(1),
                        "target_id": target.group(1),
                    },
                    cookies=shell.cookies(),
                )
                index = await client.get(f"{shell.base}/tags", cookies=shell.cookies())
        assert submitted.status_code == 303
        assert "new" in index.text
        assert ">old<" not in index.text
