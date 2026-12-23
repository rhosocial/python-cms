# tests/test_collection_visibility.py
"""Collection visibility: the audience policy, its settings and its Web gate.

The domain value answers "who may see", never "who may write" (project rule 8).
The service carries the policy through creation and update, the Web form
replaces it, and the anonymous collection page and feed are readable exactly
for a public collection -- a private one is answered as absent.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import ValidationError
from support import Collections, Times
from test_web_surface import CSRF_ALICE, Calls, sqlite_shell

from rhosocial.cms.adapters.web.forms import ShareForm
from rhosocial.cms.domain import Audience, Viewer, Visibility
from rhosocial.cms.services import CollectionChanges, CollectionSettings


class TestCollectionAudience:
    """``Collection.is_visible_to`` is the audience question only."""

    def test_an_anonymous_reader_sees_only_a_public_collection(self) -> None:
        public = Collections.root(visibility=Visibility(audience=Audience.PUBLIC))
        private = Collections.root()
        assert public.is_visible_to(None)
        assert not private.is_visible_to(None)

    def test_organization_is_not_an_anonymous_audience(self) -> None:
        item = Collections.root(visibility=Visibility(audience=Audience.ORGANIZATION))
        assert not item.is_visible_to(None)
        assert item.is_visible_to(Viewer(subject="colleague"))

    def test_the_owner_reads_its_private_collection(self) -> None:
        item = Collections.root()
        assert item.is_visible_to(Viewer(subject="author"))
        assert not item.is_visible_to(Viewer(subject="stranger"))

    def test_named_audiences_admit_their_subjects(self) -> None:
        users = Collections.root(
            visibility=Visibility(audience=Audience.USERS, subjects=("reader",))
        )
        groups = Collections.root(
            visibility=Visibility(audience=Audience.GROUPS, subjects=("editors",))
        )
        assert users.is_visible_to(Viewer(subject="reader"))
        assert not users.is_visible_to(Viewer(subject="other"))
        assert groups.is_visible_to(Viewer(subject="other", groups=frozenset({"editors"})))
        assert not groups.is_visible_to(Viewer(subject="other"))

    def test_an_expired_public_policy_is_not_public(self) -> None:
        item = Collections.root(
            visibility=Visibility(audience=Audience.PUBLIC, expires_at=Times.START)
        )
        assert not item.is_visible_to(None, at=Times.START)


class TestSettingsCarryVisibility:
    """The create/update inputs accept a typed policy and validate it once."""

    def test_the_default_is_private(self) -> None:
        settings = CollectionSettings(slug="handbook", title="Handbook")
        assert settings.visibility.audience is Audience.PRIVATE

    def test_changes_apply_the_policy_and_keep_it_when_absent(self) -> None:
        item = Collections.root()
        changed = CollectionChanges(visibility=Visibility(audience=Audience.PUBLIC)).applied_to(
            item, actor="editor", at=Times.EDIT
        )
        assert changed.visibility.is_public_at()
        kept = CollectionChanges(title="Renamed").applied_to(item, actor="editor", at=Times.EDIT)
        assert kept.visibility == item.visibility

    def test_an_unknown_audience_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            CollectionSettings.model_validate(
                {
                    "slug": "handbook",
                    "title": "Handbook",
                    "visibility": {"audience": "everyone"},
                }
            )
        with pytest.raises(ValidationError):
            CollectionChanges.model_validate({"visibility": {"audience": "everyone"}})
        with pytest.raises(ValidationError):
            ShareForm.model_validate({"audience": "everyone"})

    def test_a_named_audience_needs_subjects(self) -> None:
        with pytest.raises(ValidationError):
            CollectionChanges.model_validate({"visibility": {"audience": "users"}})
        with pytest.raises(ValidationError):
            CollectionChanges.model_validate(
                {"visibility": {"audience": "public", "subjects": ["reader"]}}
            )


class Web:
    """Collection requests and form payloads for the Web tests."""

    @staticmethod
    async def create_collection(
        shell: Any,
        client: Any,
        *,
        slug: str = "handbook",
        visibility: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/collections",
            json={"slug": slug, "name": slug.title(), "visibility": visibility or {}},
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return cast(dict[str, Any], response.json())

    @staticmethod
    def visibility_form(
        audience: str = "public",
        *,
        subjects: str = "",
        expires_at: str = "",
        csrf: str = CSRF_ALICE,
    ) -> dict[str, str]:
        return {
            "csrf_token": csrf,
            "audience": audience,
            "subjects": subjects,
            "expires_at": expires_at,
        }


class TestWebCollectionVisibility:
    """The Web page, the Web feed and the settings form on SQLite."""

    async def test_a_public_collection_is_readable_anonymously(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await Web.create_collection(
                    shell, client, visibility={"audience": "public"}
                )
                document = await Calls.create_document(
                    shell,
                    client,
                    title="Open member",
                    visibility={"audience": "public"},
                    text="Open body.",
                )
                await Calls.publish(
                    shell, client, document["document"]["id"], document["head"]["id"]
                )
                added = await client.post(
                    f"{shell.base}/collections/{collection['id']}/members",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "document": document["document"]["id"],
                        "role": "chapter",
                    },
                    cookies=shell.cookies(),
                )
                assert added.status_code == 303, added.text
                pinned = await client.post(
                    f"{shell.base}/collections/{collection['id']}/members/"
                    f"{document['document']['id']}/pin",
                    data={"csrf_token": CSRF_ALICE, "version_id": document["head"]["id"]},
                    cookies=shell.cookies(),
                )
                assert pinned.status_code == 303, pinned.text
                page = await client.get(f"{shell.base}/collections/{collection['id']}")
                feed = await client.get(f"{shell.base}/collections/{collection['id']}/feed")

        assert page.status_code == 200
        assert "Handbook" in page.text
        assert "Members" not in page.text
        assert feed.status_code == 200
        assert "Open member" in feed.text
        assert "Open body." in feed.text

    async def test_a_private_collection_is_absent_for_anonymous_readers(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await Web.create_collection(shell, client)
                page = await client.get(f"{shell.base}/collections/{collection['id']}")
                feed = await client.get(f"{shell.base}/collections/{collection['id']}/feed")

        assert page.status_code == 404
        assert "Handbook" not in page.text
        assert feed.status_code == 404

    async def test_a_non_owner_reader_gets_404_for_a_private_collection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await Web.create_collection(shell, client)
                owner = await client.get(
                    f"{shell.base}/collections/{collection['id']}",
                    cookies=shell.cookies(),
                )
                stranger = await client.get(
                    f"{shell.base}/collections/{collection['id']}",
                    cookies=shell.cookies("bob"),
                )
                stranger_compilation = await client.get(
                    f"{shell.base}/collections/{collection['id']}/compilation",
                    cookies=shell.cookies("bob"),
                )

        assert owner.status_code == 200
        assert stranger.status_code == 404
        assert "Handbook" not in stranger.text
        assert stranger_compilation.status_code == 404

    async def test_the_web_form_replaces_the_audience(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await Web.create_collection(shell, client)
                posted = await client.post(
                    f"{shell.base}/collections/{collection['id']}/visibility",
                    data=Web.visibility_form("public"),
                    cookies=shell.cookies(),
                )
                aggregate = await shell.container.services.collection_composition.get(
                    UUID(collection["id"])
                )
                page = await client.get(f"{shell.base}/collections/{collection['id']}")
                feed = await client.get(f"{shell.base}/collections/{collection['id']}/feed")

        assert posted.status_code == 303
        assert aggregate.collection.visibility.audience is Audience.PUBLIC
        assert page.status_code == 200
        assert feed.status_code == 200

    async def test_the_web_form_refuses_an_unknown_audience(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                collection = await Web.create_collection(shell, client)
                posted = await client.post(
                    f"{shell.base}/collections/{collection['id']}/visibility",
                    data=Web.visibility_form("everyone"),
                    cookies=shell.cookies(),
                )
                aggregate = await shell.container.services.collection_composition.get(
                    UUID(collection["id"])
                )

        assert posted.status_code == 422
        assert aggregate.collection.visibility.audience is Audience.PRIVATE
