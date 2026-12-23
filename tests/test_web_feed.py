# tests/test_web_feed.py
"""The feed routes of the Web surface, end to end on SQLite.

The feed documents are parsed back with :mod:`xml.etree.ElementTree`, so
"well-formed" means a parser agrees. Identity is the fake browser session of
the other Web tests; nothing here touches PostgreSQL or Keycloak.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from test_web_surface import Calls, sqlite_shell

from rhosocial.cms.media import BlockMedia

CONTENT = "{http://purl.org/rss/1.0/modules/content/}"
ATOM = "{http://www.w3.org/2005/Atom}"
DC = "{http://purl.org/dc/elements/1.1/}"
PUBLIC_URL = "https://cms.example.com"


async def create_document(
    shell: Any,
    client: Any,
    *,
    title: str,
    blocks: list[dict[str, Any]] | None = None,
    visibility: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create one document through the REST surface with explicit blocks."""
    response = await client.post(
        f"{shell.base}/api/v1/documents",
        json={
            "slug": f"feed-{uuid4().hex[:8]}",
            "title": title,
            "visibility": visibility or {},
            "blocks": blocks or [{"id": "b1", "type": "paragraph", "text": "Body."}],
        },
        headers=shell.bearer,
    )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


class Feed:
    """Parsing helpers for the two syndication syntaxes."""

    @staticmethod
    def items(text: str) -> list[ET.Element]:
        root = ET.fromstring(text)
        return root.findall("channel/item")

    @staticmethod
    def entries(text: str) -> list[ET.Element]:
        root = ET.fromstring(text)
        return root.findall(f"{ATOM}entry")

    @staticmethod
    def titles(text: str) -> list[str]:
        return [item.findtext("title") or "" for item in Feed.items(text)]


class TestSiteFeed:
    """The site channel projects published public articles only."""

    async def test_only_public_published_articles_appear(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                public = await Calls.create_document(
                    shell,
                    client,
                    title="Public story",
                    visibility={"audience": "public"},
                )
                await Calls.publish(shell, client, public["document"]["id"], public["head"]["id"])
                private = await Calls.create_document(shell, client, title="Private story")
                await Calls.publish(shell, client, private["document"]["id"], private["head"]["id"])
                await Calls.create_document(
                    shell,
                    client,
                    title="Unpublished story",
                    visibility={"audience": "public"},
                )
                response = await client.get(f"{shell.base}/feed")

        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/rss+xml")
        titles = Feed.titles(response.text)
        assert titles == ["Public story"]
        assert "Private story" not in response.text
        assert "Unpublished story" not in response.text

    async def test_entries_are_newest_first_and_links_are_absolute(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                first = await Calls.create_document(
                    shell,
                    client,
                    title="First",
                    visibility={"audience": "public"},
                )
                await Calls.publish(shell, client, first["document"]["id"], first["head"]["id"])
                second = await Calls.create_document(
                    shell,
                    client,
                    title="Second",
                    visibility={"audience": "public"},
                )
                await Calls.publish(shell, client, second["document"]["id"], second["head"]["id"])
                response = await client.get(f"{shell.base}/feed")

        assert Feed.titles(response.text) == ["Second", "First"]
        links = [item.findtext("link") for item in Feed.items(response.text)]
        assert links == [
            f"{PUBLIC_URL}/documents/{second['document']['id']}",
            f"{PUBLIC_URL}/documents/{first['document']['id']}",
        ]

    async def test_the_author_is_the_version_creator(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell,
                    client,
                    visibility={"audience": "public"},
                )
                await Calls.publish(
                    shell, client, document["document"]["id"], document["head"]["id"]
                )
                response = await client.get(f"{shell.base}/feed")

        creator = Feed.items(response.text)[0].find(f"{DC}creator")
        assert creator is not None
        assert creator.text == "alice"

    async def test_limit_is_bounded_and_applied(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                for title in ("One", "Two"):
                    document = await Calls.create_document(
                        shell,
                        client,
                        title=title,
                        visibility={"audience": "public"},
                    )
                    await Calls.publish(
                        shell, client, document["document"]["id"], document["head"]["id"]
                    )
                one = await client.get(f"{shell.base}/feed?limit=1")
                zero = await client.get(f"{shell.base}/feed?limit=0")
                too_many = await client.get(f"{shell.base}/feed?limit=101")
                unknown = await client.get(f"{shell.base}/feed?mode=bogus")

        assert len(Feed.items(one.text)) == 1
        assert zero.status_code == 422
        assert too_many.status_code == 422
        assert unknown.status_code == 422


class TestDocumentFeed:
    """One document's channel: published version only, visibility first."""

    async def test_a_private_document_is_absent_for_anonymous_and_visible_to_owner(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell,
                    client,
                    title="Private story",
                    text="Hidden body.",
                )
                await Calls.publish(
                    shell, client, document["document"]["id"], document["head"]["id"]
                )
                url = f"{shell.base}/documents/{document['document']['id']}/feed"
                anonymous = await client.get(url)
                owner = await client.get(url, cookies=shell.cookies())

        assert anonymous.status_code == 404
        assert "Hidden body." not in anonymous.text
        assert owner.status_code == 200
        assert "Hidden body." in owner.text

    async def test_a_public_document_is_anonymous(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell,
                    client,
                    title="Public story",
                    visibility={"audience": "public"},
                    text="Open body.",
                )
                await Calls.publish(
                    shell, client, document["document"]["id"], document["head"]["id"]
                )
                response = await client.get(
                    f"{shell.base}/documents/{document['document']['id']}/feed"
                )

        assert response.status_code == 200
        assert "Open body." in response.text

    async def test_an_unpublished_document_is_absent_for_anonymous(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell,
                    client,
                    visibility={"audience": "public"},
                )
                response = await client.get(
                    f"{shell.base}/documents/{document['document']['id']}/feed"
                )

        assert response.status_code == 404

    async def test_the_published_version_is_not_the_head(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from test_web_surface import CSRF_ALICE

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
                response = await client.get(f"{shell.base}/documents/{document_id}/feed")

        assert response.status_code == 200
        assert "Published text." in response.text
        assert "Newer head text." not in response.text


class TestFeedModes:
    """Full/summary, RSS/Atom and the three media deliveries."""

    async def test_full_and_summary(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell,
                    client,
                    visibility={"audience": "public"},
                    text="Article body.",
                )
                await Calls.publish(
                    shell, client, document["document"]["id"], document["head"]["id"]
                )
                full = await client.get(f"{shell.base}/feed")
                summary = await client.get(f"{shell.base}/feed?mode=summary")

        full_item = Feed.items(full.text)[0]
        assert full_item.find(f"{CONTENT}encoded") is not None
        assert "Article body." in (full_item.findtext(f"{CONTENT}encoded") or "")
        summary_item = Feed.items(summary.text)[0]
        assert summary_item.find(f"{CONTENT}encoded") is None
        assert summary_item.findtext("description") is not None

    async def test_atom_format(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell,
                    client,
                    visibility={"audience": "public"},
                )
                await Calls.publish(
                    shell, client, document["document"]["id"], document["head"]["id"]
                )
                response = await client.get(f"{shell.base}/feed?format=atom")

        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/atom+xml")
        entries = Feed.entries(response.text)
        assert len(entries) == 1
        assert entries[0].find(f"{ATOM}content") is not None

    async def test_media_inline_linked_and_omitted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            media_id = await BlockMedia.store(
                shell.container.media,
                b"\x89PNG\r\n\x1a\nfeed",
                content_type="image/png",
            )
            async with shell.client() as client:
                document = await create_document(
                    shell,
                    client,
                    title="Illustrated",
                    visibility={"audience": "public"},
                    blocks=[
                        {"id": "p1", "type": "paragraph", "text": "Before."},
                        {
                            "id": "img1",
                            "type": "image",
                            "media_id": str(media_id),
                            "alt": "Figure",
                        },
                    ],
                )
                await Calls.publish(
                    shell, client, document["document"]["id"], document["head"]["id"]
                )
                linked = await client.get(f"{shell.base}/feed")
                inline = await client.get(f"{shell.base}/feed?media=inline")
                omitted = await client.get(f"{shell.base}/feed?media=omit")

        media_url = f"{PUBLIC_URL}/media/blocks/{media_id}"
        linked_item = Feed.items(linked.text)[0]
        enclosure = linked_item.find("enclosure")
        assert enclosure is not None
        assert enclosure.attrib["url"] == media_url
        assert enclosure.attrib["type"] == "application/octet-stream"
        inline_body = Feed.items(inline.text)[0].findtext(f"{CONTENT}encoded") or ""
        assert f'src="{media_url}"' in inline_body
        omitted_item = Feed.items(omitted.text)[0]
        assert omitted_item.find("enclosure") is None
        omitted_body = omitted_item.findtext(f"{CONTENT}encoded") or ""
        assert "<img" not in omitted_body

    async def test_language_filter_selects_the_channel(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell,
                    client,
                    visibility={"audience": "public"},
                )
                await Calls.publish(
                    shell, client, document["document"]["id"], document["head"]["id"]
                )
                matching = await client.get(f"{shell.base}/feed?language=en")
                other = await client.get(f"{shell.base}/feed?language=fr")

        assert len(Feed.items(matching.text)) == 1
        assert Feed.items(other.text) == []


class TestCollectionFeed:
    """A collection's channel carries only pinned, published members."""

    @staticmethod
    async def create_collection(
        shell: Any,
        client: Any,
        *,
        slug: str,
        visibility: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/collections",
            json={"slug": slug, "name": slug.title(), "visibility": visibility or {}},
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return cast(dict[str, Any], response.json())

    async def test_only_pinned_and_published_members_appear(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from test_web_surface import CSRF_ALICE

        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await self.create_collection(
                    shell, client, slug="handbook", visibility={"audience": "public"}
                )
                pinned = await Calls.create_document(
                    shell,
                    client,
                    title="Pinned",
                    visibility={"audience": "public"},
                    text="Pinned body.",
                )
                await Calls.publish(shell, client, pinned["document"]["id"], pinned["head"]["id"])
                unpinned = await Calls.create_document(
                    shell,
                    client,
                    title="Unpinned",
                    visibility={"audience": "public"},
                )
                await Calls.publish(
                    shell, client, unpinned["document"]["id"], unpinned["head"]["id"]
                )
                for document in (pinned, unpinned):
                    added = await client.post(
                        f"{shell.base}/collections/{collection['id']}/members",
                        data={
                            "csrf_token": CSRF_ALICE,
                            "document": document["document"]["id"],
                            "role": "chapter",
                        },
                        cookies=shell.cookies(),
                    )
                    assert added.status_code == 303, added.text
                await client.post(
                    f"{shell.base}/collections/{collection['id']}/members/"
                    f"{pinned['document']['id']}/pin",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "version_id": pinned["head"]["id"],
                    },
                    cookies=shell.cookies(),
                )
                response = await client.get(f"{shell.base}/collections/{collection['id']}/feed")

        assert response.status_code == 200
        titles = Feed.titles(response.text)
        assert "Pinned" in titles
        assert "Unpinned" not in titles
        assert "Pinned body." in response.text

    async def test_a_private_collection_is_absent_for_anonymous(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from test_web_surface import CSRF_ALICE

        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await self.create_collection(shell, client, slug="private")
                document = await Calls.create_document(shell, client, title="Member")
                await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "document": document["document"]["id"],
                    },
                    cookies=shell.cookies(),
                )
                url = f"{shell.base}/collections/{collection['id']}/feed"
                anonymous = await client.get(url)
                owner = await client.get(url, cookies=shell.cookies())

        assert anonymous.status_code == 404
        assert owner.status_code == 200
