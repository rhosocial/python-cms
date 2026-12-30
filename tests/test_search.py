# tests/test_search.py
"""The lexical search slice: extraction, query shape, ranking, SQL predicate.

Nothing here needs a database. The pure half (projector, bigrams, parser,
ranker, headline) is exercised directly; the query path runs against the
in-memory repository through the same service the MCP action uses; and the SQL
compiler is asserted on its text and bound parameters -- which is exactly the
property that matters offline: the visibility predicate is inside the query
and the caller's identity is a bind, never interpolated text.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect
from support import Blocks, Documents, Identifiers, Times

from rhosocial.cms.domain import (
    AudioBlock,
    BlockList,
    CardBlock,
    ChemistryBlock,
    ChemistryKind,
    CodeBlock,
    CodeNode,
    DocumentBlock,
    DocumentStatus,
    DocumentVersion,
    EmbedBlock,
    FileBlock,
    FootnoteRefNode,
    GroupBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    LinkNode,
    ListBlock,
    Locale,
    MarkdownBlock,
    MathNode,
    MermaidBlock,
    ParagraphBlock,
    QuoteBlock,
    ReferenceNode,
    SearchFilters,
    SearchLanguage,
    SearchMode,
    SearchRequest,
    SearchScope,
    SearchSort,
    SearchSuggestionKind,
    SearchSuggestRequest,
    SearchTerms,
    SearchTextProjector,
    StrongNode,
    StructureNotation,
    TableBlock,
    TextNode,
    VideoBlock,
    Viewer,
    Visibility,
)
from rhosocial.cms.domain.anchor import AnchorSelector, ContentAnchor
from rhosocial.cms.domain.search import CjkBigrams, Headline, LexicalRanker
from rhosocial.cms.inputs import SearchQueryInput, SearchSuggestInput
from rhosocial.cms.repositories import InMemorySearchRepository
from rhosocial.cms.repositories.documents import DocumentDetail
from rhosocial.cms.repositories.search import LexicalSearchQuery, SuggestionQuery
from rhosocial.cms.schema import CmsSchema
from rhosocial.cms.services import FixedClock, SearchService
from rhosocial.cms.tables import DROP_ORDER

VIEWER = Viewer(subject="bob")
DIALECT = PostgresDialect((17, 0, 0))


def _lexical(*args: Any, **kwargs: Any) -> Any:
    return LexicalSearchQuery(DIALECT, *args, **kwargs).to_sql()


def _suggest(*args: Any, **kwargs: Any) -> Any:
    return SuggestionQuery(DIALECT, *args, **kwargs).to_sql()


OWNER = Viewer(subject="author")


class Fixtures:
    """Deterministic aggregates for the search tests."""

    @staticmethod
    def detail(
        *,
        document_id: UUID = Identifiers.DOCUMENT,
        version_id: UUID = Identifiers.VERSION_1,
        locale: str = "en",
        title: str = "Multilingual Gallery",
        body: str = "English opens the gallery.",
        summary: str | None = None,
        visibility: Visibility | None = None,
        status: DocumentStatus = DocumentStatus.DRAFT,
        updated_at: datetime = Times.START,
        blocks: BlockList | None = None,
    ) -> DocumentDetail:
        document = Documents.draft(
            document_id=document_id,
            locale=locale,
            slug="gallery",
            title=title,
            visibility=visibility if visibility is not None else Visibility(audience="public"),
            head_version_id=version_id,
            revision=1,
            updated_at=updated_at,
        ).model_copy(update={"status": status})
        version = DocumentVersion(
            id=version_id,
            document_id=document_id,
            version_no=1,
            title=title,
            summary=summary,
            blocks=blocks if blocks is not None else Blocks.single(body),
            created_by="author",
            created_at=updated_at,
        )
        return DocumentDetail(document=document, head=version)

    @staticmethod
    def second_version(document: DocumentDetail) -> DocumentVersion:
        return DocumentVersion(
            id=Identifiers.VERSION_2,
            document_id=document.document.id,
            version_no=2,
            title=document.document.title,
            blocks=Blocks.single("A second revision of the gallery."),
            base_version_id=Identifiers.VERSION_1,
            created_by="author",
            created_at=Times.EDIT_2,
        )

    @staticmethod
    def service(*details: DocumentDetail, **kwargs: object) -> SearchService:
        return SearchService(
            InMemorySearchRepository(list(details), **kwargs),  # type: ignore[arg-type]
            FixedClock(Times.EDIT_4),
        )


class TestExtraction:
    """The block-type projection rule: what is indexed and what is not."""

    def test_a_paragraph_indexes_its_inline_ast(self) -> None:
        block = ParagraphBlock(
            id="b1",
            content=(
                TextNode(text="Hello"),
                StrongNode(children=(TextNode(text="bold"),)),
                CodeNode(text="code"),
                MathNode(source="x^2"),
                LinkNode(href="https://example.com", children=(TextNode(text="linked"),)),
                ReferenceNode(target="figure-one"),
                FootnoteRefNode(target="note"),
            ),
        )
        text = SearchTextProjector.block_text(block)
        assert text == "Hello bold code x^2 linked"
        assert "@figure-one" not in text
        assert "note" not in text

    def test_a_heading_indexes_its_text(self) -> None:
        block = HeadingBlock(id="b1", level=2, content=(TextNode(text="Introduction"),))
        assert SearchTextProjector.block_text(block) == "Introduction"

    def test_a_quote_indexes_its_content(self) -> None:
        block = QuoteBlock(
            id="b1",
            content=(TextNode(text="One language is never the whole story."),),
            attribution="RhoSocial",
        )
        text = SearchTextProjector.block_text(block)
        assert "whole story" in text
        assert "RhoSocial" not in text

    def test_a_list_indexes_each_item(self) -> None:
        block = ListBlock(id="b1", items=("first item", "second item"))
        assert SearchTextProjector.block_text(block) == "first item second item"

    def test_a_table_indexes_header_and_cells_but_not_its_caption(self) -> None:
        block = TableBlock(
            id="b1",
            header=("Name", "Role"),
            rows=(("Ada", "Author"),),
            caption="A hidden caption",
        )
        text = SearchTextProjector.block_text(block)
        assert text == "Name Role Ada Author"
        assert "hidden caption" not in text

    def test_an_image_indexes_alt_and_caption(self) -> None:
        block = ImageBlock(
            id="b1",
            media_id=Identifiers.MEDIA,
            alt="A diagram",
            caption="Figure one",
        )
        assert SearchTextProjector.block_text(block) == "A diagram Figure one"

    def test_an_embed_indexes_its_title(self) -> None:
        block = EmbedBlock(
            id="b1",
            url="https://example.com/embed",
            title="The Multilingual Gallery",
        )
        assert SearchTextProjector.block_text(block) == "The Multilingual Gallery"

    def test_audio_indexes_title_and_transcript(self) -> None:
        block = AudioBlock(
            id="b1",
            media_id=Identifiers.MEDIA,
            title="Release announcement",
            transcript="The release is out.",
        )
        assert SearchTextProjector.block_text(block) == "Release announcement The release is out."

    def test_video_indexes_its_title_only(self) -> None:
        block = VideoBlock(
            id="b1",
            media_id=Identifiers.MEDIA,
            title="Walkthrough",
            transcript="A transcript is not indexed for video.",
        )
        assert SearchTextProjector.block_text(block) == "Walkthrough"

    def test_file_and_document_index_their_labels_and_descriptions(self) -> None:
        pdf = DocumentBlock(
            id="b1",
            media_id=Identifiers.MEDIA,
            display_name="Gallery brief",
            description="How the gallery was assembled.",
        )
        bundle = FileBlock(
            id="b2",
            media_id=Identifiers.MEDIA,
            display_name="Release notes",
            description="What changed in this release.",
        )
        assert SearchTextProjector.block_text(pdf) == (
            "Gallery brief How the gallery was assembled."
        )
        assert SearchTextProjector.block_text(bundle) == (
            "Release notes What changed in this release."
        )

    def test_chemistry_indexes_its_named_fields_and_not_the_notation(self) -> None:
        block = ChemistryBlock(
            id="b1",
            kind=ChemistryKind.STRUCTURE,
            source="CCO",
            notation=StructureNotation.SMILES,
            alt="Ethanol: two carbons",
            compound_name="Ethanol",
            caption="The molecule",
        )
        text = SearchTextProjector.block_text(block)
        assert "Ethanol: two carbons" in text
        assert "The molecule" in text
        assert "Ethanol" in text
        assert "CCO" in text
        assert "smiles" not in text

    def test_a_card_indexes_eyebrow_title_body_and_link_label(self) -> None:
        block = CardBlock(
            id="b1",
            eyebrow="Plan",
            title=(TextNode(text="Team"),),
            body=(TextNode(text="Everything in this gallery."),),
            link_url="https://example.com/buy",
            link_label="Choose Team",
        )
        assert SearchTextProjector.block_text(block) == (
            "Plan\nTeam\nEverything in this gallery.\nChoose Team"
        )

    def test_a_group_indexes_its_children(self) -> None:
        block = GroupBlock(
            id="g1",
            blocks=(
                ParagraphBlock(id="b1", content=(TextNode(text="Grouped prose"),)),
                ListBlock(id="b2", items=("one", "two")),
            ),
        )
        text = SearchTextProjector.block_text(block)
        assert "Grouped prose" in text
        assert "one two" in text

    def test_a_divider_indexes_nothing(self) -> None:
        from rhosocial.cms.domain import DividerBlock

        assert SearchTextProjector.block_text(DividerBlock(id="b1")) == ""

    def test_an_empty_version_still_projects_a_body(self) -> None:
        projection = SearchTextProjector.project(BlockList.empty())
        assert projection.body == ""
        assert projection.block_count == 0

    def test_a_legacy_text_block_reads_as_inline_content(self) -> None:
        blocks = BlockList.model_validate([{"id": "b1", "type": "paragraph", "text": "Old."}])
        assert SearchTextProjector.text_of(blocks) == "Old."

    def test_block_count_counts_top_level_blocks(self) -> None:
        blocks = BlockList(
            root=(
                ParagraphBlock(id="b1", content=(TextNode(text="One"),)),
                GroupBlock(
                    id="g1",
                    blocks=(
                        ParagraphBlock(id="b2", content=(TextNode(text="Two"),)),
                        ParagraphBlock(id="b3", content=(TextNode(text="Three"),)),
                    ),
                ),
            )
        )
        projection = SearchTextProjector.project(blocks)
        assert projection.block_count == 2
        assert "Three" in projection.body

    def test_ids_names_meta_and_media_are_not_indexed(self) -> None:
        block = ParagraphBlock(
            id="b1",
            name="an-alias",
            meta={"x-legal": {"note": "not prose"}},
            content=(TextNode(text="Only this."),),
        )
        text = SearchTextProjector.block_text(block)
        assert text == "Only this."
        assert "an-alias" not in text
        assert "not prose" not in text

    @pytest.mark.parametrize(
        "block",
        [
            CodeBlock(id="b1", content=(TextNode(text="print('hi')"),)),
            MarkdownBlock(id="b2", content=(TextNode(text="**bold**"),)),
            LatexBlock(id="b3", content=(TextNode(text="E = mc^2"),)),
            MermaidBlock(id="b4", content=(TextNode(text="graph TD; A-->B;"),)),
        ],
    )
    def test_every_text_bearing_block_type_projects(self, block: object) -> None:
        assert SearchTextProjector.block_text(block)  # type: ignore[arg-type]


class TestLanguage:
    """Locale to configuration, and which locales get the bigram signal."""

    @pytest.mark.parametrize(
        ("locale", "config"),
        [
            ("en", "english"),
            ("en-US", "english"),
            ("fr", "french"),
            ("es", "spanish"),
            ("ru", "russian"),
            ("ar", "arabic"),
            ("zh-CN", "simple"),
            ("zh-TW", "simple"),
            ("ja", "simple"),
            ("ko", "simple"),
            ("de", "simple"),
        ],
    )
    def test_the_configuration_of_a_locale(self, locale: str, config: str) -> None:
        assert SearchLanguage.of(locale) == config

    @pytest.mark.parametrize("locale", ["zh-CN", "zh-TW", "ja", "ko"])
    def test_cjk_locales_are_the_bigram_ones(self, locale: str) -> None:
        assert SearchLanguage.is_cjk(locale)

    @pytest.mark.parametrize("locale", ["en", "fr", "ar", "de"])
    def test_other_locales_are_not_cjk(self, locale: str) -> None:
        assert not SearchLanguage.is_cjk(locale)

    def test_an_empty_locale_filter_resolves_every_configuration(self) -> None:
        assert SearchLanguage.for_locales(()) == SearchLanguage.ALL

    def test_a_locale_filter_resolves_distinct_configurations(self) -> None:
        resolved = SearchLanguage.for_locales((Locale("en"), Locale("en-US"), Locale("zh-CN")))
        assert resolved == ("english", "simple")


class TestCjk:
    """The character-bigram fallback for scripts without a parser."""

    def test_a_run_is_split_into_bigrams(self) -> None:
        grams = CjkBigrams.of("画廊从这里继续")
        assert grams[:2] == ("画廊", "廊从")
        assert len(grams) == len("画廊从这里继续") - 1

    def test_a_seventeen_character_run_yields_sixteen_grams(self) -> None:
        run = "中" * 17
        assert len(CjkBigrams.of_run(run)) == 16

    def test_only_cjk_runs_contribute(self) -> None:
        assert CjkBigrams.of("Latin 画廊 text 中文") == ("画廊", "中文")

    def test_a_single_character_run_is_kept(self) -> None:
        assert CjkBigrams.of_run("画") == ("画",)

    def test_cjk_presence_is_detected(self) -> None:
        assert CjkBigrams.present("mixed 画廊 text")
        assert not CjkBigrams.present("plain latin text")


class TestQueryShape:
    """The rules live in the input model, not in an action."""

    def test_whitespace_is_collapsed(self) -> None:
        request = SearchQueryInput(q="  gallery \n opens  ")
        assert request.q == "gallery opens"

    def test_a_query_shorter_than_two_characters_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            SearchQueryInput(q="  a ")

    def test_an_over_long_query_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            SearchQueryInput(q="x" * 501)

    def test_the_defaults_are_the_declared_ones(self) -> None:
        request = SearchQueryInput(q="gallery")
        assert request.mode is SearchMode.HYBRID
        assert request.scope is SearchScope.HEAD
        assert request.limit == 20
        assert request.answer is False

    def test_answer_requires_the_natural_mode(self) -> None:
        with pytest.raises(ValidationError):
            SearchQueryInput(q="gallery", answer=True)
        SearchQueryInput(q="gallery", answer=True, mode=SearchMode.NATURAL)

    def test_a_version_scope_requires_its_version(self) -> None:
        with pytest.raises(ValidationError):
            SearchQueryInput(q="gallery", scope=SearchScope.VERSION)
        SearchQueryInput(
            q="gallery",
            scope=SearchScope.VERSION,
            version_id=Identifiers.VERSION_1,
        )

    def test_a_version_id_is_only_read_with_the_version_scope(self) -> None:
        with pytest.raises(ValidationError):
            SearchQueryInput(q="gallery", version_id=Identifiers.VERSION_1)

    def test_channels_are_only_read_with_the_published_scope(self) -> None:
        with pytest.raises(ValidationError):
            SearchQueryInput(q="gallery", filters=SearchFilters(channels=("web",)))
        SearchQueryInput(
            q="gallery",
            scope=SearchScope.PUBLISHED,
            filters=SearchFilters(channels=("web",)),
        )

    def test_an_identity_field_is_not_an_input(self) -> None:
        with pytest.raises(ValidationError):
            SearchQueryInput.model_validate({"q": "gallery", "user_id": "someone-else"})

    def test_the_limit_is_bounded(self) -> None:
        with pytest.raises(ValidationError):
            SearchQueryInput(q="gallery", limit=0)
        with pytest.raises(ValidationError):
            SearchQueryInput(q="gallery", limit=51)
        assert SearchQueryInput(q="gallery", limit=50).limit == 50

    def test_an_inverted_time_window_is_a_conflict(self) -> None:
        with pytest.raises(ValidationError):
            SearchFilters(updated_after=Times.EDIT_2, updated_before=Times.START)

    def test_a_suggestion_prefix_is_stripped_and_bounded(self) -> None:
        assert SearchSuggestInput(q="  gal ").q == "gal"
        with pytest.raises(ValidationError):
            SearchSuggestInput(q="   ")
        with pytest.raises(ValidationError):
            SearchSuggestInput(q="gal", limit=21)


class TestTerms:
    """The subset of websearch syntax the design relies on."""

    def test_plain_words_are_anded(self) -> None:
        terms = SearchTerms.parse("gallery opens")
        assert [clause.alternatives[0].tokens for clause in terms.clauses] == [
            ("gallery",),
            ("opens",),
        ]

    def test_a_quoted_run_is_one_phrase(self) -> None:
        terms = SearchTerms.parse('"opens the gallery"')
        assert len(terms.clauses) == 1
        assert terms.clauses[0].alternatives[0].tokens == ("opens", "the", "gallery")

    def test_or_joins_two_alternatives(self) -> None:
        terms = SearchTerms.parse("gallery OR archive")
        assert len(terms.clauses) == 1
        assert {phrase.tokens for phrase in terms.clauses[0].alternatives} == {
            ("gallery",),
            ("archive",),
        }

    def test_a_leading_minus_excludes(self) -> None:
        terms = SearchTerms.parse("gallery -draft")
        assert terms.clauses[-1].negated

    def test_a_cjk_run_becomes_its_bigrams(self) -> None:
        terms = SearchTerms.parse("画廊这里")
        assert [clause.alternatives[0].tokens for clause in terms.clauses] == [
            ("画廊",),
            ("廊这",),
            ("这里",),
        ]

    def test_an_unbalanced_quote_still_parses(self) -> None:
        assert SearchTerms.parse('"gallery').clauses


class TestRanking:
    """The in-memory mirror of ts_rank_cd and its field weights."""

    def test_a_title_hit_outranks_a_body_hit(self) -> None:
        terms = SearchTerms.parse("gallery")
        title = LexicalRanker.rank(title="Gallery", summary=None, body="other", terms=terms)
        body = LexicalRanker.rank(title="Other", summary=None, body="gallery", terms=terms)
        assert title.score > body.score > 0.0

    def test_a_summary_hit_sits_between_title_and_body(self) -> None:
        terms = SearchTerms.parse("gallery")
        title = LexicalRanker.rank(title="Gallery", summary=None, body="", terms=terms)
        summary = LexicalRanker.rank(title="Other", summary="gallery", body="", terms=terms)
        body = LexicalRanker.rank(title="Other", summary=None, body="gallery", terms=terms)
        assert title.score > summary.score > body.score

    def test_a_phrase_must_be_consecutive(self) -> None:
        ranker = LexicalRanker
        terms = SearchTerms.parse('"gallery opens"')
        hit = ranker.rank(title="x", summary=None, body="gallery opens here", terms=terms)
        miss = ranker.rank(title="x", summary=None, body="gallery here opens", terms=terms)
        assert hit.score > 0.0
        assert miss.score == 0.0

    def test_a_negative_clause_excludes_a_document(self) -> None:
        terms = SearchTerms.parse("gallery -draft")
        excluded = LexicalRanker.rank(
            title="Gallery",
            summary=None,
            body="a draft",
            terms=terms,
        )
        kept = LexicalRanker.rank(
            title="Gallery",
            summary=None,
            body="final",
            terms=terms,
        )
        assert excluded.score == 0.0
        assert kept.score > 0.0

    def test_a_cjk_bigram_query_matches_a_longer_run(self) -> None:
        terms = SearchTerms.parse("画廊")
        rank = LexicalRanker.rank(
            title="多语言画廊",
            summary=None,
            body="画廊从这里继续",
            terms=terms,
        )
        assert rank.score > 0.0


class TestHeadline:
    """The bounded snippet: marks the match, escapes the source."""

    def test_the_match_is_marked(self) -> None:
        headline = Headline.of("English opens the gallery.", SearchTerms.parse("gallery"))
        assert "<mark>gallery</mark>" in headline

    def test_the_source_is_escaped_before_marking(self) -> None:
        headline = Headline.of("<script> gallery </script>", SearchTerms.parse("gallery"))
        assert "&lt;script&gt;" in headline
        assert "<script>" not in headline
        assert "<mark>gallery</mark>" in headline

    def test_the_window_is_bounded(self) -> None:
        text = " ".join(f"word{index}" for index in range(200)) + " gallery tail"
        headline = Headline.of(text, SearchTerms.parse("gallery"), max_words=10, min_words=3)
        assert headline.count(" ") <= 12
        assert headline.startswith("\u2026")
        assert "<mark>gallery</mark>" in headline

    def test_no_match_returns_a_prefix(self) -> None:
        headline = Headline.of("one two three", SearchTerms.parse("absent"))
        assert headline == "one two three"
        assert "<mark>" not in headline


class TestServiceEnvelope:
    """What the service reports about what it ran."""

    async def test_the_default_hybrid_mode_degrades_to_lexical(self) -> None:
        service = Fixtures.service(Fixtures.detail())
        view = await service.query(SearchQueryInput(q="gallery"), viewer=VIEWER)
        assert view.mode is SearchMode.HYBRID
        assert view.mode_effective is SearchMode.LEXICAL
        assert view.degraded is True
        assert view.reranked is False

    async def test_a_lexical_request_is_not_degraded(self) -> None:
        service = Fixtures.service(Fixtures.detail())
        view = await service.query(
            SearchQueryInput(q="gallery", mode=SearchMode.LEXICAL),
            viewer=VIEWER,
        )
        assert view.degraded is False
        assert view.mode_effective is SearchMode.LEXICAL

    async def test_block_granularity_is_reported_as_degraded(self) -> None:
        service = Fixtures.service(Fixtures.detail())
        view = await service.query(
            SearchQueryInput(
                q="gallery",
                mode=SearchMode.LEXICAL,
                granularity="block",
            ),
            viewer=VIEWER,
        )
        assert view.degraded is True
        assert all(hit.block_id is None for hit in view.items)

    async def test_a_hit_carries_its_signals_and_freshness(self) -> None:
        service = Fixtures.service(Fixtures.detail())
        view = await service.query(
            SearchQueryInput(q="gallery", mode=SearchMode.LEXICAL),
            viewer=VIEWER,
        )
        hit = view.items[0]
        assert hit.signals.lexical > 0.0
        assert hit.signals.vector is None
        assert hit.age_seconds == int((Times.EDIT_4 - Times.START).total_seconds())
        assert hit.updated_at == Times.START

    async def test_a_head_hit_anchors_on_head(self) -> None:
        service = Fixtures.service(Fixtures.detail())
        view = await service.query(
            SearchQueryInput(q="gallery", mode=SearchMode.LEXICAL),
            viewer=VIEWER,
        )
        expected = ContentAnchor.for_document(Identifiers.DOCUMENT).to_uri()
        assert view.items[0].anchor == expected
        assert view.items[0].anchor.endswith("/versions/head")

    async def test_a_version_scoped_hit_anchors_on_that_version(self) -> None:
        detail = Fixtures.detail()
        service = Fixtures.service(detail, versions=(Fixtures.second_version(detail),))
        view = await service.query(
            SearchQueryInput(
                q="second revision",
                mode=SearchMode.LEXICAL,
                scope=SearchScope.VERSION,
                version_id=Identifiers.VERSION_2,
            ),
            viewer=VIEWER,
        )
        assert view.items
        expected = ContentAnchor.for_document(
            Identifiers.DOCUMENT,
            selector=AnchorSelector.version(Identifiers.VERSION_2),
        ).to_uri()
        assert view.items[0].anchor == expected

    async def test_a_published_hit_anchors_on_published(self) -> None:
        service = Fixtures.service(
            Fixtures.detail(visibility=Visibility(audience="public")),
            published={Identifiers.DOCUMENT: (Identifiers.VERSION_1,)},
        )
        view = await service.query(
            SearchQueryInput(
                q="gallery",
                mode=SearchMode.LEXICAL,
                scope=SearchScope.PUBLISHED,
            ),
            viewer=VIEWER,
        )
        assert view.items[0].anchor.endswith("/versions/published")

    async def test_a_natural_answer_is_declared_but_unavailable(self) -> None:
        service = Fixtures.service(Fixtures.detail())
        view = await service.query(
            SearchQueryInput(q="gallery", mode=SearchMode.NATURAL, answer=True),
            viewer=VIEWER,
        )
        assert view.answer is not None
        assert view.answer.refused is True
        assert view.answer.refusal == "unavailable"

    async def test_no_answer_is_attached_unless_asked(self) -> None:
        service = Fixtures.service(Fixtures.detail())
        view = await service.query(SearchQueryInput(q="gallery"), viewer=VIEWER)
        assert view.answer is None

    async def test_an_empty_corpus_is_an_empty_page(self) -> None:
        service = Fixtures.service()
        view = await service.query(SearchQueryInput(q="gallery"), viewer=VIEWER)
        assert view.items == ()
        assert view.truncated is False

    async def test_the_page_is_truncated_at_the_limit(self) -> None:
        details = [
            Fixtures.detail(
                document_id=UUID(f"018f4a1e-0000-7000-8000-00000000000{index}"),
                version_id=UUID(f"018f4a1e-0000-7000-8000-00000000010{index}"),
                body=f"gallery number {index}",
            )
            for index in range(1, 4)
        ]
        service = Fixtures.service(*details)
        view = await service.query(
            SearchQueryInput(q="gallery", mode=SearchMode.LEXICAL, limit=2),
            viewer=VIEWER,
        )
        assert len(view.items) == 2
        assert view.truncated is True

    async def test_suggestions_are_bounded_vocabulary(self) -> None:
        service = Fixtures.service(Fixtures.detail(), tags=((Identifiers.TAG, "cms"),))
        view = await service.suggest(
            SearchSuggestInput(q="multi"),
            viewer=VIEWER,
        )
        assert [item.label for item in view.items] == ["Multilingual Gallery"]
        assert view.items[0].kind is SearchSuggestionKind.TITLE


class TestRepositoryBehaviour:
    """The in-memory twin of every filter, scope and audience rule."""

    async def test_a_title_match_outranks_a_body_match(self) -> None:
        titled = Fixtures.detail(
            document_id=Identifiers.DOCUMENT,
            version_id=Identifiers.VERSION_1,
            title="Gallery",
            body="nothing here",
        )
        bodied = Fixtures.detail(
            document_id=Identifiers.OTHER_DOCUMENT,
            version_id=Identifiers.VERSION_2,
            title="Other",
            body="gallery",
        )
        service = Fixtures.service(titled, bodied)
        view = await service.query(
            SearchQueryInput(q="gallery", mode=SearchMode.LEXICAL),
            viewer=VIEWER,
        )
        assert view.items[0].document_id == Identifiers.DOCUMENT

    async def test_a_private_document_is_hidden_from_another_subject(self) -> None:
        service = Fixtures.service(Fixtures.detail(visibility=Visibility()))
        view = await service.query(
            SearchQueryInput(q="gallery", mode=SearchMode.LEXICAL),
            viewer=VIEWER,
        )
        assert view.items == ()

    async def test_the_owner_reads_its_private_document(self) -> None:
        service = Fixtures.service(Fixtures.detail(visibility=Visibility()))
        view = await service.query(
            SearchQueryInput(q="gallery", mode=SearchMode.LEXICAL),
            viewer=OWNER,
        )
        assert len(view.items) == 1

    async def test_a_public_document_is_visible(self) -> None:
        service = Fixtures.service(Fixtures.detail(visibility=Visibility(audience="public")))
        view = await service.query(
            SearchQueryInput(q="gallery", mode=SearchMode.LEXICAL),
            viewer=VIEWER,
        )
        assert len(view.items) == 1

    async def test_a_group_member_reads_a_group_document(self) -> None:
        visibility = Visibility(audience="groups", subjects=("editors",))
        service = Fixtures.service(Fixtures.detail(visibility=visibility))
        member = Viewer(subject="bob", groups=frozenset({"editors"}))
        view = await service.query(
            SearchQueryInput(q="gallery", mode=SearchMode.LEXICAL),
            viewer=member,
        )
        assert len(view.items) == 1

    async def test_a_soft_deleted_document_is_hidden(self) -> None:
        detail = Fixtures.detail(visibility=Visibility(audience="public"))
        deleted = detail.document.model_copy(update={"deleted_at": Times.EDIT})
        service = Fixtures.service(DocumentDetail(document=deleted, head=detail.head))
        view = await service.query(
            SearchQueryInput(q="gallery", mode=SearchMode.LEXICAL),
            viewer=VIEWER,
        )
        assert view.items == ()

    async def test_a_locale_filter_narrows(self) -> None:
        service = Fixtures.service(
            Fixtures.detail(
                document_id=Identifiers.DOCUMENT,
                version_id=Identifiers.VERSION_1,
                locale="en",
            ),
            Fixtures.detail(
                document_id=Identifiers.OTHER_DOCUMENT,
                version_id=Identifiers.VERSION_2,
                locale="fr",
                title="Gallery francaise",
                body="La gallery ouvre ici.",
            ),
        )
        view = await service.query(
            SearchQueryInput(
                q="gallery",
                mode=SearchMode.LEXICAL,
                filters=SearchFilters(locales=(Locale("fr"),)),
            ),
            viewer=VIEWER,
        )
        assert [item.locale for item in view.items] == ["fr"]

    async def test_a_status_filter_narrows(self) -> None:
        service = Fixtures.service(
            Fixtures.detail(status=DocumentStatus.DRAFT),
            Fixtures.detail(
                document_id=Identifiers.OTHER_DOCUMENT,
                version_id=Identifiers.VERSION_2,
                status=DocumentStatus.PUBLISHED,
                title="Gallery two",
            ),
        )
        view = await service.query(
            SearchQueryInput(
                q="gallery",
                mode=SearchMode.LEXICAL,
                filters=SearchFilters(status=(DocumentStatus.PUBLISHED,)),
            ),
            viewer=VIEWER,
        )
        assert [item.document_id for item in view.items] == [Identifiers.OTHER_DOCUMENT]

    async def test_a_block_type_filter_narrows(self) -> None:
        table = BlockList(root=(TableBlock(id="t1", header=("Gallery",), rows=(("row",),)),))
        service = Fixtures.service(
            Fixtures.detail(blocks=table),
            Fixtures.detail(
                document_id=Identifiers.OTHER_DOCUMENT,
                version_id=Identifiers.VERSION_2,
                title="Gallery two",
            ),
        )
        view = await service.query(
            SearchQueryInput(
                q="gallery",
                mode=SearchMode.LEXICAL,
                filters=SearchFilters(block_types=("table",)),
            ),
            viewer=VIEWER,
        )
        assert [item.document_id for item in view.items] == [Identifiers.DOCUMENT]

    async def test_a_tag_filter_narrows(self) -> None:
        service = Fixtures.service(
            Fixtures.detail(),
            Fixtures.detail(
                document_id=Identifiers.OTHER_DOCUMENT,
                version_id=Identifiers.VERSION_2,
                title="Gallery two",
            ),
            tag_ids={Identifiers.DOCUMENT: (Identifiers.TAG,)},
        )
        view = await service.query(
            SearchQueryInput(
                q="gallery",
                mode=SearchMode.LEXICAL,
                filters=SearchFilters(tag_ids=(Identifiers.TAG,)),
            ),
            viewer=VIEWER,
        )
        assert [item.document_id for item in view.items] == [Identifiers.DOCUMENT]

    async def test_an_updated_window_narrows(self) -> None:
        service = Fixtures.service(
            Fixtures.detail(updated_at=Times.START),
            Fixtures.detail(
                document_id=Identifiers.OTHER_DOCUMENT,
                version_id=Identifiers.VERSION_2,
                title="Gallery two",
                updated_at=Times.EDIT_3,
            ),
        )
        view = await service.query(
            SearchQueryInput(
                q="gallery",
                mode=SearchMode.LEXICAL,
                filters=SearchFilters(updated_after=Times.EDIT_2),
            ),
            viewer=VIEWER,
        )
        assert [item.document_id for item in view.items] == [Identifiers.OTHER_DOCUMENT]

    async def test_the_recent_sort_orders_by_update_time(self) -> None:
        service = Fixtures.service(
            Fixtures.detail(updated_at=Times.START),
            Fixtures.detail(
                document_id=Identifiers.OTHER_DOCUMENT,
                version_id=Identifiers.VERSION_2,
                title="Gallery two",
                updated_at=Times.EDIT_3,
            ),
        )
        view = await service.query(
            SearchQueryInput(
                q="gallery",
                mode=SearchMode.LEXICAL,
                filters=SearchFilters(sort=SearchSort.RECENT),
            ),
            viewer=VIEWER,
        )
        assert [item.document_id for item in view.items] == [
            Identifiers.OTHER_DOCUMENT,
            Identifiers.DOCUMENT,
        ]

    async def test_a_version_scope_reads_an_old_version(self) -> None:
        detail = Fixtures.detail()
        service = Fixtures.service(detail, versions=(Fixtures.second_version(detail),))
        view = await service.query(
            SearchQueryInput(
                q="second revision",
                mode=SearchMode.LEXICAL,
                scope=SearchScope.VERSION,
                version_id=Identifiers.VERSION_2,
            ),
            viewer=VIEWER,
        )
        assert [item.version_id for item in view.items] == [Identifiers.VERSION_2]

    async def test_a_published_scope_reads_only_the_pointer(self) -> None:
        detail = Fixtures.detail(visibility=Visibility(audience="public"))
        service = Fixtures.service(detail)
        unpublished = await service.query(
            SearchQueryInput(
                q="gallery",
                mode=SearchMode.LEXICAL,
                scope=SearchScope.PUBLISHED,
            ),
            viewer=VIEWER,
        )
        assert unpublished.items == ()
        published = Fixtures.service(
            detail,
            published={Identifiers.DOCUMENT: (Identifiers.VERSION_1,)},
        )
        view = await published.query(
            SearchQueryInput(
                q="gallery",
                mode=SearchMode.LEXICAL,
                scope=SearchScope.PUBLISHED,
            ),
            viewer=VIEWER,
        )
        assert len(view.items) == 1

    async def test_title_completion_and_kind_filter(self) -> None:
        service = Fixtures.service(
            Fixtures.detail(),
            tags=((Identifiers.TAG, "gallery-tags"),),
        )
        titles = await service.suggest(
            SearchSuggestInput(q="multi", kinds=(SearchSuggestionKind.TITLE,)),
            viewer=VIEWER,
        )
        assert [item.kind for item in titles.items] == [SearchSuggestionKind.TITLE]
        tags = await service.suggest(
            SearchSuggestInput(q="gal", kinds=(SearchSuggestionKind.TAG,)),
            viewer=VIEWER,
        )
        assert [item.label for item in tags.items] == ["gallery-tags"]

    async def test_completion_hides_an_invisible_document(self) -> None:
        service = Fixtures.service(Fixtures.detail(visibility=Visibility()))
        view = await service.suggest(SearchSuggestInput(q="multi"), viewer=VIEWER)
        assert view.items == ()

    async def test_completion_keeps_a_fuzzy_near_miss(self) -> None:
        service = Fixtures.service(Fixtures.detail(visibility=Visibility(audience="public")))
        view = await service.suggest(SearchSuggestInput(q="multilingal"), viewer=VIEWER)
        assert [item.label for item in view.items] == ["Multilingual Gallery"]


class TestSqlPredicate:
    """The compiled query: identity bound, visibility inside, no post-filter."""

    def test_the_audience_predicate_is_part_of_the_query(self) -> None:
        statement_sql, statement_params = _lexical(
            SearchRequest(text="gallery"),
            Viewer(subject="bob", groups=frozenset({"editors"})),
        )
        assert '"d"."created_by" = %s' in statement_sql
        assert '"d"."visibility" ->> %s' in statement_sql
        assert "public" in statement_params
        assert "jsonb_array_elements_text" in statement_sql.lower()

    def test_the_caller_identity_is_bound_not_interpolated(self) -> None:
        statement_sql, statement_params = _lexical(
            SearchRequest(text="gallery"),
            Viewer(subject="bob", groups=frozenset({"editors"})),
        )
        assert "bob" not in statement_sql
        assert "editors" not in statement_sql
        assert statement_params.count("bob") == 2
        assert any(
            list(value) == ["editors"]
            for value in statement_params
            if isinstance(value, (list, tuple))
        )

    def test_the_predicate_runs_before_the_order_and_limit(self) -> None:
        statement_sql, statement_params = _lexical(SearchRequest(text="gallery"), VIEWER)
        assert statement_sql.index('"d"."created_by"') < statement_sql.index("ORDER BY")
        assert statement_sql.index('"d"."created_by"') < statement_sql.index("LIMIT")

    def test_the_head_join_is_the_default_scope(self) -> None:
        statement_sql, statement_params = _lexical(SearchRequest(text="gallery"), VIEWER)
        assert '"d"."head_version_id" = "s"."version_id"' in statement_sql

    def test_a_version_scope_binds_its_version(self) -> None:
        statement_sql, statement_params = _lexical(
            SearchRequest(
                text="gallery",
                scope=SearchScope.VERSION,
                version_id=Identifiers.VERSION_1,
            ),
            VIEWER,
        )
        assert 'd."head_version_id" = s."version_id"' not in statement_sql
        assert Identifiers.VERSION_1 in statement_params

    def test_a_published_scope_joins_the_pointer(self) -> None:
        statement_sql, statement_params = _lexical(
            SearchRequest(
                text="gallery",
                scope=SearchScope.PUBLISHED,
                filters=SearchFilters(channels=("web",)),
            ),
            VIEWER,
        )
        assert '"publications" AS "pub"' in statement_sql
        assert ["web"] in statement_params

    def test_the_structured_filters_are_bound(self) -> None:
        statement_sql, statement_params = _lexical(
            SearchRequest(
                text="gallery",
                filters=SearchFilters(
                    locales=(Locale("fr"),),
                    status=(DocumentStatus.PUBLISHED,),
                ),
            ),
            VIEWER,
        )
        assert ["fr"] in statement_params
        assert ["published"] in statement_params

    def test_the_block_type_filter_is_a_bound_jsonpath(self) -> None:
        statement_sql, statement_params = _lexical(
            SearchRequest(
                text="gallery",
                filters=SearchFilters(block_types=("table", "card")),
            ),
            VIEWER,
        )
        assert "JSONB_PATH_EXISTS" in statement_sql
        assert any("$.**.type" in str(value) for value in statement_params)
        assert any("table" in str(value) for value in statement_params)
        assert any("card" in str(value) for value in statement_params)

    def test_the_bigram_query_is_or_ed_only_for_cjk_text(self) -> None:
        cjk_sql, _ = _lexical(SearchRequest(text="画廊"), VIEWER)
        latin_sql, _ = _lexical(SearchRequest(text="gallery"), VIEWER)
        assert "SEARCH_CJK_QUERY" in cjk_sql
        assert '"tsv_cjk"' not in cjk_sql
        assert "SEARCH_CJK_QUERY" not in latin_sql

    def test_one_tsquery_per_configuration(self) -> None:
        statement_sql, statement_params = _lexical(
            SearchRequest(text="gallery", filters=SearchFilters(locales=(Locale("en"),))),
            VIEWER,
        )
        assert "UNNEST(%s::TEXT[])::REGCONFIG" in statement_sql
        assert ["english"] in statement_params

    def test_every_placeholder_has_its_bind(self) -> None:
        statement_sql, statement_params = _lexical(
            SearchRequest(
                text="gallery",
                filters=SearchFilters(locales=(Locale("en"),), status=(DocumentStatus.DRAFT,)),
            ),
            Viewer(subject="bob", groups=frozenset({"editors"})),
        )
        assert statement_sql.count("%s") == len(statement_params)

    def test_tags_completion_uses_prefix_bounds_and_no_trigram_when_absent(self) -> None:
        statement_sql, statement_params = _suggest(
            SearchSuggestRequest(prefix="gal", kinds=(SearchSuggestionKind.TAG,)),
            VIEWER,
            trigram=False,
        )
        assert 'LOWER("t"."name") >= %s' in statement_sql
        assert "word_similarity" not in statement_sql
        assert statement_sql.count("%s") == len(statement_params)

    def test_title_completion_adds_trigram_when_present(self) -> None:
        statement_sql, statement_params = _suggest(
            SearchSuggestRequest(prefix="gal", kinds=(SearchSuggestionKind.TITLE,)),
            VIEWER,
            trigram=True,
        )
        assert "WORD_SIMILARITY" in statement_sql
        assert '"d"."created_by" = %s' in statement_sql
        assert statement_sql.count("%s") == len(statement_params)


class TestPgRoongaQuery:
    """The tokenising path, selected when the extension is installed."""

    def test_the_query_uses_the_pgroonga_operators(self) -> None:
        statement_sql, statement_params = _lexical(
            SearchRequest(text="伽罗瓦"), VIEWER, pgroonga=True
        )
        assert "&@~" in statement_sql
        lowered = statement_sql.lower()
        # The one typed operator reads the combined, field-weighted text.
        assert '"s"."index_text" &@~' in statement_sql
        assert "pgroonga_score" in lowered
        assert "pgroonga_snippet_html" in lowered
        # The optional width is stated by name, not by position.
        assert "width => %s" in statement_sql
        assert 200 in statement_params
        # The weights live in the projected text, not in a SQL literal.
        assert "weights =>" not in statement_sql
        assert "伽罗瓦" in statement_params
        # One engine: no per-configuration tsquery and no ts_headline.
        assert "TS_HEADLINE" not in statement_sql
        assert "TS_RANK_CD" not in statement_sql
        assert "UNNEST" not in statement_sql
        assert statement_sql.count("%s") == len(statement_params)

    def test_the_fallback_keeps_the_tsvector_path(self) -> None:
        statement_sql, _ = _lexical(SearchRequest(text="gallery"), VIEWER)
        assert "TS_HEADLINE" in statement_sql
        assert "pgroonga" not in statement_sql.lower()

    def test_the_headline_mark_is_the_page_mark(self) -> None:
        from rhosocial.cms.repositories.search import ActiveRecordSearchRepository

        candidate = ActiveRecordSearchRepository.candidate(
            {
                "document_id": Identifiers.DOCUMENT,
                "version_id": Identifiers.VERSION_1,
                "slug": "abel-ruffini-zh-cn",
                "locale": "zh-CN",
                "title": "五次方程",
                "updated_at": Times.EDIT,
                "rank_score": 70.0,
                "headline": ['五次方程 <span class="keyword">伽罗瓦</span> 与群论'],
            }
        )
        assert candidate.headline == "五次方程 <mark>伽罗瓦</mark> 与群论"


class TestTechnicalText:
    """The deterministic canonical forms the technical columns store."""

    def test_latex_layout_folds_to_symbols(self) -> None:
        from rhosocial.cms.domain import LatexText

        canonical = LatexText.canonical(r"\left( \alpha + \beta \right)")
        assert "α" in canonical and "β" in canonical
        assert "\\left" not in canonical and "\\alpha" not in canonical

    def test_chemistry_folds_mhchem_and_subscripts_but_keeps_case(self) -> None:
        from rhosocial.cms.domain import ChemistryBlock, ChemistryKind, ChemistryText

        water = ChemistryBlock(id="c1", kind=ChemistryKind.FORMULA, source=r"\ce{H2O}")
        assert ChemistryText.canonical(water).split()[0] == "H2O"
        subscript = ChemistryBlock(id="c2", kind=ChemistryKind.FORMULA, source="H₂O")
        assert ChemistryText.canonical(subscript).split()[0] == "H2O"
        cobalt = ChemistryBlock(id="c3", kind=ChemistryKind.FORMULA, source="Co")
        monoxide = ChemistryBlock(id="c4", kind=ChemistryKind.FORMULA, source="CO")
        assert ChemistryText.canonical(cobalt) != ChemistryText.canonical(monoxide)

    def test_code_tokens_mask_secret_values_and_keep_keys(self) -> None:
        from rhosocial.cms.domain import CodeText

        tokens = CodeText.index_text("password: hunter2\nTimeoutError = 1\nretry.max: 3", "yaml")
        assert "password" in tokens
        assert "hunter2" not in tokens
        assert "TimeoutError" in tokens
        assert "retry.max" in tokens


class TestProjectionInsert:
    """The projection is one INSERT ... SELECT, and it must render as one."""

    def test_the_insert_selects_its_rows_instead_of_holding_a_bare_query(self) -> None:
        from rhosocial.cms.domain.search import SEARCH_EXTRACTOR_VERSION
        from rhosocial.cms.repositories.search import ProjectionQuery

        detail = Fixtures.detail()
        statement_sql, statement_params = ProjectionQuery.build(
            DIALECT,
            detail.document,
            detail.head,
            extractor_version=SEARCH_EXTRACTOR_VERSION,
            schema="tenant_cms",
        ).to_sql()

        assert statement_sql.startswith('INSERT INTO "tenant_cms"."document_search"')
        assert "SELECT" in statement_sql
        # A re-projection of the same version must not be a fatal duplicate, but
        # the statement is derived from the key it is given: the absence probe
        # and the caller's transaction decide, not the insert.
        assert "CONFLICT" not in statement_sql.upper()
        # One vector: the CJK bigrams are folded into `tsv` with the same
        # A/B/C weights as the lexical terms, not stored in a second column.
        assert "SEARCH_CJK" in statement_sql.upper()
        assert '"tsv_cjk"' not in statement_sql
        assert statement_sql.count("%s") == len(statement_params)


class TestProjectionDdl:
    """The projection table, its indexes and the text-search statements."""

    @pytest.fixture
    def statements(self) -> tuple[str, ...]:
        from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

        dialect = PostgresDialect(version=(18, 0, 0))
        return tuple(sql for sql, _ in CmsSchema.create_statements(dialect, "tenant_cms"))

    def test_the_projection_table_carries_the_documented_columns(
        self, statements: tuple[str, ...]
    ) -> None:
        table = next(
            sql
            for sql in statements
            if sql.startswith('CREATE TABLE IF NOT EXISTS "document_search" (')
        )
        assert '"version_id" UUID PRIMARY KEY REFERENCES "document_versions"("id")' in table
        assert '"document_id" UUID NOT NULL REFERENCES "documents"("id")' in table
        assert '"lang" regconfig NOT NULL' in table
        assert '"summary" TEXT NOT NULL' in table
        assert '"index_text" TEXT NOT NULL' in table
        assert '"tags" TEXT NOT NULL' in table
        assert '"headings" TEXT NOT NULL' in table
        assert '"diagram" TEXT NOT NULL' in table
        assert '"formula" TEXT NOT NULL' in table
        assert '"chemistry" TEXT NOT NULL' in table
        assert '"code" TEXT NOT NULL' in table
        assert '"code_languages" TEXT NOT NULL' in table
        assert '"tsv" tsvector NOT NULL' in table
        assert '"tsv_cjk" tsvector' not in table
        assert '"block_count" INTEGER NOT NULL DEFAULT 0 CHECK ("block_count" >= 0)' in table
        assert '"extractor_version" INTEGER NOT NULL CHECK ("extractor_version" >= 1)' in table

    def test_the_projection_indexes_are_declared(self, statements: tuple[str, ...]) -> None:
        joined = "\n".join(statements)
        assert (
            'CREATE INDEX IF NOT EXISTS "ix_document_search_document" '
            'ON "document_search" ("document_id")'
        ) in joined
        assert (
            'CREATE INDEX IF NOT EXISTS "gin_document_search_tsv" '
            'ON "document_search" USING GIN ("tsv")'
        ) in joined
        assert '"gin_document_search_cjk"' not in joined
        assert "CREATE EXTENSION IF NOT EXISTS pgroonga SCHEMA public" in joined
        assert (
            'CREATE INDEX IF NOT EXISTS "pgroonga_document_search" ON "document_search" '
            'USING pgroonga ("index_text", "title", "tags", "headings", "diagram", '
            '"summary", "body", "formula", "chemistry", "code") '
            "WITH (tokenizer = 'TokenBigram')"
        ) in joined

    def test_the_search_functions_are_emitted(self, statements: tuple[str, ...]) -> None:
        joined = "\n".join(statements)
        for name in (
            '"search_lang"',
            '"search_text"',
            '"search_cjk"',
            '"search_cjk_query"',
        ):
            assert f"CREATE OR REPLACE FUNCTION {name}" in joined
        assert 'CREATE TRIGGER "document_versions_project_search"' not in joined

    def test_the_functions_resolve_the_deployment_schema_themselves(
        self, statements: tuple[str, ...]
    ) -> None:
        # The backend no longer sets a session search_path, so a function body
        # names the schema it was generated for.
        functions = [sql for sql in statements if "CREATE OR REPLACE FUNCTION" in sql]
        assert len(functions) == 4
        for sql in functions:
            assert 'SET search_path = "tenant_cms", "public"' in sql

    def test_the_functions_declare_their_characteristics(self, statements: tuple[str, ...]) -> None:
        # Volatility, null-input behaviour and parallel safety are node fields;
        # the body between the `$$` delimiters is the only text left, and every
        # function is `CREATE OR REPLACE`, so re-applying the plan is harmless.
        functions = [sql for sql in statements if "CREATE OR REPLACE FUNCTION" in sql]
        assert len(functions) == 4
        for sql in functions:
            assert " IMMUTABLE" in sql
            assert " PARALLEL SAFE SET search_path" in sql
            assert " LANGUAGE sql AS $$ " in sql
            assert sql.count("$$") == 2
            # The body must not carry the statement's own wrapper a second time.
            assert "CREATE OR REPLACE FUNCTION" not in sql[sql.index("AS $$") :]

        strict = next(sql for sql in functions if '"search_lang"' in sql)
        assert "IMMUTABLE STRICT PARALLEL SAFE" in strict
        assert '"search_lang"(locale text) RETURNS regconfig' in strict
        assert '"search_cjk"(text) RETURNS tsvector' in "\n".join(functions)
        assert '"search_cjk_query"(text) RETURNS tsquery' in "\n".join(functions)
        assert '"search_text"(blocks jsonb) RETURNS text' in "\n".join(functions)
        # Only `search_lang` is strict: the others handle a NULL argument.
        assert sum(sql.count("STRICT") for sql in functions) == 1

    def test_the_old_projection_trigger_is_dropped(self, statements: tuple[str, ...]) -> None:
        # The projection is written application-side from the assembled tree;
        # applying the schema removes the trigger a database may still carry.
        joined = "\n".join(statements)
        assert (
            'DROP TRIGGER IF EXISTS "document_versions_project_search" '
            'ON "document_versions"' in joined
        )
        assert '"tenant_cms".""' not in joined

    def test_without_a_schema_no_function_declares_one(self) -> None:
        from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

        from rhosocial.cms.schema.document_search import SearchDdl

        sql = SearchDdl.search_lang(PostgresDialect(version=(18, 0, 0))).to_sql()[0]
        assert "SET search_path" not in sql

    def test_a_schema_name_is_quoted_not_interpolated(self) -> None:
        # Quoting is the node's job now; a name that would smuggle a second
        # schema into the clause is refused instead of being spliced in.
        from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

        from rhosocial.cms.schema.document_search import SearchDdl

        dialect = PostgresDialect(version=(18, 0, 0))
        sql = SearchDdl.search_lang(dialect, "tenant_cms").to_sql()[0]
        assert 'SET search_path = "tenant_cms", "public"' in sql
        with pytest.raises(ValueError, match="change the clause"):
            SearchDdl.search_lang(dialect, 'we"ird')

    def test_the_trigram_indexes_are_typed_statements(self, statements: tuple[str, ...]) -> None:
        # The guarded DO block is gone: the plan installs the extension, then
        # declares the two GIN indexes as their own statements.
        joined = "\n".join(statements)
        assert "DO $do$" not in joined
        extension = next(
            index
            for index, sql in enumerate(statements)
            if sql.startswith('CREATE EXTENSION IF NOT EXISTS "pg_trgm"')
        )
        indexes = [
            index
            for index, sql in enumerate(statements)
            if '"gin_documents_title_trgm"' in sql or '"gin_tags_name_trgm"' in sql
        ]
        assert len(indexes) == 2
        assert all(position > extension for position in indexes)
        # Both indexes name a table, so the tables must exist first: a fresh
        # deployment runs the plan in this order and has neither table yet.
        tables = {
            name: next(
                position
                for position, sql in enumerate(statements)
                if sql.startswith(f'CREATE TABLE IF NOT EXISTS "{name}" (')
            )
            for name in ("documents", "tags")
        }
        assert tables["documents"] < indexes[0]
        assert tables["tags"] < indexes[1]
        assert (
            'CREATE INDEX IF NOT EXISTS "gin_documents_title_trgm" ON "documents" '
            'USING GIN ((LOWER("title")) gin_trgm_ops)'
        ) in joined
        assert (
            'CREATE INDEX IF NOT EXISTS "gin_tags_name_trgm" ON "tags" '
            'USING GIN ((LOWER("name")) gin_trgm_ops)'
        ) in joined

    def test_no_search_statement_names_the_schema(self, statements: tuple[str, ...]) -> None:
        search = [sql for sql in statements if "document_search" in sql or "search_lang" in sql]
        assert search
        assert all('"cms"' not in sql for sql in search)

    def test_the_projection_is_dropped_before_its_parents(self) -> None:
        assert DROP_ORDER.index("document_search") < DROP_ORDER.index("document_versions")
        assert DROP_ORDER.index("document_search") < DROP_ORDER.index("documents")


class TestNoRawSqlNode:
    """The package names no raw-SQL escape hatch.

    ``Raw``-SQL nodes embed caller-authored statement text, which is one
    injection boundary too many; this package expresses every statement
    through the typed expression layer (and, where the layer lacks a node,
    through a backend factory such as the pgroonga operators). The check is
    a text scan of the repository's Python code, so a new import or f-string
    fails here rather than in review.
    """

    def test_the_package_never_names_a_raw_sql_node(self) -> None:
        root = Path(__file__).resolve().parents[1]
        roots = [root / name for name in ("src", "tests", "scripts", "docker")]
        banned = ("Raw" + "SQL", "Raw" + "SQLPredicate")
        offenders = sorted(
            f"{path.relative_to(root)}:{number}"
            for base in roots
            if base.is_dir()
            for path in base.rglob("*.py")
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if any(token in line for token in banned)
        )
        assert offenders == []
