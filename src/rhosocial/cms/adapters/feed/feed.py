# src/rhosocial/cms/adapters/feed/feed.py
"""RSS 2.0 and Atom projections of rendered CMS entries.

A feed is a projection like any other (plan decision D5): typed entries go in,
one XML document comes out, and nothing here reads a database or a request.
The two syntaxes share everything that carries meaning -- entry identity, the
rendered article, the summary, the media list -- and differ only in how they
spell it:

- RSS 2.0: ``<item>`` with ``<guid isPermaLink="false">``, ``<pubDate>`` in
  RFC 822 form, ``<content:encoded>`` for the full article, ``<dc:creator>``
  for the author display name and ``<enclosure>`` for linked media.
- Atom: ``<entry>`` with ``<id>``, ``<published>``/``<updated>`` in RFC 3339
  form, ``<content type="html">`` and ``<link rel="enclosure">``.

The identity of an entry is the document id plus the version id (plan D8 and
section 6): a version is immutable, so the guid never moves when a title, a
URL or the content changes -- a new version is a new entry. Everything is
built with :mod:`xml.etree.ElementTree`, which escapes text and attribute
values, and the article HTML is already allowlisted by :class:`BlockRenderer`,
so a hostile block can produce readable text but never markup. Media URLs are
typed ``HttpUrl``: a relative address is rejected by the model instead of
leaking into a feed that resolves it against the subscriber's machine.
"""

from __future__ import annotations

import html
import mimetypes
import unicodedata
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import format_datetime
from enum import StrEnum
from typing import ClassVar, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)

from ...domain import BlockList, Locale, TagRules, TextBlock, TextRules
from ...domain.rendering import (
    MediaRequirement,
    RenderedFragment,
    RenderModality,
    RenderProfile,
)
from ..web.render import BlockRenderer

__all__ = [
    "FeedChannel",
    "FeedEnclosure",
    "FeedEntry",
    "FeedFormat",
    "FeedMediaMode",
    "FeedMode",
    "FeedRenderer",
    "FeedTimestamp",
]


class FeedFormat(StrEnum):
    """The syndication syntax a feed document is written in."""

    RSS = "rss"
    ATOM = "atom"


class FeedMode(StrEnum):
    """How much of an entry the feed carries (plan decision D8)."""

    FULL = "full"
    SUMMARY = "summary"


class FeedMediaMode(StrEnum):
    """Where media goes: inside the HTML, as enclosures, or nowhere."""

    INLINE = "inline"
    LINKED = "linked"
    OMIT = "omit"


class FeedTimestamp:
    """RFC 822 and RFC 3339 formatting of timezone-aware timestamps.

    RSS 2.0 dates are RFC 822 (``Mon, 21 Dec 2026 10:00:00 +0000``); Atom
    dates are RFC 3339 (``2026-12-21T10:00:00Z``). Both keep the instant and
    the offset, and neither depends on the machine locale.
    """

    @classmethod
    def rfc822(cls, value: datetime) -> str:
        """The RSS 2.0 date form of ``value``."""
        return format_datetime(value)

    @classmethod
    def rfc3339(cls, value: datetime) -> str:
        """The Atom date form of ``value``, normalised to UTC."""
        return value.astimezone(UTC).isoformat().removesuffix("+00:00") + "Z"


class FeedEnclosure(BaseModel):
    """One media asset advertised outside the HTML.

    RSS spells it ``<enclosure url length type>``, Atom
    ``<link rel="enclosure" href type>``. The media type is guessed from the
    URL path because the feed carries only resolved URLs; an unknown type is
    the generic binary type, and the byte length is unknown (zero).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    DEFAULT_CONTENT_TYPE: ClassVar[str] = "application/octet-stream"

    url: HttpUrl
    content_type: str
    length: int = Field(default=0, ge=0)

    @field_validator("content_type", mode="after")
    @classmethod
    def normalize_content_type(cls, value: str) -> str:
        """Fold case and trim; an empty declaration is the generic type."""
        return value.strip().lower() or cls.DEFAULT_CONTENT_TYPE

    @classmethod
    def for_media(cls, url: HttpUrl) -> Self:
        """An enclosure for ``url``, with the type guessed from its path."""
        guessed, _ = mimetypes.guess_type(str(url))
        return cls(url=url, content_type=guessed or cls.DEFAULT_CONTENT_TYPE)


class FeedEntry(BaseModel):
    """One article at one immutable version, ready to syndicate.

    ``document_id`` plus ``version_id`` is the entry's identity: the
    :meth:`identifier` never changes when the title, the link or the content
    do, because a version is immutable and a new version is a new entry.
    ``media_urls`` maps a block's media id to its absolute URL; a relative
    address is rejected by ``HttpUrl`` at construction, so a feed can never
    carry a URL that only resolves on the author's machine.

    ``blocks`` is the stored snapshot, not pre-rendered HTML: the feed
    renderer is one projection among several (plan decision D12), so it runs
    the same :class:`BlockRenderer` as the reading page.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_TITLE_LENGTH: ClassVar[int] = 500
    MAX_SUMMARY_LENGTH: ClassVar[int] = 2_000
    MAX_AUTHOR_LENGTH: ClassVar[int] = 200
    MAX_MEDIA_KEY_LENGTH: ClassVar[int] = 100
    ELLIPSIS: ClassVar[str] = "…"

    document_id: UUID
    version_id: UUID
    title: str = Field(min_length=1, max_length=MAX_TITLE_LENGTH)
    link: HttpUrl
    summary: str = Field(default="", max_length=MAX_SUMMARY_LENGTH)
    author: str = Field(min_length=1, max_length=MAX_AUTHOR_LENGTH)
    published: AwareDatetime
    updated: AwareDatetime
    blocks: BlockList = Field(default_factory=BlockList.empty)
    media_urls: Mapping[str, HttpUrl] = Field(default_factory=dict)
    tags: tuple[str, ...] = ()

    @field_validator("title", "author", mode="after")
    @classmethod
    def normalize_visible(cls, value: str) -> str:
        """Canonical line endings, no control characters, something visible."""
        return TextRules.require_visible(TextRules.normalize(value))

    @field_validator("tags", mode="after")
    @classmethod
    def canonical_tags(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """Every category is a canonical, folded-unique tag name."""
        canonical: list[str] = []
        seen: set[str] = set()
        for value in values:
            name = TagRules.validate(value)
            key = TagRules.normalize_key(name)
            if key in seen:
                continue
            seen.add(key)
            canonical.append(name)
        return tuple(canonical)

    @field_validator("summary", mode="after")
    @classmethod
    def normalize_summary(cls, value: str) -> str:
        """Canonical line endings and no control characters; may be empty."""
        return TextRules.normalize(value)

    @field_validator("media_urls", mode="after")
    @classmethod
    def canonicalize_media(cls, value: Mapping[str, HttpUrl]) -> Mapping[str, HttpUrl]:
        """Trim keys and reject blanks, whitespace, control characters and duplicates."""
        canonical: dict[str, HttpUrl] = {}
        for key, url in value.items():
            normalized = key.strip()
            if not normalized:
                raise ValueError("a media key must not be blank")
            if len(normalized) > cls.MAX_MEDIA_KEY_LENGTH:
                raise ValueError(f"a media key holds at most {cls.MAX_MEDIA_KEY_LENGTH} characters")
            if any(character.isspace() for character in normalized):
                raise ValueError("a media key holds no whitespace")
            if any(unicodedata.category(character) == "Cc" for character in normalized):
                raise ValueError("a media key holds no control characters")
            if normalized in canonical:
                raise ValueError(f"media key {normalized!r} is listed twice")
            canonical[normalized] = url
        return canonical

    @model_validator(mode="after")
    def enforce_timeline(self) -> Self:
        """An entry cannot be updated before it was first published."""
        if self.updated < self.published:
            raise ValueError("an entry cannot be updated before it was published")
        return self

    def identifier(self) -> str:
        """The stable entry id: document id plus version id, nothing else."""
        return f"urn:cms:{self.document_id}:{self.version_id}"

    def order_key(self) -> tuple[datetime, datetime, str]:
        """Newest-first sort key; the identifier breaks timestamp ties."""
        return (self.updated, self.published, self.identifier())

    def absolute_media_urls(self) -> dict[str, str]:
        """The media map as plain strings, keeping only absolute http(s) URLs.

        The field type already guarantees this; the filter is a second belt
        at the boundary where the map is handed to the HTML renderer.
        """
        return {
            key: str(url)
            for key, url in self.media_urls.items()
            if url.scheme in {"http", "https"} and url.host
        }

    def rendered_html(self, media: FeedMediaMode = FeedMediaMode.OMIT) -> str:
        """The article as allowlisted HTML, rendered for the feed profile.

        Inline media is only embedded when the feed profile allows it and can
        express images; otherwise the renderer gets no media map and an image
        degrades to its alt-text placeholder. The block renderer sanitises the
        whole fragment against its tag allowlist, so a script, iframe or
        interactive widget in hostile content cannot survive even before the
        XML layer escapes it. The ``feed`` presentation mode is passed
        explicitly: media becomes a link (not a player), a PDF never becomes a
        frame, and chemistry keeps its source instead of a drawing.
        """
        profile = RenderProfile.feed()
        inline = (
            media is FeedMediaMode.INLINE
            and profile.allows_inline_media
            and profile.supports(RenderModality.IMAGE)
        )
        urls = self.absolute_media_urls() if inline else {}
        return str(
            BlockRenderer(media_urls=urls, presentation=BlockRenderer.FEED).render_blocks(
                self.blocks
            )
        )

    def projected_summary(self) -> str:
        """A bounded plain-text projection of the blocks, for a missing summary."""
        parts = [block.plain_text for block in self.blocks.blocks() if isinstance(block, TextBlock)]
        text = " ".join(" ".join(parts).split())
        if len(text) <= self.MAX_SUMMARY_LENGTH:
            return text
        return text[: self.MAX_SUMMARY_LENGTH - 1].rstrip() + self.ELLIPSIS

    def summary_text(self) -> str:
        """The typed summary, or the bounded projection when none was given."""
        return self.summary.strip() or self.projected_summary()

    def summary_html(self) -> str:
        """The summary plus a link to the article, as an HTML fragment."""
        href = html.escape(str(self.link), quote=True)
        parts = [f'<p><a href="{href}">{html.escape(self.title)}</a></p>']
        text = self.summary_text()
        if text:
            parts.insert(0, f"<p>{html.escape(text)}</p>")
        return "".join(parts)

    def enclosures(self) -> tuple[FeedEnclosure, ...]:
        """Media advertised as enclosures, ordered by media key for stable output."""
        return tuple(FeedEnclosure.for_media(url) for _, url in self.ordered_media())

    def ordered_media(self) -> tuple[tuple[str, HttpUrl], ...]:
        """Media id/URL pairs in media-id order, for deterministic output."""
        return tuple((key, self.media_urls[key]) for key in sorted(self.media_urls))

    @classmethod
    def media_uuid(cls, key: str) -> UUID | None:
        """The media key as a UUID when it is one, else ``None``.

        The domain references media by UUID; a non-UUID key can still be
        rendered as a URL but cannot name a stored asset in a fragment.
        """
        try:
            return UUID(key)
        except ValueError:
            return None

    def fragment(self, media: FeedMediaMode = FeedMediaMode.OMIT) -> RenderedFragment:
        """The entry body as the single output shape of every projection (D12).

        ``media`` lists the assets the body (or the feed packaging) depends
        on, for media ids that are UUIDs; ``plain_text`` is the bounded
        readable projection of the blocks.
        """
        requirements: list[MediaRequirement] = []
        if media is not FeedMediaMode.OMIT:
            for key, url in self.ordered_media():
                identifier = self.media_uuid(key)
                if identifier is None:
                    continue
                requirements.append(
                    MediaRequirement(
                        media_id=identifier,
                        url=url,
                        content_type=FeedEnclosure.for_media(url).content_type,
                    )
                )
        return RenderedFragment(
            body=self.rendered_html(media),
            media=tuple(requirements),
            plain_text=self.projected_summary(),
        )


class FeedChannel(BaseModel):
    """A feed's identity and its entries, already in subscriber order.

    ``link`` is the absolute address of the site (or collection) the feed
    describes; ``feed_url`` is the absolute address of the feed document
    itself. Entries are canonicalised newest first and bounded by
    :attr:`MAX_ENTRIES`; the same document at the same version may appear only
    once. ``updated`` is the channel timestamp when the publisher knows it;
    otherwise it is the newest entry's update time.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_ENTRIES: ClassVar[int] = 100
    MAX_TITLE_LENGTH: ClassVar[int] = 500
    MAX_DESCRIPTION_LENGTH: ClassVar[int] = 2_000

    title: str = Field(min_length=1, max_length=MAX_TITLE_LENGTH)
    description: str = Field(default="", max_length=MAX_DESCRIPTION_LENGTH)
    link: HttpUrl
    feed_url: HttpUrl
    language: Locale | None = None
    updated: AwareDatetime | None = None
    entries: tuple[FeedEntry, ...] = Field(default=(), max_length=MAX_ENTRIES)

    @field_validator("title", mode="after")
    @classmethod
    def normalize_title(cls, value: str) -> str:
        """Canonical line endings, no control characters, something visible."""
        return TextRules.require_visible(TextRules.normalize(value))

    @field_validator("description", mode="after")
    @classmethod
    def normalize_description(cls, value: str) -> str:
        """Canonical line endings and no control characters; may be empty."""
        return TextRules.normalize(value)

    @field_validator("entries", mode="after")
    @classmethod
    def canonicalize_entries(cls, value: tuple[FeedEntry, ...]) -> tuple[FeedEntry, ...]:
        """Order newest first and reject the same document version twice."""
        ordered = tuple(sorted(value, key=FeedEntry.order_key, reverse=True))
        seen: set[str] = set()
        for entry in ordered:
            identifier = entry.identifier()
            if identifier in seen:
                raise ValueError(f"entry {identifier!r} is listed twice")
            seen.add(identifier)
        return ordered

    def identifier(self) -> str:
        """The feed's own Atom id: its absolute feed URL."""
        return str(self.feed_url)

    def feed_updated(self) -> datetime | None:
        """The channel timestamp: explicit, else the newest entry's update."""
        if self.updated is not None:
            return self.updated
        return self.entries[0].updated if self.entries else None


class FeedRenderer(BaseModel):
    """One feed projection: syntax x depth x media delivery.

    The renderer holds only the three choices; the channel holds the content.
    ``mode`` decides whether the article body is emitted at all, and
    ``media`` decides whether media appears inside that HTML, as enclosures,
    or not at all. Inline media only has a place in full mode -- a summary is
    text plus a link -- so a summary channel that wants media chooses linked.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    RSS_VERSION: ClassVar[str] = "2.0"
    CONTENT_NS: ClassVar[str] = "http://purl.org/rss/1.0/modules/content/"
    DC_NS: ClassVar[str] = "http://purl.org/dc/elements/1.1/"
    ATOM_NS: ClassVar[str] = "http://www.w3.org/2005/Atom"
    RSS_CONTENT_TYPE: ClassVar[str] = "application/rss+xml"
    ATOM_CONTENT_TYPE: ClassVar[str] = "application/atom+xml"

    format: FeedFormat = FeedFormat.RSS
    mode: FeedMode = FeedMode.SUMMARY
    media: FeedMediaMode = FeedMediaMode.OMIT

    def render(self, channel: FeedChannel) -> str:
        """The complete XML document, declaration included."""
        return ET.tostring(self.document(channel), encoding="unicode", xml_declaration=True)

    def document(self, channel: FeedChannel) -> ET.Element:
        """The root element of the selected syntax."""
        if self.format is FeedFormat.ATOM:
            return self.atom_feed(channel)
        return self.rss_feed(channel)

    def rss_feed(self, channel: FeedChannel) -> ET.Element:
        """The ``<rss>`` document element of ``channel``."""
        root = ET.Element(
            "rss",
            {
                "version": self.RSS_VERSION,
                "xmlns:content": self.CONTENT_NS,
                "xmlns:dc": self.DC_NS,
                "xmlns:atom": self.ATOM_NS,
            },
        )
        rss_channel = ET.SubElement(root, "channel")
        ET.SubElement(rss_channel, "title").text = channel.title
        ET.SubElement(rss_channel, "link").text = str(channel.link)
        ET.SubElement(rss_channel, "description").text = channel.description
        if channel.language is not None:
            ET.SubElement(rss_channel, "language").text = str(channel.language)
        ET.SubElement(
            rss_channel,
            "atom:link",
            {"href": str(channel.feed_url), "rel": "self", "type": self.RSS_CONTENT_TYPE},
        )
        for entry in channel.entries:
            rss_channel.append(self.rss_item(entry))
        return root

    def rss_item(self, entry: FeedEntry) -> ET.Element:
        """One ``<item>``: identity, date, author, summary and optional article."""
        item = ET.Element("item")
        ET.SubElement(item, "title").text = entry.title
        ET.SubElement(item, "link").text = str(entry.link)
        guid = ET.SubElement(item, "guid", {"isPermaLink": "false"})
        guid.text = entry.identifier()
        ET.SubElement(item, "pubDate").text = FeedTimestamp.rfc822(entry.published)
        ET.SubElement(item, "dc:creator").text = entry.author
        ET.SubElement(item, "description").text = entry.summary_html()
        for tag in entry.tags:
            ET.SubElement(item, "category").text = tag
        if self.mode is FeedMode.FULL:
            ET.SubElement(item, "content:encoded").text = entry.rendered_html(self.media)
        if self.media is FeedMediaMode.LINKED:
            for enclosure in entry.enclosures():
                ET.SubElement(
                    item,
                    "enclosure",
                    {
                        "url": str(enclosure.url),
                        "length": str(enclosure.length),
                        "type": enclosure.content_type,
                    },
                )
        return item

    def atom_feed(self, channel: FeedChannel) -> ET.Element:
        """The ``<feed>`` document element of ``channel``."""
        root = ET.Element("feed", {"xmlns": self.ATOM_NS})
        if channel.language is not None:
            root.set("xml:lang", str(channel.language))
        ET.SubElement(root, "title").text = channel.title
        ET.SubElement(root, "subtitle").text = channel.description
        ET.SubElement(root, "link", {"href": str(channel.link), "rel": "alternate"})
        ET.SubElement(
            root,
            "link",
            {"href": str(channel.feed_url), "rel": "self", "type": self.ATOM_CONTENT_TYPE},
        )
        ET.SubElement(root, "id").text = channel.identifier()
        updated = channel.feed_updated()
        if updated is not None:
            ET.SubElement(root, "updated").text = FeedTimestamp.rfc3339(updated)
        for entry in channel.entries:
            root.append(self.atom_entry(entry))
        return root

    def atom_entry(self, entry: FeedEntry) -> ET.Element:
        """One ``<entry>``: identity, dates, author, summary and optional article."""
        element = ET.Element("entry")
        ET.SubElement(element, "title").text = entry.title
        ET.SubElement(element, "link", {"href": str(entry.link), "rel": "alternate"})
        ET.SubElement(element, "id").text = entry.identifier()
        ET.SubElement(element, "published").text = FeedTimestamp.rfc3339(entry.published)
        ET.SubElement(element, "updated").text = FeedTimestamp.rfc3339(entry.updated)
        author = ET.SubElement(element, "author")
        ET.SubElement(author, "name").text = entry.author
        for tag in entry.tags:
            ET.SubElement(element, "category", {"term": tag})
        ET.SubElement(element, "summary", {"type": "html"}).text = entry.summary_html()
        if self.mode is FeedMode.FULL:
            ET.SubElement(element, "content", {"type": "html"}).text = entry.rendered_html(
                self.media
            )
        if self.media is FeedMediaMode.LINKED:
            for enclosure in entry.enclosures():
                ET.SubElement(
                    element,
                    "link",
                    {
                        "rel": "enclosure",
                        "href": str(enclosure.url),
                        "type": enclosure.content_type,
                    },
                )
        return element
