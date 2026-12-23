# src/rhosocial/cms/site/contracts.py
"""Typed values shared by the public-site projections.

Everything in this package is standard library only: the public site is a
read-only projection of already-published content and must stay importable
without the CMS persistence stack. Values here describe what may be projected
(``PublishedArticle``), how the site addresses itself (``SiteConfig``) and
which kind of page a projection is going into (``PageKind``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from urllib.parse import urlsplit
from uuid import UUID


class PageKind(StrEnum):
    """What a rendered page is for.

    Only ``PUBLIC_READING`` is a public projection; the other kinds are
    authenticated surfaces and never receive third-party scripts.
    """

    PUBLIC_READING = "public_reading"
    EDITOR = "editor"
    ADMIN = "admin"
    PRIVATE_SHARE = "private_share"

    @property
    def is_public(self) -> bool:
        """Whether the page is the public reading surface."""
        return self is PageKind.PUBLIC_READING


class Audience(StrEnum):
    """Visibility audience of a publication.

    Audience says who may see the content; it is not an authorization
    decision. A projection only ever handles ``PUBLIC`` material.
    """

    PRIVATE = "private"
    USERS = "users"
    GROUPS = "groups"
    ORGANIZATION = "organization"
    PUBLIC = "public"


class WebUrl:
    """Validation of absolute http(s) URLs.

    Canonical links, feed ids and sitemap locations are exchanged with other
    systems, so they must already be absolute when they reach this layer.
    """

    @staticmethod
    def validate(value: str, *, field: str = "url") -> str:
        """Return ``value`` if it is an absolute http(s) URL, else raise."""
        if not value or value != value.strip():
            raise ValueError(f"{field} must be a non-empty URL without surrounding space")
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValueError(f"{field} must be an absolute http(s) URL: {value!r}")
        if any(character.isspace() for character in value):
            raise ValueError(f"{field} must not contain whitespace: {value!r}")
        return value


@dataclass(frozen=True, slots=True)
class SiteConfig:
    """How the public site addresses itself and how big its projections are.

    ``base_url`` may carry a path prefix (``https://example.com/kb``); every
    generated link keeps that prefix. Feed and sitemap limits are upper
    bounds, never targets: a smaller deployment lowers them, a larger one
    cannot exceed the protocol limits enforced by the projection itself.
    """

    base_url: str
    title: str
    description: str = ""
    language: str = "en"
    feed_max_entries: int = 20
    sitemap_max_urls: int = 50_000
    sitemap_max_bytes: int = 50 * 1024 * 1024

    def __post_init__(self) -> None:
        WebUrl.validate(self.base_url, field="base_url")
        parts = urlsplit(self.base_url)
        if parts.query or parts.fragment:
            raise ValueError("base_url must not carry a query string or fragment")
        if not self.title.strip():
            raise ValueError("title must not be empty")
        if not self.language.strip():
            raise ValueError("language must not be empty")
        if self.feed_max_entries < 1:
            raise ValueError("feed_max_entries must be at least 1")
        if self.sitemap_max_urls < 1:
            raise ValueError("sitemap_max_urls must be at least 1")
        if self.sitemap_max_bytes < 1:
            raise ValueError("sitemap_max_bytes must be at least 1")
        object.__setattr__(self, "base_url", self.base_url.rstrip("/"))

    def url(self, path: str = "") -> str:
        """Resolve a site-relative ``path`` against the (possibly prefixed) base.

        A leading slash on ``path`` is not special: ``/en/a/x`` and
        ``en/a/x`` both resolve below the base path, so a base prefix is
        never dropped the way :func:`urllib.parse.urljoin` would drop it.
        """
        if not path:
            return f"{self.base_url}/"
        return f"{self.base_url}/{path.lstrip('/')}"


@dataclass(frozen=True, slots=True)
class PublishedArticle:
    """One article as it appears on the public site.

    This is a projection of an active publication pointer, not a draft: the
    values are already the published version's metadata, rendered HTML and
    canonical address. ``audience`` is carried so a projection can refuse
    non-public material even when a caller hands it over by mistake.
    """

    article_id: UUID
    slug: str
    title: str
    summary: str | None
    language: str
    tags: tuple[str, ...]
    authors: tuple[str, ...]
    published_at: datetime
    updated_at: datetime
    canonical_url: str
    content_html: str | None = None
    audience: Audience = Audience.PUBLIC

    def __post_init__(self) -> None:
        for label, value in (
            ("slug", self.slug),
            ("title", self.title),
            ("language", self.language),
        ):
            if not value.strip():
                raise ValueError(f"{label} must not be empty")
        if not self.authors:
            raise ValueError("an article needs at least one author")
        if len(set(self.authors)) != len(self.authors):
            raise ValueError("authors must be unique")
        if len(set(self.tags)) != len(self.tags):
            raise ValueError("tags must be unique")
        for stamp in (self.published_at, self.updated_at):
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                raise ValueError("timestamps must be timezone-aware")
        WebUrl.validate(self.canonical_url, field="canonical_url")

    @property
    def is_public(self) -> bool:
        """Whether the article belongs in a public projection."""
        return self.audience is Audience.PUBLIC
