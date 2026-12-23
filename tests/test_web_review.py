# tests/test_web_review.py
"""The Web review/sharing slice, on SQLite and a fake browser identity.

Covers the version timeline and block diff, restore-as-new-version, suggestion
accept/reject (including the stale refusal), the sharing form, and the draft
preview. No PostgreSQL, no Keycloak, no browser -- and every POST is exercised
without its CSRF token.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from test_web_surface import CSRF_ALICE, WebShell, sqlite_shell

from rhosocial.cms.domain import DiffKind, DocumentEditor, SuggestionStatus


class ReviewCalls:
    """Requests and form payloads shared by the review tests."""

    @staticmethod
    async def create(
        shell: WebShell,
        client: httpx.AsyncClient,
        *,
        blocks: list[dict[str, Any]] | None = None,
        visibility: dict[str, Any] | None = None,
        title: str = "Notes",
    ) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/documents",
            json={
                "slug": f"doc-{uuid4().hex[:8]}",
                "title": title,
                "visibility": visibility or {},
                "blocks": (
                    blocks
                    if blocks is not None
                    else [{"id": "b1", "type": "paragraph", "text": "Body."}]
                ),
            },
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return response.json()

    @staticmethod
    def rows(blocks: list[tuple[str, str]]) -> dict[str, list[str]]:
        """Repeated block fields for ``(id, text)`` paragraph pairs."""
        return {
            "block_id": [block_id for block_id, _ in blocks],
            "block_type": ["paragraph"] * len(blocks),
            "block_text": [text for _, text in blocks],
            "block_extra": ["{}"] * len(blocks),
        }

    @staticmethod
    async def autosave(
        shell: WebShell,
        client: httpx.AsyncClient,
        document_id: str,
        blocks: list[tuple[str, str]],
        *,
        title: str = "Notes",
    ) -> httpx.Response:
        return await client.post(
            f"{shell.base}/edit/{document_id}/autosave",
            data={
                "csrf_token": CSRF_ALICE,
                "title": title,
                "draft_revision": "",
                "base_version_id": "",
                **ReviewCalls.rows(blocks),
            },
            cookies=shell.cookies(),
        )

    @staticmethod
    async def save(
        shell: WebShell,
        client: httpx.AsyncClient,
        document_id: str,
        *,
        expected_revision: int,
    ) -> httpx.Response:
        return await client.post(
            f"{shell.base}/edit/{document_id}/save",
            data={"csrf_token": CSRF_ALICE, "expected_revision": str(expected_revision)},
            cookies=shell.cookies(),
        )

    @staticmethod
    async def commit(
        shell: WebShell,
        client: httpx.AsyncClient,
        document_id: str,
        blocks: list[tuple[str, str]],
        *,
        expected_revision: int,
    ) -> httpx.Response:
        autosaved = await ReviewCalls.autosave(shell, client, document_id, blocks)
        assert autosaved.status_code == 303, autosaved.text
        saved = await ReviewCalls.save(
            shell,
            client,
            document_id,
            expected_revision=expected_revision,
        )
        assert saved.status_code == 303, saved.text
        return saved

    @staticmethod
    async def suggest(
        shell: WebShell,
        client: httpx.AsyncClient,
        document_id: str,
        *,
        base_version_id: str,
        text: str = "Suggested text.",
        title: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "base_version_id": base_version_id,
            "proposed_blocks": [{"id": "b1", "type": "paragraph", "text": text}],
            "note": "Please review.",
        }
        if title is not None:
            payload["proposed_title"] = title
        response = await client.post(
            f"{shell.base}/api/v1/documents/{document_id}/suggestions",
            json=payload,
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return response.json()

    @staticmethod
    async def editor(shell: WebShell, document_id: str) -> DocumentEditor:
        editor = await shell.container.repositories.documents.editor(UUID(document_id))
        assert editor is not None
        return editor

    @staticmethod
    async def suggestion(shell: WebShell, suggestion_id: str) -> Any:
        stored = await shell.container.repositories.suggestions.get(UUID(suggestion_id))
        assert stored is not None
        return stored


class TestVersionTimeline:
    """W5: the immutable history is listed and compared at block level."""

    async def test_the_timeline_lists_versions_newest_first(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                await ReviewCalls.commit(
                    shell, client, document_id, [("b1", "One")], expected_revision=1
                )
                await ReviewCalls.commit(
                    shell, client, document_id, [("b1", "Two")], expected_revision=2
                )
                page = await client.get(
                    f"{shell.base}/edit/{document_id}/versions",
                    cookies=shell.cookies(),
                )
                api = await client.get(
                    f"{shell.base}/api/v1/documents/{document_id}/versions",
                    headers=shell.bearer,
                )

        assert page.status_code == 200
        assert page.text.index("Version 3") < page.text.index("Version 2")
        assert page.text.index("Version 2") < page.text.index("Version 1")
        assert api.status_code == 200
        assert [item["version_no"] for item in api.json()["versions"]] == [3, 2, 1]

    async def test_the_diff_reports_added_removed_and_changed_blocks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(
                    shell,
                    client,
                    blocks=[
                        {"id": "b1", "type": "paragraph", "text": "One"},
                        {"id": "b2", "type": "paragraph", "text": "Two"},
                        {"id": "b3", "type": "paragraph", "text": "Three"},
                    ],
                )
                document_id = document["document"]["id"]
                await ReviewCalls.commit(
                    shell,
                    client,
                    document_id,
                    [("b1", "One edited"), ("b2", "Two"), ("b4", "Four")],
                    expected_revision=1,
                )
                page = await client.get(
                    f"{shell.base}/edit/{document_id}/versions/diff?from_version=1&to_version=2",
                    cookies=shell.cookies(),
                )
                api = await client.get(
                    f"{shell.base}/api/v1/documents/{document_id}/diff?from_version=1&to_version=2",
                    headers=shell.bearer,
                )

        assert page.status_code == 200
        for label in ("Added", "Removed", "Changed"):
            assert label in page.text, label
        for block_id in ("b1", "b3", "b4"):
            assert block_id in page.text, block_id
        assert api.status_code == 200
        changes = api.json()["diff"]["changes"]
        assert {change["kind"] for change in changes} == {
            DiffKind.ADDED.value,
            DiffKind.REMOVED.value,
            DiffKind.CHANGED.value,
        }
        by_id = {change["block_id"]: change for change in changes}
        assert by_id["b1"]["kind"] == "changed"
        assert by_id["b3"]["kind"] == "removed"
        assert by_id["b4"]["kind"] == "added"
        assert by_id["b1"]["before"]["content"][0]["text"] == "One"
        assert by_id["b1"]["after"]["content"][0]["text"] == "One edited"

    def test_unchanged_and_moved_blocks_are_not_changes(self) -> None:
        from rhosocial.cms.domain import BlockDiff, BlockList, ParagraphBlock, TextNode

        first = ParagraphBlock(id="b1", content=(TextNode(text="Same."),))
        second = ParagraphBlock(id="b2", content=(TextNode(text="Other."),))
        before = BlockList(root=(first, second))
        after = BlockList(root=(second, first))

        assert BlockDiff.between(before, after).empty


class TestRestore:
    """W5: restoring appends a copy; no old snapshot is rewritten."""

    async def test_restore_creates_a_new_version_and_keeps_the_old_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(
                    shell,
                    client,
                    blocks=[{"id": "b1", "type": "paragraph", "text": "First"}],
                )
                document_id = document["document"]["id"]
                await ReviewCalls.commit(
                    shell, client, document_id, [("b1", "Second")], expected_revision=1
                )
                before = await ReviewCalls.editor(shell, document_id)
                first = before.history.by_number(1)
                second = before.history.by_number(2)
                restored = await client.post(
                    f"{shell.base}/edit/{document_id}/versions/restore",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "version_id": str(first.id),
                        "expected_revision": "2",
                        "note": "back to the first",
                    },
                    cookies=shell.cookies(),
                )
                after = await ReviewCalls.editor(shell, document_id)

        assert restored.status_code == 303
        assert len(after.history) == 3
        assert after.history.by_number(1) == first
        assert after.history.by_number(2) == second
        new = after.history.by_number(3)
        assert new.source.value == "rollback"
        assert new.base_version_id == first.id
        assert new.blocks.root[0].text == "First"
        assert new.note == "back to the first"
        assert after.document.head_version_id == new.id
        assert after.document.revision == 3

    async def test_restore_with_a_stale_revision_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                await ReviewCalls.commit(
                    shell, client, document_id, [("b1", "Second")], expected_revision=1
                )
                editor = await ReviewCalls.editor(shell, document_id)
                first = editor.history.by_number(1)
                refused = await client.post(
                    f"{shell.base}/edit/{document_id}/versions/restore",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "version_id": str(first.id),
                        "expected_revision": "1",
                    },
                    cookies=shell.cookies(),
                )
                unchanged = await ReviewCalls.editor(shell, document_id)

        assert refused.status_code == 409
        assert len(unchanged.history) == 2
        assert unchanged.document.revision == 2


class TestSuggestionReview:
    """W6: accepting is one new version; rejecting only changes the state."""

    async def test_accept_creates_one_version_and_advances_the_head(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                head = document["head"]["id"]
                suggestion = await ReviewCalls.suggest(
                    shell,
                    client,
                    document_id,
                    base_version_id=head,
                    text="Accepted text.",
                )
                reviewed = await client.get(
                    f"{shell.base}/edit/{document_id}/suggestions",
                    cookies=shell.cookies(),
                )
                accepted = await client.post(
                    f"{shell.base}/edit/{document_id}/suggestions/{suggestion['id']}/accept",
                    data={"csrf_token": CSRF_ALICE, "expected_revision": "1"},
                    cookies=shell.cookies(),
                )
                editor = await ReviewCalls.editor(shell, document_id)
                decided = await ReviewCalls.suggestion(shell, suggestion["id"])

        assert reviewed.status_code == 200
        assert "Please review." in reviewed.text
        assert accepted.status_code == 303
        assert len(editor.history) == 2
        assert editor.document.revision == 2
        assert editor.document.head_version_id == editor.history.by_number(2).id
        assert editor.history.by_number(2).blocks.root[0].text == "Accepted text."
        assert editor.history.by_number(2).source.value == "suggestion"
        assert decided.status is SuggestionStatus.ACCEPTED
        assert decided.applied_version_id == editor.history.by_number(2).id
        assert decided.decided_by == "alice"

    async def test_the_rest_accept_action_runs_the_same_decision(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                suggestion = await ReviewCalls.suggest(
                    shell,
                    client,
                    document_id,
                    base_version_id=document["head"]["id"],
                )
                accepted = await client.post(
                    f"{shell.base}/api/v1/documents/{document_id}"
                    f"/suggestions/{suggestion['id']}/accept",
                    json={"expected_revision": 1},
                    headers=shell.bearer,
                )
                editor = await ReviewCalls.editor(shell, document_id)

        assert accepted.status_code == 201, accepted.text
        assert accepted.json()["head"]["version_no"] == 2
        assert len(editor.history) == 2

    async def test_a_stale_suggestion_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                suggestion = await ReviewCalls.suggest(
                    shell,
                    client,
                    document_id,
                    base_version_id=document["head"]["id"],
                )
                await ReviewCalls.commit(
                    shell, client, document_id, [("b1", "Moved on")], expected_revision=1
                )
                refused = await client.post(
                    f"{shell.base}/edit/{document_id}/suggestions/{suggestion['id']}/accept",
                    data={"csrf_token": CSRF_ALICE, "expected_revision": "2"},
                    cookies=shell.cookies(),
                )
                editor = await ReviewCalls.editor(shell, document_id)
                decided = await ReviewCalls.suggestion(shell, suggestion["id"])

        assert refused.status_code == 409
        assert "older version" in refused.text
        assert len(editor.history) == 2
        assert editor.document.revision == 2
        assert decided.status is SuggestionStatus.OPEN
        assert decided.applied_version_id is None

    async def test_reject_changes_nothing_but_the_suggestion(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                suggestion = await ReviewCalls.suggest(
                    shell,
                    client,
                    document_id,
                    base_version_id=document["head"]["id"],
                )
                rejected = await client.post(
                    f"{shell.base}/edit/{document_id}/suggestions/{suggestion['id']}/reject",
                    data={"csrf_token": CSRF_ALICE},
                    cookies=shell.cookies(),
                )
                editor = await ReviewCalls.editor(shell, document_id)
                decided = await ReviewCalls.suggestion(shell, suggestion["id"])

        assert rejected.status_code == 303
        assert len(editor.history) == 1
        assert editor.document.revision == 1
        assert editor.document.head_version_id == UUID(document["head"]["id"])
        assert decided.status is SuggestionStatus.REJECTED
        assert decided.decided_by == "alice"
        assert decided.applied_version_id is None


class TestSharing:
    """W8: the visibility form changes the audience, not a version."""

    async def test_sharing_changes_who_may_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                denied = await client.get(
                    f"{shell.base}/documents/{document_id}",
                    cookies=shell.cookies("bob"),
                )
                shared = await client.post(
                    f"{shell.base}/edit/{document_id}/share",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "audience": "users",
                        "subjects": "bob",
                        "expires_at": "",
                    },
                    cookies=shell.cookies(),
                )
                allowed = await client.get(
                    f"{shell.base}/documents/{document_id}",
                    cookies=shell.cookies("bob"),
                )
                editor = await ReviewCalls.editor(shell, document_id)

        assert denied.status_code == 404
        assert shared.status_code == 303
        assert allowed.status_code == 200
        assert len(editor.history) == 1
        assert editor.document.revision == 1
        assert list(editor.document.visibility.subjects) == ["bob"]

    async def test_an_expired_public_share_stops_admitting_readers(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                await client.post(
                    f"{shell.base}/edit/{document_id}/share",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "audience": "public",
                        "subjects": "",
                        "expires_at": "2000-01-01T00:00",
                    },
                    cookies=shell.cookies(),
                )
                expired = await client.get(
                    f"{shell.base}/documents/{document_id}",
                    cookies=shell.cookies("bob"),
                )
                owner = await client.get(
                    f"{shell.base}/documents/{document_id}",
                    cookies=shell.cookies(),
                )

        assert expired.status_code == 404
        assert owner.status_code == 200

    async def test_the_form_reports_an_audience_mismatch_inline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                refused = await client.post(
                    f"{shell.base}/edit/{document_id}/share",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "audience": "groups",
                        "subjects": "",
                        "expires_at": "",
                    },
                    cookies=shell.cookies(),
                )
                editor = await ReviewCalls.editor(shell, document_id)

        assert refused.status_code == 422
        assert "subjects do not match" in refused.text
        assert editor.document.visibility.audience.value == "private"


class TestPreview:
    """W10: the draft is rendered for readers, never for the public."""

    async def test_preview_needs_a_session_and_permission(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                await ReviewCalls.autosave(
                    shell, client, document_id, [("b1", "Draft preview text.")]
                )
                anonymous = await client.get(f"{shell.base}/documents/{document_id}/preview")
                other = await client.get(
                    f"{shell.base}/documents/{document_id}/preview",
                    cookies=shell.cookies("bob"),
                )
                owner = await client.get(
                    f"{shell.base}/documents/{document_id}/preview",
                    cookies=shell.cookies(),
                )

        assert anonymous.status_code == 303
        assert anonymous.headers["location"].startswith("/auth/login")
        assert other.status_code == 404
        assert owner.status_code == 200
        assert "Draft preview text." in owner.text
        assert 'name="robots" content="noindex"' in owner.text
        assert 'rel="canonical"' not in owner.text
        assert 'property="og:' not in owner.text
        assert "application/ld+json" not in owner.text
        assert owner.headers["cache-control"] == "no-store"

    async def test_a_published_public_document_is_still_not_publicly_previewable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(
                    shell,
                    client,
                    visibility={"audience": "public"},
                )
                document_id = document["document"]["id"]
                published = await client.post(
                    f"{shell.base}/api/v1/documents/{document_id}/publications",
                    json={"version_id": document["head"]["id"]},
                    headers=shell.bearer,
                )
                anonymous = await client.get(f"{shell.base}/documents/{document_id}/preview")
                public_page = await client.get(f"{shell.base}/documents/{document_id}")

        assert published.status_code == 201
        assert public_page.status_code == 200
        assert anonymous.status_code == 303
        assert anonymous.headers["location"].startswith("/auth/login")


class TestCsrf:
    """Every new POST refuses a request without its double-submit token."""

    async def test_each_post_is_refused_without_csrf(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await ReviewCalls.create(shell, client)
                document_id = document["document"]["id"]
                head_id = document["head"]["id"]
                suggestion = await ReviewCalls.suggest(
                    shell,
                    client,
                    document_id,
                    base_version_id=head_id,
                )
                suggestion_id = suggestion["id"]
                cookies = shell.cookies()
                restore = await client.post(
                    f"{shell.base}/edit/{document_id}/versions/restore",
                    data={"version_id": head_id, "expected_revision": "1"},
                    cookies=cookies,
                )
                accept = await client.post(
                    f"{shell.base}/edit/{document_id}/suggestions/{suggestion_id}/accept",
                    data={"expected_revision": "1"},
                    cookies=cookies,
                )
                reject = await client.post(
                    f"{shell.base}/edit/{document_id}/suggestions/{suggestion_id}/reject",
                    data={},
                    cookies=cookies,
                )
                share = await client.post(
                    f"{shell.base}/edit/{document_id}/share",
                    data={"audience": "public"},
                    cookies=cookies,
                )
                editor = await ReviewCalls.editor(shell, document_id)
                pending = await ReviewCalls.suggestion(shell, suggestion_id)

        for response in (restore, accept, reject, share):
            assert response.status_code == 403, response.text
        assert len(editor.history) == 1
        assert editor.document.revision == 1
        assert pending.status is SuggestionStatus.OPEN
        assert editor.document.visibility.audience.value == "private"


class TestCatalogues:
    """The review strings exist and are translated in every shipped catalogue."""

    NEW_MESSAGES = (
        "web.versions.difference_title",
        "web.nav.sharing",
        "web.nav.preview",
        "web.diff.added",
        "web.diff.removed",
        "web.diff.changed",
        "web.sharing.save",
        "web.diff.back",
        "domain.suggestion.state",
    )

    @pytest.mark.parametrize("locale", ("zh_CN", "ar", "fr", "ru", "es"))
    def test_the_review_messages_are_translated(self, locale: str) -> None:
        from rhosocial.cms.i18n import translations

        for message in self.NEW_MESSAGES:
            component = message.split(".")[0]
            catalog = translations(component, locale)
            assert catalog.gettext(message) != message, (locale, message)
