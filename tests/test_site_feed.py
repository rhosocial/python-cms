# tests/test_site_feed.py
"""Feed projections: golden output, escaping, visibility and bounds."""

import json
import re
import xml.etree.ElementTree as ElementTree
from pathlib import Path

from site_support import SiteIds, SiteSamples, SiteTimes

from rhosocial.cms.site import FeedFormat, FeedProjection

FIXTURES = Path(__file__).parent / "fixtures" / "site"
ATOM_NAMESPACE = {"atom": "http://www.w3.org/2005/Atom"}


class Feeds:
    """Feed projections and golden documents shared by the tests."""

    @staticmethod
    def projection(feed_format: FeedFormat = FeedFormat.ATOM) -> FeedProjection:
        paths = {
            FeedFormat.ATOM: "feeds/atom.xml",
            FeedFormat.RSS: "feeds/rss.xml",
            FeedFormat.JSON: "feeds/feed.json",
        }
        return FeedProjection(
            SiteSamples.config(),
            SiteSamples.articles(),
            path=paths[feed_format],
        )

    @staticmethod
    def golden(name: str) -> str:
        return (FIXTURES / name).read_text(encoding="utf-8")


def test_atom_matches_golden() -> None:
    assert Feeds.projection(FeedFormat.ATOM).atom() == Feeds.golden("feed.atom.xml")


def test_rss_matches_golden() -> None:
    assert Feeds.projection(FeedFormat.RSS).rss() == Feeds.golden("feed.rss.xml")


def test_json_feed_matches_golden() -> None:
    assert Feeds.projection(FeedFormat.JSON).json_feed() == Feeds.golden("feed.json")


def test_render_dispatches_by_format() -> None:
    projection = Feeds.projection(FeedFormat.RSS)
    assert projection.render(FeedFormat.RSS) == projection.rss()
    assert projection.render_bytes(FeedFormat.RSS) == projection.rss().encode("utf-8")


def test_only_public_articles_are_projected() -> None:
    for feed_format in FeedFormat:
        projection = Feeds.projection(feed_format)
        assert {entry.article_id for entry in projection.entries} == {
            SiteIds.ENGLISH,
            SiteIds.CHINESE,
        }
        document = projection.render(feed_format)
        assert "Internal notes" not in document
        assert str(SiteIds.PRIVATE) not in document


def test_entries_are_bounded_by_the_site_limit() -> None:
    projection = FeedProjection(
        SiteSamples.config(feed_max_entries=1),
        SiteSamples.articles(),
        path="feeds/atom.xml",
    )
    assert [entry.article_id for entry in projection.entries] == [SiteIds.CHINESE]
    assert projection.atom().count("<entry>") == 1


def test_entries_are_bounded_by_an_explicit_limit() -> None:
    projection = FeedProjection(
        SiteSamples.config(),
        SiteSamples.articles(),
        path="feeds/atom.xml",
        limit=1,
    )
    assert [entry.article_id for entry in projection.entries] == [SiteIds.CHINESE]


def test_entry_ids_do_not_depend_on_the_feed_location() -> None:
    first = FeedProjection(SiteSamples.config(), (SiteSamples.english(),), path="feeds/atom.xml")
    second = FeedProjection(
        SiteSamples.config(), (SiteSamples.english(),), path="elsewhere/feed.xml"
    )
    expected = f"urn:uuid:{SiteIds.ENGLISH}"
    assert expected in first.atom()
    assert expected in second.atom()
    assert first.entries[0].article_id == second.entries[0].article_id


def test_updated_comes_from_the_newest_entry() -> None:
    projection = Feeds.projection()
    assert projection.updated_at == SiteTimes.UPDATED_SECOND
    assert f"<updated>{projection.isoformat(SiteTimes.UPDATED_SECOND)}</updated>" in (
        projection.atom()
    )


def test_atom_escapes_hostile_text() -> None:
    document = Feeds.projection(FeedFormat.ATOM).atom()
    root = ElementTree.fromstring(document)
    titles = [element.text for element in root.findall("atom:entry/atom:title", ATOM_NAMESPACE)]
    assert "中文 & <em>指南</em>" in titles
    assert "Getting started with <blocks> & more" in titles
    assert "<em>" not in document
    assert "&amp;" in document


def test_rss_escapes_hostile_text() -> None:
    document = Feeds.projection(FeedFormat.RSS).rss()
    root = ElementTree.fromstring(document)
    descriptions = [element.text for element in root.findall("./channel/item/description")]
    assert "<p>你好，世界。</p>" in descriptions
    assert "<p>Hello & welcome, <em>reader</em>.</p>" in descriptions
    assert "<p>" not in document


def test_atom_links_are_absolute_and_keep_the_base_prefix() -> None:
    document = Feeds.projection(FeedFormat.ATOM).atom()
    hrefs = re.findall(r'href="([^"]+)"', document)
    assert hrefs
    assert all(href.startswith("https://example.com/kb/") for href in hrefs)


def test_rss_links_are_absolute_and_keep_the_base_prefix() -> None:
    root = ElementTree.fromstring(Feeds.projection(FeedFormat.RSS).rss())
    links = [
        element.text
        for element in (root.findall("./channel/link") + root.findall("./channel/item/link"))
    ]
    assert links
    assert all(link is not None and link.startswith("https://example.com/kb/") for link in links)


def test_json_feed_links_are_absolute_and_keep_the_base_prefix() -> None:
    payload = json.loads(Feeds.projection(FeedFormat.JSON).json_feed())
    assert payload["home_page_url"] == "https://example.com/kb/"
    assert payload["feed_url"] == "https://example.com/kb/feeds/feed.json"
    for item in payload["items"]:
        assert item["url"].startswith("https://example.com/kb/")


def test_base_url_without_a_prefix_is_used_as_is() -> None:
    site = SiteSamples.config(base_url="https://example.com")
    projection = FeedProjection(
        site,
        (SiteSamples.english(canonical_url=site.url("en/a/getting-started")),),
        path="feed.xml",
    )
    assert 'href="https://example.com/en/a/getting-started"' in projection.atom()


def test_content_can_be_disabled() -> None:
    projection = FeedProjection(
        SiteSamples.config(),
        SiteSamples.articles(),
        path="feeds/atom.xml",
        include_content=False,
    )
    assert "<content" not in projection.atom()
    assert '"content_html"' not in projection.json_feed()
    assert "<description>Quotes \" and apostrophes ' are fine.</description>" in (projection.rss())


def test_empty_feed_is_well_formed() -> None:
    projection = FeedProjection(SiteSamples.config(), (), path="feeds/atom.xml")
    root = ElementTree.fromstring(projection.atom())
    author = root.find("atom:author/atom:name", ATOM_NAMESPACE)
    assert author is not None
    assert author.text == "RhoSocial Knowledge"
    assert json.loads(projection.json_feed())["items"] == []
    ElementTree.fromstring(projection.rss())
