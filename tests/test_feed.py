# tests/test_feed.py
"""Feed projection: RSS 2.0 and Atom documents parsed back with ElementTree.

No database and no HTTP: typed entries go in, one XML document comes out.
Every document is parsed with :mod:`xml.etree.ElementTree`, and the HTML it
carries is parsed again with an HTML parser, so "escaped" means "a parser
agrees", not "the string looks escaped".
"""

import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import ClassVar, Self
from uuid import UUID

import pytest
from pydantic import HttpUrl, ValidationError

from rhosocial.cms.adapters.feed import (
    FeedChannel,
    FeedEntry,
    FeedFormat,
    FeedMediaMode,
    FeedMode,
    FeedRenderer,
)
from rhosocial.cms.domain.blocks import (
    BlockList,
    ImageBlock,
    MarkdownBlock,
    ParagraphBlock,
)
from rhosocial.cms.domain.documents import Locale
from rhosocial.cms.domain.inline import TextNode


class Tags(HTMLParser):
    """Collect the elements and attributes of a rendered HTML fragment."""

    FORBIDDEN: ClassVar[frozenset[str]] = frozenset(
        {"script", "style", "iframe", "object", "embed", "form", "svg", "math", "template"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append((tag, dict(attrs)))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    @classmethod
    def of(cls, fragment: str) -> Self:
        collector = cls()
        collector.feed(fragment)
        collector.close()
        return collector

    def names(self) -> set[str]:
        return {tag for tag, _ in self.elements}

    def forbidden(self) -> set[str]:
        return self.names() & self.FORBIDDEN

    def attribute(self, tag: str, name: str) -> list[str]:
        return [
            value
            for found, attributes in self.elements
            if found == tag
            for key, value in attributes.items()
            if key == name and value is not None
        ]


class Sample:
    """Deterministic entries and channels shared by the feed tests."""

    DOCUMENT = UUID("018f4a1e-0000-7000-8000-000000000201")
    VERSION = UUID("018f4a1e-0000-7000-8000-000000000202")
    OTHER_VERSION = UUID("018f4a1e-0000-7000-8000-000000000203")
    MEDIA = UUID("018f4a1e-0000-7000-8000-000000000204")
    MEDIA_URL = "https://media.example.test/images/figure.png"
    SITE = "https://cms.example.test/"
    FEED_URL = "https://cms.example.test/feed/full"
    ARTICLE = "https://cms.example.test/articles/hello"
    OTHER_ARTICLE = "https://cms.example.test/articles/other"
    AUTHOR = "Ada Lovelace"
    PUBLISHED = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
    UPDATED = datetime(2026, 12, 21, 9, 30, tzinfo=UTC)
    ATOM = "{http://www.w3.org/2005/Atom}"
    CONTENT = "{http://purl.org/rss/1.0/modules/content/}"
    DC = "{http://purl.org/dc/elements/1.1/}"

    @classmethod
    def blocks(cls, *, hostile: bool = False) -> BlockList:
        if hostile:
            return BlockList(
                root=(
                    ParagraphBlock(
                        id="p1",
                        content=(TextNode(text='<script>alert("boom")</script>'),),
                    ),
                    MarkdownBlock(
                        id="m1",
                        content=(
                            TextNode(
                                text=(
                                    '<iframe src="https://evil.example/"></iframe>\n\n'
                                    '[click](javascript:alert(1)) & "quoted"'
                                )
                            ),
                        ),
                    ),
                )
            )
        return BlockList(
            root=(
                ParagraphBlock(id="p1", content=(TextNode(text="First paragraph."),)),
                ImageBlock(
                    id="img1",
                    media_id=cls.MEDIA,
                    alt="Architecture",
                    caption="The architecture",
                ),
            )
        )

    @classmethod
    def entry(
        cls,
        *,
        title: str = "Hello",
        version: UUID = VERSION,
        link: str = ARTICLE,
        summary: str = "A short summary.",
        author: str = AUTHOR,
        published: datetime = PUBLISHED,
        updated: datetime = UPDATED,
        blocks: BlockList | None = None,
        media_urls: dict[str, HttpUrl] | None = None,
    ) -> FeedEntry:
        return FeedEntry(
            document_id=cls.DOCUMENT,
            version_id=version,
            title=title,
            link=HttpUrl(link),
            summary=summary,
            author=author,
            published=published,
            updated=updated,
            blocks=cls.blocks() if blocks is None else blocks,
            media_urls=(
                {str(cls.MEDIA): HttpUrl(cls.MEDIA_URL)} if media_urls is None else media_urls
            ),
        )

    @classmethod
    def payload(cls) -> dict[str, object]:
        """A valid entry as raw values, for tests that validate malformed input."""
        return {
            "document_id": cls.DOCUMENT,
            "version_id": cls.VERSION,
            "title": "Hello",
            "link": cls.ARTICLE,
            "summary": "A short summary.",
            "author": cls.AUTHOR,
            "published": cls.PUBLISHED,
            "updated": cls.UPDATED,
            "blocks": cls.blocks(),
            "media_urls": {str(cls.MEDIA): cls.MEDIA_URL},
        }

    @classmethod
    def channel(cls, *entries: FeedEntry) -> FeedChannel:
        return FeedChannel(
            title="Example CMS",
            description="Articles from the example CMS",
            link=HttpUrl(cls.SITE),
            feed_url=HttpUrl(cls.FEED_URL),
            language=Locale("en"),
            entries=entries,
        )

    @classmethod
    def render(
        cls,
        channel: FeedChannel,
        *,
        syntax: FeedFormat = FeedFormat.RSS,
        mode: FeedMode = FeedMode.FULL,
        media: FeedMediaMode = FeedMediaMode.OMIT,
    ) -> str:
        return FeedRenderer(format=syntax, mode=mode, media=media).render(channel)

    @classmethod
    def rss_item(cls, xml: str) -> ET.Element:
        item = ET.fromstring(xml).find("channel/item")
        assert item is not None
        return item

    @classmethod
    def atom_entry(cls, xml: str) -> ET.Element:
        entry = ET.fromstring(xml).find(f"{cls.ATOM}entry")
        assert entry is not None
        return entry

    @classmethod
    def rss_content(cls, xml: str) -> str:
        content = cls.rss_item(xml).findtext(f"{cls.CONTENT}encoded")
        assert content is not None
        return content

    @classmethod
    def atom_content(cls, xml: str) -> str:
        content = cls.atom_entry(xml).find(f"{cls.ATOM}content")
        assert content is not None
        assert content.text is not None
        return content.text


class TestRssDocument:
    """The RSS 2.0 document: channel metadata and item fields."""

    def test_channel_metadata_is_present(self) -> None:
        root = ET.fromstring(Sample.render(Sample.channel(Sample.entry())))
        assert root.tag == "rss"
        assert root.attrib["version"] == "2.0"
        channel = root.find("channel")
        assert channel is not None
        assert channel.findtext("title") == "Example CMS"
        assert channel.findtext("link") == Sample.SITE
        assert channel.findtext("description") == "Articles from the example CMS"
        assert channel.findtext("language") == "en"
        self_link = channel.find(f"{Sample.ATOM}link")
        assert self_link is not None
        assert self_link.attrib["href"] == Sample.FEED_URL
        assert self_link.attrib["rel"] == "self"

    def test_item_identity_date_author_and_content(self) -> None:
        entry = Sample.entry()
        item = Sample.rss_item(Sample.render(Sample.channel(entry)))
        guid = item.find("guid")
        assert guid is not None
        assert guid.attrib["isPermaLink"] == "false"
        assert guid.text == entry.identifier()
        assert str(Sample.DOCUMENT) in entry.identifier()
        assert str(Sample.VERSION) in entry.identifier()
        pub_date = item.findtext("pubDate")
        assert pub_date is not None
        assert parsedate_to_datetime(pub_date) == Sample.PUBLISHED
        creator = item.find(f"{Sample.DC}creator")
        assert creator is not None
        assert creator.text == Sample.AUTHOR
        assert item.find(f"{Sample.CONTENT}encoded") is not None


class TestAtomDocument:
    """The Atom document: feed metadata and entry fields."""

    def test_feed_metadata_is_present(self) -> None:
        root = ET.fromstring(Sample.render(Sample.channel(Sample.entry()), syntax=FeedFormat.ATOM))
        assert root.tag == f"{Sample.ATOM}feed"
        assert root.attrib["{http://www.w3.org/XML/1998/namespace}lang"] == "en"
        assert root.findtext(f"{Sample.ATOM}title") == "Example CMS"
        assert root.findtext(f"{Sample.ATOM}subtitle") == "Articles from the example CMS"
        assert root.findtext(f"{Sample.ATOM}id") == Sample.FEED_URL
        links = {
            (link.attrib["rel"], link.attrib["href"]) for link in root.findall(f"{Sample.ATOM}link")
        }
        assert links == {("alternate", Sample.SITE), ("self", Sample.FEED_URL)}
        updated = root.findtext(f"{Sample.ATOM}updated")
        assert updated is not None
        assert datetime.fromisoformat(updated.replace("Z", "+00:00")) == Sample.UPDATED

    def test_entry_fields(self) -> None:
        entry = Sample.entry()
        node = Sample.atom_entry(Sample.render(Sample.channel(entry), syntax=FeedFormat.ATOM))
        assert node.findtext(f"{Sample.ATOM}id") == entry.identifier()
        assert node.findtext(f"{Sample.ATOM}published") == "2026-12-20T08:00:00Z"
        assert node.findtext(f"{Sample.ATOM}updated") == "2026-12-21T09:30:00Z"
        assert node.findtext(f"{Sample.ATOM}author/{Sample.ATOM}name") == Sample.AUTHOR
        link = node.find(f"{Sample.ATOM}link")
        assert link is not None
        assert link.attrib == {"href": Sample.ARTICLE, "rel": "alternate"}
        content = node.find(f"{Sample.ATOM}content")
        assert content is not None
        assert content.attrib["type"] == "html"


class TestEscaping:
    """Hostile blocks and metadata never become markup."""

    @pytest.mark.parametrize("syntax", [FeedFormat.RSS, FeedFormat.ATOM])
    def test_hostile_blocks_parse_and_stay_text(self, syntax: FeedFormat) -> None:
        entry = Sample.entry(blocks=Sample.blocks(hostile=True))
        xml = Sample.render(Sample.channel(entry), syntax=syntax)
        ET.fromstring(xml)
        content = Sample.rss_content(xml) if syntax is FeedFormat.RSS else Sample.atom_content(xml)
        assert "<script" not in content.lower()
        assert "<iframe" not in content.lower()
        assert Tags.of(content).forbidden() == set()
        assert "alert" in content
        assert "boom" in content

    @pytest.mark.parametrize("syntax", [FeedFormat.RSS, FeedFormat.ATOM])
    def test_hostile_metadata_round_trips_as_text(self, syntax: FeedFormat) -> None:
        hostile = "A & B <C> \"D\" 'E' ]]>"
        entry = Sample.entry(title=hostile, author=hostile, summary=hostile)
        xml = Sample.render(Sample.channel(entry), syntax=syntax)
        ET.fromstring(xml)
        if syntax is FeedFormat.RSS:
            item = Sample.rss_item(xml)
            assert item.findtext("title") == hostile
            assert item.findtext(f"{Sample.DC}creator") == hostile
            description = item.findtext("description") or ""
            assert "<C>" not in description
        else:
            node = Sample.atom_entry(xml)
            assert node.findtext(f"{Sample.ATOM}title") == hostile
            assert node.findtext(f"{Sample.ATOM}author/{Sample.ATOM}name") == hostile
            summary = node.findtext(f"{Sample.ATOM}summary") or ""
            assert "<C>" not in summary
        assert "<C>" not in xml
        assert "]]>" not in xml

    def test_control_characters_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Sample.entry(title="bad\x00title")
        with pytest.raises(ValidationError):
            FeedChannel(
                title="Channel",
                description="bad\x00description",
                link=HttpUrl(Sample.SITE),
                feed_url=HttpUrl(Sample.FEED_URL),
            )


class TestIdentity:
    """The guid is document id plus version id, never title or URL."""

    def test_identifier_survives_title_and_link_changes(self) -> None:
        first = Sample.entry(title="First", link=Sample.ARTICLE)
        second = Sample.entry(title="Second", link=Sample.OTHER_ARTICLE)
        assert first.identifier() == second.identifier()

    def test_identifier_changes_with_the_version(self) -> None:
        first = Sample.entry()
        second = Sample.entry(version=Sample.OTHER_VERSION)
        assert first.identifier() != second.identifier()

    def test_rendered_guids_are_equal_across_titles(self) -> None:
        first = Sample.rss_item(Sample.render(Sample.channel(Sample.entry(title="One"))))
        second = Sample.rss_item(Sample.render(Sample.channel(Sample.entry(title="Two"))))
        assert first.findtext("guid") == second.findtext("guid")
        assert "One" not in (first.findtext("guid") or "")

    def test_rendered_atom_ids_are_equal_across_titles(self) -> None:
        first = Sample.atom_entry(
            Sample.render(Sample.channel(Sample.entry(title="One")), syntax=FeedFormat.ATOM)
        )
        second = Sample.atom_entry(
            Sample.render(Sample.channel(Sample.entry(title="Two")), syntax=FeedFormat.ATOM)
        )
        assert first.findtext(f"{Sample.ATOM}id") == second.findtext(f"{Sample.ATOM}id")


class TestModes:
    """Full carries the article; summary carries the summary plus a link."""

    def test_full_rss_carries_the_article(self) -> None:
        content = Sample.rss_content(Sample.render(Sample.channel(Sample.entry())))
        assert "<p>First paragraph.</p>" in content

    def test_summary_rss_drops_the_article_and_links_it(self) -> None:
        item = Sample.rss_item(Sample.render(Sample.channel(Sample.entry()), mode=FeedMode.SUMMARY))
        assert item.find(f"{Sample.CONTENT}encoded") is None
        description = item.findtext("description")
        assert description is not None
        assert "A short summary." in description
        assert Tags.of(description).attribute("a", "href") == [Sample.ARTICLE]

    def test_full_atom_carries_the_article(self) -> None:
        content = Sample.atom_content(
            Sample.render(Sample.channel(Sample.entry()), syntax=FeedFormat.ATOM)
        )
        assert "<p>First paragraph.</p>" in content

    def test_summary_atom_drops_the_article_and_links_it(self) -> None:
        entry = Sample.atom_entry(
            Sample.render(
                Sample.channel(Sample.entry()),
                syntax=FeedFormat.ATOM,
                mode=FeedMode.SUMMARY,
            )
        )
        assert entry.find(f"{Sample.ATOM}content") is None
        summary = entry.find(f"{Sample.ATOM}summary")
        assert summary is not None
        assert summary.attrib["type"] == "html"
        assert Tags.of(summary.text or "").attribute("a", "href") == [Sample.ARTICLE]

    def test_summary_falls_back_to_block_text(self) -> None:
        item = Sample.rss_item(
            Sample.render(Sample.channel(Sample.entry(summary="")), mode=FeedMode.SUMMARY)
        )
        description = item.findtext("description")
        assert description is not None
        assert "First paragraph." in description


class TestMedia:
    """Inline media, enclosure links and omission."""

    def test_inline_embeds_the_absolute_image(self) -> None:
        xml = Sample.render(Sample.channel(Sample.entry()), media=FeedMediaMode.INLINE)
        assert Tags.of(Sample.rss_content(xml)).attribute("img", "src") == [Sample.MEDIA_URL]
        assert Sample.rss_item(xml).find("enclosure") is None

    def test_linked_advertises_the_enclosure_without_inlining(self) -> None:
        xml = Sample.render(Sample.channel(Sample.entry()), media=FeedMediaMode.LINKED)
        assert "img" not in Tags.of(Sample.rss_content(xml)).names()
        enclosure = Sample.rss_item(xml).find("enclosure")
        assert enclosure is not None
        assert enclosure.attrib == {
            "url": Sample.MEDIA_URL,
            "type": "image/png",
            "length": "0",
        }

    def test_omit_drops_media_everywhere(self) -> None:
        xml = Sample.render(Sample.channel(Sample.entry()), media=FeedMediaMode.OMIT)
        assert "img" not in Tags.of(Sample.rss_content(xml)).names()
        assert Sample.rss_item(xml).find("enclosure") is None

    def test_atom_linked_is_an_enclosure_link(self) -> None:
        entry = Sample.atom_entry(
            Sample.render(
                Sample.channel(Sample.entry()),
                syntax=FeedFormat.ATOM,
                media=FeedMediaMode.LINKED,
            )
        )
        links = [
            link
            for link in entry.findall(f"{Sample.ATOM}link")
            if link.attrib.get("rel") == "enclosure"
        ]
        assert [link.attrib["href"] for link in links] == [Sample.MEDIA_URL]
        assert links[0].attrib["type"] == "image/png"

    def test_fragment_reports_inline_media(self) -> None:
        fragment = Sample.entry().fragment(FeedMediaMode.INLINE)
        assert fragment.body.startswith("<p>")
        assert [str(requirement.media_id) for requirement in fragment.media] == [str(Sample.MEDIA)]
        assert str(fragment.media[0].url) == Sample.MEDIA_URL
        assert fragment.media[0].content_type == "image/png"
        assert "First paragraph." in fragment.plain_text

    def test_fragment_drops_media_when_omitted(self) -> None:
        assert Sample.entry().fragment(FeedMediaMode.OMIT).media == ()

    def test_relative_media_url_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            FeedEntry.model_validate(
                {**Sample.payload(), "media_urls": {str(Sample.MEDIA): "/media/figure.png"}}
            )

    def test_non_http_media_url_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            FeedEntry.model_validate(
                {**Sample.payload(), "media_urls": {str(Sample.MEDIA): "javascript:alert(1)"}}
            )

    def test_relative_article_link_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            FeedEntry.model_validate({**Sample.payload(), "link": "/articles/hello"})


class TestOrdering:
    """Newest first, unique entries and a bounded count."""

    def test_entries_are_newest_first(self) -> None:
        older = Sample.entry(
            title="Older",
            version=Sample.OTHER_VERSION,
            published=datetime(2026, 12, 18, 8, 0, tzinfo=UTC),
            updated=datetime(2026, 12, 18, 8, 0, tzinfo=UTC),
        )
        newer = Sample.entry(title="Newer")
        channel = Sample.channel(older, newer)
        assert [entry.title for entry in channel.entries] == ["Newer", "Older"]
        items = ET.fromstring(Sample.render(channel)).findall("channel/item")
        assert [item.findtext("title") for item in items] == ["Newer", "Older"]

    def test_the_same_version_twice_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Sample.channel(Sample.entry(), Sample.entry())

    def test_entry_count_is_bounded(self) -> None:
        entries = tuple(
            Sample.entry(version=UUID(int=index + 1))
            for index in range(FeedChannel.MAX_ENTRIES + 1)
        )
        with pytest.raises(ValidationError):
            Sample.channel(*entries)


class TestEmptyChannel:
    """A channel without entries is still a well-formed document."""

    @pytest.mark.parametrize("syntax", [FeedFormat.RSS, FeedFormat.ATOM])
    def test_empty_feed_parses_with_no_entries(self, syntax: FeedFormat) -> None:
        root = ET.fromstring(Sample.render(Sample.channel(), syntax=syntax))
        if syntax is FeedFormat.RSS:
            channel = root.find("channel")
            assert channel is not None
            assert channel.findtext("title") == "Example CMS"
            assert channel.findall("item") == []
        else:
            assert root.findtext(f"{Sample.ATOM}title") == "Example CMS"
            assert root.findall(f"{Sample.ATOM}entry") == []


class TestModels:
    """Model-level invariants: frozen fields and validated values."""

    def test_entry_is_frozen(self) -> None:
        entry = Sample.entry()
        with pytest.raises(ValidationError):
            entry.title = "Changed"

    def test_updated_before_published_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Sample.entry(published=Sample.UPDATED, updated=Sample.PUBLISHED)

    def test_media_keys_colliding_after_trimming_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Sample.entry(
                media_urls={
                    "m": HttpUrl(Sample.MEDIA_URL),
                    " m ": HttpUrl(Sample.MEDIA_URL),
                }
            )

    def test_media_key_whitespace_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Sample.entry(media_urls={"a b": HttpUrl(Sample.MEDIA_URL)})
