# tests/test_web_collections.py
"""The collection pages of the Web surface, end to end on SQLite.

Collections are created through the REST surface (the Web surface lists and
composes them), then members are added, moved, pinned and excluded through the
CSRF-protected Web forms. Identity is the fake browser session of the other Web
tests, and one test reads every page in Arabic to check the RTL shell.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from test_web_surface import CSRF_ALICE, CSRF_BOB, Calls, FakeBrowser, sqlite_shell

from rhosocial.cms.adapters.identity.base import Principal
from rhosocial.cms.adapters.web.base import BrowserIdentity
from rhosocial.cms.i18n import LOCALE_COOKIE


async def create_collection(
    shell: Any,
    client: Any,
    *,
    slug: str = "handbook",
    name: str = "Handbook",
) -> dict[str, Any]:
    """Create one collection through the REST surface."""
    response = await client.post(
        f"{shell.base}/api/v1/collections",
        json={"slug": slug, "name": name},
        headers=shell.bearer,
    )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


class Forms:
    """The repeated form payloads of the collection pages."""

    @staticmethod
    def add(document: str, role: str = "chapter", **extra: str) -> dict[str, str]:
        return {
            "csrf_token": CSRF_ALICE,
            "document": document,
            "role": role,
            **extra,
        }

    @staticmethod
    def write(**fields: str) -> dict[str, str]:
        return {"csrf_token": CSRF_ALICE, **fields}


class Members:
    """Reading the composition aggregate back from the service."""

    @staticmethod
    async def of(shell: Any, collection_id: str) -> Any:
        return await shell.container.services.collection_composition.get(UUID(collection_id))


class TestIndex:
    """The collection index: title, slug, member count and numbering scope."""

    async def test_anonymous_is_redirected_to_login(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                response = await client.get(f"{shell.base}/collections")

        assert response.status_code == 303
        assert response.headers["location"].startswith("/auth/login")

    async def test_the_index_lists_the_composition_facts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                document = await Calls.create_document(shell, client, title="Member")
                await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data=Forms.add(document["document"]["id"]),
                    cookies=shell.cookies(),
                )
                response = await client.get(f"{shell.base}/collections", cookies=shell.cookies())

        assert response.status_code == 200
        assert "Handbook" in response.text
        assert "handbook" in response.text
        assert "1 member" in response.text
        assert "Numbering Collection" in response.text

    async def test_an_empty_index_says_so(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                response = await client.get(f"{shell.base}/collections", cookies=shell.cookies())

        assert "There are no collections yet." in response.text


class TestMembership:
    """Add, move, re-role, pin, exclude and remove one member at a time."""

    async def test_add_by_id_and_by_slug(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                first = await Calls.create_document(shell, client, title="First")
                second = await Calls.create_document(shell, client, title="Second")
                by_id = await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data=Forms.add(first["document"]["id"]),
                    cookies=shell.cookies(),
                )
                by_slug = await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data=Forms.add(second["document"]["slug"], role="appendix"),
                    cookies=shell.cookies(),
                )
                aggregate = await Members.of(shell, collection["id"])

        assert by_id.status_code == 303
        assert by_slug.status_code == 303
        assert [member.document_id for member in aggregate.members] == [
            UUID(first["document"]["id"]),
            UUID(second["document"]["id"]),
        ]
        assert aggregate.members[1].role.value == "appendix"

    async def test_an_unknown_document_is_invalid(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                response = await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data=Forms.add("no-such-document"),
                    cookies=shell.cookies(),
                )
                aggregate = await Members.of(shell, collection["id"])

        assert response.status_code == 422
        assert aggregate.members == ()

    async def test_move_up_and_down(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                first = await Calls.create_document(shell, client, title="First")
                second = await Calls.create_document(shell, client, title="Second")
                for document in (first, second):
                    await client.post(
                        f"{shell.base}/collections/{collection['id']}/members",
                        data=Forms.add(document["document"]["id"]),
                        cookies=shell.cookies(),
                    )
                move = (
                    f"{shell.base}/collections/{collection['id']}/members/"
                    f"{second['document']['id']}/move"
                )
                await client.post(move, data=Forms.write(direction="up"), cookies=shell.cookies())
                moved_up = await Members.of(shell, collection["id"])
                await client.post(move, data=Forms.write(direction="down"), cookies=shell.cookies())
                moved_down = await Members.of(shell, collection["id"])

        assert [member.document_id for member in moved_up.members] == [
            UUID(second["document"]["id"]),
            UUID(first["document"]["id"]),
        ]
        assert [member.document_id for member in moved_down.members] == [
            UUID(first["document"]["id"]),
            UUID(second["document"]["id"]),
        ]

    async def test_role_pin_and_exclusion(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                document = await Calls.create_document(shell, client, title="Member")
                document_id = document["document"]["id"]
                base = f"{shell.base}/collections/{collection['id']}/members/{document_id}"
                await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data=Forms.add(document_id),
                    cookies=shell.cookies(),
                )
                await client.post(
                    f"{base}/role", data=Forms.write(role="cover"), cookies=shell.cookies()
                )
                await client.post(
                    f"{base}/pin",
                    data=Forms.write(version_id=document["head"]["id"]),
                    cookies=shell.cookies(),
                )
                await client.post(
                    f"{base}/exclude",
                    data=Forms.write(excluded="1"),
                    cookies=shell.cookies(),
                )
                aggregate = await Members.of(shell, collection["id"])
                page = await client.get(
                    f"{shell.base}/collections/{collection['id']}", cookies=shell.cookies()
                )

        member = aggregate.members[0]
        assert member.role.value == "cover"
        assert str(member.pinned_version_id) == document["head"]["id"]
        assert member.excluded is True
        assert "Pinned to version 1" in page.text
        assert "Excluded" in page.text

    async def test_a_singleton_role_is_refused_twice(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                first = await Calls.create_document(shell, client, title="First")
                second = await Calls.create_document(shell, client, title="Second")
                for document in (first, second):
                    await client.post(
                        f"{shell.base}/collections/{collection['id']}/members",
                        data=Forms.add(document["document"]["id"]),
                        cookies=shell.cookies(),
                    )
                await client.post(
                    f"{shell.base}/collections/{collection['id']}/members/"
                    f"{first['document']['id']}/role",
                    data=Forms.write(role="cover"),
                    cookies=shell.cookies(),
                )
                refused = await client.post(
                    f"{shell.base}/collections/{collection['id']}/members/"
                    f"{second['document']['id']}/role",
                    data=Forms.write(role="cover"),
                    cookies=shell.cookies(),
                )

        assert refused.status_code == 409
        assert "already taken" in refused.text

    async def test_remove_closes_the_gap(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                first = await Calls.create_document(shell, client, title="First")
                second = await Calls.create_document(shell, client, title="Second")
                for document in (first, second):
                    await client.post(
                        f"{shell.base}/collections/{collection['id']}/members",
                        data=Forms.add(document["document"]["id"]),
                        cookies=shell.cookies(),
                    )
                removed = await client.post(
                    f"{shell.base}/collections/{collection['id']}/members/"
                    f"{first['document']['id']}/remove",
                    data=Forms.write(),
                    cookies=shell.cookies(),
                )
                aggregate = await Members.of(shell, collection["id"])

        assert removed.status_code == 303
        assert [member.document_id for member in aggregate.members] == [
            UUID(second["document"]["id"])
        ]
        assert aggregate.members[0].position == 0


class TestManifest:
    """Compilation: refused on an unpinned member, deterministic once pinned."""

    async def test_an_unpinned_member_refuses_with_a_clear_message(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                document = await Calls.create_document(shell, client, title="Blocking member")
                await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data=Forms.add(document["document"]["id"]),
                    cookies=shell.cookies(),
                )
                page = await client.get(
                    f"{shell.base}/collections/{collection['id']}", cookies=shell.cookies()
                )
                compilation = await client.get(
                    f"{shell.base}/collections/{collection['id']}/compilation",
                    cookies=shell.cookies(),
                )
                download = await client.get(
                    f"{shell.base}/collections/{collection['id']}/compilation?download=1",
                    cookies=shell.cookies(),
                )

        assert "This collection cannot be compiled yet." in page.text
        assert "Blocking member" in page.text
        assert compilation.status_code == 409
        assert download.status_code == 409

    async def test_a_pinned_member_compiles_and_downloads(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                document = await Calls.create_document(shell, client, title="Compiled member")
                document_id = document["document"]["id"]
                await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data=Forms.add(document_id),
                    cookies=shell.cookies(),
                )
                await client.post(
                    f"{shell.base}/collections/{collection['id']}/members/" f"{document_id}/pin",
                    data=Forms.write(version_id=document["head"]["id"]),
                    cookies=shell.cookies(),
                )
                page = await client.get(
                    f"{shell.base}/collections/{collection['id']}", cookies=shell.cookies()
                )
                compilation = await client.get(
                    f"{shell.base}/collections/{collection['id']}/compilation",
                    cookies=shell.cookies(),
                )
                download = await client.get(
                    f"{shell.base}/collections/{collection['id']}/compilation?download=1",
                    cookies=shell.cookies(),
                )

        digest = re.search(r"Digest ([0-9a-f]{64})", page.text)
        assert digest is not None
        assert digest.group(1) in compilation.text
        assert download.status_code == 200
        assert download.headers["content-type"].startswith("application/json")
        assert "attachment" in download.headers["content-disposition"]
        payload = download.json()
        assert payload["collection_id"] == collection["id"]
        assert payload["entries"][0]["document_id"] == document_id
        assert payload["entries"][0]["version_id"] == document["head"]["id"]

    async def test_an_excluded_member_does_not_block_compilation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                document = await Calls.create_document(shell, client, title="Skipped")
                document_id = document["document"]["id"]
                await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data=Forms.add(document_id),
                    cookies=shell.cookies(),
                )
                await client.post(
                    f"{shell.base}/collections/{collection['id']}/members/"
                    f"{document_id}/exclude",
                    data=Forms.write(excluded="1"),
                    cookies=shell.cookies(),
                )
                compilation = await client.get(
                    f"{shell.base}/collections/{collection['id']}/compilation",
                    cookies=shell.cookies(),
                )

        assert compilation.status_code == 200
        assert "Digest " in compilation.text


class TestLanding:
    """A collection's page leads with its landing document."""

    async def test_the_landing_head_renders_for_a_signed_in_reader(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell, client, title="Landing", text="Landing copy."
                )
                response = await client.post(
                    f"{shell.base}/api/v1/collections",
                    json={
                        "slug": "with-landing",
                        "name": "With landing",
                        "landing_document_id": document["document"]["id"],
                    },
                    headers=shell.bearer,
                )
                assert response.status_code == 201, response.text
                collection = response.json()
                page = await client.get(
                    f"{shell.base}/collections/{collection['id']}",
                    cookies=shell.cookies(),
                )
        assert page.status_code == 200
        assert "data-collection-landing" in page.text
        assert "Landing copy." in page.text

    async def test_the_anonymous_page_reads_the_published_landing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                document = await Calls.create_document(
                    shell,
                    client,
                    title="Open landing",
                    visibility={"audience": "public"},
                    text="Public landing copy.",
                )
                await Calls.publish(
                    shell, client, document["document"]["id"], document["head"]["id"]
                )
                response = await client.post(
                    f"{shell.base}/api/v1/collections",
                    json={
                        "slug": "open-landing",
                        "name": "Open landing",
                        "visibility": {"audience": "public"},
                        "landing_document_id": document["document"]["id"],
                    },
                    headers=shell.bearer,
                )
                assert response.status_code == 201, response.text
                collection = response.json()
                page = await client.get(f"{shell.base}/collections/{collection['id']}")
        assert page.status_code == 200
        assert "data-collection-landing" in page.text
        assert "Public landing copy." in page.text


class TestAuthorization:
    """CSRF on writes, the collection scope, and identity from the session."""

    async def test_a_write_without_csrf_changes_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                document = await Calls.create_document(shell, client, title="Member")
                missing = await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data={
                        "document": document["document"]["id"],
                        "role": "chapter",
                    },
                    cookies=shell.cookies(),
                )
                wrong = await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data={**Forms.add(document["document"]["id"]), "csrf_token": "nope"},
                    cookies=shell.cookies(),
                )
                aggregate = await Members.of(shell, collection["id"])

        assert missing.status_code == 403
        assert wrong.status_code == 403
        assert aggregate.members == ()

    async def test_a_user_id_field_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                document = await Calls.create_document(shell, client, title="Member")
                response = await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data=Forms.add(document["document"]["id"], user_id="someone"),
                    cookies=shell.cookies(),
                )
                aggregate = await Members.of(shell, collection["id"])

        assert response.status_code == 422
        assert aggregate.members == ()

    async def test_a_session_without_scopes_reads_what_its_viewer_may_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        browser = FakeBrowser(
            {
                "alice-session": BrowserIdentity(
                    principal=Principal(subject="alice", scopes=frozenset()),
                    csrf_token=CSRF_ALICE,
                    csrf_digest=hashlib.sha256(CSRF_ALICE.encode("utf-8")).hexdigest(),
                )
            }
        )
        async with sqlite_shell(tmp_path, monkeypatch, browser=browser) as shell:
            async with shell.client() as client:
                response = await client.get(f"{shell.base}/collections", cookies=shell.cookies())

        # A browser session carries no scope vocabulary; the index filters rows
        # by the viewer, so authentication alone is the read gate.
        assert response.status_code == 200

    async def test_a_session_manages_only_its_own_collections(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        browser = FakeBrowser(
            {
                "alice-session": BrowserIdentity(
                    principal=Principal(subject="alice", scopes=frozenset()),
                    csrf_token=CSRF_ALICE,
                    csrf_digest=hashlib.sha256(CSRF_ALICE.encode("utf-8")).hexdigest(),
                ),
                "bob-session": BrowserIdentity(
                    principal=Principal(subject="bob", scopes=frozenset()),
                    csrf_token=CSRF_BOB,
                    csrf_digest=hashlib.sha256(CSRF_BOB.encode("utf-8")).hexdigest(),
                ),
            }
        )
        async with sqlite_shell(tmp_path, monkeypatch, browser=browser) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                document = await Calls.create_document(shell, client, title="Member")
                own = await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data=Forms.add(document["document"]["id"]),
                    cookies=shell.cookies(),
                )
                foreign = await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data={**Forms.add(document["document"]["id"]), "csrf_token": CSRF_BOB},
                    cookies=shell.cookies(subject="bob"),
                )

        assert own.status_code == 303
        assert foreign.status_code == 403

    async def test_an_unknown_collection_is_404(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                response = await client.get(
                    f"{shell.base}/collections/{uuid4()}", cookies=shell.cookies()
                )

        assert response.status_code == 404


class TestLocalization:
    """Arabic is right-to-left and its catalogue is really loaded."""

    async def test_the_collection_pages_render_arabic_rtl(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await create_collection(shell, client)
                cookies = {**shell.cookies(), LOCALE_COOKIE: "ar"}
                index = await client.get(f"{shell.base}/collections", cookies=cookies)
                detail = await client.get(
                    f"{shell.base}/collections/{collection['id']}", cookies=cookies
                )

        assert index.status_code == 200
        assert 'lang="ar" dir="rtl"' in index.text
        assert "المجموعات" in index.text
        assert detail.status_code == 200
        assert 'dir="rtl"' in detail.text
        assert "الأعضاء" in detail.text

    def test_the_stylesheet_stays_logical(self) -> None:
        sheet = (
            Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web/static/cms.css"
        ).read_text(encoding="utf-8")
        for physical in (
            "margin-left",
            "margin-right",
            "padding-left",
            "padding-right",
            "float: left",
            "float: right",
            "text-align: left",
            "text-align: right",
        ):
            assert physical not in sheet, physical
