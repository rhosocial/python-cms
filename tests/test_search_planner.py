# tests/test_search_planner.py
"""The natural-language planning port: a planner refines the query, never the access.

No database and no model: a recording planner and a recording repository show
what the service actually asks for, and what it reports when planning is
absent or fails.
"""

from __future__ import annotations

from rhosocial.cms.domain import SearchMode, Viewer
from rhosocial.cms.domain.search import SearchPlan
from rhosocial.cms.inputs import SearchQueryInput
from rhosocial.cms.repositories import InMemorySearchRepository
from rhosocial.cms.services import Clock, SearchService

VIEWER = Viewer(subject="reader")


class RecordingPlanner:
    """A planner that keeps the questions and returns one fixed plan."""

    def __init__(self, text: str = "planned query", *, fails: bool = False) -> None:
        self.text = text
        self.fails = fails
        self.questions: list[str] = []

    async def plan(self, question: str) -> SearchPlan:
        self.questions.append(question)
        if self.fails:
            raise RuntimeError("the planner is down")
        return SearchPlan(text=self.text)


class RecordingRepository(InMemorySearchRepository):
    """The in-memory port, keeping every request the service sent."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[object] = []

    async def search(self, request, viewer):  # type: ignore[override]
        self.requests.append(request)
        return await super().search(request, viewer)


def input_of(q: str = "which formula proves it") -> SearchQueryInput:
    return SearchQueryInput(q=q, mode=SearchMode.NATURAL)


class TestPlanning:
    async def test_a_planner_refines_the_query_and_is_not_degraded(self) -> None:
        repository = RecordingRepository()
        planner = RecordingPlanner(text="galois solvable")
        service = SearchService(repository, Clock(), planner=planner)

        view = await service.query(input_of(), viewer=VIEWER)

        assert planner.questions == ["which formula proves it"]
        assert repository.requests[0].text == "galois solvable"  # type: ignore[attr-defined]
        assert view.degraded is False

    async def test_without_a_planner_the_raw_question_runs_and_is_degraded(self) -> None:
        repository = RecordingRepository()
        service = SearchService(repository, Clock())

        view = await service.query(input_of(), viewer=VIEWER)

        assert repository.requests[0].text == "which formula proves it"  # type: ignore[attr-defined]
        assert view.degraded is True

    async def test_a_failing_planner_falls_back_to_the_question(self) -> None:
        repository = RecordingRepository()
        planner = RecordingPlanner(fails=True)
        service = SearchService(repository, Clock(), planner=planner)

        view = await service.query(input_of(), viewer=VIEWER)

        assert planner.questions == ["which formula proves it"]
        assert repository.requests[0].text == "which formula proves it"  # type: ignore[attr-defined]
        assert view.degraded is True

    async def test_a_lexical_request_never_calls_the_planner(self) -> None:
        repository = RecordingRepository()
        planner = RecordingPlanner()
        service = SearchService(repository, Clock(), planner=planner)

        await service.query(
            SearchQueryInput(q="plain words", mode=SearchMode.LEXICAL), viewer=VIEWER
        )

        assert planner.questions == []
