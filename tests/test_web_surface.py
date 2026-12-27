# tests/test_web_surface.py
"""The Web surface end to end, on SQLite and on a fake browser identity.

No PostgreSQL, no Keycloak and no browser: the session cookie is resolved by a
fake authenticator, and the pages go through the same services and
ActiveRecord repositories as production.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlite_support import SqliteEnvironment
from test_app_shell import ALL_SCOPES, Environments, FakeIdentity, NoopStorage, memory_repositories

from rhosocial.cms.adapters.identity.base import Principal
from rhosocial.cms.adapters.web.base import BrowserIdentity
from rhosocial.cms.app import CmsApplications, UnsupportedSurfaceError
from rhosocial.cms.container import Container
from rhosocial.cms.i18n import (
    DEFAULT_LOCALE,
    LOCALE_COOKIE,
    SUPPORTED_LOCALES,
    LocaleFormat,
    resolve_locale,
    switcher,
    text_direction,
    translations,
)
from rhosocial.cms.settings import Settings

CSRF_ALICE = "csrf-token-alice"
CSRF_BOB = "csrf-token-bob"

#: One label per catalogue, so a load failure or an empty file cannot pass.
DOCUMENTS_LABEL = {
    "en": "Documents",
    "zh_CN": "文档",
    "ar": "المستندات",
    "fr": "Documents",
    "ru": "Документы",
    "es": "Documentos",
    "de": "Dokumente",
    "ja": "文書",
    "pt": "Documentos",
    "ko": "문서",
}


class FakeBrowser:
    """One session cookie maps to one browser identity; the rest is anonymous."""

    def __init__(self, sessions: dict[str, BrowserIdentity] | None = None) -> None:
        self._sessions = sessions or {
            "alice-session": FakeBrowser.session("alice", CSRF_ALICE),
            "bob-session": FakeBrowser.session("bob", CSRF_BOB),
        }

    @staticmethod
    def session(subject: str, csrf: str) -> BrowserIdentity:
        """A browser identity whose CSRF cookie is bound to a session digest."""
        return BrowserIdentity(
            principal=Principal(subject=subject, scopes=ALL_SCOPES),
            csrf_token=csrf,
            csrf_digest=hashlib.sha256(csrf.encode("utf-8")).hexdigest(),
        )

    async def authenticate(self, cookies: Any, headers: Any) -> BrowserIdentity | None:
        del headers
        return self._sessions.get(cookies.get("RHOSOCIAL_SESSION"))


class WebShell:
    """One assembled CMS with REST and Web mounted, plus a cookie jar."""

    def __init__(
        self,
        settings: Settings,
        *,
        storage: Any,
        browser: FakeBrowser,
        repositories: Any,
        completion: Any = None,
    ) -> None:
        self.settings = settings
        self.browser = browser
        self.container = Container.from_settings(
            settings,
            storage=storage,
            identity=FakeIdentity(),
            repositories=repositories,
            browser=browser,
            completion=completion,
        )
        self.applications = CmsApplications.from_container(self.container)
        self.app = FastAPI()
        self.applications.mount_rest(self.app, prefix=settings.base_path, probes=False)
        self.applications.mount_web(self.app, prefix=settings.base_path)

    @property
    def base(self) -> str:
        return self.settings.base_path

    def client(self, **kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver",
            follow_redirects=False,
            **kwargs,
        )

    def cookies(self, subject: str = "alice") -> dict[str, str]:
        if subject == "bob":
            return {"RHOSOCIAL_SESSION": "bob-session", "csrf_token": CSRF_BOB}
        return {"RHOSOCIAL_SESSION": "alice-session", "csrf_token": CSRF_ALICE}

    @property
    def bearer(self) -> dict[str, str]:
        return {"Authorization": "Bearer alice-token"}


class Calls:
    """Requests and form payloads shared by the Web tests."""

    @staticmethod
    async def create_document(
        shell: WebShell,
        client: httpx.AsyncClient,
        *,
        title: str = "Notes",
        visibility: dict[str, Any] | None = None,
        text: str = "Body.",
        kind: str = "article",
        layout: str = "article",
    ) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/documents",
            json={
                "slug": f"doc-{uuid4().hex[:8]}",
                "title": title,
                "kind": kind,
                "layout": layout,
                "visibility": visibility or {},
                "blocks": [{"id": "b1", "type": "paragraph", "text": text}],
            },
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return response.json()

    @staticmethod
    async def publish(
        shell: WebShell,
        client: httpx.AsyncClient,
        document_id: str,
        version_id: str,
    ) -> None:
        response = await client.post(
            f"{shell.base}/api/v1/documents/{document_id}/publications",
            json={"version_id": version_id},
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text

    @staticmethod
    def row_fields(blocks: Any) -> dict[str, list[str]]:
        """Repeated form fields for an existing block list."""
        return {
            "block_id": [block.id for block in blocks.root],
            "block_type": [block.type for block in blocks.root],
            "block_text": [getattr(block, "plain_text", "") for block in blocks.root],
            "block_extra": [
                json.dumps(
                    {
                        key: value
                        for key, value in block.model_dump(mode="json").items()
                        if key not in ("id", "type", "text", "content")
                    }
                )
                for block in blocks.root
            ],
        }

    @staticmethod
    def autosave_fields(
        *,
        csrf: str | None = CSRF_ALICE,
        title: str = "Notes",
        text: str = "Edited working copy.",
    ) -> dict[str, str]:
        fields = {
            "title": title,
            "draft_revision": "",
            "base_version_id": "",
            "block_id": "b1",
            "block_type": "paragraph",
            "block_text": text,
            "block_extra": "{}",
        }
        if csrf is not None:
            fields["csrf_token"] = csrf
        return fields


@asynccontextmanager
async def sqlite_shell(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    settings: Settings | None = None,
    browser: FakeBrowser | None = None,
    completion: Any = None,
) -> AsyncIterator[WebShell]:
    """A Web shell on a real SQLite backend, opened around one test."""
    environment = SqliteEnvironment(tmp_path / "cms.sqlite3")
    environment.adapt(monkeypatch)
    storage = await environment.prepare()
    try:
        resolved = settings or Environments.settings(tmp_path, CMS_ENABLE_WEB="1")
        yield WebShell(
            resolved,
            storage=storage,
            browser=browser or FakeBrowser(),
            repositories=Container.repositories_from(storage),
            completion=completion,
        )
    finally:
        await environment.release()


class TestBrowserIdentity:
    """Anonymous, private and public reads through the session cookie."""

    async def test_the_web_surface_is_off_by_default(self, tmp_path: Path) -> None:
        settings = Environments.settings(tmp_path)
        container = Container.from_settings(
            settings,
            storage=NoopStorage(),
            identity=FakeIdentity(),
            repositories=memory_repositories(),
        )
        applications = CmsApplications.from_container(container)

        assert container.settings.surfaces.web is False
        assert applications.web is None
        with pytest.raises(UnsupportedSurfaceError):
            applications.mount_web(FastAPI())

    async def test_an_anonymous_visit_is_redirected_to_login_with_next(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                response = await client.get(f"{shell.base}/documents")

        assert response.status_code == 303
        location = response.headers["location"]
        assert location.startswith("/auth/login?")
        assert "next=%2Fdocuments" in location

    async def test_a_private_document_is_denied_and_a_public_one_is_readable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                private = await Calls.create_document(shell, client, title="Private")
                public = await Calls.create_document(
                    shell,
                    client,
                    title="Public",
                    visibility={"audience": "public"},
                    text="Everyone may read this.",
                )
                await Calls.publish(shell, client, public["document"]["id"], public["head"]["id"])
                anonymous_private = await client.get(
                    f"{shell.base}/documents/{private['document']['id']}"
                )
                anonymous_public = await client.get(
                    f"{shell.base}/documents/{public['document']['id']}"
                )
                owner_private = await client.get(
                    f"{shell.base}/documents/{private['document']['id']}",
                    cookies=shell.cookies(),
                )
                other_private = await client.get(
                    f"{shell.base}/documents/{private['document']['id']}",
                    cookies=shell.cookies("bob"),
                )

        assert anonymous_private.status_code == 404
        assert anonymous_public.status_code == 200
        assert "Everyone may read this." in anonymous_public.text
        assert owner_private.status_code == 200
        assert other_private.status_code == 404

    async def test_the_list_shows_only_what_the_caller_may_see(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                await Calls.create_document(shell, client, title="Alice private")
                await Calls.create_document(
                    shell,
                    client,
                    title="Shared with the organization",
                    visibility={"audience": "organization"},
                )
                alice = await client.get(f"{shell.base}/documents", cookies=shell.cookies())
                bob = await client.get(f"{shell.base}/documents", cookies=shell.cookies("bob"))

        assert "Alice private" in alice.text
        assert "Shared with the organization" in alice.text
        assert "Alice private" not in bob.text
        assert "Shared with the organization" in bob.text


class TestEditor:
    """Autosave is not a version; explicit save is; publication is a pointer."""

    async def test_autosave_does_not_create_a_version(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(shell, client)
                document_id = document["document"]["id"]
                page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())
                autosaved = await client.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data=Calls.autosave_fields(),
                    cookies=shell.cookies(),
                )
                fetched = await client.get(
                    f"{shell.base}/api/v1/documents/{document_id}", headers=shell.bearer
                )
                draft = await shell.container.repositories.drafts.get(UUID(document_id))

        assert page.status_code == 200
        assert autosaved.status_code == 303
        assert autosaved.headers["location"].startswith(f"/edit/{document_id}")
        assert fetched.json()["head"]["version_no"] == 1
        assert fetched.json()["document"]["revision"] == 1
        assert draft is not None and draft.revision == 1

    async def test_explicit_save_creates_one_immutable_version(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(shell, client)
                document_id = document["document"]["id"]
                await client.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data=Calls.autosave_fields(text="Committed text."),
                    cookies=shell.cookies(),
                )
                saved = await client.post(
                    f"{shell.base}/edit/{document_id}/save",
                    data={"csrf_token": CSRF_ALICE, "expected_revision": "1", "note": "slice"},
                    cookies=shell.cookies(),
                )
                fetched = await client.get(
                    f"{shell.base}/api/v1/documents/{document_id}", headers=shell.bearer
                )
                draft = await shell.container.repositories.drafts.get(UUID(document_id))

        assert saved.status_code == 303
        assert fetched.json()["head"]["version_no"] == 2
        assert fetched.json()["head"]["blocks"][0]["content"][0]["text"] == "Committed text."
        assert fetched.json()["document"]["revision"] == 2
        assert draft is None

    async def test_publish_moves_the_pointer_and_unpublish_deactivates_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(shell, client)
                document_id = document["document"]["id"]
                version_id = document["head"]["id"]
                published = await client.post(
                    f"{shell.base}/edit/{document_id}/publish",
                    data={"csrf_token": CSRF_ALICE, "version_id": version_id, "channel": "web"},
                    cookies=shell.cookies(),
                )
                active = await shell.container.repositories.publications.get_active(
                    UUID(document_id), "web"
                )
                unpublished = await client.post(
                    f"{shell.base}/edit/{document_id}/unpublish",
                    data={"csrf_token": CSRF_ALICE, "channel": "web"},
                    cookies=shell.cookies(),
                )
                after = await shell.container.repositories.publications.get_active(
                    UUID(document_id), "web"
                )

        assert published.status_code == 303
        assert active is not None and str(active.version_id) == version_id
        assert unpublished.status_code == 303
        assert after is None

    async def test_blocks_can_be_added_reordered_and_removed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(shell, client, text="First.")
                document_id = document["document"]["id"]
                url = f"{shell.base}/edit/{document_id}/autosave"
                cookies = shell.cookies()

                await client.post(
                    url,
                    data={
                        "csrf_token": CSRF_ALICE,
                        "title": "Notes",
                        "block_id": "b1",
                        "block_type": "paragraph",
                        "block_text": "First.",
                        "block_extra": "{}",
                    },
                    cookies=cookies,
                )
                first = await shell.container.repositories.drafts.get(UUID(document_id))
                assert first is not None
                await client.post(
                    url,
                    data={
                        "csrf_token": CSRF_ALICE,
                        "title": "Notes",
                        "draft_revision": str(first.revision),
                        "operation": "add",
                        "new_type": "paragraph",
                        "new_text": "Second.",
                        **Calls.row_fields(first.blocks),
                    },
                    cookies=cookies,
                )
                added = await shell.container.repositories.drafts.get(UUID(document_id))
                assert added is not None
                await client.post(
                    url,
                    data={
                        "csrf_token": CSRF_ALICE,
                        "title": "Notes",
                        "draft_revision": str(added.revision),
                        "operation": "move-up:1",
                        **Calls.row_fields(added.blocks),
                    },
                    cookies=cookies,
                )
                moved = await shell.container.repositories.drafts.get(UUID(document_id))
                assert moved is not None
                await client.post(
                    url,
                    data={
                        "csrf_token": CSRF_ALICE,
                        "title": "Notes",
                        "draft_revision": str(moved.revision),
                        "operation": "remove:0",
                        **Calls.row_fields(moved.blocks),
                    },
                    cookies=cookies,
                )
                removed = await shell.container.repositories.drafts.get(UUID(document_id))

        assert removed is not None
        assert [block.text for block in added.blocks.root] == ["First.", "Second."]
        assert [block.text for block in moved.blocks.root] == ["Second.", "First."]
        assert [block.text for block in removed.blocks.root] == ["First."]

    async def test_a_post_without_csrf_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(shell, client)
                document_id = document["document"]["id"]
                missing = await client.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data=Calls.autosave_fields(csrf=None),
                    cookies=shell.cookies(),
                )
                wrong = await client.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data=Calls.autosave_fields(csrf="not-the-cookie"),
                    cookies=shell.cookies(),
                )
                draft = await shell.container.repositories.drafts.get(UUID(document_id))

        assert missing.status_code == 403
        assert wrong.status_code == 403
        assert draft is None

    async def test_a_token_not_bound_to_the_session_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        browser = FakeBrowser(
            {
                "alice-session": BrowserIdentity(
                    principal=Principal(subject="alice", scopes=ALL_SCOPES),
                    csrf_token=CSRF_ALICE,
                    csrf_digest=hashlib.sha256(b"another-session").hexdigest(),
                )
            }
        )
        async with sqlite_shell(tmp_path, monkeypatch, browser=browser) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(shell, client)
                document_id = document["document"]["id"]
                response = await client.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data=Calls.autosave_fields(),
                    cookies=shell.cookies(),
                )

        assert response.status_code == 403


class TestBasePath:
    """A /cms deployment keeps its prefix in links, assets and redirects."""

    async def test_every_link_and_redirect_keeps_the_prefix(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings = Environments.settings(
            tmp_path,
            CMS_ENABLE_WEB="1",
            CMS_PUBLIC_URL="http://testserver/cms",
        )
        async with sqlite_shell(tmp_path, monkeypatch, settings=settings) as shell:
            async with shell.client() as client:
                prefixed = await client.get("/cms/documents", cookies=shell.cookies())
                bare = await client.get("/documents", cookies=shell.cookies())
                anonymous = await client.get("/cms/documents")

        assert prefixed.status_code == 200
        assert 'href="/cms/documents' in prefixed.text
        assert 'href="/cms/static/webui/webui.css"' in prefixed.text
        assert 'href="/cms/web-assets/cms.css"' in prefixed.text
        assert bare.status_code == 404
        assert anonymous.status_code == 303
        assert "next=%2Fcms%2Fdocuments" in anonymous.headers["location"]


class TestMediaServing:
    """The local provider's root is served at its public URL base."""

    async def test_an_uploaded_object_is_reachable_at_its_media_url(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            media_root = Path(shell.settings.media.local_root)
            object_path = media_root / "blocks" / "b106537b-dff0-51fb-b7c5-3de3a8d383b2"
            object_path.parent.mkdir(parents=True)
            object_path.write_bytes(b"\x89PNG\r\n\x1a\n")
            async with shell.client() as client:
                response = await client.get("/media/blocks/b106537b-dff0-51fb-b7c5-3de3a8d383b2")

        assert response.status_code == 200
        assert response.content == b"\x89PNG\r\n\x1a\n"


class TestPublicReading:
    """The public page shows the published version, not the head."""

    async def test_the_pointer_version_is_shown_after_the_head_moves(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell,
                    client,
                    visibility={"audience": "public"},
                    text="Published text.",
                )
                document_id = document["document"]["id"]
                await Calls.publish(shell, client, document_id, document["head"]["id"])
                await client.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data=Calls.autosave_fields(text="Newer head text."),
                    cookies=shell.cookies(),
                )
                await client.post(
                    f"{shell.base}/edit/{document_id}/save",
                    data={"csrf_token": CSRF_ALICE, "expected_revision": "1"},
                    cookies=shell.cookies(),
                )
                public = await client.get(f"{shell.base}/documents/{document_id}")

        assert public.status_code == 200
        assert "Published text." in public.text
        assert "Newer head text." not in public.text
        assert 'rel="canonical"' in public.text
        assert 'property="og:title"' in public.text
        assert "application/ld+json" in public.text

    async def test_unpublishing_removes_the_public_page(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell, client, visibility={"audience": "public"}
                )
                document_id = document["document"]["id"]
                await Calls.publish(shell, client, document_id, document["head"]["id"])
                before = await client.get(f"{shell.base}/documents/{document_id}")
                await client.post(
                    f"{shell.base}/edit/{document_id}/unpublish",
                    data={"csrf_token": CSRF_ALICE, "channel": "web"},
                    cookies=shell.cookies(),
                )
                after = await client.get(f"{shell.base}/documents/{document_id}")

        assert before.status_code == 200
        assert after.status_code == 404


class TestCrossSurface:
    """The Web page and the REST/MCP surfaces read the same rows."""

    async def test_web_publication_equals_the_rest_pointer_and_the_feed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from rhosocial.cms.site import Audience, FeedProjection, PublishedArticle, SiteConfig

        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell,
                    client,
                    title="One story",
                    visibility={"audience": "public"},
                )
                document_id = document["document"]["id"]
                version_id = document["head"]["id"]
                await Calls.publish(shell, client, document_id, version_id)
                page = await client.get(f"{shell.base}/documents/{document_id}")
                pointer = await shell.container.repositories.publications.get_active(
                    UUID(document_id), "web"
                )

        assert pointer is not None
        article = PublishedArticle(
            article_id=UUID(document_id),
            slug="one-story",
            title="One story",
            summary=None,
            language="en",
            tags=(),
            authors=("alice",),
            published_at=pointer.published_at,
            updated_at=pointer.published_at,
            canonical_url=shell.container.site.url(f"documents/{document_id}"),
            audience=Audience.PUBLIC,
        )
        feed = FeedProjection(
            site=SiteConfig(base_url="https://cms.example.com", title="CMS"),
            articles=(article,),
            path="feed.atom.xml",
        )
        assert "One story" in page.text
        assert str(pointer.version_id) == version_id
        assert [entry.article_id for entry in feed.entries] == [UUID(document_id)]

    async def test_a_mcp_draft_opens_in_the_web_editor(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from rhosocial.agentplane.context import ActionContext
        from rhosocial.agentplane.security.base import Principal as FrameworkPrincipal

        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            created = await shell.applications.dispatch_on(
                "mcp",
                "document.create_draft",
                ActionContext(
                    identity=FrameworkPrincipal(subject="alice", scopes=ALL_SCOPES),
                    input={"slug": f"mcp-{uuid4().hex[:8]}", "title": "From MCP"},
                ),
            )
            path = urlsplit(created.edit_url).path
            async with shell.client() as client:
                page = await client.get(path, cookies=shell.cookies())

        assert path == f"/edit/{created.article_id}"
        assert page.status_code == 200
        assert f"Head version {created.version}" in page.text


class TestLocalization:
    """The shipped catalogues, negotiation and locale-aware rendering."""

    def test_the_supported_catalogues_are_the_ones_the_components_ship(self) -> None:
        assert SUPPORTED_LOCALES == (
            "en",
            "zh_CN",
            "ar",
            "fr",
            "ru",
            "es",
            "de",
            "ja",
            "pt",
            "ko",
        )
        assert DEFAULT_LOCALE == "en"

    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    def test_each_catalogue_loads(self, locale: str) -> None:
        assert translations("web", locale).gettext("web.nav.documents") == DOCUMENTS_LABEL[locale]

    def test_plurals_use_the_locale_rule(self) -> None:
        russian = translations("web", "ru")
        arabic = translations("web", "ar")
        chinese = translations("web", "zh_CN")

        assert russian.ngettext("web.documents.count", "web.documents.count.plural", 3) == (
            "%(count)s документа"
        )
        assert arabic.ngettext("web.documents.count", "web.documents.count.plural", 2) == "مستندان"
        assert chinese.ngettext("web.documents.count", "web.documents.count.plural", 5) == (
            "%(count)s 个文档"
        )

    def test_a_missing_catalogue_falls_back_to_the_key(self) -> None:
        # Dutch is offered by the interface but has no catalogue here.
        missing = translations("web", "nl")

        assert missing.gettext("web.nav.documents") == "web.nav.documents"
        assert missing.ngettext("web.documents.count", "web.documents.count.plural", 2) == (
            "web.documents.count.plural"
        )

    def test_a_component_without_strings_has_no_catalogue(self) -> None:
        assert translations("site", "en").gettext("site.page.title") == "site.page.title"

    def test_negotiation_is_cookie_then_header_then_english(self) -> None:
        assert resolve_locale("zh_CN", "en-US") == "zh_CN"
        assert resolve_locale(None, "zh-TW,zh;q=0.9") == "zh_CN"
        # A shipped catalogue outranks the neighbour table: Portuguese,
        # German, Japanese and Korean are catalogues of their own now, while
        # Galician, Ukrainian and Persian still map to es, ru and ar.
        assert resolve_locale(None, "pt-BR") == "pt"
        assert resolve_locale(None, "gl-ES") == "es"
        assert resolve_locale(None, "uk-UA") == "ru"
        assert resolve_locale(None, "fa-IR") == "ar"
        assert resolve_locale(None, "de-DE") == "de"
        assert resolve_locale(None, "ja-JP") == "ja"
        assert resolve_locale(None, "ko-KR") == "ko"
        # A language the interface offers without a catalogue still answers
        # in English: the fallback is deliberate, not a missing match.
        assert resolve_locale(None, "th-TH") == "en"
        assert resolve_locale("el", None) == "en"
        assert resolve_locale(None, None) == "en"

    def test_only_arabic_is_right_to_left(self) -> None:
        assert text_direction("ar") == "rtl"
        for locale in ("en", "zh_CN", "fr", "ru", "es"):
            assert text_direction(locale) == "ltr"

    def test_the_switcher_lists_six_native_names(self) -> None:
        choices = dict(switcher())

        assert set(choices) == {"en", "zh-CN", "ar", "fr", "ru", "es"}
        assert choices["zh-CN"] == "简体中文"

    def test_dates_and_numbers_follow_the_locale(self) -> None:
        moment = datetime(2026, 12, 21, 9, 30, tzinfo=UTC)

        assert "2026" in LocaleFormat("zh_CN").stamp(moment)
        assert LocaleFormat("zh_CN").stamp(moment) != LocaleFormat("en").stamp(moment)
        assert LocaleFormat("en").number(1234) == "1,234"
        assert LocaleFormat("fr").number(1234) != LocaleFormat("en").number(1234)
        assert "234" in LocaleFormat("fr").number(1234)

    async def test_a_chinese_cookie_renders_chinese(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                response = await client.get(
                    f"{shell.base}/documents",
                    cookies={**shell.cookies(), LOCALE_COOKIE: "zh_CN"},
                )

        assert response.status_code == 200
        assert "文档" in response.text
        assert 'lang="zh-CN"' in response.text
        assert 'dir="ltr"' in response.text

    async def test_accept_language_negotiates_without_a_cookie(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                response = await client.get(
                    f"{shell.base}/documents",
                    cookies=shell.cookies(),
                    headers={"Accept-Language": "zh-CN,zh;q=0.9"},
                )

        assert "文档" in response.text

    async def test_arabic_is_right_to_left_in_reading_and_editing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(shell, client)
                cookies = {**shell.cookies(), LOCALE_COOKIE: "ar"}
                reading = await client.get(
                    f"{shell.base}/documents/{document['document']['id']}", cookies=cookies
                )
                editing = await client.get(
                    f"{shell.base}/edit/{document['document']['id']}", cookies=cookies
                )

        assert reading.status_code == 200
        assert 'lang="ar" dir="rtl"' in reading.text
        assert "المستندات" in reading.text
        assert editing.status_code == 200
        assert 'lang="ar" dir="rtl"' in editing.text
        assert "العنوان" in editing.text

    async def test_the_language_route_sets_the_cookie_and_a_safe_next(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                switched = await client.get(
                    f"{shell.base}/locale?lang=zh-CN&next={shell.base}/documents"
                )
                unsafe = await client.get(f"{shell.base}/locale?lang=ar&next=//evil.example")

        assert switched.status_code == 303
        assert switched.headers["location"] == "/documents"
        assert f"{LOCALE_COOKIE}=zh-CN" in switched.headers["set-cookie"]
        assert unsafe.status_code == 303
        assert unsafe.headers["location"] == "/documents"

    def test_the_stylesheet_uses_logical_properties_for_rtl(self) -> None:
        sheet = (
            Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web/static/cms.css"
        ).read_text(encoding="utf-8")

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

    def test_the_editor_form_is_submitted_by_the_default_button(self) -> None:
        template = (
            Path(__file__).resolve().parent.parent
            / "src/rhosocial/cms/adapters/web/templates/editor.html"
        ).read_text(encoding="utf-8")

        # Enter in a text field must autosave, not press the first row button.
        assert template.index('value="" class="cms-default-submit"') < template.index(
            "cms-block-list"
        )


class TestTemplateScan:
    """Every literal text node and user-facing attribute goes through gettext."""

    TEMPLATES = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web/templates"
    JINJA = re.compile(r"{{.*?}}|{%.*?%}|{#.*?#}", re.S)
    #: Code and stylesheet bodies are not prose: CSS comments and JS syntax are
    #: full of words that no translator ever sees.
    BLOCK = re.compile(r"<(style|script)\b[^>]*>.*?</\1>", re.S | re.I)
    TAG = re.compile(r"<[^>]+>")
    #: A character reference such as ``&ge;`` or ``&#8594;``; removing these
    #: leaves no prose behind.
    ENTITY = re.compile(r"&(?:[A-Za-z][A-Za-z0-9]*|#\d+|#x[0-9A-Fa-f]+);")
    ATTRIBUTE = re.compile(r'([A-Za-z0-9_-]+)="([^"]*)"')
    TECHNICAL_ATTRIBUTES = frozenset(
        {
            "class",
            "href",
            "action",
            "method",
            "name",
            "type",
            "value",
            "rows",
            "maxlength",
            "for",
            "id",
            "role",
            "rel",
            "charset",
            "content",
            "property",
            "colspan",
            "enctype",
            "scope",
            "draggable",
            "accept",
            "list",
            "step",
            "min",
            "max",
            "aria-controls",
            "aria-hidden",
            "aria-labelledby",
            "aria-describedby",
            "aria-owns",
            "aria-activedescendant",
            "aria-details",
            "aria-errormessage",
            "target",
            "aria-live",
            "aria-relevant",
            "aria-selected",
            "aria-expanded",
            "aria-current",
            "aria-pressed",
            "aria-keyshortcuts",
            "autocomplete",
            "aria-multiline",
            "tabindex",
            "spellcheck",
            "dir",
            "lang",
            "open",
            # SVG geometry and painting: an icon's shape, never prose.
            "viewBox",
            "preserveAspectRatio",
            "xmlns",
            "d",
            "x",
            "y",
            "x1",
            "y1",
            "x2",
            "y2",
            "cx",
            "cy",
            "r",
            "rx",
            "ry",
            "width",
            "height",
            "points",
            "fill",
            "stroke",
            "stroke-width",
            "stroke-linecap",
            "stroke-linejoin",
            "opacity",
            "focusable",
            "font-size",
            "font-family",
            "font-weight",
            "text-anchor",
            "transform",
            "style",
        }
    )

    def stripped(self, path: Path) -> str:
        """The template with Jinja, code bodies and markup removed."""
        text = self.JINJA.sub("", path.read_text(encoding="utf-8"))
        return self.BLOCK.sub(" ", text)

    def offenders(self, path: Path) -> list[str]:
        text = self.stripped(path)
        offenders = []
        for token in re.findall(r"[^\s]+", self.TAG.sub(" ", text)):
            letters = self.ENTITY.sub("", token)
            # A single letter is a glyph (the bold ``B``, the italic ``I``),
            # not a word a translator should replace.
            if len(letters) > 1 and re.search(r"[A-Za-z]", letters):
                offenders.append(token)
        for match in self.ATTRIBUTE.finditer(text):
            name, value = match.group(1), match.group(2)
            if name in self.TECHNICAL_ATTRIBUTES or name.startswith("data-"):
                continue
            if re.search(r"[A-Za-z]", self.ENTITY.sub("", value)):
                offenders.append(f"{name}={value!r}")
        return offenders

    def test_the_scan_still_catches_unwrapped_prose(self, tmp_path: Path) -> None:
        """Exempting icon geometry and code bodies must not weaken the guard."""
        sample = tmp_path / "sample.html"
        sample.write_text(
            "<p>Untranslated</p>"
            "<style>body { color: red }</style>"
            '<span aria-hidden="true"><b>B</b> &ge;</span>'
            '<svg viewBox="0 0 16 16"><path d="M1 2h3"/></svg>',
            encoding="utf-8",
        )

        assert self.offenders(sample) == ["Untranslated"]

    def test_every_template_literal_is_wrapped(self) -> None:
        found = {path.name: self.offenders(path) for path in sorted(self.TEMPLATES.glob("*.html"))}

        assert not {name: items for name, items in found.items() if items}
