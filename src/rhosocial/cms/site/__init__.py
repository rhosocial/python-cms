# src/rhosocial/cms/site/__init__.py
"""Public-site projections of published CMS content.

The package is a pure, standard-library-only read layer: feeds, sitemaps,
robots policy and analytics descriptors are derived from publication
pointers and never introduce state of their own. Private or unpublished
content never enters a projection.
"""

from .analytics import (
    AnalyticsPlan,
    AnalyticsProvider,
    AnalyticsSnippet,
    BaiduAnalytics,
    ConsentState,
    GoogleAnalytics,
)
from .contracts import Audience, PageKind, PublishedArticle, SiteConfig
from .feed import FeedFormat, FeedProjection
from .robots import (
    CrawlAction,
    CrawlerCatalog,
    CrawlerCategory,
    CrawlerMatch,
    CrawlerPolicy,
    CrawlerRule,
)
from .sitemap import (
    ChangeFrequency,
    SitemapAlternate,
    SitemapBundle,
    SitemapEntry,
    SitemapFile,
    SitemapIndex,
    SitemapIndexEntry,
    SitemapLimitError,
    SitemapLimits,
    SitemapPlan,
    SitemapSection,
    SitemapUrlset,
)

__all__ = [
    "AnalyticsPlan",
    "AnalyticsProvider",
    "AnalyticsSnippet",
    "Audience",
    "BaiduAnalytics",
    "ChangeFrequency",
    "ConsentState",
    "CrawlAction",
    "CrawlerCatalog",
    "CrawlerCategory",
    "CrawlerMatch",
    "CrawlerPolicy",
    "CrawlerRule",
    "FeedFormat",
    "FeedProjection",
    "GoogleAnalytics",
    "PageKind",
    "PublishedArticle",
    "SiteConfig",
    "SitemapAlternate",
    "SitemapBundle",
    "SitemapEntry",
    "SitemapFile",
    "SitemapIndex",
    "SitemapIndexEntry",
    "SitemapLimitError",
    "SitemapLimits",
    "SitemapPlan",
    "SitemapSection",
    "SitemapUrlset",
]
