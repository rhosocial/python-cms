# tests/test_search_intent.py
"""Query understanding: a typed intent compiles into typed filters, never SQL.

No database and no model. An in-memory label lookup stands in for the tag and
collection vocabularies, and every assertion is about the typed result:
resolved ids, issues carrying candidate labels, and the assumptions that
record a filled default.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest
from pydantic import ValidationError

from rhosocial.cms.domain.documents import DocumentStatus, Locale
from rhosocial.cms.domain.search import (
    BlockKind,
    FilterCompilation,
    FilterIssue,
    FilterIssueReason,
    FilterSlot,
    LabelCandidate,
    LocaleLabels,
    SearchFilters,
    SearchGranularity,
    SearchIntent,
    SearchIntentCompiler,
    SearchScope,
)

ALGEBRA = UUID(int=1)
ALGEBRA_TWO = UUID(int=2)
ANALYSIS = UUID(int=3)
HANDBOOK = UUID(int=4)

START = datetime(2026, 1, 1, tzinfo=UTC)
END = datetime(2026, 2, 1, tzinfo=UTC)


class MemoryLabels:
    """A bounded in-memory label lookup: exact matches first, then prefixes."""

    LIMIT = 20

    def __init__(self, rows: dict[str, UUID]) -> None:
        self.rows = rows
        self.asked: list[str] = []

    def resolve(self, label: str) -> tuple[LabelCandidate, ...]:
        self.asked.append(label)
        folded = label.casefold()
        exact = [
            LabelCandidate(id=identifier, label=name)
            for name, identifier in self.rows.items()
            if name.casefold() == folded
        ]
        prefix = [
            LabelCandidate(id=identifier, label=name)
            for name, identifier in self.rows.items()
            if name.casefold().startswith(folded) and name.casefold() != folded
        ]
        return tuple((exact + prefix)[: self.LIMIT])


class Vocabulary:
    """Fresh in-memory stand-ins for the tag and collection tables."""

    @classmethod
    def tags(cls) -> MemoryLabels:
        return MemoryLabels({"algebra": ALGEBRA, "algebra-2": ALGEBRA_TWO, "analysis": ANALYSIS})

    @classmethod
    def collections(cls) -> MemoryLabels:
        return MemoryLabels({"Handbook": HANDBOOK})


class Compilation:
    """Runs the compiler against a fresh vocabulary."""

    @classmethod
    def of(
        cls,
        intent: SearchIntent,
        *,
        tags: MemoryLabels | None = None,
        collections: MemoryLabels | None = None,
    ) -> FilterCompilation:
        return SearchIntentCompiler.compile(
            intent,
            tags=tags if tags is not None else Vocabulary.tags(),
            collections=collections if collections is not None else Vocabulary.collections(),
        )


class TestIntentBounds:
    def test_keywords_are_required_and_bounded(self) -> None:
        assert SearchIntent(keywords="gallery").keywords == "gallery"
        assert SearchIntent(keywords="x" * SearchIntent.MAX_KEYWORDS).keywords
        with pytest.raises(ValidationError):
            SearchIntent(keywords="")
        with pytest.raises(ValidationError):
            SearchIntent(keywords="x" * (SearchIntent.MAX_KEYWORDS + 1))

    def test_keywords_collapse_whitespace(self) -> None:
        assert SearchIntent(keywords="  Abel \n Ruffini ").keywords == "Abel Ruffini"

    def test_blank_keywords_are_refused(self) -> None:
        with pytest.raises(ValidationError):
            SearchIntent(keywords="   ")

    def test_label_tuples_are_bounded_stripped_and_ordered(self) -> None:
        labels = ("tag",) * SearchIntent.MAX_LABELS
        assert SearchIntent(keywords="k", tag_labels=labels).tag_labels == labels
        with pytest.raises(ValidationError):
            SearchIntent(keywords="k", tag_labels=("tag",) * (SearchIntent.MAX_LABELS + 1))
        assert SearchIntent(keywords="k", tag_labels=(" a ", "", " b ")).tag_labels == ("a", "b")

    def test_extra_fields_are_forbidden_so_identity_cannot_be_an_input(self) -> None:
        with pytest.raises(ValidationError):
            SearchIntent(keywords="k", user_id="someone")

    def test_naive_times_are_refused_in_the_model(self) -> None:
        with pytest.raises(ValidationError):
            SearchIntent(keywords="k", updated_after=datetime(2026, 1, 1))

    def test_documented_defaults(self) -> None:
        intent = SearchIntent(keywords="k")
        assert intent.locale_labels == ()
        assert intent.block_types == ()
        assert intent.scope is SearchScope.HEAD
        assert intent.granularity is SearchGranularity.DOCUMENT
        assert intent.wants_answer is True


class TestIntentVocabulary:
    def test_block_types_accept_only_the_closed_enum(self) -> None:
        intent = SearchIntent(keywords="k", block_types=("table", "code"))
        assert intent.block_types == (BlockKind.TABLE, BlockKind.CODE)
        with pytest.raises(ValidationError):
            SearchIntent(keywords="k", block_types=("sql",))

    def test_status_accepts_only_document_statuses(self) -> None:
        intent = SearchIntent(keywords="k", status=("published",))
        assert intent.status == (DocumentStatus.PUBLISHED,)
        with pytest.raises(ValidationError):
            SearchIntent(keywords="k", status=("deleted",))


class TestLocaleLabels:
    def test_a_tag_is_canonicalised_and_a_name_maps_to_its_subtag(self) -> None:
        assert LocaleLabels.resolve("zh_tw") == Locale("zh-TW")
        assert LocaleLabels.resolve("French") == Locale("fr")
        assert LocaleLabels.resolve("中文") == Locale("zh")

    def test_an_unparseable_label_resolves_to_nothing(self) -> None:
        assert LocaleLabels.resolve("nonsense") is None
        assert LocaleLabels.resolve("  ") is None

    def test_suggestions_are_bounded_prefixes(self) -> None:
        suggestions = LocaleLabels.suggest("fr")
        assert "french" in suggestions
        assert len(suggestions) <= LocaleLabels.LIMIT
        assert LocaleLabels.suggest("") == ()


class TestCompilation:
    def test_a_clean_intent_compiles_to_typed_filters(self) -> None:
        intent = SearchIntent(
            keywords="abel",
            locale_labels=("French", "zh-cn"),
            collection_labels=("handbook",),
            tag_labels=("algebra",),
            block_types=("table",),
            status=("published",),
            updated_after=START,
            updated_before=END,
        )
        compilation = Compilation.of(intent)
        assert compilation.ready is True
        assert compilation.issues == ()
        filters = compilation.filters
        assert isinstance(filters, SearchFilters)
        assert filters.locales == (Locale("fr"), Locale("zh-CN"))
        assert filters.collection_ids == (HANDBOOK,)
        assert filters.tag_ids == (ALGEBRA,)
        assert filters.block_types == (BlockKind.TABLE,)
        assert filters.status == (DocumentStatus.PUBLISHED,)
        assert filters.updated_after == START
        assert filters.updated_before == END

    def test_locale_labels_are_canonicalised_by_locale(self) -> None:
        compilation = Compilation.of(SearchIntent(keywords="k", locale_labels=("FR", "zh_cn")))
        assert compilation.filters is not None
        assert compilation.filters.locales == (Locale("fr"), Locale("zh-CN"))

    def test_an_unknown_locale_is_unknown_with_suggestions(self) -> None:
        compilation = Compilation.of(SearchIntent(keywords="k", locale_labels=("Fren",)))
        assert compilation.ready is False
        assert compilation.filters is None
        issue = compilation.issues[0]
        assert issue.slot is FilterSlot.LOCALE
        assert issue.reason is FilterIssueReason.UNKNOWN
        assert "french" in issue.candidates

    def test_duplicate_labels_resolve_once_in_order(self) -> None:
        compilation = Compilation.of(
            SearchIntent(keywords="k", tag_labels=("Algebra", "analysis", "algebra"))
        )
        assert compilation.filters is not None
        assert compilation.filters.tag_ids == (ALGEBRA, ANALYSIS)

    def test_an_exact_tag_wins_over_its_prefixes(self) -> None:
        compilation = Compilation.of(SearchIntent(keywords="k", tag_labels=("algebra",)))
        assert compilation.filters is not None
        assert compilation.filters.tag_ids == (ALGEBRA,)

    def test_one_prefix_candidate_is_unknown_with_the_suggestion(self) -> None:
        compilation = Compilation.of(SearchIntent(keywords="k", tag_labels=("analy",)))
        issue = compilation.issues[0]
        assert issue.reason is FilterIssueReason.UNKNOWN
        assert issue.candidates == ("analysis",)

    def test_several_candidates_are_ambiguous(self) -> None:
        compilation = Compilation.of(SearchIntent(keywords="k", tag_labels=("alge",)))
        issue = compilation.issues[0]
        assert issue.reason is FilterIssueReason.AMBIGUOUS
        assert issue.candidates == ("algebra", "algebra-2")

    def test_an_unknown_tag_has_no_candidates(self) -> None:
        compilation = Compilation.of(SearchIntent(keywords="k", tag_labels=("zzz",)))
        issue = compilation.issues[0]
        assert issue.reason is FilterIssueReason.UNKNOWN
        assert issue.candidates == ()

    def test_collection_labels_use_their_own_vocabulary(self) -> None:
        compilation = Compilation.of(SearchIntent(keywords="k", collection_labels=("handbook",)))
        assert compilation.filters is not None
        assert compilation.filters.collection_ids == (HANDBOOK,)

    def test_a_tag_label_is_not_a_collection(self) -> None:
        compilation = Compilation.of(SearchIntent(keywords="k", collection_labels=("algebra",)))
        issue = compilation.issues[0]
        assert issue.slot is FilterSlot.COLLECTION
        assert issue.reason is FilterIssueReason.UNKNOWN

    def test_the_ports_are_the_only_lookup(self) -> None:
        tags = Vocabulary.tags()
        Compilation.of(SearchIntent(keywords="k", tag_labels=("algebra", "nope")), tags=tags)
        assert tags.asked == ["algebra", "nope"]

    def test_an_inverted_window_is_a_conflict_not_an_exception(self) -> None:
        compilation = Compilation.of(
            SearchIntent(keywords="k", updated_after=END, updated_before=START)
        )
        assert compilation.ready is False
        assert compilation.filters is None
        issue = compilation.issues[0]
        assert issue.slot is FilterSlot.TIME
        assert issue.reason is FilterIssueReason.CONFLICTS

    def test_an_equal_window_is_not_a_conflict(self) -> None:
        compilation = Compilation.of(
            SearchIntent(keywords="k", updated_after=START, updated_before=START)
        )
        assert compilation.ready is True


class TestAssumptions:
    def test_defaults_are_recorded(self) -> None:
        compilation = Compilation.of(SearchIntent(keywords="k"))
        assert compilation.assumptions == (
            SearchIntentCompiler.ASSUME_LOCALE_ALL,
            SearchIntentCompiler.ASSUME_SCOPE_HEAD,
            SearchIntentCompiler.ASSUME_LIMIT_20,
        )

    def test_explicit_values_are_not_assumed(self) -> None:
        compilation = Compilation.of(
            SearchIntent(keywords="k", locale_labels=("fr",), scope=SearchScope.PUBLISHED)
        )
        assert SearchIntentCompiler.ASSUME_LOCALE_ALL not in compilation.assumptions
        assert SearchIntentCompiler.ASSUME_SCOPE_HEAD not in compilation.assumptions
        assert SearchIntentCompiler.ASSUME_LIMIT_20 in compilation.assumptions


class TestReadiness:
    def test_ready_is_exactly_the_presence_of_filters(self) -> None:
        ready = Compilation.of(SearchIntent(keywords="k"))
        blocked = Compilation.of(SearchIntent(keywords="k", tag_labels=("zzz",)))
        assert ready.ready is True and ready.filters is not None
        assert blocked.ready is False and blocked.filters is None

    def test_filters_and_a_blocking_issue_cannot_coexist(self) -> None:
        with pytest.raises(ValidationError):
            FilterCompilation(
                filters=SearchFilters(),
                issues=(FilterIssue.of(FilterSlot.TAG, FilterIssueReason.UNKNOWN),),
            )

    def test_a_blocked_compilation_needs_an_issue(self) -> None:
        with pytest.raises(ValidationError):
            FilterCompilation(filters=None)

    def test_an_unsupported_issue_does_not_block(self) -> None:
        issue = FilterIssue.of(FilterSlot.STATUS, FilterIssueReason.UNSUPPORTED)
        compilation = FilterCompilation(filters=SearchFilters(), issues=(issue,))
        assert compilation.ready is True


class TestNoSql:
    def test_the_intent_has_exactly_the_documented_fields(self) -> None:
        assert set(SearchIntent.model_fields) == {
            "keywords",
            "locale_labels",
            "collection_labels",
            "tag_labels",
            "block_types",
            "status",
            "updated_after",
            "updated_before",
            "scope",
            "granularity",
            "wants_answer",
        }

    def test_the_compilation_has_exactly_the_documented_fields(self) -> None:
        assert set(FilterCompilation.model_fields) == {"filters", "issues", "assumptions"}

    def test_a_hostile_keyword_never_reaches_the_filters(self) -> None:
        hostile = "x'; DROP TABLE documents; --"
        compilation = Compilation.of(SearchIntent(keywords=hostile))
        filters = compilation.filters
        assert filters is not None
        assert hostile not in filters.model_dump_json()
        assert "documents" not in filters.model_dump_json()

    def test_issue_messages_are_keys_not_prose(self) -> None:
        issue = FilterIssue.of(FilterSlot.TAG, FilterIssueReason.UNKNOWN)
        assert issue.message == "search.filter.tag.unknown"
        with pytest.raises(ValidationError):
            FilterIssue(slot="tag", reason="unknown", message="Tag not found")

    def test_an_assumption_is_a_key_not_prose(self) -> None:
        with pytest.raises(ValidationError):
            FilterCompilation(
                filters=SearchFilters(),
                assumptions=("the time window is the last 30 days",),
            )
