# tests/test_web_article_meta.py
"""Reading-page affordances: the collection strip, the metadata control and
anchored jumps.

The pages are built on SQLite and rendered through the ordinary Web surface;
the identity is the fake browser session of the other Web tests. The browser
side of the metadata control is verified statically (the template hooks and
the persistence the script performs), because nothing here runs a JavaScript
engine.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from test_app_shell import ALL_SCOPES, Environments
from test_settings import Environments as IdentityEnvironments
from test_web_surface import CSRF_ALICE, Calls, FakeBrowser, sqlite_shell

from rhosocial.cms.adapters.identity.base import Principal
from rhosocial.cms.adapters.web.base import BrowserIdentity
from rhosocial.cms.i18n import LOCALE_COOKIE
from rhosocial.cms.settings import (
    DEFAULT_ARTICLE_META,
    ArticleMetaField,
    ConfigurationError,
    Settings,
)

PUBLIC = {"audience": "public"}


class Articles:
    """Creating and publishing documents through the REST surface."""

    @staticmethod
    async def create(
        shell: Any,
        client: Any,
        *,
        title: str = "Story",
        blocks: list[dict[str, Any]] | None = None,
        text: str = "Body.",
    ) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/documents",
            json={
                "slug": f"article-{uuid4().hex[:8]}",
                "title": title,
                "visibility": PUBLIC,
                "blocks": blocks or [{"id": "b1", "type": "paragraph", "text": text}],
            },
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return cast(dict[str, Any], response.json())

    @staticmethod
    async def publish(
        shell: Any,
        client: Any,
        document: dict[str, Any],
        *,
        public: bool = True,
    ) -> str:
        document_id = str(document["document"]["id"])
        if public:
            await Calls.publish(shell, client, document_id, document["head"]["id"])
        return document_id


class Collections:
    """Creating a collection and putting one document in it."""

    @staticmethod
    async def create(
        shell: Any,
        client: Any,
        *,
        slug: str = "gallery",
        name: str = "Multilingual Gallery",
    ) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/collections",
            json={"slug": slug, "name": name},
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return cast(dict[str, Any], response.json())

    @staticmethod
    async def add(
        shell: Any,
        client: Any,
        collection_id: str,
        document_id: str,
    ) -> None:
        response = await client.post(
            f"{shell.base}/collections/{collection_id}/members",
            data={"csrf_token": CSRF_ALICE, "document": document_id, "role": "chapter"},
            cookies=shell.cookies(),
        )
        assert response.status_code < 400, response.text


class Browsers:
    """A browser identity that carries a display name for the author."""

    @staticmethod
    def named(subject: str, name: str) -> FakeBrowser:
        identity = BrowserIdentity(
            principal=Principal(subject=subject, scopes=ALL_SCOPES, display_name=name),
            csrf_token=CSRF_ALICE,
            csrf_digest=hashlib.sha256(CSRF_ALICE.encode("utf-8")).hexdigest(),
        )
        return FakeBrowser(sessions={f"{subject}-session": identity})


class Paths:
    """Where the reading page's own assets live."""

    ROOT = Path(__file__).resolve().parent.parent
    STATIC = ROOT / "src/rhosocial/cms/adapters/web/static"
    TEMPLATES = ROOT / "src/rhosocial/cms/adapters/web/templates"


class TestCollectionStrip:
    """The article says which collections it belongs to, in one small line."""

    async def test_the_strip_lists_and_links_the_collections(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client)
                document_id = await Articles.publish(shell, client, article)
                gallery = await Collections.create(shell, client)
                walkthrough = await Collections.create(
                    shell, client, slug="walkthrough", name="Walkthrough"
                )
                await Collections.add(shell, client, gallery["id"], document_id)
                await Collections.add(shell, client, walkthrough["id"], document_id)
                page = await client.get(f"{shell.base}/documents/{document_id}")

        assert page.status_code == 200
        assert "cms-collection-strip" in page.text
        assert "Multilingual Gallery" in page.text
        assert "Walkthrough" in page.text
        assert f'href="/collections/{gallery["id"]}"' in page.text
        assert f'href="/collections/{walkthrough["id"]}"' in page.text

    async def test_no_strip_when_the_article_belongs_to_no_collection(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client)
                document_id = await Articles.publish(shell, client, article)
                page = await client.get(f"{shell.base}/documents/{document_id}")

        assert page.status_code == 200
        assert "cms-collection-strip" not in page.text
        assert "Collections" not in page.text

    async def test_the_editor_document_head_carries_the_strip(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client)
                document_id = article["document"]["id"]
                gallery = await Collections.create(shell, client)
                await Collections.add(shell, client, gallery["id"], document_id)
                editor = await client.get(
                    f"{shell.base}/edit/{document_id}", cookies=shell.cookies()
                )

        assert editor.status_code == 200
        assert "cms-collection-strip" in editor.text
        assert "Multilingual Gallery" in editor.text
        assert f'href="/collections/{gallery["id"]}"' in editor.text

    async def test_the_editor_context_sits_above_the_title_outside_the_meta_row(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client)
                document_id = article["document"]["id"]
                gallery = await Collections.create(shell, client)
                await Collections.add(shell, client, gallery["id"], document_id)
                editor = await client.get(
                    f"{shell.base}/edit/{document_id}", cookies=shell.cookies()
                )

        html = editor.text
        head = html[html.index('<header class="doc-head">') : html.index('class="doc-meta"')]
        assert "doc-context" in head
        assert "Multilingual Gallery" in head
        assert head.index("doc-context") < head.index('id="doc-title"')
        meta = html[html.index('class="doc-meta"') : html.index('class="doc-head__actions"')]
        assert "cms-collection-strip" not in meta

    async def test_the_editor_context_names_the_role_and_position(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client)
                document_id = article["document"]["id"]
                gallery = await Collections.create(shell, client)
                await Collections.add(shell, client, gallery["id"], document_id)
                editor = await client.get(
                    f"{shell.base}/edit/{document_id}", cookies=shell.cookies()
                )

        assert "Chapter" in editor.text
        assert "doc-context--single" in editor.text

    async def test_the_editor_title_keeps_its_own_language_and_direction(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client, title="عنوان عربي")
                document_id = article["document"]["id"]
                editor = await client.get(
                    f"{shell.base}/edit/{document_id}", cookies=shell.cookies()
                )

        assert 'dir="auto"' in editor.text
        assert 'lang="en"' in editor.text
        assert "عنوان عربي" in editor.text
        # The document language, not the interface language, is the badge.
        assert 'class="badge badge--muted numeric" dir="ltr">en</span>' in editor.text

    @pytest.mark.parametrize("language", ["en", "zh_CN", "ar", "fr", "ru", "es"])
    async def test_the_editor_context_renders_in_every_language(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, language: str
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client)
                document_id = article["document"]["id"]
                gallery = await Collections.create(shell, client)
                await Collections.add(shell, client, gallery["id"], document_id)
                editor = await client.get(
                    f"{shell.base}/edit/{document_id}",
                    cookies={**shell.cookies(), LOCALE_COOKIE: language},
                )

        html = editor.text
        assert editor.status_code == 200
        assert "doc-context" in html
        assert "Multilingual Gallery" in html
        assert html.index("doc-context") < html.index('id="doc-title"')
        if language == "ar":
            assert 'dir="rtl"' in html
            assert "المجموعات" in html

    async def test_the_collection_context_keeps_one_h1(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from test_a11y_markup import Elements

        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client)
                document_id = article["document"]["id"]
                gallery = await Collections.create(shell, client)
                await Collections.add(shell, client, gallery["id"], document_id)
                editor = await client.get(
                    f"{shell.base}/edit/{document_id}", cookies=shell.cookies()
                )

        elements = Elements.of(editor.text)
        assert len(elements.named("h1")) == 1
        canvas = [
            attrs
            for attrs in elements.named("section")
            if "editor-canvas" in attrs.get("class", "")
        ]
        assert canvas and canvas[0].get("aria-labelledby") == "doc-title-heading"

    def test_the_context_wraps_and_the_title_can_break(self) -> None:
        css = (Paths.STATIC / "cms.css").read_text(encoding="utf-8")

        context = css[css.index(".doc-context {") :]
        context = context[: context.index("}")]
        assert "display: flex" in context
        assert "flex-wrap: wrap" in context
        assert "min-inline-size: 0" in context

        title = css[css.index(".doc-title {") :]
        title = title[: title.index("}")]
        assert "min-inline-size: 0" in title
        assert "overflow-wrap: anywhere" in title
        assert "white-space: nowrap" not in title


class TestArticleMeta:
    """The metadata row and the reader's one control over it."""

    async def test_defaults_match_the_deployment_setting(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings = Environments.settings(
            tmp_path, CMS_ENABLE_WEB="1", CMS_ARTICLE_META="updated,version"
        )
        async with sqlite_shell(tmp_path, monkeypatch, settings=settings) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client)
                document_id = await Articles.publish(shell, client, article)
                page = await client.get(f"{shell.base}/documents/{document_id}")

        assert page.status_code == 200
        assert '<input type="checkbox" data-meta-toggle="updated" checked>' in page.text
        assert '<input type="checkbox" data-meta-toggle="version" checked>' in page.text
        assert '<input type="checkbox" data-meta-toggle="words" checked>' not in page.text
        assert 'data-meta-field="updated" hidden' not in page.text
        assert 'data-meta-field="words" hidden' in page.text

    async def test_every_field_has_a_checkbox_except_the_unavailable_author(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client, text="One two three.")
                document_id = await Articles.publish(shell, client, article)
                page = await client.get(f"{shell.base}/documents/{document_id}")

        fields = ("updated", "words", "reading_time", "version")
        for field in fields:
            assert f'data-meta-toggle="{field}"' in page.text, field
        assert 'data-meta-toggle="author"' not in page.text
        assert re.search(r'<details class="cms-article-info"', page.text)

    async def test_the_author_is_omitted_without_a_display_name(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client)
                document_id = await Articles.publish(shell, client, article)
                page = await client.get(f"{shell.base}/documents/{document_id}")

        assert 'data-meta-field="author"' not in page.text
        assert 'data-meta-toggle="author"' not in page.text
        # The opaque subject never reaches the metadata row.
        row = page.text.split('<div class="cms-document-meta">', 1)[1].split("</div>", 1)[0]
        assert "alice" not in row

    async def test_the_author_display_name_comes_from_the_identity_projection(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        browser = Browsers.named("alice", "Alice Example")
        async with sqlite_shell(tmp_path, monkeypatch, browser=browser) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client)
                document_id = await Articles.publish(shell, client, article)
                page = await client.get(
                    f"{shell.base}/documents/{document_id}", cookies=shell.cookies()
                )

        assert 'data-meta-field="author"' in page.text
        assert "Alice Example" in page.text
        assert '<input type="checkbox" data-meta-toggle="author" checked>' in page.text

    async def test_reading_time_is_computed_from_the_word_count(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = " ".join(["word"] * 250)
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client, text=text)
                document_id = await Articles.publish(shell, client, article)
                page = await client.get(f"{shell.base}/documents/{document_id}")

        assert "250 words" in page.text
        # 250 words at 200 per minute is one and a quarter minutes: two whole
        # minutes. The browser never computes this number.
        assert "2 min read" in page.text
        assert "200 words per minute" in page.text

    def test_the_choice_is_persisted_through_local_storage_and_a_cookie(self) -> None:
        script = (Paths.STATIC / "article.js").read_text(encoding="utf-8")

        assert "cms-article-meta" in script
        assert "RHOSOCIAL_ARTICLE_META" in script
        assert "localStorage.setItem" in script
        assert "document.cookie" in script
        assert "data-meta-toggle" in script

    async def test_arabic_keeps_the_rtl_page_and_translates_the_controls(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client)
                document_id = await Articles.publish(shell, client, article)
                gallery = await Collections.create(shell, client)
                await Collections.add(shell, client, gallery["id"], document_id)
                cookies = {**shell.cookies(), LOCALE_COOKIE: "ar"}
                page = await client.get(f"{shell.base}/documents/{document_id}", cookies=cookies)

        assert page.status_code == 200
        assert 'lang="ar" dir="rtl"' in page.text
        assert "المجموعات" in page.text
        assert "آخر تحديث" in page.text
        assert "وقت القراءة" in page.text
        assert 'data-meta-toggle="updated"' in page.text


class TestAnchors:
    """Fragment links land below the sticky header and flash the target."""

    BLOCKS: list[dict[str, Any]] = [
        {
            "id": "h1",
            "type": "heading",
            "level": 2,
            "content": [{"kind": "text", "text": "Section one"}],
        },
        {"id": "fig1", "type": "image", "media_id": str(uuid4()), "alt": "Diagram"},
        {
            "id": "p1",
            "type": "paragraph",
            "content": [
                {"kind": "text", "text": "See "},
                {"kind": "reference", "target": "fig1"},
            ],
        },
        {
            "id": "p2",
            "type": "paragraph",
            "content": [
                {"kind": "text", "text": "See the note"},
                {"kind": "footnote_ref", "target": "note1"},
            ],
        },
        {
            "id": "note1",
            "type": "paragraph",
            "content": [{"kind": "text", "text": "The note body."}],
        },
    ]

    async def test_references_footnotes_and_headings_carry_fragment_targets(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Articles.create(shell, client, blocks=self.BLOCKS)
                document_id = await Articles.publish(shell, client, article)
                page = await client.get(f"{shell.base}/documents/{document_id}")

        assert page.status_code == 200
        assert 'id="block-h1"' in page.text
        assert 'id="block-fig1"' in page.text
        assert 'href="#block-fig1"' in page.text
        assert 'id="block-note1"' in page.text
        assert 'href="#block-note1"' in page.text

    def test_the_flash_hook_and_the_reduced_motion_rule_exist(self) -> None:
        script = (Paths.STATIC / "article.js").read_text(encoding="utf-8")
        sheet = (Paths.STATIC / "article.css").read_text(encoding="utf-8")

        assert "cms-anchor-flash" in script
        assert "history.pushState" in script
        assert "prefers-reduced-motion" in script
        assert "getBoundingClientRect" in script
        assert ".cms-anchor-flash" in sheet
        assert "prefers-reduced-motion" in sheet
        assert "scroll-margin-block-start" in sheet
        assert "--cms-anchor-offset" in sheet

    def test_the_reading_templates_link_the_article_assets(self) -> None:
        document = (Paths.TEMPLATES / "document.html").read_text(encoding="utf-8")
        preview = (Paths.TEMPLATES / "preview.html").read_text(encoding="utf-8")

        for template in (document, preview):
            assert "/web-assets/article.css" in template
            assert "/web-assets/article.js" in template
            assert "data-meta-field" in template
            assert "data-meta-toggle" in template


class TestArticleMetaSetting:
    """CMS_ARTICLE_META is a closed vocabulary read once at startup."""

    def test_the_default_lists_every_field(self) -> None:
        settings = Settings.from_env(IdentityEnvironments.local())

        assert settings.article_meta == DEFAULT_ARTICLE_META

    def test_the_setting_names_the_default_visible_fields(self) -> None:
        settings = Settings.from_env(IdentityEnvironments.local(CMS_ARTICLE_META="version,updated"))

        assert settings.article_meta == (
            ArticleMetaField.VERSION,
            ArticleMetaField.UPDATED,
        )

    def test_an_unknown_field_is_refused_at_startup(self) -> None:
        with pytest.raises(ConfigurationError, match="CMS_ARTICLE_META"):
            Settings.from_env(IdentityEnvironments.local(CMS_ARTICLE_META="updated,reading"))
