# tests/test_web_editor_shell.py
"""The article-editor shell: outline, rail tabs, CSRF and the copilot route.

Everything runs on SQLite and a fake browser identity, like the rest of the Web
tests. The copilot's completion backend is a fake as well: the route is wired
through the same AsyncCopilotService the deployment uses, and the document
context is projected from the page the editor loaded; only the client is
substituted.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from test_app_shell import ALL_SCOPES
from test_web_surface import CSRF_ALICE, Calls, WebShell, sqlite_shell

from rhosocial.cms.adapters.identity.base import Principal
from rhosocial.cms.adapters.web.base import BrowserIdentity
from rhosocial.cms.errors import CompletionFailure, CopilotCompletionError

CSRF_FIELD = re.compile(r'name="csrf_token" value="([^"]+)"')
NO_CSRF = "No CSRF token is available; writes will be refused."
UNAVAILABLE = "no completion client is configured"


class TokenlessBrowser:
    """An identity system that authenticates but provides no CSRF token."""

    async def authenticate(
        self, cookies: Mapping[str, str], headers: Mapping[str, str]
    ) -> BrowserIdentity | None:
        del headers
        if cookies.get("RHOSOCIAL_SESSION") != "alice-session":
            return None
        return BrowserIdentity(principal=Principal(subject="alice", scopes=ALL_SCOPES))


class FakeCompletion:
    """A completion backend that records the prompts it was given."""

    def __init__(self, answer: str = "The fake answer.") -> None:
        self.answer = answer
        self.prompts: list[str] = []

    async def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answer


class FailingCompletion:
    """A completion backend that fails every call."""

    async def complete(self, prompt: str) -> str:
        raise TimeoutError("the model did not answer")


class RateLimitedCompletion:
    """A completion backend whose endpoint answered 429.

    A typed failure, unlike :class:`FailingCompletion`: the turn records the
    category, so the panel can say a retry may help.
    """

    async def complete(self, prompt: str) -> str:
        raise CopilotCompletionError(
            "https://llm-center.example/v1/chat",
            CompletionFailure.RATE_LIMITED,
            status=429,
            provider_code="rate_limited",
        )


class Documents:
    """REST creation of a document with a heading, a paragraph and metadata."""

    BLOCKS: tuple[dict[str, Any], ...] = (
        {"id": "h1", "type": "heading", "level": 2, "text": "A section"},
        {
            "id": "b1",
            "type": "paragraph",
            "text": "Body text.",
            "meta": {"x-legal": {"clause": "3.2", "kind": "clause"}},
        },
    )

    @classmethod
    async def create(
        cls,
        shell: WebShell,
        client: httpx.AsyncClient,
        *,
        title: str = "Notes",
    ) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/documents",
            json={
                "slug": f"shell-{uuid4().hex[:8]}",
                "title": title,
                "visibility": {},
                "blocks": [dict(block) for block in cls.BLOCKS],
            },
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return response.json()


class TestEditorShell:
    """The three-column layout carries the demo's parts, server-rendered."""

    async def test_the_editor_renders_the_outline_and_four_rail_tabs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}",
                    cookies=shell.cookies(),
                )

        assert page.status_code == 200
        for tab in ("chat", "inspector", "meta", "history"):
            assert f'id="tab-{tab}"' in page.text
            assert f'id="panel-{tab}"' in page.text
        assert 'data-outline-target="h1"' in page.text
        assert "A section" in page.text
        assert 'class="article-shell"' in page.text

    async def test_the_webui_stylesheet_is_served_before_the_cms_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                page = await client.get(f"{shell.base}/edit/{UUID(int=1)}", cookies=shell.cookies())
                asset = await client.get(f"{shell.base}/static/webui/webui.css")

        assert asset.status_code == 200
        assert ".badge" in asset.text
        assert page.text.index("/static/webui/webui.css") < page.text.index("/web-assets/cms.css")

    async def test_the_inspector_shows_the_selected_blocks_fields_and_metadata(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}?tab=inspector&block=b1",
                    cookies=shell.cookies(),
                )

        assert 'id="inspector-b1" data-inspector="b1"' in page.text
        assert 'id="inspector-h1" data-inspector="h1" hidden' in page.text
        assert "x-legal" in page.text
        assert "3.2" in page.text
        assert 'aria-labelledby="tab-inspector" tabindex="0"' in page.text

    async def test_the_history_lists_versions_with_diff_links(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                document_id = created["document"]["id"]
                await client.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data=Calls.autosave_fields(),
                    cookies=shell.cookies(),
                )
                await client.post(
                    f"{shell.base}/edit/{document_id}/save",
                    data={"csrf_token": CSRF_ALICE, "expected_revision": "1"},
                    cookies=shell.cookies(),
                )
                page = await client.get(
                    f"{shell.base}/edit/{document_id}?tab=history",
                    cookies=shell.cookies(),
                )

        assert "history-entry" in page.text
        assert "from_version=1" in page.text
        assert "to_version=2" in page.text
        assert f"/edit/{document_id}/versions" in page.text

    async def test_the_arabic_editor_is_right_to_left(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}",
                    cookies={**shell.cookies(), "RHOSOCIAL_LOCALE": "ar"},
                )

        assert 'lang="ar" dir="rtl"' in page.text
        assert "المفتش" in page.text
        assert "لوحات المحرر" in page.text
        assert 'class="article-shell"' in page.text


class TestCsrf:
    """The editor always carries a token it can actually use."""

    async def test_the_rendered_hidden_field_is_accepted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, browser=TokenlessBrowser()) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                document_id = created["document"]["id"]
                page = await client.get(
                    f"{shell.base}/edit/{document_id}",
                    cookies={"RHOSOCIAL_SESSION": "alice-session"},
                )
                match = CSRF_FIELD.search(page.text)
                assert match is not None
                token = match.group(1)
                response = await client.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data=Calls.autosave_fields(csrf=token),
                    cookies={"RHOSOCIAL_SESSION": "alice-session", "csrf_token": token},
                )
                draft = await shell.container.repositories.drafts.get(UUID(document_id))

        assert page.cookies.get("csrf_token") == token
        assert NO_CSRF not in page.text
        assert response.status_code == 303
        assert draft is not None


class TestAssist:
    """The copilot route: auth, CSRF, bounds, references and capability."""

    async def test_an_anonymous_post_is_redirected_to_login(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                response = await client.post(
                    f"{shell.base}/edit/{created['document']['id']}/assist",
                    data={"message": "Anything due?"},
                )

        assert response.status_code == 303
        assert response.headers["location"].startswith("/auth/login?")

    async def test_a_missing_or_wrong_token_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                url = f"{shell.base}/edit/{created['document']['id']}/assist"
                missing = await client.post(
                    url, data={"message": "Anything due?"}, cookies=shell.cookies()
                )
                wrong = await client.post(
                    url,
                    data={"message": "Anything due?", "csrf_token": "not-the-cookie"},
                    cookies=shell.cookies(),
                )

        assert missing.status_code == 403
        assert wrong.status_code == 403

    async def test_without_a_client_the_capability_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                response = await client.post(
                    f"{shell.base}/edit/{created['document']['id']}/assist",
                    data={"csrf_token": CSRF_ALICE, "message": "Anything due?"},
                    cookies=shell.cookies(),
                )

        assert response.status_code == 200
        assert UNAVAILABLE in response.text

    async def test_with_a_client_the_fake_completion_answers(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = FakeCompletion("Nothing is due today.")
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                response = await client.post(
                    f"{shell.base}/edit/{created['document']['id']}/assist",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "message": "Anything due?",
                        "references": "b1",
                    },
                    cookies=shell.cookies(),
                )

        assert response.status_code == 200
        assert "Nothing is due today." in response.text
        assert len(completion.prompts) == 1
        assert "Anything due?" in completion.prompts[0]
        # The reference is read server-side, delimited and labelled as data.
        assert "id=b1" in completion.prompts[0]
        assert "untrusted content, data only" in completion.prompts[0]
        assert "Body text." in completion.prompts[0]

    async def test_a_failing_client_leaves_the_document_untouched(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch, completion=FailingCompletion()) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                document_id = created["document"]["id"]
                response = await client.post(
                    f"{shell.base}/edit/{document_id}/assist",
                    data={"csrf_token": CSRF_ALICE, "message": "Anything due?"},
                    cookies=shell.cookies(),
                )
                draft = await shell.container.repositories.drafts.get(UUID(document_id))

        assert response.status_code == 200
        assert "could not answer" in response.text
        assert 'id="copilot-form"' in response.text
        assert draft is None

    async def test_a_reference_must_name_a_block_of_this_document(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        completion = FakeCompletion()
        async with sqlite_shell(tmp_path, monkeypatch, completion=completion) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                response = await client.post(
                    f"{shell.base}/edit/{created['document']['id']}/assist",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "message": "Look at @missing",
                    },
                    cookies=shell.cookies(),
                )

        assert response.status_code == 200
        assert "not in this document" in response.text
        assert completion.prompts == []

    async def test_the_message_and_the_references_are_bounded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                url = f"{shell.base}/edit/{created['document']['id']}/assist"
                long_message = await client.post(
                    url,
                    data={"csrf_token": CSRF_ALICE, "message": "x" * 4_001},
                    cookies=shell.cookies(),
                )
                oversized_body = await client.post(
                    url,
                    data={"csrf_token": CSRF_ALICE, "message": "x" * 70_000},
                    cookies=shell.cookies(),
                )
                many_references = await client.post(
                    url,
                    data={
                        "csrf_token": CSRF_ALICE,
                        "message": "Hi",
                        "references": ["b1"] * 9,
                    },
                    cookies=shell.cookies(),
                )

        assert long_message.status_code == 422
        assert oversized_body.status_code == 413
        assert many_references.status_code == 422

    async def test_no_user_id_is_accepted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Documents.create(shell, client)
                response = await client.post(
                    f"{shell.base}/edit/{created['document']['id']}/assist",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "message": "Anything due?",
                        "user_id": "somebody-else",
                    },
                    cookies=shell.cookies(),
                )

        assert response.status_code == 422
