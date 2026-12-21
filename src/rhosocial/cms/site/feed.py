# src/rhosocial/cms/site/feed.py
"""Syndication feeds: Atom (RFC 4287), RSS 2.0 and JSON Feed 1.1.

A feed is a read-only projection of publication pointers (design section
3.6): entries are the published versions of public articles, ordered newest
first and bounded by the configured limit. Nothing here introduces state of
its own -- ``updated`` is the article's publication-update time, so a feed
only changes when a publication pointer moves.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime
from enum import StrEnum

from .contracts import PublishedArticle, SiteConfig
from .xml import XmlText


class FeedFormat(StrEnum):
    """The three serialisations a feed projection can render."""

    ATOM = "atom"
    RSS = "rss"
    JSON = "json"

    @property
    def media_type(self) -> str:
        """The HTTP content type of this format."""
        return {
            FeedFormat.ATOM: "application/atom+xml",
            FeedFormat.RSS: "application/rss+xml",
            FeedFormat.JSON: "application/feed+json",
        }[self]


@dataclass(frozen=True, slots=True)
class FeedProjection:
    """One feed's entries rendered as Atom, RSS or JSON Feed.

    ``path`` is the site-relative address of the feed itself; it becomes the
    Atom id, the RSS self link and the JSON ``feed_url``. Only articles whose
    audience is public are projected, and at most ``limit`` (or the site's
    ``feed_max_entries``) of them.
    """

    site: SiteConfig
    articles: tuple[PublishedArticle, ...]
    path: str
    title: str | None = None
    description: str | None = None
    limit: int | None = None
    include_content: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "articles", tuple(self.articles))
        if not self.path.strip():
            raise ValueError("path must not be empty")
        if self.limit is not None and self.limit < 1:
            raise ValueError("limit must be at least 1")

    @property
    def feed_title(self) -> str:
        """The feed title, defaulting to the site title."""
        return self.site.title if self.title is None else self.title

    @property
    def feed_description(self) -> str:
        """The feed subtitle, defaulting to the site description."""
        return self.site.description if self.description is None else self.description

    @property
    def feed_url(self) -> str:
        """Absolute URL of the feed itself."""
        return self.site.url(self.path)

    @property
    def home_url(self) -> str:
        """Absolute URL of the public site."""
        return self.site.url()

    @property
    def entries(self) -> tuple[PublishedArticle, ...]:
        """Public articles, newest first, bounded by the effective limit."""
        visible = [article for article in self.articles if article.is_public]
        visible.sort(key=lambda article: (article.published_at, str(article.article_id)))
        visible.reverse()
        limit = self.site.feed_max_entries if self.limit is None else self.limit
        return tuple(visible[:limit])

    @property
    def updated_at(self) -> datetime:
        """The newest entry update, or the epoch for an empty feed."""
        entries = self.entries
        if not entries:
            return datetime(1970, 1, 1, tzinfo=UTC)
        return max(article.updated_at for article in entries)

    @staticmethod
    def entry_id(article: PublishedArticle) -> str:
        """A stable entry id: the article id, never its URL."""
        return f"urn:uuid:{article.article_id}"

    @staticmethod
    def isoformat(value: datetime) -> str:
        """RFC 3339 timestamp, normalised to UTC."""
        return value.astimezone(UTC).isoformat()

    @staticmethod
    def rfc822(value: datetime) -> str:
        """RFC 822 timestamp for RSS, with fixed English day/month names."""
        return format_datetime(value.astimezone(UTC))

    def render(self, feed_format: FeedFormat) -> str:
        """Render this projection in ``feed_format``."""
        if feed_format is FeedFormat.ATOM:
            return self.atom()
        if feed_format is FeedFormat.RSS:
            return self.rss()
        return self.json_feed()

    def render_bytes(self, feed_format: FeedFormat) -> bytes:
        """Render as UTF-8 bytes, ready to write or serve."""
        return self.render(feed_format).encode("utf-8")

    def atom(self) -> str:
        """Render Atom 1.0 (RFC 4287)."""
        lines = [
            '<?xml version="1.0" encoding="utf-8"?>',
            '<feed xmlns="http://www.w3.org/2005/Atom" '
            f"xml:lang={XmlText.attribute(self.site.language)}>",
            f"  <id>{XmlText.text(self.feed_url)}</id>",
            f"  <title>{XmlText.text(self.feed_title)}</title>",
        ]
        if self.feed_description:
            lines.append(f"  <subtitle>{XmlText.text(self.feed_description)}</subtitle>")
        lines.extend(
            (
                f"  <updated>{self.isoformat(self.updated_at)}</updated>",
                '  <link rel="self" type="application/atom+xml" '
                f"href={XmlText.attribute(self.feed_url)}/>",
                '  <link rel="alternate" type="text/html" '
                f"href={XmlText.attribute(self.home_url)}/>",
            )
        )
        if not self.entries:
            lines.append(f"  <author><name>{XmlText.text(self.site.title)}</name></author>")
        for article in self.entries:
            lines.extend(self.atom_entry(article))
        lines.append("</feed>")
        return "\n".join(lines) + "\n"

    def atom_entry(self, article: PublishedArticle) -> tuple[str, ...]:
        """Project one article as an Atom ``entry``."""
        lines = [
            "  <entry>",
            f"    <id>{XmlText.text(self.entry_id(article))}</id>",
            f"    <title>{XmlText.text(article.title)}</title>",
            '    <link rel="alternate" type="text/html" '
            f"href={XmlText.attribute(article.canonical_url)}/>",
            f"    <published>{self.isoformat(article.published_at)}</published>",
            f"    <updated>{self.isoformat(article.updated_at)}</updated>",
        ]
        if article.summary is not None:
            lines.append(f'    <summary type="text">{XmlText.text(article.summary)}</summary>')
        if self.include_content and article.content_html is not None:
            lines.append(f'    <content type="html">{XmlText.text(article.content_html)}</content>')
        if article.summary is None and not (self.include_content and article.content_html):
            lines.append(f'    <summary type="text">{XmlText.text(article.title)}</summary>')
        for tag in article.tags:
            lines.append(f"    <category term={XmlText.attribute(tag)}/>")
        for author in article.authors:
            lines.extend(
                ("    <author>", f"      <name>{XmlText.text(author)}</name>", "    </author>")
            )
        lines.append("  </entry>")
        return tuple(lines)

    def rss(self) -> str:
        """Render RSS 2.0 with the Atom self link and Dublin Core creators."""
        lines = [
            '<?xml version="1.0" encoding="utf-8"?>',
            '<rss version="2.0" '
            'xmlns:atom="http://www.w3.org/2005/Atom" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">',
            "  <channel>",
            f"    <title>{XmlText.text(self.feed_title)}</title>",
            f"    <link>{XmlText.text(self.home_url)}</link>",
            f"    <description>{XmlText.text(self.feed_description)}</description>",
            f"    <language>{XmlText.text(self.site.language)}</language>",
            "    <atom:link "
            f'href={XmlText.attribute(self.feed_url)} rel="self" type="application/rss+xml"/>',
            f"    <lastBuildDate>{self.rfc822(self.updated_at)}</lastBuildDate>",
        ]
        for article in self.entries:
            lines.extend(self.rss_item(article))
        lines.extend(("  </channel>", "</rss>"))
        return "\n".join(lines) + "\n"

    def rss_item(self, article: PublishedArticle) -> tuple[str, ...]:
        """Project one article as an RSS ``item``."""
        description = article.summary
        if self.include_content and article.content_html is not None:
            description = article.content_html
        if description is None:
            description = article.title
        lines = [
            "    <item>",
            f"      <title>{XmlText.text(article.title)}</title>",
            f"      <link>{XmlText.text(article.canonical_url)}</link>",
            "      <guid " f'isPermaLink="false">{XmlText.text(self.entry_id(article))}</guid>',
            f"      <pubDate>{self.rfc822(article.published_at)}</pubDate>",
            f"      <description>{XmlText.text(description)}</description>",
        ]
        for tag in article.tags:
            lines.append(f"      <category>{XmlText.text(tag)}</category>")
        for author in article.authors:
            lines.append(f"      <dc:creator>{XmlText.text(author)}</dc:creator>")
        lines.append("    </item>")
        return tuple(lines)

    def json_feed(self) -> str:
        """Render JSON Feed 1.1."""
        payload: dict[str, object] = {
            "version": "https://jsonfeed.org/version/1.1",
            "title": self.feed_title,
            "home_page_url": self.home_url,
            "feed_url": self.feed_url,
        }
        if self.feed_description:
            payload["description"] = self.feed_description
        payload["language"] = self.site.language
        payload["items"] = [self.json_item(article) for article in self.entries]
        return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    def json_item(self, article: PublishedArticle) -> dict[str, object]:
        """Project one article as a JSON Feed item."""
        item: dict[str, object] = {
            "id": self.entry_id(article),
            "url": article.canonical_url,
            "title": article.title,
        }
        if article.summary is not None:
            item["summary"] = article.summary
        if self.include_content and article.content_html is not None:
            item["content_html"] = article.content_html
        item["date_published"] = self.isoformat(article.published_at)
        item["date_modified"] = self.isoformat(article.updated_at)
        item["authors"] = [{"name": author} for author in article.authors]
        if article.tags:
            item["tags"] = list(article.tags)
        item["language"] = article.language
        return item
