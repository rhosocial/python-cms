# tests/test_web_editing_sessions.py
"""The editor's session picker, holder cookie, takeover and flushed save."""

from test_web_editor import CSRF_ALICE, Editor, Rows, Samples
from test_web_surface import sqlite_shell

EDITOR_COOKIE = "cms_editor_sessions"


def cookies_with(shell, response) -> dict[str, str]:
    merged = dict(shell.cookies())
    stored = response.cookies.get(EDITOR_COOKIE)
    if stored:
        merged[EDITOR_COOKIE] = stored
    return merged


async def test_the_first_browser_begins_and_a_second_gets_the_picker(tmp_path, monkeypatch) -> None:
    blocks = Samples.texts("First.")
    async with sqlite_shell(tmp_path, monkeypatch) as shell:
        async with shell.client() as first:
            created = await Editor.create(shell, first, blocks)
            document_id = created["document"]["id"]
            page = await first.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())
            async with shell.client() as second:
                picker = await second.get(
                    f"{shell.base}/edit/{document_id}", cookies=shell.cookies()
                )

    assert page.status_code == 200
    assert 'name="session_id"' in page.text
    assert "cms-session-banner" in page.text
    assert picker.status_code == 200
    assert 'class="cms-session"' in picker.text
    assert 'name="session_id"' not in picker.text


async def test_autosave_and_save_belong_to_the_session(tmp_path, monkeypatch) -> None:
    blocks = Samples.texts("First.")
    async with sqlite_shell(tmp_path, monkeypatch) as shell:
        async with shell.client() as client:
            created = await Editor.create(shell, client, blocks)
            document_id = created["document"]["id"]
            page = await client.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())
            session_id = page.text.split('name="session_id" value="')[1].split('"')[0]
            edited = Samples.texts("Session edit")
            form = {
                "csrf_token": CSRF_ALICE,
                "title": "Notes",
                "session_id": session_id,
                "draft_revision": "0",
                **Rows.of(edited),
            }
            autosaved = await client.post(
                f"{shell.base}/edit/{document_id}/autosave",
                data=form,
                cookies=shell.cookies(),
                headers={"X-CMS-Views": "1"},
            )
            draft_revision = autosaved.json()["draft_revision"]
            saved = await client.post(
                f"{shell.base}/edit/{document_id}/save",
                data={
                    "csrf_token": CSRF_ALICE,
                    "session_id": session_id,
                    "expected_revision": str(created["document"]["revision"]),
                    "expected_draft_revision": str(draft_revision),
                },
                cookies=shell.cookies(),
                follow_redirects=False,
            )
            fetched = await client.get(
                f"{shell.base}/api/v1/documents/{document_id}", headers=shell.bearer
            )

    assert autosaved.status_code == 200
    assert autosaved.json()["draft_revision"] == 1
    assert saved.status_code == 303
    assert fetched.json()["head"]["blocks"][0]["content"][0]["text"] == "Session edit"


async def test_a_takeover_supersedes_the_old_browser(tmp_path, monkeypatch) -> None:
    blocks = Samples.texts("First.")
    async with sqlite_shell(tmp_path, monkeypatch) as shell:
        async with shell.client() as first:
            created = await Editor.create(shell, first, blocks)
            document_id = created["document"]["id"]
            page = await first.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())
            session_id = page.text.split('name="session_id" value="')[1].split('"')[0]
            async with shell.client() as second:
                picker = await second.get(
                    f"{shell.base}/edit/{document_id}", cookies=shell.cookies()
                )
                taken = await second.post(
                    f"{shell.base}/edit/{document_id}/session/{session_id}/takeover",
                    data={"csrf_token": CSRF_ALICE},
                    cookies=shell.cookies(),
                    follow_redirects=False,
                )
                state_first = await first.get(
                    f"{shell.base}/edit/{document_id}/session-state?session={session_id}",
                    cookies=shell.cookies(),
                )
                state_second = await second.get(
                    f"{shell.base}/edit/{document_id}/session-state?session={session_id}",
                    cookies=shell.cookies(),
                )
                stale_write = await first.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "title": "Notes",
                        "session_id": session_id,
                        "draft_revision": "0",
                        **Rows.of(Samples.texts("Old browser")),
                    },
                    cookies=shell.cookies(),
                )
                live_write = await second.post(
                    f"{shell.base}/edit/{document_id}/autosave",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "title": "Notes",
                        "session_id": session_id,
                        "draft_revision": "0",
                        **Rows.of(Samples.texts("New browser")),
                    },
                    cookies=shell.cookies(),
                    follow_redirects=False,
                )

    assert picker.status_code == 200
    assert 'class="cms-session"' in picker.text
    assert taken.status_code == 303
    assert state_first.json()["is_holder"] is False
    assert state_second.json()["is_holder"] is True
    assert stale_write.status_code == 409
    assert live_write.status_code == 303


async def test_a_second_browser_previews_the_draft_read_only(tmp_path, monkeypatch) -> None:
    blocks = Samples.texts("First.")
    async with sqlite_shell(tmp_path, monkeypatch) as shell:
        async with shell.client() as first:
            created = await Editor.create(shell, first, blocks)
            document_id = created["document"]["id"]
            page = await first.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())
            session_id = page.text.split('name="session_id" value="')[1].split('"')[0]
            await first.post(
                f"{shell.base}/edit/{document_id}/autosave",
                data={
                    "csrf_token": CSRF_ALICE,
                    "title": "Notes",
                    "session_id": session_id,
                    "draft_revision": "0",
                    **Rows.of(Samples.texts("Draft secret")),
                },
                cookies=shell.cookies(),
                headers={"X-CMS-Views": "1"},
            )
            async with shell.client() as second:
                picker = await second.get(
                    f"{shell.base}/edit/{document_id}",
                    cookies=shell.cookies(),
                    headers={"Accept-Language": "en"},
                )
                preview = await second.get(
                    f"{shell.base}/edit/{document_id}/session/{session_id}/preview",
                    cookies=shell.cookies(),
                    headers={"Accept-Language": "en"},
                )
                holder = await first.get(
                    f"{shell.base}/edit/{document_id}/session/{session_id}/preview",
                    cookies=cookies_with(shell, page),
                    headers={"Accept-Language": "en"},
                    follow_redirects=False,
                )

    assert picker.status_code == 200
    assert "Preview working copy" in picker.text
    assert preview.status_code == 200
    assert "Draft secret" in preview.text
    assert "Read-only preview" in preview.text
    assert 'name="session_id"' not in preview.text
    assert holder.status_code == 303


async def test_a_preview_before_an_autosave_shows_the_session_start_copy(
    tmp_path, monkeypatch
) -> None:
    blocks = Samples.texts("First.")
    async with sqlite_shell(tmp_path, monkeypatch) as shell:
        async with shell.client() as first:
            created = await Editor.create(shell, first, blocks)
            document_id = created["document"]["id"]
            page = await first.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())
            session_id = page.text.split('name="session_id" value="')[1].split('"')[0]
            async with shell.client() as second:
                preview = await second.get(
                    f"{shell.base}/edit/{document_id}/session/{session_id}/preview",
                    cookies=shell.cookies(),
                    headers={"Accept-Language": "en"},
                )

    assert preview.status_code == 200
    assert "First." in preview.text
    assert "Read-only preview" in preview.text


async def test_an_idle_session_is_labelled_and_still_takeoverable(tmp_path, monkeypatch) -> None:
    from datetime import timedelta

    from rhosocial.cms.domain import EditingSession

    monkeypatch.setattr(EditingSession, "IDLE_AFTER", timedelta(0))
    blocks = Samples.texts("First.")
    async with sqlite_shell(tmp_path, monkeypatch) as shell:
        async with shell.client() as first:
            created = await Editor.create(shell, first, blocks)
            document_id = created["document"]["id"]
            page = await first.get(f"{shell.base}/edit/{document_id}", cookies=shell.cookies())
            session_id = page.text.split('name="session_id" value="')[1].split('"')[0]
            async with shell.client() as second:
                picker = await second.get(
                    f"{shell.base}/edit/{document_id}",
                    cookies=shell.cookies(),
                    headers={"Accept-Language": "en"},
                )
                taken = await second.post(
                    f"{shell.base}/edit/{document_id}/session/{session_id}/takeover",
                    data={"csrf_token": CSRF_ALICE},
                    cookies=shell.cookies(),
                    follow_redirects=False,
                )

    assert "No activity for 1 h" in picker.text
    assert "Take over" in picker.text
    assert taken.status_code == 303
