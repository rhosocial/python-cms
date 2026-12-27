# tests/test_web_home.py
"""The site root: a bound home page, or the legacy document list fallback."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_web_surface import Calls, sqlite_shell

from rhosocial.cms.domain import RoutePurpose


class TestHomeRoute:
    async def test_underscore_and_hyphen_locales_share_the_same_slot(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell, client, title="Locale home", kind="page"
                )
                bound = await client.put(
                    f"{shell.base}/api/v1/site-routes",
                    json={
                        "purpose": "home",
                        "locale": "zh-CN",
                        "document_id": document["document"]["id"],
                    },
                    headers=shell.bearer,
                )
                assert bound.status_code == 200, bound.text
                route = await shell.container.services.site_routes.route_for(
                    RoutePurpose.HOME, "zh_CN"
                )
        assert route is not None
        assert route.locale.root == "zh-CN"

    async def test_the_root_serves_a_bound_public_page(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell,
                    client,
                    title="Home",
                    visibility={"audience": "public"},
                    text="Home body.",
                    kind="page",
                    layout="landing",
                )
                await Calls.publish(
                    shell, client, document["document"]["id"], document["head"]["id"]
                )
                bound = await client.put(
                    f"{shell.base}/api/v1/site-routes",
                    json={
                        "purpose": "home",
                        "locale": "en",
                        "document_id": document["document"]["id"],
                    },
                    headers=shell.bearer,
                )
                assert bound.status_code == 200, bound.text
                page = await client.get(f"{shell.base}/")
        assert page.status_code == 200
        assert "Home body." in page.text

    async def test_an_unbound_root_keeps_the_sign_in_fallback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                page = await client.get(f"{shell.base}/")
        assert page.status_code == 303

    async def test_pages_are_absent_from_the_document_list(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                article = await Calls.create_document(shell, client, title="Article")
                page = await Calls.create_document(shell, client, title="Site page", kind="page")
                listing = await client.get(
                    f"{shell.base}/api/v1/documents",
                    headers=shell.bearer,
                )
        assert listing.status_code == 200
        body = listing.json()
        titles = [row["title"] for row in body["items"]]
        assert article["document"]["title"] in titles
        assert page["document"]["title"] not in titles

    async def test_the_sitemap_carries_public_articles_and_tag_archives(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell,
                    client,
                    title="Indexed",
                    visibility={"audience": "public"},
                )
                await Calls.publish(
                    shell, client, document["document"]["id"], document["head"]["id"]
                )
                tagged = await client.put(
                    f"{shell.base}/api/v1/documents/{document['document']['id']}/tags",
                    json={"tags": ["Rust"], "expected_revision": document["document"]["revision"]},
                    headers=shell.bearer,
                )
                assert tagged.status_code == 200, tagged.text
                sitemap = await client.get(f"{shell.base}/sitemap.xml")
        assert sitemap.status_code == 200
        assert sitemap.headers["content-type"].startswith("application/xml")
        assert "/tags/rust" in sitemap.text
        assert f"/documents/{document['document']['id']}" in sitemap.text

    async def test_a_listing_block_lists_the_admitted_articles(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                await Calls.create_document(shell, client, title="Alpha")
                home = await client.post(
                    f"{shell.base}/api/v1/documents",
                    json={
                        "slug": "home-listing",
                        "title": "Home with listing",
                        "kind": "page",
                        "layout": "landing",
                        "blocks": [
                            {
                                "id": "b1",
                                "type": "listing",
                                "spec": {"source": "articles", "limit": 5},
                            }
                        ],
                    },
                    headers=shell.bearer,
                )
                assert home.status_code == 201, home.text
                bound = await client.put(
                    f"{shell.base}/api/v1/site-routes",
                    json={
                        "purpose": "home",
                        "locale": "en",
                        "document_id": home.json()["document"]["id"],
                    },
                    headers=shell.bearer,
                )
                assert bound.status_code == 200, bound.text
                page = await client.get(f"{shell.base}/", cookies=shell.cookies())
        assert page.status_code == 200
        assert "Alpha" in page.text
        assert "cms-listing" in page.text
