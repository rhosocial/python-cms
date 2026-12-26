# tests/test_editing_session_actions.py
"""The editing-session actions over REST: begin, list, take over, discard."""

from test_app_shell import Environments, memory_shell


async def test_a_session_is_begun_listed_taken_over_and_discarded(tmp_path) -> None:
    shell = memory_shell(Environments.settings(tmp_path))

    async with shell.client() as client:
        created = await client.post(
            "/api/v1/documents",
            json={"slug": "notes", "title": "Notes"},
            headers=shell.headers,
        )
        document_id = created.json()["document"]["id"]
        begun = await client.post(
            f"/api/v1/documents/{document_id}/editing-sessions",
            json={},
            headers=shell.headers,
        )
        listed = await client.get(
            f"/api/v1/documents/{document_id}/editing-sessions",
            headers=shell.headers,
        )
        session_id = begun.json()["session"]["session_id"]
        taken = await client.post(
            f"/api/v1/documents/{document_id}/editing-sessions/{session_id}/takeover",
            json={},
            headers=shell.headers,
        )
        discarded = await client.post(
            f"/api/v1/documents/{document_id}/editing-sessions/{session_id}/discard",
            json={},
            headers=shell.headers,
        )

    assert begun.status_code == 201
    assert begun.json()["holder_secret"]
    assert begun.json()["session"]["status"] == "open"
    assert listed.status_code == 200
    assert [row["session_id"] for row in listed.json()["sessions"]] == [session_id]
    assert "holder_secret" not in listed.json()["sessions"][0]
    assert taken.status_code == 200
    assert taken.json()["holder_secret"] != begun.json()["holder_secret"]
    assert discarded.status_code == 200
    assert discarded.json()["status"] == "discarded"
