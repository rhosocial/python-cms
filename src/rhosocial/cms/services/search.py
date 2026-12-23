# src/rhosocial/cms/services/search.py
"""The search service: one query path shared by every surface.

The service owns the envelope, not the SQL: it turns a validated input into a
repository request, projects the ranked candidates into the V layer (headline,
freshness, citation anchor) and states what actually ran.

The vector half is injected and optional. ``provider`` embeds the query text
and ``embeddings`` runs the nearest-neighbour scan; without either one a
request for a vector-bearing mode is answered lexically with
``mode_effective=lexical`` and ``degraded=true`` -- the design's explicit
fallback, never a silent change of meaning and never an error. When both are
wired and the request is hybrid (or natural), the lexical order and the
nearest-neighbour order are fused by reciprocal rank.

The answer half is injected and optional too: ``answerer`` writes a cited
answer from the hits this service already returned. Without one a request that
asks for an answer is refused as ``unavailable``; a failing answerer is
refused as ``failed`` while the retrieved hits stay in the envelope.
"""

from __future__ import annotations

from time import perf_counter
from typing import ClassVar

from ..domain import (
    AnswerRefusal,
    SearchAnswer,
    SearchCandidate,
    SearchGranularity,
    SearchMode,
    SearchPage,
    SearchPlan,
    SearchRequest,
    SearchScope,
    SearchSort,
    SearchSuggestRequest,
    Viewer,
)
from ..domain.anchor import AnchorSelector
from ..domain.embeddings import EmbeddingRules
from ..domain.search import ReciprocalRankFusion, SearchAnswerer, SearchPlanner
from ..inputs import SearchQueryInput, SearchSuggestInput
from ..repositories import SearchRepository
from ..repositories.embeddings import EmbeddingNeighbour, EmbeddingRepository
from ..views import (
    SearchAnswerView,
    SearchHitView,
    SearchPlanView,
    SearchResultListView,
    SearchSuggestionListView,
    SearchSuggestionView,
)
from .content import Clock
from .embeddings import AsyncEmbeddingProvider

__all__ = ["SearchService"]


class SearchService:
    """Run search and completion, fuse the vector half when it is wired.

    ``provider`` and ``embeddings`` are two halves of one capability (embed the
    query, scan the vectors) and both default to absent, which is the lexical
    deployment. ``planner`` is the optional natural-language half: it turns a
    question into a lexical query, and the CMS keeps retrieval and fusion.
    ``answerer`` is the other optional half: it writes a cited answer from the
    hits this service already returned, and without it an ``answer=true``
    request keeps its explicit ``unavailable`` refusal.
    The weights are the design's: the lexical list counts 1.0 and
    the vector list 0.8, so a vector hit can reorder near-ties but not
    outvote the lexical order on its own.
    """

    RRF_K: ClassVar[int] = 60
    LEXICAL_WEIGHT: ClassVar[float] = 1.0
    VECTOR_WEIGHT: ClassVar[float] = 0.8

    def __init__(
        self,
        search: SearchRepository,
        clock: Clock,
        provider: AsyncEmbeddingProvider | None = None,
        embeddings: EmbeddingRepository | None = None,
        planner: SearchPlanner | None = None,
        answerer: SearchAnswerer | None = None,
    ) -> None:
        self._search = search
        self._clock = clock
        self._provider = provider
        self._embeddings = embeddings
        self._planner = planner
        self._answerer = answerer

    @property
    def planner(self) -> SearchPlanner | None:
        """The natural-language planner this deployment wired, if any."""
        return self._planner

    @property
    def planner_enabled(self) -> bool:
        """Whether this deployment can plan a natural-language query.

        Without a planner ``mode=natural`` is answered as a degraded lexical
        search; a surface that offers the natural-language form asks this
        before pretending the capability exists.
        """
        return self._planner is not None

    @property
    def answerer(self) -> SearchAnswerer | None:
        """The answer synthesizer this deployment wired, if any."""
        return self._answerer

    @property
    def answer_enabled(self) -> bool:
        """Whether this deployment can synthesize a cited answer."""
        return self._answerer is not None

    async def query(
        self,
        request: SearchQueryInput,
        *,
        viewer: Viewer,
    ) -> SearchResultListView:
        """Run one query and report the mode that actually ran."""
        started = perf_counter()
        text = request.q
        filters = request.filters
        plan: SearchPlan | None = None
        planned = False
        if request.mode is SearchMode.NATURAL and self._planner is not None:
            try:
                plan = await self._planner.plan(request.q)
            except Exception:  # noqa: BLE001 - a planner failure degrades, never breaks search
                plan = None
            else:
                text = plan.text
                filters = plan.filters or request.filters
                planned = plan.planned
        page = await self._search.search(
            SearchRequest(
                text=text,
                filters=filters,
                scope=request.scope,
                version_id=request.version_id,
                limit=request.limit,
                offset=request.offset,
            ),
            viewer,
        )
        fused = await self.fused(request, page, viewer)
        effective = SearchMode.LEXICAL if fused is None else SearchMode.HYBRID
        now = self._clock.now()
        selector = self.selector(request)
        hits = page.items if fused is None else fused
        items = tuple(
            SearchHitView.from_candidate(candidate, now=now, selector=selector)
            for candidate in hits
        )
        return SearchResultListView(
            items=items,
            mode=request.mode,
            mode_effective=effective,
            degraded=self.degraded(request, effective, planned=planned),
            reranked=False,
            answer=await self.synthesized(request, hits, items),
            plan=SearchPlanView.from_plan(request.q, plan) if plan is not None else None,
            truncated=page.truncated,
            took_ms=int((perf_counter() - started) * 1_000),
        )

    async def fused(
        self,
        request: SearchQueryInput,
        page: SearchPage,
        viewer: Viewer,
    ) -> tuple[SearchCandidate, ...] | None:
        """The fused order of the page, or ``None`` when no vector list ran.

        ``None`` is the lexical answer: no provider or no vector repository, a
        mode that does not ask for vectors, a non-head scope (the nearest scan
        reads head versions), an explicit non-relevance sort, or an empty
        recall. Vector-only documents are not materialised in this slice -- the
        nearest scan returns identities and the fusion reorders the hits the
        lexical half already described.
        """
        if request.filters.sort is not SearchSort.RELEVANCE:
            return None
        neighbours = await self.recall(request, viewer)
        if not neighbours:
            return None
        ranked = ReciprocalRankFusion.fuse(
            (
                tuple(str(candidate.document.version_id) for candidate in page.items),
                tuple(str(neighbour.version_id) for neighbour in neighbours),
            ),
            k=self.RRF_K,
            weights=(self.LEXICAL_WEIGHT, self.VECTOR_WEIGHT),
        )
        by_version = {str(candidate.document.version_id): candidate for candidate in page.items}
        distance = {str(neighbour.version_id): neighbour.distance for neighbour in neighbours}
        fused: list[SearchCandidate] = []
        for entry in ranked:
            candidate = by_version.get(entry.key)
            if candidate is None:
                continue
            fused.append(
                candidate.model_copy(
                    update={
                        "score": entry.score,
                        "vector": self.similarity(distance.get(entry.key)),
                    }
                )
            )
        return tuple(fused)

    async def recall(
        self,
        request: SearchQueryInput,
        viewer: Viewer,
    ) -> tuple[EmbeddingNeighbour, ...]:
        """The nearest versions of the query, or empty when the vector half is off.

        A provider failure is a degradation, never a request failure: the
        design keeps lexical working when embeddings do not.
        """
        provider = self._provider
        embeddings = self._embeddings
        if provider is None or embeddings is None:
            return ()
        if request.mode not in (SearchMode.HYBRID, SearchMode.NATURAL):
            return ()
        if request.scope is not SearchScope.HEAD:
            return ()
        try:
            vectors = await provider.embed((request.q,))
        except Exception:  # a provider failure degrades; it never fails the search
            return ()
        if not vectors:
            return ()
        try:
            EmbeddingRules.check(vectors[0], model=provider.model, dims=provider.dims)
        except ValueError:
            return ()
        return await embeddings.nearest(vectors[0], viewer=viewer)

    @classmethod
    def degraded(
        cls, request: SearchQueryInput, effective: SearchMode, *, planned: bool = False
    ) -> bool:
        """Whether what ran is narrower than what the caller asked for.

        A natural-language request that a planner turned into a lexical query
        is not degraded: the mode it asked for was served by planning, and the
        retrieval half is the CMS's own. Without a planner (or after one
        failed) the same request falls back to the raw text and is degraded.
        """
        return request.granularity is not SearchGranularity.DOCUMENT or (
            request.mode is not effective and not planned
        )

    @staticmethod
    def similarity(distance: float | None) -> float | None:
        """Cosine distance as the bounded similarity the envelope carries."""
        if distance is None:
            return None
        return max(0.0, min(1.0, 1.0 - distance))

    async def suggest(
        self,
        request: SearchSuggestInput,
        *,
        viewer: Viewer,
    ) -> SearchSuggestionListView:
        """Complete a prefix over the vocabulary the caller may see."""
        suggestions = await self._search.suggest(
            SearchSuggestRequest(
                prefix=request.q,
                kinds=request.kinds,
                limit=request.limit,
            ),
            viewer,
        )
        return SearchSuggestionListView(
            items=tuple(SearchSuggestionView.from_suggestion(item) for item in suggestions),
            truncated=len(suggestions) >= request.limit,
        )

    @classmethod
    def selector(cls, request: SearchQueryInput) -> AnchorSelector:
        """The anchor selector matching the scope the request asked for."""
        if request.scope is SearchScope.VERSION and request.version_id is not None:
            return AnchorSelector.version(request.version_id)
        if request.scope is SearchScope.PUBLISHED:
            return AnchorSelector.published()
        return AnchorSelector.head()

    async def synthesized(
        self,
        request: SearchQueryInput,
        hits: tuple[SearchCandidate, ...],
        items: tuple[SearchHitView, ...],
    ) -> SearchAnswerView | None:
        """The answer half of the envelope: one cited answer when one was asked.

        Without an answerer the request keeps its explicit capability answer
        (``refused``, ``unavailable``). With one, a failure is a refusal that
        keeps the retrieved hits: ``failed`` is an outcome of the answer,
        never of the search.
        """
        if not request.answer:
            return None
        if self._answerer is None:
            return SearchAnswerView(
                text="",
                refused=True,
                refusal=AnswerRefusal.UNAVAILABLE.value,
            )
        try:
            answer = await self._answerer.answer(request.q, hits)
        except Exception:  # noqa: BLE001 - an answerer failure never fails the search
            answer = SearchAnswer.refuse(AnswerRefusal.FAILED)
        return SearchAnswerView.from_answer(answer, items)
