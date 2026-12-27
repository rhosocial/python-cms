# tests/test_search_hybrid.py
"""The hybrid search slice: RRF, the nearest-neighbour statement, the degrade path.

Nothing here needs a database or a network. The fusion is a pure value object
exercised directly; the nearest statement is asserted on its SQL text and bound
parameters (the audience predicate is inside it and every caller value is a
bind); the in-memory vector repository is the second implementation of the same
port; and the service is driven through the same action the MCP surface calls,
with and without the two injected vector halves.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

import pytest
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect
from support import Blocks, Documents, Identifiers, Times

from rhosocial.cms.controllers import DocumentsController
from rhosocial.cms.domain import (
    DocumentStatus,
    DocumentVersion,
    SearchFilters,
    SearchMode,
    SearchScope,
    SearchSort,
    Viewer,
    Visibility,
)
from rhosocial.cms.domain.embeddings import (
    EmbeddingPart,
    EmbeddingRules,
    EmbeddingVector,
)
from rhosocial.cms.domain.search import ReciprocalRankFusion
from rhosocial.cms.inputs import SearchQueryInput, SearchSuggestInput
from rhosocial.cms.repositories import (
    DocumentDetail,
    InMemoryCollectionRepository,
    InMemoryDocumentRepository,
    InMemorySearchRepository,
    InMemorySiteRouteRepository,
    InMemoryTagRepository,
)
from rhosocial.cms.repositories.embeddings import (
    EmbeddingQuery,
    EmbeddingRecord,
    EmbeddingStatement,
    EmbeddingTarget,
    InMemoryEmbeddingRepository,
)
from rhosocial.cms.services import (
    Clock,
    DocumentService,
    FixedClock,
    SearchService,
    SiteRouteService,
    TagService,
)
from rhosocial.cms.site import SiteConfig

VIEWER = Viewer(subject="bob", groups=frozenset({"editors"}))
OWNER = Viewer(subject="author")
QUERY_VECTOR = EmbeddingVector(model="fixed", dims=2, values=(1.0, 0.0))


class Fixtures:
    """Deterministic aggregates for the hybrid tests."""

    @staticmethod
    def detail(
        *,
        document_id: UUID = Identifiers.DOCUMENT,
        version_id: UUID = Identifiers.VERSION_1,
        title: str = "Multilingual Gallery",
        body: str = "English opens the gallery.",
        visibility: Visibility | None = None,
        status: DocumentStatus = DocumentStatus.DRAFT,
        updated_at: datetime = Times.START,
        locale: str = "en",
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
            blocks=Blocks.single(body),
            created_by="author",
            created_at=updated_at,
        )
        return DocumentDetail(document=document, head=version)

    @staticmethod
    def record(
        *,
        document_id: UUID = Identifiers.DOCUMENT,
        version_id: UUID = Identifiers.VERSION_1,
        part: EmbeddingPart = EmbeddingPart.TITLE,
        model: str = "fixed",
        values: tuple[float, ...] = (1.0, 0.0),
        content: str = "text",
    ) -> EmbeddingRecord:
        return EmbeddingRecord(
            target=EmbeddingTarget(
                document_id=document_id,
                version_id=version_id,
                part=part,
                model=model,
                dims=len(values),
                content_hash=EmbeddingRules.digest(content),
            ),
            vector=EmbeddingVector(model=model, dims=len(values), values=values),
            created_at=Times.START,
        )


class FixedProvider:
    """A provider that always embeds to one vector and counts its calls."""

    model = "fixed"
    dims = 2
    version = "test"

    def __init__(self, values: tuple[float, ...] = (1.0, 0.0)) -> None:
        self.values = values
        self.calls = 0

    async def embed(self, texts: tuple[str, ...]) -> tuple[EmbeddingVector, ...]:
        self.calls += 1
        return tuple(
            EmbeddingVector(model=self.model, dims=self.dims, values=self.values) for _ in texts
        )


class FailingProvider:
    """A provider whose backend is down: every call raises."""

    model = "fixed"
    dims = 2
    version = "test"

    async def embed(self, texts: tuple[str, ...]) -> tuple[EmbeddingVector, ...]:
        raise RuntimeError("provider down")


class LyingProvider:
    """A provider that returns another width than the one it declares."""

    model = "fixed"
    dims = 2
    version = "test"

    async def embed(self, texts: tuple[str, ...]) -> tuple[EmbeddingVector, ...]:
        return tuple(
            EmbeddingVector(model="fixed", dims=4, values=(1.0, 0.0, 0.0, 0.0)) for _ in texts
        )


class TestReciprocalRankFusion:
    """The rank fusion: order, weights, ties, duplicates and empty lists."""

    def test_one_list_keeps_its_order(self) -> None:
        fused = ReciprocalRankFusion.fuse((("b", "a", "c"),))
        assert [entry.key for entry in fused] == ["b", "a", "c"]

    def test_the_score_is_the_reciprocal_rank(self) -> None:
        fused = ReciprocalRankFusion.fuse((("a",), ("a",)), k=60, weights=(1.0, 0.8))
        assert fused[0].score == pytest.approx(1.0 / 61 + 0.8 / 61)

    def test_a_short_second_list_can_overtake_the_lexical_head(self) -> None:
        fused = ReciprocalRankFusion.fuse((("a", "b"), ("b",)), weights=(1.0, 0.8))
        assert [entry.key for entry in fused] == ["b", "a"]

    def test_an_equal_score_prefers_the_lexical_list(self) -> None:
        fused = ReciprocalRankFusion.fuse((("a", "b"), ("b", "a")))
        assert [entry.key for entry in fused] == ["a", "b"]

    def test_a_weight_shifts_the_order(self) -> None:
        fused = ReciprocalRankFusion.fuse((("a", "b"), ("b", "a")), weights=(0.1, 1.0))
        assert [entry.key for entry in fused] == ["b", "a"]

    def test_a_duplicate_counts_once_at_its_first_position(self) -> None:
        fused = ReciprocalRankFusion.fuse((("a", "a", "b"),))
        assert [entry.key for entry in fused] == ["a", "b"]
        assert fused[1].score == pytest.approx(1.0 / 63)

    @pytest.mark.parametrize(
        ("lists", "expected"),
        [
            ((), ()),
            (((), ()), ()),
            (((), ("a",)), ("a",)),
            ((("a",), ()), ("a",)),
        ],
    )
    def test_empty_lists_are_safe(
        self,
        lists: tuple[tuple[str, ...], ...],
        expected: tuple[str, ...],
    ) -> None:
        fused = ReciprocalRankFusion.fuse(lists)
        assert tuple(entry.key for entry in fused) == expected

    def test_the_order_is_deterministic(self) -> None:
        lists = (("a", "b", "c"), ("c", "a"))
        assert ReciprocalRankFusion.fuse(lists) == ReciprocalRankFusion.fuse(lists)

    def test_keys_are_stringified(self) -> None:
        fused = ReciprocalRankFusion.fuse(((Identifiers.VERSION_1,),))
        assert fused[0].key == str(Identifiers.VERSION_1)

    def test_a_weight_per_list_is_enforced(self) -> None:
        with pytest.raises(ValueError):
            ReciprocalRankFusion.fuse((("a",),), weights=(1.0, 0.8))

    def test_a_negative_k_is_refused(self) -> None:
        with pytest.raises(ValueError):
            ReciprocalRankFusion.fuse((("a",),), k=-1)


class TestNearestStatement:
    """The ANN statement: pgvector operator, binds and audience inside."""

    def statement(self, *, limit: int = 5) -> EmbeddingStatement:
        return EmbeddingQuery.nearest(
            QUERY_VECTOR,
            viewer=VIEWER,
            dialect=PostgresDialect((17, 0, 0)),
            limit=limit,
        )

    def test_the_statement_orders_by_cosine_distance(self) -> None:
        statement = self.statement()
        assert '"e"."embedding" <=> %s::VECTOR' in statement.sql
        assert 'ORDER BY "e"."embedding" <=> %s::VECTOR' in statement.sql
        assert "LIMIT %s" in statement.sql

    def test_the_query_vector_is_bound_not_interpolated(self) -> None:
        statement = self.statement()
        assert QUERY_VECTOR.to_text() not in statement.sql
        assert QUERY_VECTOR.to_text() in statement.params

    def test_the_model_and_the_width_filter_the_scan(self) -> None:
        statement = self.statement()
        assert '"e"."model" = %s' in statement.sql
        assert '"e"."dims" = %s' in statement.sql
        assert "fixed" in statement.params
        assert QUERY_VECTOR.dims in statement.params

    def test_the_parts_are_bound(self) -> None:
        statement = EmbeddingQuery.nearest(
            QUERY_VECTOR,
            viewer=VIEWER,
            dialect=PostgresDialect((17, 0, 0)),
            parts=(EmbeddingPart.BODY,),
        )
        assert '"e"."part" = ANY (%s::SMALLINT[])' in statement.sql
        assert [int(EmbeddingPart.BODY)] in statement.params

    def test_the_audience_predicate_is_inside_the_statement(self) -> None:
        statement = self.statement()
        assert '"d"."created_by" = %s' in statement.sql
        assert '"d"."visibility" ->> %s' in statement.sql
        assert "public" in statement.params
        assert "JSONB_ARRAY_ELEMENTS_TEXT" in statement.sql
        assert statement.sql.index('"d"."created_by"') < statement.sql.index("ORDER BY")
        assert statement.sql.index('"d"."created_by"') < statement.sql.index("LIMIT")

    def test_the_caller_identity_is_bound_not_interpolated(self) -> None:
        statement = self.statement()
        assert "bob" not in statement.sql
        assert "editors" not in statement.sql
        assert "bob" in statement.params
        assert ["editors"] in statement.params

    def test_the_head_join_is_the_scope(self) -> None:
        assert '"d"."head_version_id" = "e"."version_id"' in self.statement().sql

    def test_the_soft_delete_is_excluded(self) -> None:
        assert '"d"."deleted_at" IS NULL' in self.statement().sql

    def test_every_placeholder_has_its_bind(self) -> None:
        statement = self.statement()
        assert statement.sql.count("%s") == len(statement.params)


class TestInMemoryNearest:
    """The fake applies the same keys as the SQL: identity, audience, closest."""

    async def test_versions_are_ordered_by_cosine_distance(self) -> None:
        repository = InMemoryEmbeddingRepository()
        await repository.store(Fixtures.record(version_id=Identifiers.VERSION_1, values=(1.0, 0.0)))
        await repository.store(Fixtures.record(version_id=Identifiers.VERSION_2, values=(0.0, 1.0)))
        nearest = await repository.nearest(QUERY_VECTOR, viewer=VIEWER)
        assert [item.version_id for item in nearest] == [
            Identifiers.VERSION_1,
            Identifiers.VERSION_2,
        ]
        assert nearest[0].distance == pytest.approx(0.0)
        assert nearest[1].distance == pytest.approx(1.0)

    async def test_a_version_keeps_its_closest_part(self) -> None:
        repository = InMemoryEmbeddingRepository()
        await repository.store(
            Fixtures.record(
                version_id=Identifiers.VERSION_1,
                part=EmbeddingPart.TITLE,
                values=(1.0, 0.0),
                content="title",
            )
        )
        await repository.store(
            Fixtures.record(
                version_id=Identifiers.VERSION_1,
                part=EmbeddingPart.BODY,
                values=(0.0, 1.0),
                content="body",
            )
        )
        nearest = await repository.nearest(QUERY_VECTOR, viewer=VIEWER)
        assert len(nearest) == 1
        assert nearest[0].distance == pytest.approx(0.0)

    async def test_another_model_or_width_is_not_compared(self) -> None:
        repository = InMemoryEmbeddingRepository()
        await repository.store(Fixtures.record(model="other"))
        await repository.store(Fixtures.record(values=(1.0, 0.0, 0.0, 0.0), content="wide"))
        assert await repository.nearest(QUERY_VECTOR, viewer=VIEWER) == ()

    async def test_a_part_outside_the_request_is_not_compared(self) -> None:
        repository = InMemoryEmbeddingRepository()
        await repository.store(Fixtures.record(part=EmbeddingPart.BLOCK))
        nearest = await repository.nearest(
            QUERY_VECTOR, viewer=VIEWER, parts=(EmbeddingPart.TITLE,)
        )
        assert nearest == ()

    async def test_the_limit_bounds_the_recall(self) -> None:
        repository = InMemoryEmbeddingRepository()
        await repository.store(Fixtures.record(version_id=Identifiers.VERSION_1))
        await repository.store(Fixtures.record(version_id=Identifiers.VERSION_2))
        assert len(await repository.nearest(QUERY_VECTOR, viewer=VIEWER, limit=1)) == 1

    async def test_an_invisible_version_is_not_recalled(self) -> None:
        document = Documents.draft(
            visibility=Visibility(),
            head_version_id=Identifiers.VERSION_1,
            revision=1,
        )
        repository = InMemoryEmbeddingRepository([document])
        await repository.store(Fixtures.record(document_id=document.id))
        assert await repository.nearest(QUERY_VECTOR, viewer=VIEWER) == ()
        assert len(await repository.nearest(QUERY_VECTOR, viewer=OWNER)) == 1


class TestHybridService:
    """The service reports what ran and fuses only when the vector half is wired."""

    @staticmethod
    def service(
        *details: DocumentDetail,
        provider: object = None,
        embeddings: InMemoryEmbeddingRepository | None = None,
    ) -> SearchService:
        return SearchService(
            InMemorySearchRepository(list(details)),
            FixedClock(Times.EDIT_4),
            provider,  # type: ignore[arg-type]
            embeddings,
        )

    async def test_without_a_provider_hybrid_degrades_to_lexical(self) -> None:
        service = self.service(Fixtures.detail())
        view = await service.query(SearchQueryInput(q="gallery"), viewer=VIEWER)
        assert view.mode is SearchMode.HYBRID
        assert view.mode_effective is SearchMode.LEXICAL
        assert view.degraded is True

    async def test_a_provider_without_a_vector_repository_degrades(self) -> None:
        service = self.service(Fixtures.detail(), provider=FixedProvider())
        view = await service.query(SearchQueryInput(q="gallery"), viewer=VIEWER)
        assert view.mode_effective is SearchMode.LEXICAL
        assert view.degraded is True

    async def test_a_hybrid_request_fuses_the_two_orders(self) -> None:
        older = Fixtures.detail(updated_at=Times.EDIT_3)
        newer = Fixtures.detail(
            document_id=Identifiers.OTHER_DOCUMENT,
            version_id=Identifiers.VERSION_2,
            title="Gallery two",
            updated_at=Times.START,
        )
        embeddings = InMemoryEmbeddingRepository()
        await embeddings.store(
            Fixtures.record(
                document_id=Identifiers.OTHER_DOCUMENT,
                version_id=Identifiers.VERSION_2,
            )
        )
        service = self.service(
            older,
            newer,
            provider=FixedProvider(),
            embeddings=embeddings,
        )
        view = await service.query(SearchQueryInput(q="gallery"), viewer=VIEWER)
        assert view.mode_effective is SearchMode.HYBRID
        assert view.degraded is False
        # The lexical order is the more recently updated document first; the
        # only vector entry is the other one, and its short-list rank lifts it.
        assert [item.document_id for item in view.items] == [
            Identifiers.OTHER_DOCUMENT,
            Identifiers.DOCUMENT,
        ]

    async def test_a_fused_hit_carries_its_vector_signal(self) -> None:
        detail = Fixtures.detail()
        embeddings = InMemoryEmbeddingRepository()
        await embeddings.store(Fixtures.record())
        service = self.service(detail, provider=FixedProvider(), embeddings=embeddings)
        view = await service.query(SearchQueryInput(q="gallery"), viewer=VIEWER)
        assert view.items[0].signals.vector == pytest.approx(1.0)

    async def test_a_failing_provider_degrades_without_raising(self) -> None:
        service = self.service(
            Fixtures.detail(),
            provider=FailingProvider(),
            embeddings=InMemoryEmbeddingRepository(),
        )
        view = await service.query(SearchQueryInput(q="gallery"), viewer=VIEWER)
        assert view.mode_effective is SearchMode.LEXICAL
        assert view.degraded is True

    async def test_a_wrong_width_provider_degrades(self) -> None:
        service = self.service(
            Fixtures.detail(),
            provider=LyingProvider(),
            embeddings=InMemoryEmbeddingRepository(),
        )
        view = await service.query(SearchQueryInput(q="gallery"), viewer=VIEWER)
        assert view.mode_effective is SearchMode.LEXICAL

    async def test_an_empty_vector_list_keeps_the_lexical_order(self) -> None:
        service = self.service(
            Fixtures.detail(),
            provider=FixedProvider(),
            embeddings=InMemoryEmbeddingRepository(),
        )
        view = await service.query(SearchQueryInput(q="gallery"), viewer=VIEWER)
        assert view.mode_effective is SearchMode.LEXICAL
        assert view.degraded is True

    async def test_a_lexical_request_never_calls_the_provider(self) -> None:
        provider = FixedProvider()
        service = self.service(
            Fixtures.detail(),
            provider=provider,
            embeddings=InMemoryEmbeddingRepository(),
        )
        await service.query(SearchQueryInput(q="gallery", mode=SearchMode.LEXICAL), viewer=VIEWER)
        assert provider.calls == 0

    async def test_a_natural_request_reports_the_hybrid_that_ran(self) -> None:
        embeddings = InMemoryEmbeddingRepository()
        await embeddings.store(Fixtures.record())
        service = self.service(
            Fixtures.detail(),
            provider=FixedProvider(),
            embeddings=embeddings,
        )
        view = await service.query(
            SearchQueryInput(q="gallery", mode=SearchMode.NATURAL), viewer=VIEWER
        )
        assert view.mode is SearchMode.NATURAL
        assert view.mode_effective is SearchMode.HYBRID
        assert view.degraded is True

    async def test_a_non_head_scope_is_not_vector_recalled(self) -> None:
        embeddings = InMemoryEmbeddingRepository()
        await embeddings.store(Fixtures.record())
        service = self.service(
            Fixtures.detail(),
            provider=FixedProvider(),
            embeddings=embeddings,
        )
        view = await service.query(
            SearchQueryInput(
                q="gallery",
                scope=SearchScope.VERSION,
                version_id=Identifiers.VERSION_1,
            ),
            viewer=VIEWER,
        )
        assert view.mode_effective is SearchMode.LEXICAL

    async def test_a_recent_sort_is_not_fused(self) -> None:
        embeddings = InMemoryEmbeddingRepository()
        await embeddings.store(Fixtures.record())
        service = self.service(
            Fixtures.detail(),
            provider=FixedProvider(),
            embeddings=embeddings,
        )
        view = await service.query(
            SearchQueryInput(
                q="gallery",
                filters=SearchFilters(sort=SearchSort.RECENT),
            ),
            viewer=VIEWER,
        )
        assert view.mode_effective is SearchMode.LEXICAL


class TestSuggestTool:
    """The completion action is declared once and bound to MCP only."""

    @staticmethod
    def controller(search: SearchService | None = None) -> DocumentsController:
        documents = InMemoryDocumentRepository()
        clock = Clock()
        tags = InMemoryTagRepository()
        tag_service = TagService(tags, documents, clock)
        return DocumentsController(
            DocumentService(
                documents,
                InMemoryCollectionRepository(),
                clock,
                tag_service,
            ),
            SiteConfig(base_url="http://testserver", title="Test CMS"),
            tag_service,
            search or SearchService(InMemorySearchRepository(), clock),
            SiteRouteService(InMemorySiteRouteRepository(), documents, clock),
        )

    def test_the_suggest_spec_is_an_mcp_tool(self) -> None:
        spec = next(spec for spec in self.controller().actions if spec.id == "search.suggest")
        assert spec.mcp is not None
        assert spec.mcp.tool == "cms_search_suggest"
        assert spec.mcp.read_only_hint is True
        assert spec.rest is None
        assert spec.surfaces == frozenset({"mcp"})
        assert spec.scopes == frozenset({"cms.documents:read"})
        assert spec.input is SearchSuggestInput

    async def test_the_tool_answers_with_bounded_suggestions(self) -> None:
        from rhosocial.agentplane.context import ActionContext
        from rhosocial.agentplane.security.base import Principal
        from rhosocial.agentplane.surfaces.async_ import abare_surface

        search = SearchService(
            InMemorySearchRepository([Fixtures.detail()]),
            Clock(),
        )
        controller = self.controller(search)
        view = await controller.run(
            "search.suggest",
            ActionContext(
                identity=Principal(
                    subject="bob",
                    scopes=frozenset({"cms.documents:read"}),
                ),
                input=SearchSuggestInput(q="multi"),
            ),
            surface=abare_surface(),
        )
        assert [item.label for item in view.items] == ["Multilingual Gallery"]
