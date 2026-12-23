# tests/site_support.py
"""Deterministic builders shared by the public-site projection tests.

Every UUID and timestamp is fixed so golden outputs are reproducible across
machines. Builders live in classes to keep the project's object-oriented
style.
"""

from datetime import UTC, datetime
from uuid import UUID

from rhosocial.cms.site import Audience, PublishedArticle, SiteConfig


class SiteTimes:
    """Stable aware timestamps in increasing order."""

    PUBLISHED_FIRST = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    UPDATED_FIRST = datetime(2026, 12, 20, 9, 30, tzinfo=UTC)
    PUBLISHED_SECOND = datetime(2026, 12, 21, 8, 0, tzinfo=UTC)
    UPDATED_SECOND = datetime(2026, 12, 21, 8, 15, tzinfo=UTC)
    PUBLISHED_PRIVATE = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    UPDATED_PRIVATE = datetime(2026, 12, 22, 10, 30, tzinfo=UTC)


class SiteIds:
    """Stable article UUIDs used across the tests."""

    ENGLISH = UUID("018f4a1e-0000-7000-8000-000000000011")
    CHINESE = UUID("018f4a1e-0000-7000-8000-000000000012")
    PRIVATE = UUID("018f4a1e-0000-7000-8000-000000000013")


class SiteSamples:
    """Site configuration and article builders."""

    @staticmethod
    def config(
        *,
        base_url: str = "https://example.com/kb",
        feed_max_entries: int = 10,
    ) -> SiteConfig:
        return SiteConfig(
            base_url=base_url,
            title="RhoSocial Knowledge",
            description="Notes & guides",
            language="en",
            feed_max_entries=feed_max_entries,
        )

    @staticmethod
    def english(
        *,
        article_id: UUID = SiteIds.ENGLISH,
        canonical_url: str | None = None,
    ) -> PublishedArticle:
        return PublishedArticle(
            article_id=article_id,
            slug="getting-started",
            title="Getting started with <blocks> & more",
            summary="Quotes \" and apostrophes ' are fine.",
            language="en",
            tags=("cms", "guide"),
            authors=("Ada Lovelace", "Grace Hopper"),
            published_at=SiteTimes.PUBLISHED_FIRST,
            updated_at=SiteTimes.UPDATED_FIRST,
            canonical_url=(
                SiteSamples.config().url("en/a/getting-started")
                if canonical_url is None
                else canonical_url
            ),
            content_html="<p>Hello & welcome, <em>reader</em>.</p>",
        )

    @staticmethod
    def chinese() -> PublishedArticle:
        return PublishedArticle(
            article_id=SiteIds.CHINESE,
            slug="zh-guide",
            title="中文 & <em>指南</em>",
            summary="第一篇中文文章，包含 & 符号。",
            language="zh-CN",
            tags=("指南", "cms & more"),
            authors=("张三",),
            published_at=SiteTimes.PUBLISHED_SECOND,
            updated_at=SiteTimes.UPDATED_SECOND,
            canonical_url=SiteSamples.config().url("zh-CN/a/zh-guide"),
            content_html="<p>你好，世界。</p>",
        )

    @staticmethod
    def private() -> PublishedArticle:
        return PublishedArticle(
            article_id=SiteIds.PRIVATE,
            slug="internal-notes",
            title="Internal notes",
            summary="Not for the public site.",
            language="en",
            tags=("internal",),
            authors=("Ada Lovelace",),
            published_at=SiteTimes.PUBLISHED_PRIVATE,
            updated_at=SiteTimes.UPDATED_PRIVATE,
            canonical_url=SiteSamples.config().url("en/a/internal-notes"),
            content_html="<p>Secret.</p>",
            audience=Audience.ORGANIZATION,
        )

    @staticmethod
    def articles() -> tuple[PublishedArticle, ...]:
        """Two public articles and one non-public article, unordered."""
        return (SiteSamples.english(), SiteSamples.chinese(), SiteSamples.private())
