# tests/test_site_contracts.py
"""Site values: base URL joining, article invariants and page kinds."""

from dataclasses import replace
from datetime import datetime

import pytest
from site_support import SiteSamples

from rhosocial.cms.site import PageKind, SiteConfig


def test_url_keeps_a_base_path_prefix() -> None:
    site = SiteConfig(base_url="https://example.com/kb/", title="Knowledge")
    assert site.base_url == "https://example.com/kb"
    assert site.url() == "https://example.com/kb/"
    assert site.url("/en/a/getting-started") == ("https://example.com/kb/en/a/getting-started")
    assert site.url("en/a/getting-started") == ("https://example.com/kb/en/a/getting-started")


def test_url_without_a_path_prefix() -> None:
    site = SiteConfig(base_url="https://example.com", title="Knowledge")
    assert site.url() == "https://example.com/"
    assert site.url("feed.xml") == "https://example.com/feed.xml"


@pytest.mark.parametrize(
    "base_url",
    [
        "example.com",
        "/kb",
        "ftp://example.com/kb",
        "https://example.com/kb?lang=en",
        "https://example.com/kb#top",
    ],
)
def test_invalid_base_urls_are_rejected(base_url: str) -> None:
    with pytest.raises(ValueError):
        SiteConfig(base_url=base_url, title="Knowledge")


def test_article_rejects_naive_timestamps() -> None:
    with pytest.raises(ValueError):
        replace(
            SiteSamples.english(),
            published_at=datetime(2026, 12, 20, 9, 0),
        )


def test_article_rejects_a_relative_canonical_url() -> None:
    with pytest.raises(ValueError):
        replace(SiteSamples.english(), canonical_url="/en/a/getting-started")


def test_article_requires_an_author() -> None:
    with pytest.raises(ValueError):
        replace(SiteSamples.english(), authors=())


def test_article_audience_drives_publicity() -> None:
    assert SiteSamples.english().is_public
    assert not SiteSamples.private().is_public


def test_only_public_reading_is_a_public_page() -> None:
    assert PageKind.PUBLIC_READING.is_public
    assert not PageKind.EDITOR.is_public
    assert not PageKind.ADMIN.is_public
    assert not PageKind.PRIVATE_SHARE.is_public
