# tests/test_multilingual_gallery.py
"""Acceptance test of the six-language gallery: rendering, compilation, feeds.

One SQLite environment per test: six articles are created through the real
services, composed into one collection and compiled. The assertions cover

* every block type in every article's numbered HTML rendering;
* native and mixed languages (bidi input) surviving each projection;
* a deterministic compilation whose numbering continues across documents;
* Markdown and plain text being marker text, never HTML;
* RSS and Atom documents for the collection parsing with six entries;
* the Arabic reading page being RTL while its Latin code stays LTR.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import ClassVar

import pytest
from multilingual_gallery import (
    GalleryBlocks,
    GalleryCollection,
    GalleryEnvironment,
    GalleryMarkup,
    GalleryRender,
    GallerySignatures,
    Languages,
    MixedText,
)
from test_web_surface import sqlite_shell

from rhosocial.cms.adapters.feed import FeedFormat, FeedMediaMode, FeedMode, FeedRenderer
from rhosocial.cms.adapters.text.render import BlockTextRenderer
from rhosocial.cms.adapters.web.render import BlockRenderer
from rhosocial.cms.domain import Locale
from rhosocial.cms.domain.numbering import (
    NumberingPlan,
    NumberKind,
    ReferenceResolution,
)
from rhosocial.cms.domain.rendering import NumberingScope
from rhosocial.cms.inputs import DocumentCreateInput


class TestArticleRendering:
    """Every article renders every block type, numbered, through the real stack."""

    async def test_every_block_type_appears_in_every_article(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async with GalleryEnvironment(tmp_path, monkeypatch) as gallery:
            signatures = GallerySignatures.per_type()
            for article in gallery.articles:
                rendered = GalleryRender.numbered(article.blocks)
                for block_type, signature in signatures.items():
                    assert (
                        signature in rendered
                    ), f"{block_type} missing from the {article.language.catalogue} article"
                # The group is a container with at least two rendered children.
                group = re.search(
                    r'<div class="cms-group cms-group--row">(.*?)</div>',
                    rendered,
                    re.DOTALL,
                )
                assert group is not None
                children = group.group(1)
                assert children.count("<p>") == 1
                assert "<ul><li>" in children
                # The named figure and table resolve the reference paragraph.
                assert 'class="cms-reference" href="#block-fig-1"' in rendered
                assert 'class="cms-reference" href="#block-tab-1"' in rendered


class TestLanguageCoverage:
    """The six locales, their native wording and the mixed-direction paragraphs."""

    async def test_native_and_mixed_text_reach_the_rendering(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async with GalleryEnvironment(tmp_path, monkeypatch) as gallery:
            assert tuple(article.language.catalogue for article in gallery.articles) == (
                "en",
                "zh_CN",
                "ar",
                "fr",
                "ru",
                "es",
            )
            for article in gallery.articles:
                rendered = GalleryRender.numbered(article.blocks)
                assert article.document.title == article.language.title
                assert article.document.locale.root == article.language.tag
                assert article.language.heading in rendered
                assert article.language.prose in rendered
                for mixed in (MixedText.ARABIC, MixedText.CHINESE, MixedText.RUSSIAN):
                    assert mixed in rendered
                # Code is highlighted, so its source is no longer one run of
                # text; the tokens and the string it carries are still there.
                assert '<span class="tok-keyword">def</span>' in rendered
                assert "Hello, " in rendered

            arabic = gallery.article("ar")
            arabic_rendered = GalleryRender.numbered(arabic.blocks)
            assert GalleryMarkup.has_rtl(arabic.language.prose)
            assert GalleryMarkup.has_rtl(MixedText.ARABIC)
            assert not GalleryMarkup.has_rtl(MixedText.CODE)
            assert '<span class="tok-keyword">def</span>' in arabic_rendered
            assert "Hello, " in arabic_rendered
            assert arabic.language.prose in arabic_rendered


class TestCollectionCompilation:
    """One collection over six pinned versions: deterministic and continuous."""

    async def test_the_manifest_is_deterministic_and_pinned(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async with GalleryEnvironment(tmp_path, monkeypatch) as gallery:
            composition = gallery.container.services.collection_composition
            aggregate = await composition.get(gallery.collection.id)
            first = await composition.manifest(gallery.collection.id)
            second = await composition.manifest(gallery.collection.id)

            assert first == second
            assert first.digest == second.digest
            assert first.compilation_id == second.compilation_id
            assert aggregate.collection.numbering_scope is NumberingScope.COLLECTION
            assert [member.position for member in aggregate.members] == [0, 1, 2, 3, 4, 5]
            assert first.document_ids() == tuple(
                article.document.id for article in gallery.articles
            )
            assert [entry.version_id for entry in first.entries] == [
                article.version_id for article in gallery.articles
            ]
            assert first.roles() == GalleryCollection.ROLES

    async def test_numbering_continues_across_the_compiled_documents(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async with GalleryEnvironment(tmp_path, monkeypatch) as gallery:
            documents = gallery.container.repositories.documents
            plan: NumberingPlan | None = None
            figures: list[str] = []
            tables: list[str] = []
            headings: list[str] = []
            for position, entry in enumerate(gallery.manifest.entries):
                editor = await documents.editor(entry.document_id)
                assert editor is not None
                version = editor.history.get(entry.version_id)
                sequence = tuple(version.blocks.walk())
                plan = NumberingPlan.build(
                    sequence,
                    scope=NumberingScope.COLLECTION,
                    continue_from=plan,
                )
                references = ReferenceResolution.resolve(sequence, plan)
                rendered = str(
                    BlockRenderer(
                        GalleryBlocks.media_urls(),
                        numbering=plan,
                        references=references,
                    ).render_blocks(version.blocks)
                )
                figures.append(plan.entries_of(NumberKind.FIGURE)[0].number)
                tables.append(plan.entries_of(NumberKind.TABLE)[0].number)
                headings.append(plan.entries_of(NumberKind.SECTION)[0].number)
                assert f"<figcaption>Figure {position + 1}" in rendered
                assert f"<caption>Table {position + 1}</caption>" in rendered

            assert figures == ["1", "2", "3", "4", "5", "6"]
            assert tables == ["1", "2", "3", "4", "5", "6"]
            assert headings == ["1", "2", "3", "4", "5", "6"]


class TestTextProjections:
    """Markdown and plain text are marker text, never HTML."""

    async def test_markdown_and_text_projections_of_the_arabic_article(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async with GalleryEnvironment(tmp_path, monkeypatch) as gallery:
            article = gallery.article("ar")
            markdown = BlockTextRenderer.markdown(article.blocks)
            text = BlockTextRenderer.text(article.blocks)

            assert markdown.strip()
            assert text.strip()
            for projection in (markdown, text):
                assert GalleryMarkup.tags_of(projection) == set()
                assert "<script" not in projection.lower()
                assert "<p>" not in projection
                assert "<div" not in projection
            assert article.language.prose in markdown
            assert article.language.prose in text
            assert MixedText.CHINESE in markdown
            assert MixedText.CHINESE in text


class TestCollectionFeed:
    """The collection's RSS and Atom documents parse and keep six entries."""

    XML_LANG: ClassVar[str] = "{http://www.w3.org/XML/1998/namespace}lang"
    ATOM: ClassVar[str] = "{http://www.w3.org/2005/Atom}"

    async def test_rss_and_atom_carry_the_language_and_six_entries(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async with GalleryEnvironment(tmp_path, monkeypatch) as gallery:
            channel = GalleryCollection.feed_channel(gallery.articles)
            titles = {article.language.title for article in gallery.articles}
            rss_xml = FeedRenderer(
                format=FeedFormat.RSS,
                mode=FeedMode.FULL,
                media=FeedMediaMode.OMIT,
            ).render(channel)
            atom_xml = FeedRenderer(
                format=FeedFormat.ATOM,
                mode=FeedMode.FULL,
                media=FeedMediaMode.OMIT,
            ).render(channel)

        rss = ET.fromstring(rss_xml)
        assert rss.findtext("channel/language") == "en"
        items = rss.findall("channel/item")
        assert len(items) == 6
        assert {item.findtext("title") for item in items} == titles
        assert len({item.findtext("guid") for item in items}) == 6

        atom = ET.fromstring(atom_xml)
        assert atom.attrib[self.XML_LANG] == "en"
        entries = atom.findall(f"{self.ATOM}entry")
        assert len(entries) == 6
        assert {entry.findtext(f"{self.ATOM}title") for entry in entries} == titles


class TestArabicWebPage:
    """The Arabic article's reading page is RTL; its Latin code stays LTR."""

    async def test_the_reading_page_is_rtl_and_the_code_stays_ltr(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # ``dir`` is an interface state (the page shell's language), while the
        # article's own locale is stored on the document. Both are Arabic here,
        # so the page is RTL and the article content is the Arabic one.
        language = Languages.get("ar")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            created = await shell.container.services.documents.create(
                DocumentCreateInput(
                    slug="gallery-ar",
                    locale=Locale("ar"),
                    title=language.title,
                    blocks=GalleryBlocks.article(language),
                ),
                actor="alice",
            )
            assert created.document.locale == "ar"
            async with shell.client() as client:
                page = await client.get(
                    f"{shell.base}/documents/{created.document.id}",
                    cookies={**shell.cookies(), "RHOSOCIAL_LOCALE": "ar"},
                )

        assert page.status_code == 200
        assert '<html lang="ar" dir="rtl"' in page.text
        # The article carries its own language and direction, independent of the
        # interface: that is what makes a mixed-language set display correctly.
        assert '<article class="cms-document" lang="ar" dir="rtl"' in page.text
        assert language.title in page.text
        assert language.prose in page.text
        assert MixedText.CHINESE in page.text
        # The code keeps its own LTR content, which the bidi algorithm renders
        # left to right inside the RTL article.
        code = re.search(
            r'<pre><code class="language-python">(.*?)</code></pre>',
            page.text,
            re.DOTALL,
        )
        assert code is not None
        snippet = code.group(1)
        assert '<span class="tok-keyword">def</span>' in snippet
        assert '<span class="tok-function">greet</span>' in snippet
        assert "Hello, " in snippet
        assert not GalleryMarkup.has_rtl(snippet)

    async def test_the_article_language_is_independent_of_the_interface(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An English interface must still render an Arabic article RTL."""
        language = Languages.get("ar")
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            created = await shell.container.services.documents.create(
                DocumentCreateInput(
                    slug="gallery-ar",
                    locale=Locale("ar"),
                    title=language.title,
                    blocks=GalleryBlocks.article(language),
                ),
                actor="alice",
            )
            async with shell.client() as client:
                page = await client.get(
                    f"{shell.base}/documents/{created.document.id}",
                    cookies={**shell.cookies(), "RHOSOCIAL_LOCALE": "en"},
                )

        assert page.status_code == 200
        assert '<html lang="en" dir="ltr"' in page.text
        assert '<article class="cms-document" lang="ar" dir="rtl"' in page.text
