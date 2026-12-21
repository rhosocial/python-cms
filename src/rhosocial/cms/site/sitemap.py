# src/rhosocial/cms/site/sitemap.py
"""Sitemap index and urlset projections (design section 3.7).

A sitemap is another read-only projection of public publications: the
``loc`` is the canonical URL, ``lastmod`` the publication pointer time and
``xhtml:link`` alternates carry the other language variants. Chunking keeps
every file inside the protocol limits (50 000 URLs and 50 MB uncompressed by
default); the index lists the chunks so a crawler can find them all.
"""

from __future__ import annotations

import gzip
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import ClassVar

from .contracts import PublishedArticle, SiteConfig, WebUrl
from .xml import XmlText

URLSET_OPEN = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
    'xmlns:xhtml="http://www.w3.org/1999/xhtml">\n'
)
URLSET_CLOSE = "</urlset>\n"
INDEX_OPEN = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
)
INDEX_CLOSE = "</sitemapindex>\n"


class ChangeFrequency(StrEnum):
    """The optional ``changefreq`` hint of a sitemap entry."""

    ALWAYS = "always"
    HOURLY = "hourly"
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    YEARLY = "yearly"
    NEVER = "never"


class SitemapLimitError(ValueError):
    """A single URL or the index cannot fit inside the configured limits."""


@dataclass(frozen=True, slots=True)
class SitemapLimits:
    """Upper bounds for one sitemap file, mirroring the protocol limits.

    ``max_urls`` and ``max_bytes`` bound each urlset chunk. The index has its
    own protocol capacity (50 000 sitemap entries), exposed as class
    constants: a deployment that lowers chunk limits must still be able to
    list every chunk in the index.
    """

    MAX_INDEX_ENTRIES: ClassVar[int] = 50_000
    MAX_INDEX_BYTES: ClassVar[int] = 50 * 1024 * 1024

    max_urls: int = 50_000
    max_bytes: int = 50 * 1024 * 1024

    def __post_init__(self) -> None:
        if self.max_urls < 1:
            raise ValueError("max_urls must be at least 1")
        if self.max_bytes < 1:
            raise ValueError("max_bytes must be at least 1")

    @classmethod
    def from_site(cls, site: SiteConfig) -> SitemapLimits:
        """Take the deployment's bounds from a site configuration."""
        return cls(max_urls=site.sitemap_max_urls, max_bytes=site.sitemap_max_bytes)


@dataclass(frozen=True, slots=True)
class SitemapAlternate:
    """One ``xhtml:link`` alternate: a language variant of the same content."""

    hreflang: str
    href: str

    def __post_init__(self) -> None:
        if not self.hreflang.strip():
            raise ValueError("hreflang must not be empty")
        WebUrl.validate(self.href, field="alternate href")

    def render(self) -> str:
        """Render the alternate link element."""
        return (
            "    <xhtml:link "
            f'rel="alternate" hreflang={XmlText.attribute(self.hreflang)} '
            f"href={XmlText.attribute(self.href)}/>"
        )


@dataclass(frozen=True, slots=True)
class SitemapEntry:
    """One URL in a sitemap, with its optional hints and alternates."""

    loc: str
    lastmod: datetime | None = None
    alternates: tuple[SitemapAlternate, ...] = ()
    changefreq: ChangeFrequency | None = None
    priority: float | None = None

    def __post_init__(self) -> None:
        WebUrl.validate(self.loc, field="loc")
        if self.lastmod is not None and (
            self.lastmod.tzinfo is None or self.lastmod.utcoffset() is None
        ):
            raise ValueError("lastmod must be timezone-aware")
        if self.priority is not None and not 0.0 <= self.priority <= 1.0:
            raise ValueError("priority must be between 0 and 1")
        languages = [alternate.hreflang for alternate in self.alternates]
        if len(set(languages)) != len(languages):
            raise ValueError("alternates must have unique hreflang values")

    @classmethod
    def from_article(
        cls,
        article: PublishedArticle,
        alternates: tuple[SitemapAlternate, ...] = (),
    ) -> SitemapEntry:
        """Project a published article: canonical URL and pointer time."""
        return cls(
            loc=article.canonical_url,
            lastmod=article.updated_at,
            alternates=alternates,
        )

    def render(self) -> str:
        """Render this entry as a ``url`` element."""
        lines = ["  <url>", f"    <loc>{XmlText.text(self.loc)}</loc>"]
        if self.lastmod is not None:
            lines.append(f"    <lastmod>{SitemapTime.format(self.lastmod)}</lastmod>")
        if self.changefreq is not None:
            lines.append(f"    <changefreq>{self.changefreq.value}</changefreq>")
        if self.priority is not None:
            lines.append(f"    <priority>{self.priority:.1f}</priority>")
        lines.extend(alternate.render() for alternate in self.alternates)
        lines.append("  </url>")
        return "\n".join(lines) + "\n"


class SitemapTime:
    """W3C datetime formatting shared by urlsets and indexes."""

    @staticmethod
    def format(value: datetime) -> str:
        """Render an aware timestamp in UTC with an explicit offset."""
        return value.astimezone(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class SitemapSection:
    """A named group of URLs, e.g. ``articles`` or ``tags``."""

    name: str
    entries: tuple[SitemapEntry, ...] = ()

    def __post_init__(self) -> None:
        if not self.name or not all(
            character.isalnum() or character == "-" for character in self.name
        ):
            raise ValueError("section name must be non-empty alphanumerics or '-'")

    @classmethod
    def from_articles(cls, name: str, articles: tuple[PublishedArticle, ...]) -> SitemapSection:
        """Project the public articles of a sequence, dropping the rest."""
        return cls(
            name=name,
            entries=tuple(
                SitemapEntry.from_article(article) for article in articles if article.is_public
            ),
        )


@dataclass(frozen=True, slots=True)
class SitemapUrlset:
    """One ``urlset`` file: a bounded list of URLs."""

    entries: tuple[SitemapEntry, ...]

    def __len__(self) -> int:
        return len(self.entries)

    @property
    def byte_size(self) -> int:
        """Size of the uncompressed document in bytes."""
        return len(self.render())

    def render(self) -> bytes:
        """Render the urlset as UTF-8 bytes."""
        body = "".join(entry.render() for entry in self.entries)
        return (URLSET_OPEN + body + URLSET_CLOSE).encode("utf-8")

    def render_gzip(self) -> bytes:
        """Render the urlset gzipped, with a fixed mtime for reproducibility."""
        return gzip.compress(self.render(), mtime=0)


@dataclass(frozen=True, slots=True)
class SitemapIndexEntry:
    """One sitemap file listed in the index."""

    loc: str
    lastmod: datetime | None = None

    def __post_init__(self) -> None:
        WebUrl.validate(self.loc, field="loc")
        if self.lastmod is not None and (
            self.lastmod.tzinfo is None or self.lastmod.utcoffset() is None
        ):
            raise ValueError("lastmod must be timezone-aware")

    def render(self) -> str:
        """Render this entry as a ``sitemap`` element."""
        lines = ["  <sitemap>", f"    <loc>{XmlText.text(self.loc)}</loc>"]
        if self.lastmod is not None:
            lines.append(f"    <lastmod>{SitemapTime.format(self.lastmod)}</lastmod>")
        lines.append("  </sitemap>")
        return "\n".join(lines) + "\n"


@dataclass(frozen=True, slots=True)
class SitemapIndex:
    """The ``sitemapindex`` file listing every chunk."""

    entries: tuple[SitemapIndexEntry, ...]

    def __len__(self) -> int:
        return len(self.entries)

    def render(self) -> bytes:
        """Render the index as UTF-8 bytes."""
        body = "".join(entry.render() for entry in self.entries)
        return (INDEX_OPEN + body + INDEX_CLOSE).encode("utf-8")

    def render_gzip(self) -> bytes:
        """Render the index gzipped, with a fixed mtime for reproducibility."""
        return gzip.compress(self.render(), mtime=0)


@dataclass(frozen=True, slots=True)
class SitemapFile:
    """One generated file: its site-relative path and bytes."""

    path: str
    content: bytes
    gzipped: bool = False

    @property
    def media_type(self) -> str:
        """The HTTP content type to serve this file with."""
        return "application/gzip" if self.gzipped else "application/xml"


@dataclass(frozen=True, slots=True)
class SitemapBundle:
    """Every file of one sitemap generation: the chunks and the index."""

    chunks: tuple[SitemapFile, ...]
    index: SitemapFile

    @property
    def files(self) -> tuple[SitemapFile, ...]:
        """The chunks followed by the index."""
        return (*self.chunks, self.index)


@dataclass(frozen=True, slots=True)
class SitemapPlan:
    """Chunk sections into sitemap files and write the index.

    ``compress`` appends ``.gz`` to chunk paths and gzips their content; the
    index stays plain XML so ``robots.txt`` can point at a stable URL.
    """

    site: SiteConfig
    limits: SitemapLimits | None = None
    index_path: str = "sitemap.xml"
    compress: bool = False

    @property
    def effective_limits(self) -> SitemapLimits:
        """The explicit limits, or the site's configured ones."""
        return SitemapLimits.from_site(self.site) if self.limits is None else self.limits

    def chunk_entries(
        self,
        entries: tuple[SitemapEntry, ...],
    ) -> tuple[tuple[SitemapEntry, ...], ...]:
        """Greedily pack entries into chunks inside both limits."""
        limits = self.effective_limits
        overhead = len(URLSET_OPEN.encode("utf-8")) + len(URLSET_CLOSE.encode("utf-8"))
        chunks: list[tuple[SitemapEntry, ...]] = []
        current: list[SitemapEntry] = []
        current_bytes = overhead
        for entry in entries:
            entry_bytes = len(entry.render().encode("utf-8"))
            if overhead + entry_bytes > limits.max_bytes:
                raise SitemapLimitError("one URL entry exceeds the sitemap byte limit")
            if current and (
                len(current) >= limits.max_urls or current_bytes + entry_bytes > limits.max_bytes
            ):
                chunks.append(tuple(current))
                current = []
                current_bytes = overhead
            current.append(entry)
            current_bytes += entry_bytes
        if current:
            chunks.append(tuple(current))
        return tuple(chunks)

    def chunk_path(self, section: str, number: int, total: int) -> str:
        """Site-relative path of one chunk file."""
        stem = f"sitemaps/{section}-{number}" if total > 1 else f"sitemaps/{section}"
        return stem + (".xml.gz" if self.compress else ".xml")

    def build(self, sections: tuple[SitemapSection, ...]) -> SitemapBundle:
        """Chunk every section, then build the index over all chunks."""
        chunks: list[SitemapFile] = []
        index_entries: list[SitemapIndexEntry] = []
        for section in sections:
            grouped = self.chunk_entries(section.entries)
            for number, entries in enumerate(grouped, start=1):
                urlset = SitemapUrlset(entries)
                path = self.chunk_path(section.name, number, len(grouped))
                content = urlset.render_gzip() if self.compress else urlset.render()
                chunks.append(SitemapFile(path=path, content=content, gzipped=self.compress))
                lastmods = [entry.lastmod for entry in entries if entry.lastmod is not None]
                index_entries.append(
                    SitemapIndexEntry(
                        loc=self.site.url(path),
                        lastmod=max(lastmods) if lastmods else None,
                    )
                )
        index = SitemapIndex(tuple(index_entries))
        if len(index) > SitemapLimits.MAX_INDEX_ENTRIES:
            raise SitemapLimitError("the sitemap index exceeds the URL limit")
        if len(index.render()) > SitemapLimits.MAX_INDEX_BYTES:
            raise SitemapLimitError("the sitemap index exceeds the byte limit")
        index_file = SitemapFile(path=self.index_path, content=index.render())
        return SitemapBundle(chunks=tuple(chunks), index=index_file)
