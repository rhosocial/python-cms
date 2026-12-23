# tests/test_web_search.py
"""The Web search console: rendering, filters, paging, escaping and audience.

No PostgreSQL and no browser: the page runs over the in-memory search
repository through the same ``SearchService`` the MCP action uses, and the
session cookie is the fake identity every Web shell test already uses. What is
asserted is the adapter's own work -- typed parameters, escaped headlines, the
empty and degraded wording, the pager -- plus the one property that must never
regress: a reader only ever sees what the server's audience predicate admits.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from support import Blocks, Documents, Times
from test_app_shell import Environments, NoopStorage, memory_repositories
from test_web_surface import FakeBrowser, WebShell

from rhosocial.cms import i18n
from rhosocial.cms.adapters.web.base import WebLinks
from rhosocial.cms.adapters.web.pages import SearchAnswerBlock
from rhosocial.cms.domain import (
    BlockList,
    DocumentStatus,
    DocumentVersion,
    TableBlock,
    Tag,
    Visibility,
)
from rhosocial.cms.i18n import SUPPORTED_LOCALES, translations
from rhosocial.cms.repositories import (
    DocumentDetail,
    InMemorySearchRepository,
    InMemoryTagRepository,
)
from rhosocial.cms.views import CitationView, SearchAnswerView

#: Stable identities of the fixture corpus.
IDS = {
    "english": UUID("018f4a1e-0000-7000-8000-00000000a001"),
    "french": UUID("018f4a1e-0000-7000-8000-00000000a003"),
    "tagged": UUID("018f4a1e-0000-7000-8000-00000000a005"),
    "private": UUID("018f4a1e-0000-7000-8000-00000000a007"),
    "public": UUID("018f4a1e-0000-7000-8000-00000000a009"),
}
VERSIONS = {
    "english": UUID("018f4a1e-0000-7000-8000-00000000b001"),
    "french": UUID("018f4a1e-0000-7000-8000-00000000b003"),
    "tagged": UUID("018f4a1e-0000-7000-8000-00000000b005"),
    "private": UUID("018f4a1e-0000-7000-8000-00000000b007"),
    "public": UUID("018f4a1e-0000-7000-8000-00000000b009"),
}
COLLECTION = UUID("018f4a1e-0000-7000-8000-00000000c001")
ALGEBRA = Tag(
    id=UUID("018f4a1e-0000-7000-8000-00000000d001"),
    name="algebra",
    created_by="author",
    created_at=Times.START,
)
ALGEBRA_TWO = Tag(
    id=UUID("018f4a1e-0000-7000-8000-00000000d002"),
    name="algebra-2",
    created_by="author",
    created_at=Times.START,
)


class Corpus:
    """Document aggregates the in-memory search repository serves."""

    @staticmethod
    def detail(
        name: str,
        *,
        title: str,
        body: str = "English opens the gallery.",
        locale: str = "en",
        status: DocumentStatus = DocumentStatus.DRAFT,
        visibility: Visibility | None = None,
        collection_id: UUID | None = None,
        created_by: str = "author",
        updated_at: datetime = Times.START,
        blocks: BlockList | None = None,
        document_id: UUID | None = None,
        version_id: UUID | None = None,
    ) -> DocumentDetail:
        identity = document_id or IDS[name]
        head_id = version_id or VERSIONS[name]
        document = Documents.draft(
            document_id=identity,
            locale=locale,
            slug=f"article-{name}",
            title=title,
            visibility=(visibility if visibility is not None else Visibility(audience="public")),
            head_version_id=head_id,
            revision=1,
            updated_at=updated_at,
        ).model_copy(
            update={
                "status": status,
                "collection_id": collection_id,
                "created_by": created_by,
                "updated_by": created_by,
            }
        )
        version = DocumentVersion(
            id=head_id,
            document_id=identity,
            version_no=1,
            title=title,
            blocks=blocks if blocks is not None else Blocks.single(body),
            created_by=created_by,
            created_at=updated_at,
        )
        return DocumentDetail(document=document, head=version)

    @staticmethod
    def three() -> tuple[DocumentDetail, ...]:
        """One English draft, one French published, one with a table block."""
        table = BlockList(root=(TableBlock(id="t1", header=("Gallery",), rows=(("cell",),)),))
        return (
            Corpus.detail(
                "english",
                title="English gallery",
                body="A plain gallery paragraph.",
                collection_id=COLLECTION,
            ),
            Corpus.detail(
                "french",
                title="Galerie fran莽aise",
                body="Une gallery en fran莽ais.",
                locale="fr",
                status=DocumentStatus.PUBLISHED,
            ),
            Corpus.detail(
                "tagged",
                title="Table gallery",
                status=DocumentStatus.PUBLISHED,
                blocks=table,
            ),
        )


class PlannerCompletion:
    """A completion backend returning one scripted search-intent reply."""

    def __init__(self, reply: str | Exception) -> None:
        self.reply = reply
        self.prompts: list[str] = []

    async def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class AnswerCompletion:
    """A completion that plans a query and answers a question from one client.

    A deployment wires the same completion client into the planner and the
    answerer, so the double routes on the prompt's own words instead of on
    call order: the answer prompt is the one that demands grounding.
    """

    PLAN = json.dumps({"keywords": "gallery"})
    ANSWER = json.dumps({"answer": "The gallery opens [1].", "citations": [1]})

    def __init__(self, answer: str | None = None, plan: str | None = None) -> None:
        self.answer = answer if answer is not None else self.ANSWER
        self.plan = plan if plan is not None else self.PLAN
        self.prompts: list[str] = []

    async def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answer if self.answering(prompt) else self.plan

    @staticmethod
    def answering(prompt: str) -> bool:
        """Whether this prompt is the answerer's, not the planner's."""
        return "Answer only from the excerpts" in prompt

    @property
    def answer_prompts(self) -> list[str]:
        """Every prompt the answerer received."""
        return [prompt for prompt in self.prompts if self.answering(prompt)]


@asynccontextmanager
async def search_shell(
    tmp_path: Path,
    details: Sequence[DocumentDetail] = (),
    *,
    tag_ids: Mapping[UUID, tuple[UUID, ...]] | None = None,
    tag_rows: Sequence[Tag] = (ALGEBRA,),
    completion: Any = None,
) -> AsyncIterator[WebShell]:
    """A Web shell whose search service reads the given corpus in memory."""
    tags = InMemoryTagRepository(tag_rows)
    search = InMemorySearchRepository(
        details,
        tag_ids=tag_ids or {},
        tags=tuple((tag.id, tag.name) for tag in tag_rows),
    )
    repositories = replace(memory_repositories(), tags=tags, search=search)
    settings = Environments.settings(tmp_path, CMS_ENABLE_WEB="1")
    yield WebShell(
        settings,
        storage=NoopStorage(),
        browser=FakeBrowser(),
        repositories=repositories,
        completion=completion,
    )


class Page:
    """Requests and extractions shared by the console tests."""

    @staticmethod
    async def get(
        shell: WebShell,
        client: httpx.AsyncClient,
        params: Mapping[str, str] | None = None,
        *,
        subject: str = "alice",
    ) -> httpx.Response:
        return await client.get(
            f"{shell.base}/search",
            params=dict(params or {}),
            cookies=shell.cookies(subject),
        )

    @staticmethod
    def href(response: httpx.Response, relation: str) -> str | None:
        """The unescaped href of the pager link carrying ``rel``."""
        match = re.search(rf'rel="{relation}" href="([^"]+)"', response.text)
        return html.unescape(match.group(1)) if match else None

    @staticmethod
    def hits(response: httpx.Response) -> int:
        return response.text.count('class="cms-search-hit"')

    @staticmethod
    def section(response: httpx.Response, name: str) -> str:
        """The first ``<section class="name">`` element, markup included."""
        match = re.search(rf'<section class="{re.escape(name)}".*?</section>', response.text, re.S)
        return match.group(0) if match else ""


class TestConsolePage:
    """The page renders, the natural-language slot is honest, modes degrade."""

    async def test_an_anonymous_visit_is_redirected_to_login(self, tmp_path: Path) -> None:
        async with search_shell(tmp_path) as shell:
            async with shell.client() as client:
                response = await client.get(f"{shell.base}/search")

        assert response.status_code == 303
        assert "next=%2Fsearch" in response.headers["location"]

    async def test_the_form_renders_without_a_planner(self, tmp_path: Path) -> None:
        async with search_shell(tmp_path) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client)

        assert response.status_code == 200
        assert 'name="q"' in response.text
        assert 'name="mode"' in response.text
        assert 'name="block_type"' in response.text
        assert "Natural-language search is not enabled in this deployment." in response.text
        assert 'value="natural"' not in response.text

    async def test_natural_mode_without_a_planner_runs_nothing(self, tmp_path: Path) -> None:
        async with search_shell(tmp_path, Corpus.three()) as shell:
            async with shell.client() as client:
                response = await Page.get(
                    shell,
                    client,
                    {"q": "gallery in french please", "mode": "natural"},
                )

        assert response.status_code == 200
        assert "Natural-language search is not enabled in this deployment." in response.text
        assert 'class="cms-search-results"' not in response.text

    async def test_hybrid_without_vectors_is_explicitly_lexical(self, tmp_path: Path) -> None:
        async with search_shell(tmp_path, Corpus.three()) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, {"q": "gallery", "mode": "hybrid"})

        assert response.status_code == 200
        assert "Vector search is not available here; these results are lexical." in response.text


class TestNaturalLanguage:
    """The natural-language form exists exactly when a planner is wired."""

    async def test_the_form_is_enabled_with_a_planner(self, tmp_path: Path) -> None:
        completion = PlannerCompletion(json.dumps({"keywords": "gallery"}))
        async with search_shell(tmp_path, completion=completion) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client)

        assert response.status_code == 200
        assert 'value="natural"' in response.text
        assert "Natural-language search is not enabled in this deployment." not in response.text

    async def test_a_natural_query_shows_the_compiled_plan(self, tmp_path: Path) -> None:
        reply = json.dumps(
            {
                "keywords": "gallery",
                "locale_labels": ["fr"],
                "tag_labels": ["algebra"],
                "status": ["published"],
            }
        )
        completion = PlannerCompletion(reply)
        async with search_shell(
            tmp_path,
            Corpus.three(),
            tag_ids={IDS["french"]: (ALGEBRA.id,)},
            completion=completion,
        ) as shell:
            async with shell.client() as client:
                response = await Page.get(
                    shell,
                    client,
                    {"q": "the French published gallery tagged algebra", "mode": "natural"},
                )

        assert response.status_code == 200
        assert "How the question was understood" in response.text
        assert "Search text: gallery" in response.text
        assert "Assumptions" in response.text
        assert "First 20 results" in response.text
        assert "Filters that did not resolve" not in response.text
        assert "Galerie fran莽aise" in response.text
        assert "English gallery" not in response.text

    async def test_an_ambiguous_tag_shows_its_candidates(self, tmp_path: Path) -> None:
        completion = PlannerCompletion(json.dumps({"keywords": "gallery", "tag_labels": ["alge"]}))
        async with search_shell(
            tmp_path,
            Corpus.three(),
            tag_rows=(ALGEBRA, ALGEBRA_TWO),
            completion=completion,
        ) as shell:
            async with shell.client() as client:
                response = await Page.get(
                    shell, client, {"q": "gallery tagged alge", "mode": "natural"}
                )

        assert response.status_code == 200
        assert "Filters that did not resolve" in response.text
        assert "Candidates: algebra, algebra-2" in response.text
        # The unstructured half still runs on the planned keywords.
        assert "English gallery" in response.text

    async def test_a_failing_planner_degrades_to_lexical(self, tmp_path: Path) -> None:
        completion = PlannerCompletion(TimeoutError("the model is down"))
        async with search_shell(tmp_path, Corpus.three(), completion=completion) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, {"q": "gallery", "mode": "natural"})

        assert response.status_code == 200
        assert "The question could not be fully understood" in response.text
        assert "English gallery" in response.text

    async def test_another_subjects_private_document_never_appears(self, tmp_path: Path) -> None:
        private = Corpus.detail(
            "private",
            title="Alice private gallery",
            visibility=Visibility(audience="private"),
            created_by="alice",
        )
        public = Corpus.detail(
            "public",
            title="Public gallery",
            visibility=Visibility(audience="public"),
            created_by="alice",
        )
        completion = PlannerCompletion(json.dumps({"keywords": "gallery"}))
        async with search_shell(tmp_path, (private, public), completion=completion) as shell:
            async with shell.client() as client:
                owner = await Page.get(
                    shell, client, {"q": "gallery", "mode": "natural"}, subject="alice"
                )
                other = await Page.get(
                    shell, client, {"q": "gallery", "mode": "natural"}, subject="bob"
                )

        assert "Alice private gallery" in owner.text
        assert "Alice private gallery" not in other.text
        assert "Public gallery" in other.text
        assert all("Alice private gallery" not in prompt for prompt in completion.prompts)


class TestAnswer:
    """The answer half: asked for explicitly, rendered with grounded citations."""

    async def test_the_checkbox_belongs_to_the_natural_form(self, tmp_path: Path) -> None:
        async with search_shell(tmp_path, completion=AnswerCompletion()) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client)

        assert response.status_code == 200
        assert 'name="answer"' in response.text
        assert "Generate an answer" in response.text

    async def test_without_the_checkbox_no_answer_is_requested(self, tmp_path: Path) -> None:
        completion = AnswerCompletion()
        async with search_shell(tmp_path, Corpus.three(), completion=completion) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, {"q": "gallery", "mode": "natural"})

        assert response.status_code == 200
        assert completion.answer_prompts == []
        assert 'class="cms-search-answer"' not in response.text

    async def test_a_checked_answer_renders_its_citation_as_a_link(self, tmp_path: Path) -> None:
        detail = Corpus.detail(
            "english",
            title="English gallery",
            body="English opens the gallery.",
        )
        completion = AnswerCompletion()
        async with search_shell(tmp_path, (detail,), completion=completion) as shell:
            async with shell.client() as client:
                response = await Page.get(
                    shell,
                    client,
                    {"q": "gallery", "mode": "natural", "answer": "true"},
                )

        assert response.status_code == 200
        assert completion.answer_prompts
        block = Page.section(response, "cms-search-answer")
        assert "The gallery opens [1]." in block
        assert '<li class="cms-search-answer-citation" value="1">' in block
        assert f'<a href="/documents/{IDS["english"]}">English gallery</a>' in block

    async def test_a_refusal_shows_its_wording_and_no_empty_answer(self, tmp_path: Path) -> None:
        completion = AnswerCompletion(
            json.dumps({"answer": "", "citations": [], "refusal": "the excerpts do not say"})
        )
        async with search_shell(tmp_path, Corpus.three(), completion=completion) as shell:
            async with shell.client() as client:
                response = await Page.get(
                    shell,
                    client,
                    {"q": "gallery", "mode": "natural", "answer": "true"},
                )

        block = Page.section(response, "cms-search-answer")
        assert "The sources do not support a confident answer." in block
        assert 'class="cms-search-answer-text"' not in block

    async def test_no_hits_refuse_with_the_no_results_wording(self, tmp_path: Path) -> None:
        completion = AnswerCompletion(plan=json.dumps({"keywords": "absentword"}))
        async with search_shell(tmp_path, Corpus.three(), completion=completion) as shell:
            async with shell.client() as client:
                response = await Page.get(
                    shell,
                    client,
                    {"q": "absentword", "mode": "natural", "answer": "true"},
                )

        block = Page.section(response, "cms-search-answer")
        assert "No documents matched, so no answer was written." in block
        assert 'class="cms-search-answer-text"' not in block
        assert completion.answer_prompts == []

    async def test_the_answer_text_is_escaped(self, tmp_path: Path) -> None:
        detail = Corpus.detail("english", title="English gallery", body="English gallery.")
        completion = AnswerCompletion(
            json.dumps(
                {
                    "answer": "<script>alert('x')</script> opens [1].",
                    "citations": [1],
                }
            )
        )
        async with search_shell(tmp_path, (detail,), completion=completion) as shell:
            async with shell.client() as client:
                response = await Page.get(
                    shell,
                    client,
                    {"q": "gallery", "mode": "natural", "answer": "true"},
                )

        assert "<script>alert" not in response.text
        assert "&lt;script&gt;" in response.text
        assert "[1]" in Page.section(response, "cms-search-answer")

    def test_a_citation_that_is_not_on_the_page_keeps_its_title_only(self) -> None:
        answer = SearchAnswerView(
            text="Elsewhere [9].",
            citations=(
                CitationView(
                    marker=9,
                    document_id=UUID(int=909),
                    version_id=UUID(int=910),
                    title="Elsewhere",
                    snippet="",
                    anchor="cms://document/018f4a1e-0000-7000-8000-00000000a0ff/versions/head",
                ),
            ),
        )

        block = SearchAnswerBlock.of(answer, (), WebLinks(), i18n.language(None, None))

        assert block.citations[0].title == "Elsewhere"
        assert block.citations[0].href is None

    def test_assumptions_are_carried_to_the_card(self) -> None:
        answer = SearchAnswerView(text="A gallery [1].", assumed=("scope defaults to head",))

        block = SearchAnswerBlock.of(answer, (), WebLinks(), i18n.language(None, None))

        assert block.assumed == ("scope defaults to head",)

    @pytest.mark.parametrize(
        ("refusal", "wording"),
        (
            ("no_results", "No documents matched, so no answer was written."),
            ("low_confidence", "The sources do not support a confident answer."),
            ("budget", "The answer budget was used up before an answer was written."),
            ("unavailable", "Answer generation is not enabled in this deployment."),
            ("failed", "The answer could not be generated; the results below are unchanged."),
        ),
    )
    def test_every_refusal_reason_has_its_wording(self, refusal: str, wording: str) -> None:
        message = SearchAnswerBlock.message_of(i18n.language(None, None), refusal)

        assert message == wording


class TestHits:
    """A hit carries its facets; a headline stays text except its markers."""

    async def test_a_hit_renders_its_facets(self, tmp_path: Path) -> None:
        detail = Corpus.detail(
            "english",
            title="Multilingual Gallery",
            body="English opens the gallery.",
            status=DocumentStatus.PUBLISHED,
        )
        async with search_shell(tmp_path, (detail,)) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, {"q": "gallery"})

        assert response.status_code == 200
        assert "Multilingual Gallery" in response.text
        assert f"/documents/{IDS['english']}" in response.text
        assert f"/edit/{IDS['english']}/versions" in response.text
        assert "<mark>gallery</mark>" in response.text
        assert '<span class="cms-chip">en</span>' in response.text
        assert '<span class="cms-chip">Published</span>' in response.text
        assert "Score" in response.text

    async def test_a_headline_is_escaped_apart_from_its_markers(self, tmp_path: Path) -> None:
        detail = Corpus.detail(
            "english",
            title="A gallery",
            body="<script>alert('gallery')</script>",
        )
        async with search_shell(tmp_path, (detail,)) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, {"q": "gallery"})

        assert "<script>" not in response.text
        assert "&lt;script&gt;" in response.text
        assert "<mark>gallery</mark>" in response.text

    async def test_a_forged_marker_stays_text(self, tmp_path: Path) -> None:
        detail = Corpus.detail(
            "english",
            title="A gallery",
            body="<mark><script>alert(1)</script></mark> gallery",
        )
        async with search_shell(tmp_path, (detail,)) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, {"q": "gallery"})

        assert "<mark><script>" not in response.text
        assert "&lt;mark&gt;" in response.text

    async def test_an_empty_result_keeps_its_own_wording(self, tmp_path: Path) -> None:
        async with search_shell(tmp_path, Corpus.three()) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, {"q": "absentword"})

        assert response.status_code == 200
        assert "No documents matched." in response.text
        assert Page.hits(response) == 0


class TestFilters:
    """Every filter narrows through the same service, never in the adapter."""

    async def test_a_locale_filter_selects_one_language(self, tmp_path: Path) -> None:
        async with search_shell(tmp_path, Corpus.three()) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, {"q": "gallery", "locale": "fr"})

        assert "Galerie fran莽aise" in response.text
        assert "English gallery" not in response.text
        assert "Table gallery" not in response.text

    async def test_a_status_filter_selects_one_state(self, tmp_path: Path) -> None:
        async with search_shell(tmp_path, Corpus.three()) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, {"q": "gallery", "status": "published"})

        assert "Galerie fran莽aise" in response.text
        assert "Table gallery" in response.text
        assert "English gallery" not in response.text

    async def test_a_tag_filter_resolves_the_name(self, tmp_path: Path) -> None:
        async with search_shell(
            tmp_path,
            Corpus.three(),
            tag_ids={IDS["french"]: (ALGEBRA.id,)},
        ) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, {"q": "gallery", "tag": "algebra"})

        assert "Galerie fran莽aise" in response.text
        assert "English gallery" not in response.text
        assert "Table gallery" not in response.text

    async def test_an_unknown_tag_name_is_reported_on_the_page(self, tmp_path: Path) -> None:
        async with search_shell(tmp_path, Corpus.three()) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, {"q": "gallery", "tag": "missing"})

        assert response.status_code == 200
        assert "No tag is named missing." in response.text
        assert 'class="cms-search-results"' not in response.text

    async def test_a_collection_filter_selects_one_collection(self, tmp_path: Path) -> None:
        async with search_shell(tmp_path, Corpus.three()) as shell:
            async with shell.client() as client:
                response = await Page.get(
                    shell,
                    client,
                    {"q": "gallery", "collection": str(COLLECTION)},
                )

        assert "English gallery" in response.text
        assert "Galerie fran莽aise" not in response.text
        assert "Table gallery" not in response.text

    async def test_a_block_type_filter_selects_one_kind(self, tmp_path: Path) -> None:
        async with search_shell(tmp_path, Corpus.three()) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, {"q": "gallery", "block_type": "table"})

        assert "Table gallery" in response.text
        assert "English gallery" not in response.text
        assert "Galerie fran莽aise" not in response.text


class TestInvalidParameters:
    """An out-of-vocabulary value is a readable 422 page, never a 500."""

    CASES = (
        {"q": "a"},
        {"q": "gallery", "mode": "bogus"},
        {"q": "gallery", "mode": "vector"},
        {"q": "gallery", "answer": "true"},
        {"q": "gallery", "collection": "not-a-uuid"},
        {"q": "gallery", "locale": "not a tag"},
        {"q": "gallery", "status": "bogus"},
        {"q": "gallery", "block_type": "bogus"},
        {"q": "gallery", "sort": "bogus"},
        {"q": "gallery", "limit": "0"},
        {"q": "gallery", "cursor": "garbage"},
    )

    @pytest.mark.parametrize("params", CASES)
    async def test_a_bad_value_is_a_readable_page(
        self, tmp_path: Path, params: dict[str, str]
    ) -> None:
        async with search_shell(tmp_path, Corpus.three()) as shell:
            async with shell.client() as client:
                response = await Page.get(shell, client, params)

        assert response.status_code == 422
        assert "The search parameters could not be read" in response.text


class TestPagination:
    """The opaque cursor walks the ranked list forwards and backwards."""

    async def test_the_cursor_walks_to_the_next_page(self, tmp_path: Path) -> None:
        details = tuple(
            Corpus.detail(
                "english",
                document_id=UUID(f"018f4a1e-0000-7000-8000-00000000e10{index}"),
                version_id=UUID(f"018f4a1e-0000-7000-8000-00000000f10{index}"),
                title=f"Gallery {index}",
                body=f"gallery page {index}",
            )
            for index in range(3)
        )
        async with search_shell(tmp_path, details) as shell:
            async with shell.client() as client:
                first = await Page.get(shell, client, {"q": "gallery", "limit": "2"})
                next_href = Page.href(first, "next")
                assert next_href is not None
                second = await client.get(next_href, cookies=shell.cookies())

        assert Page.hits(first) == 2
        assert Page.href(first, "prev") is None
        assert Page.hits(second) == 1
        assert Page.href(second, "next") is None
        assert Page.href(second, "prev") is not None


class TestAudience:
    """The server's predicate decides, not the query text."""

    async def test_another_subjects_private_document_never_appears(self, tmp_path: Path) -> None:
        private = Corpus.detail(
            "private",
            title="Alice private gallery",
            visibility=Visibility(audience="private"),
            created_by="alice",
        )
        public = Corpus.detail(
            "public",
            title="Public gallery",
            visibility=Visibility(audience="public"),
            created_by="alice",
        )
        async with search_shell(tmp_path, (private, public)) as shell:
            async with shell.client() as client:
                owner = await Page.get(shell, client, {"q": "gallery"}, subject="alice")
                other = await Page.get(shell, client, {"q": "gallery"}, subject="bob")

        assert "Alice private gallery" in owner.text
        assert "Alice private gallery" not in other.text
        assert "Public gallery" in other.text


class TestCatalogues:
    """Every shipped interface language carries the console's strings."""

    KEYS = (
        "web.search.title",
        "web.search.query",
        "web.search.empty",
        "web.search.natural_unavailable",
        "web.search.tag_unknown",
        "web.status.published",
        "web.search.answer_generate",
        "web.search.answer_title",
        "web.search.answer_citations",
        "web.search.answer_assumptions",
        "web.search.answer_refused_no_results",
        "web.search.answer_refused_low_confidence",
        "web.search.answer_refused_budget",
        "web.search.answer_refused_unavailable",
        "web.search.answer_refused_failed",
    )

    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    def test_every_language_translates_the_console(self, locale: str) -> None:
        catalogue = translations("web", locale)
        for key in self.KEYS:
            text = catalogue.gettext(key)
            assert text, (locale, key)
            assert text != key, (locale, key)
