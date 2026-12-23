# tests/multilingual_gallery.py
"""The six-language gallery: fixture data and builders for its acceptance test.

One article per United Nations working language (en, zh_CN, ar, fr, ru, es),
each carrying every block type, paragraphs of the other languages (bidi and
font fallback) and one named figure/table a reference points at. The articles
are created through the real ``DocumentService`` and composed into one
collection through ``CollectionCompositionService`` over a SQLite backend, so
the test exercises the same services as production without a PostgreSQL
server.

Everything is grouped in classes (the project's object-oriented rule): fixed
data on the class that owns it, builders as classmethods, and one context
manager for the SQLite environment.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import HttpUrl

if TYPE_CHECKING:
    import pytest
    from sqlite_support import SqliteEnvironment

from rhosocial.cms.adapters.feed import FeedChannel, FeedEntry
from rhosocial.cms.adapters.identity.base import Principal
from rhosocial.cms.adapters.web.render import BlockRenderer
from rhosocial.cms.container import Container
from rhosocial.cms.domain import (
    BlockList,
    CodeBlock,
    Collection,
    CollectionRole,
    CompilationManifest,
    DividerBlock,
    Document,
    EmbedBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    ListBlock,
    Locale,
    MarkdownBlock,
    MermaidBlock,
    ParagraphBlock,
    QuoteBlock,
    ReferenceNode,
    TableBlock,
    TextNode,
)
from rhosocial.cms.domain.blocks import GroupBlock, GroupLayout
from rhosocial.cms.domain.numbering import NumberingPlan, ReferenceResolution
from rhosocial.cms.domain.rendering import NumberingScope
from rhosocial.cms.inputs import DocumentCreateInput
from rhosocial.cms.services import CollectionSettings, FixedClock, MemberAddition
from rhosocial.cms.settings import Settings


@dataclass(frozen=True)
class Language:
    """One gallery language: its catalogue name, document tag and wording.

    ``catalogue`` is the interface catalogue spelling (``zh_CN``) while ``tag``
    is the BCP 47 document locale (``zh-CN``); the two vocabularies are
    deliberately not merged.
    """

    catalogue: str
    tag: str
    title: str
    heading: str
    prose: str
    quote: str
    list_item: str
    figure_caption: str
    group_prose: str

    @property
    def slug(self) -> str:
        """A URL-safe article slug derived from the catalogue name."""
        return "gallery-" + self.catalogue.lower().replace("_", "-")

    @property
    def markdown(self) -> str:
        """Markdown source for the Markdown block: a stable bold signature."""
        return f"**bold projection** for {self.title}\n\n- {self.list_item}\n- mixed"


class Languages:
    """The six UN working languages, in the order the collection composes them."""

    EN = Language(
        catalogue="en",
        tag="en",
        title="The Multilingual Gallery",
        heading="Introduction",
        prose="English opens the gallery with a plain paragraph.",
        quote="One language is never the whole story.",
        list_item="English list item",
        figure_caption="The gallery figure",
        group_prose="English grouped prose",
    )
    ZH = Language(
        catalogue="zh_CN",
        tag="zh-CN",
        title="多语言画廊",
        heading="引言",
        prose="中文段落：画廊从这里继续。",
        quote="一种语言从来讲不完整个故事。",
        list_item="中文列表项",
        figure_caption="画廊插图",
        group_prose="中文分组段落",
    )
    AR = Language(
        catalogue="ar",
        tag="ar",
        title="معرض متعدد اللغات",
        heading="مقدمة",
        prose="الفقرة العربية: يبدأ المعرض هنا مع نص من اليمين إلى اليسار.",
        quote="اللغة الواحدة لا تحكي القصة كاملة.",
        list_item="عنصر قائمة عربي",
        figure_caption="شكل المعرض",
        group_prose="فقرة عربية مجمعة",
    )
    FR = Language(
        catalogue="fr",
        tag="fr",
        title="La galerie multilingue",
        heading="Introduction",
        prose="Le français poursuit la galerie avec une phrase accentuée : déjà vu.",
        quote="Une langue ne raconte jamais toute l'histoire.",
        list_item="Élément de liste français",
        figure_caption="La figure de la galerie",
        group_prose="Paragraphe groupé français",
    )
    RU = Language(
        catalogue="ru",
        tag="ru",
        title="Многоязычная галерея",
        heading="Введение",
        prose="Русский абзац: галерея продолжается кириллицей.",
        quote="Один язык никогда не расскажет всю историю.",
        list_item="Элемент списка на русском",
        figure_caption="Иллюстрация галереи",
        group_prose="Сгруппированный русский абзац",
    )
    ES = Language(
        catalogue="es",
        tag="es",
        title="La galería multilingüe",
        heading="Introducción",
        prose="El español cierra la galería con una frase acentuada: ¿qué tal?",
        quote="Un idioma nunca cuenta toda la historia.",
        list_item="Elemento de lista en español",
        figure_caption="La figura de la galería",
        group_prose="Párrafo agrupado en español",
    )

    ALL: ClassVar[tuple[Language, ...]] = (EN, ZH, AR, FR, RU, ES)

    @classmethod
    def get(cls, catalogue: str) -> Language:
        """One language by its catalogue name."""
        for language in cls.ALL:
            if language.catalogue == catalogue:
                return language
        raise KeyError(catalogue)


class MixedText:
    """Paragraphs in other languages mixed into every article (bidi coverage)."""

    ARABIC = "نص عربي للاختبار: مرحبا بالعالم."
    CHINESE = "中文混排：这是用于双向文本测试的段落。"
    RUSSIAN = "Русский текст для проверки: привет, мир."
    CODE = 'def greet(name):\n    return "Hello, " + name'


class GalleryInstant:
    """One fixed instant (and per-position offsets) so nothing depends on the clock."""

    AT: ClassVar[datetime] = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)

    @classmethod
    def at(cls, minutes: int = 0) -> datetime:
        """The fixed instant shifted by ``minutes``, for per-entry timestamps."""
        return cls.AT + timedelta(minutes=minutes)


class GalleryBlocks:
    """Article builders: every block type, mixed languages, one named reference."""

    MEDIA_ID: ClassVar[UUID] = uuid5(NAMESPACE_URL, "cms:gallery:figure")
    MEDIA_URL: ClassVar[str] = "/media/blocks/gallery-figure.png"

    @classmethod
    def media_urls(cls) -> dict[str, str]:
        """The media registry entry the figure resolves through."""
        return {str(cls.MEDIA_ID): cls.MEDIA_URL}

    @staticmethod
    def inline(value: str) -> tuple[TextNode, ...]:
        """One plain run as inline content."""
        return (TextNode(text=value),)

    @classmethod
    def article(cls, language: Language) -> BlockList:
        """One article: every block type, mixed languages and one reference."""
        return BlockList(
            root=(
                HeadingBlock(
                    id="head-intro",
                    level=1,
                    name="section-intro",
                    content=cls.inline(language.heading),
                ),
                ParagraphBlock(id="p-native", content=cls.inline(language.prose)),
                ParagraphBlock(id="p-arabic", content=cls.inline(MixedText.ARABIC)),
                ParagraphBlock(id="p-chinese", content=cls.inline(MixedText.CHINESE)),
                ParagraphBlock(id="p-russian", content=cls.inline(MixedText.RUSSIAN)),
                ListBlock(id="list-1", items=(language.list_item, MixedText.CHINESE)),
                TableBlock(
                    id="tab-1",
                    name="table-one",
                    header=(language.heading, "Script"),
                    rows=(
                        (language.prose, "native"),
                        (MixedText.ARABIC, "Arabic"),
                        (MixedText.CHINESE, "Han"),
                        (MixedText.RUSSIAN, "Cyrillic"),
                    ),
                ),
                QuoteBlock(
                    id="quote-1",
                    content=cls.inline(language.quote),
                    attribution=language.title,
                ),
                CodeBlock(
                    id="code-1",
                    language="python",
                    content=cls.inline(MixedText.CODE),
                ),
                MarkdownBlock(id="md-1", content=cls.inline(language.markdown)),
                LatexBlock(
                    id="eq-1",
                    name="equation-one",
                    content=cls.inline("E = mc^2"),
                    display=True,
                ),
                MermaidBlock(id="mermaid-1", content=cls.inline("graph TD; A-->B;")),
                ImageBlock(
                    id="fig-1",
                    name="figure-one",
                    media_id=cls.MEDIA_ID,
                    alt=language.title,
                    caption=language.figure_caption,
                ),
                DividerBlock(id="divider-1"),
                EmbedBlock(
                    id="embed-1",
                    url=HttpUrl("https://example.test/embedded"),
                    title=language.title,
                ),
                GroupBlock(
                    id="group-1",
                    layout=GroupLayout.ROW,
                    blocks=(
                        ParagraphBlock(id="group-p", content=cls.inline(language.group_prose)),
                        ListBlock(id="group-list", items=(language.heading, MixedText.RUSSIAN)),
                    ),
                ),
                ParagraphBlock(
                    id="p-ref",
                    content=(
                        TextNode(text=f"{language.heading}: "),
                        ReferenceNode(target="figure-one"),
                        TextNode(text=" / "),
                        ReferenceNode(target="table-one"),
                    ),
                ),
            )
        )


@dataclass(frozen=True)
class GalleryArticle:
    """One created article: its language, place, stored document and pin."""

    language: Language
    position: int
    document: Document
    version_id: UUID
    blocks: BlockList


class GalleryCollection:
    """The one collection: its settings, member roles and feed projection."""

    SLUG: ClassVar[str] = "multilingual-gallery"
    TITLE: ClassVar[str] = "Multilingual Gallery"
    ROLES: ClassVar[tuple[CollectionRole, ...]] = (
        CollectionRole.COVER,
        CollectionRole.FRONT_MATTER,
        CollectionRole.CHAPTER,
        CollectionRole.CHAPTER,
        CollectionRole.APPENDIX,
        CollectionRole.BACK_MATTER,
    )
    SITE_URL: ClassVar[str] = "https://cms.example.test/"
    FEED_URL: ClassVar[str] = "https://cms.example.test/feeds/gallery.xml"
    LANGUAGE: ClassVar[Locale] = Locale("en")

    @classmethod
    def settings(cls) -> CollectionSettings:
        """The composition rules: one flat collection with continuous numbering."""
        return CollectionSettings(
            slug=cls.SLUG,
            title=cls.TITLE,
            description="Six languages, one compiled gallery.",
            numbering_scope=NumberingScope.COLLECTION,
            toc_depth=3,
        )

    @classmethod
    def feed_channel(cls, articles: tuple[GalleryArticle, ...]) -> FeedChannel:
        """One channel over the six entries.

        A collection has no locale of its own, so the channel language is the
        site's source language (English); each entry keeps its own title in its
        own script.
        """
        return FeedChannel(
            title=cls.TITLE,
            description="The compiled six-language gallery.",
            link=HttpUrl(cls.SITE_URL),
            feed_url=HttpUrl(cls.FEED_URL),
            language=cls.LANGUAGE,
            entries=tuple(
                FeedEntry(
                    document_id=article.document.id,
                    version_id=article.version_id,
                    title=article.language.title,
                    link=HttpUrl(f"https://cms.example.test/articles/{article.language.slug}"),
                    summary=f"Gallery entry in {article.language.catalogue}.",
                    author="Gallery curator",
                    published=GalleryInstant.at(article.position),
                    updated=GalleryInstant.at(article.position),
                    blocks=article.blocks,
                )
                for article in articles
            ),
        )


class GalleryRender:
    """The numbered HTML projection of one article, as the reading page does it."""

    @staticmethod
    def plan(blocks: BlockList, *, continue_from: NumberingPlan | None = None) -> NumberingPlan:
        """Pass one, in document scope or continued across a collection."""
        sequence = tuple(blocks.walk())
        if continue_from is None:
            return NumberingPlan.build(sequence, scope=NumberingScope.DOCUMENT)
        return NumberingPlan.build(
            sequence,
            scope=NumberingScope.COLLECTION,
            continue_from=continue_from,
        )

    @classmethod
    def numbered(cls, blocks: BlockList) -> str:
        """The article as allowlisted HTML with section/figure/table numbers."""
        sequence = tuple(blocks.walk())
        plan = cls.plan(blocks)
        references = ReferenceResolution.resolve(sequence, plan)
        renderer = BlockRenderer(
            GalleryBlocks.media_urls(),
            numbering=plan,
            references=references,
        )
        return str(renderer.render_blocks(blocks))


class GallerySignatures:
    """One stable fragment per block type, asserted in every numbered rendering."""

    @classmethod
    def per_type(cls) -> dict[str, str]:
        """The block type and the substring its HTML rendering must contain."""
        return {
            "paragraph": "<p>",
            "heading": '<h1 id="block-head-intro"><span class="cms-section-number">',
            "list": "<ul><li>",
            "table": 'class="cms-table"><caption>Table ',
            "quote": "<blockquote><p>",
            "code": '<pre><code class="language-python">',
            "markdown": "<strong>bold projection</strong>",
            "latex": 'class="cms-latex" data-display="true"',
            "mermaid": 'class="cms-mermaid"',
            "image": 'class="cms-figure"><img src="/media/blocks/gallery-figure.png"',
            "divider": '<hr class="cms-divider">',
            "embed": 'class="cms-embed"',
            "group": 'class="cms-group cms-group--row"',
        }


class GalleryMarkup(HTMLParser):
    """Collect the HTML element names a projection would open.

    A Markdown or plain-text projection must never contain raw HTML; parsing
    with an HTML parser (instead of matching ``<...>`` by hand) is what makes
    that claim mean "a parser agrees". Only lower-case letter/digit names are
    counted, so the angle-bracketed embed URL is not mistaken for a tag.
    """

    REAL_TAG: ClassVar[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9]*$")
    RTL_CLASSES: ClassVar[frozenset[str]] = frozenset({"R", "AL", "AN"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append(tag)

    @classmethod
    def tags_of(cls, value: str) -> set[str]:
        """The real HTML element names ``value`` would open."""
        collector = cls()
        collector.feed(value)
        collector.close()
        return {tag for tag in collector.elements if cls.REAL_TAG.match(tag)}

    @classmethod
    def has_rtl(cls, value: str) -> bool:
        """Whether ``value`` carries a strongly right-to-left character."""
        return any(unicodedata.bidirectional(character) in cls.RTL_CLASSES for character in value)


class GallerySettings:
    """The minimal valid deployment settings, with the database overridden."""

    @classmethod
    def of(cls, tmp_path: Path) -> Settings:
        """Settings that never touch PostgreSQL or Keycloak."""
        return Settings.from_env(
            {
                "CMS_IDENTITY_SYSTEM": "agentplane",
                "CMS_IDENTITY_OAUTH_ISSUER": "https://keycloak.example.com/realms/rhosocial",
                "CMS_IDENTITY_RESOURCE": "https://cms.example.com",
                "CMS_PUBLIC_URL": "https://cms.example.com",
                "CMS_MEDIA_LOCAL_ROOT": str(tmp_path / "media"),
                "CMS_MEDIA_LOCAL_URL_BASE": "/media",
            }
        )


class AnonymousIdentity:
    """An identity resolver that refuses everything: the gallery never authenticates."""

    async def resolve_bearer(self, token: str) -> Principal | None:
        return None

    async def resolve_request(
        self,
        cookies: Mapping[str, str],
        headers: Mapping[str, str],
    ) -> Principal | None:
        return None


@dataclass(frozen=True)
class Gallery:
    """The assembled six-language gallery: container, collection, articles, manifest."""

    container: Container
    collection: Collection
    articles: tuple[GalleryArticle, ...]
    manifest: CompilationManifest

    @classmethod
    async def build(cls, container: Container) -> Gallery:
        """Create the six articles and compile the collection over them."""
        composition = container.services.collection_composition
        documents = container.services.documents
        collection = await composition.create(GalleryCollection.settings(), actor="curator")
        translation_group = uuid5(NAMESPACE_URL, "cms:gallery:translation-group")
        articles: list[GalleryArticle] = []
        for position, language in enumerate(Languages.ALL):
            created = await documents.create(
                DocumentCreateInput(
                    slug=language.slug,
                    locale=Locale(language.tag),
                    title=language.title,
                    translation_group=translation_group,
                    blocks=GalleryBlocks.article(language),
                ),
                actor="curator",
            )
            stored = await container.repositories.documents.get(created.document.id)
            if stored is None or stored.head is None:
                raise AssertionError(f"article {language.slug} was not persisted")
            articles.append(
                GalleryArticle(
                    language=language,
                    position=position,
                    document=stored.document,
                    version_id=stored.head.id,
                    blocks=stored.head.blocks,
                )
            )
        for article, role in zip(articles, GalleryCollection.ROLES, strict=True):
            await composition.add_member(
                collection.id,
                MemberAddition(
                    document_id=article.document.id,
                    role=role,
                    pinned_version_id=article.version_id,
                ),
            )
        manifest = await composition.manifest(collection.id)
        return cls(
            container=container,
            collection=collection,
            articles=tuple(articles),
            manifest=manifest,
        )

    def article(self, catalogue: str) -> GalleryArticle:
        """One article by its language catalogue name."""
        for article in self.articles:
            if article.language.catalogue == catalogue:
                return article
        raise KeyError(catalogue)


class GalleryEnvironment:
    """One SQLite database plus the real services the gallery is built through.

    A context manager like the shell helpers: the environment exists for the
    duration of one test, so tests never share a database file.
    """

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self._tmp_path = tmp_path
        self._monkeypatch = monkeypatch
        self._environment: SqliteEnvironment | None = None

    async def __aenter__(self) -> Gallery:
        from sqlite_support import SqliteEnvironment

        environment = SqliteEnvironment(self._tmp_path / "gallery.sqlite3")
        environment.adapt(self._monkeypatch)
        storage = await environment.prepare()
        self._environment = environment
        container = Container.from_settings(
            GallerySettings.of(self._tmp_path),
            storage=storage,
            identity=AnonymousIdentity(),
            repositories=Container.repositories_from(storage),
            clock=FixedClock(GalleryInstant.AT),
        )
        return await Gallery.build(container)

    async def __aexit__(self, *exc_info: object) -> None:
        if self._environment is not None:
            await self._environment.release()
