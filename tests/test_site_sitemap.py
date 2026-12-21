# tests/test_site_sitemap.py
"""Sitemap urlsets and indexes: limits, alternates, gzip and visibility."""

import gzip
from datetime import UTC, datetime

import pytest
from site_support import SiteSamples, SiteTimes

from rhosocial.cms.site import (
    SitemapAlternate,
    SitemapEntry,
    SitemapLimitError,
    SitemapLimits,
    SitemapPlan,
    SitemapSection,
    SitemapUrlset,
)


class Entries:
    """Sitemap entries shared by the tests."""

    @staticmethod
    def five() -> tuple[SitemapEntry, ...]:
        return tuple(
            SitemapEntry(
                loc=f"https://example.com/kb/en/a/article-{number}",
                lastmod=datetime(2026, 12, 20, 9, number, tzinfo=UTC),
            )
            for number in range(5)
        )


def test_url_limit_chunks_and_builds_the_index() -> None:
    plan = SitemapPlan(SiteSamples.config(), limits=SitemapLimits(max_urls=2))
    bundle = plan.build((SitemapSection("articles", Entries.five()),))
    assert [chunk.path for chunk in bundle.chunks] == [
        "sitemaps/articles-1.xml",
        "sitemaps/articles-2.xml",
        "sitemaps/articles-3.xml",
    ]
    index = bundle.index.content.decode("utf-8")
    assert index.count("<sitemap>") == 3
    assert "https://example.com/kb/sitemaps/articles-1.xml" in index
    assert "2026-12-20T09:01:00+00:00" in index
    assert "2026-12-20T09:04:00+00:00" in index


def test_byte_limit_chunks_every_file() -> None:
    plan = SitemapPlan(
        SiteSamples.config(),
        limits=SitemapLimits(max_urls=100, max_bytes=700),
    )
    bundle = plan.build((SitemapSection("articles", Entries.five()),))
    assert len(bundle.chunks) > 1
    assert all(len(chunk.content) <= 700 for chunk in bundle.chunks)
    assert sum(chunk.content.count(b"<url>") for chunk in bundle.chunks) == 5


def test_entry_over_the_byte_limit_raises() -> None:
    plan = SitemapPlan(
        SiteSamples.config(),
        limits=SitemapLimits(max_urls=100, max_bytes=200),
    )
    with pytest.raises(SitemapLimitError):
        plan.build((SitemapSection("articles", Entries.five()),))


def test_alternates_are_rendered_as_xhtml_links() -> None:
    entry = SitemapEntry(
        loc="https://example.com/kb/en/a/getting-started",
        lastmod=SiteTimes.UPDATED_FIRST,
        alternates=(
            SitemapAlternate(
                hreflang="en",
                href="https://example.com/kb/en/a/getting-started",
            ),
            SitemapAlternate(
                hreflang="zh-CN",
                href="https://example.com/kb/zh-CN/a/getting-started",
            ),
        ),
    )
    document = SitemapUrlset((entry,)).render().decode("utf-8")
    assert 'xmlns:xhtml="http://www.w3.org/1999/xhtml"' in document
    assert (
        '<xhtml:link rel="alternate" hreflang="zh-CN" '
        'href="https://example.com/kb/zh-CN/a/getting-started"/>'
    ) in document
    assert "<lastmod>2026-12-20T09:30:00+00:00</lastmod>" in document


def test_article_section_drops_non_public_articles() -> None:
    section = SitemapSection.from_articles("articles", SiteSamples.articles())
    locations = [entry.loc for entry in section.entries]
    assert len(locations) == 2
    assert SiteSamples.english().canonical_url in locations
    assert SiteSamples.chinese().canonical_url in locations
    assert SiteSamples.private().canonical_url not in locations


def test_render_returns_gzip_ready_bytes() -> None:
    urlset = SitemapUrlset(Entries.five())
    document = urlset.render()
    assert isinstance(document, bytes)
    assert document.startswith(b"<?xml")
    assert gzip.decompress(urlset.render_gzip()) == document
    assert urlset.byte_size == len(document)


def test_compressed_bundle_uses_gz_paths() -> None:
    plan = SitemapPlan(
        SiteSamples.config(),
        limits=SitemapLimits(max_urls=2),
        compress=True,
    )
    bundle = plan.build((SitemapSection("articles", Entries.five()),))
    assert all(chunk.path.endswith(".xml.gz") for chunk in bundle.chunks)
    assert all(chunk.gzipped for chunk in bundle.chunks)
    assert gzip.decompress(bundle.chunks[0].content).startswith(b"<?xml")
    assert bundle.index.path == "sitemap.xml"
    assert not bundle.index.gzipped
    assert "sitemaps/articles-1.xml.gz" in bundle.index.content.decode("utf-8")


def test_files_include_the_index_last() -> None:
    plan = SitemapPlan(SiteSamples.config(), limits=SitemapLimits(max_urls=2))
    bundle = plan.build((SitemapSection("articles", Entries.five()),))
    assert bundle.files[-1] == bundle.index
    assert bundle.files[:-1] == bundle.chunks
