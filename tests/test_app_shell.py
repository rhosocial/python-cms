# tests/test_app_shell.py
"""The application shell end to end, on fakes and on SQLite.

No PostgreSQL and no Keycloak: the identity resolver is a fake that maps one
bearer string to a principal, and the storage is either in-memory or a real
SQLite backend through the same ActiveRecord stack.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.security.base import Principal as FrameworkPrincipal
from sqlite_support import SqliteEnvironment, SqliteStorage
from support import Editors, Identifiers

from rhosocial.cms.adapters.identity.base import Principal
from rhosocial.cms.app import CmsApplications, UnsupportedSurfaceError
from rhosocial.cms.container import Container, Repositories
from rhosocial.cms.repositories import (
    DocumentDetail,
    InMemoryCollectionMemberRepository,
    InMemoryCollectionRepository,
    InMemoryDocumentRepository,
    InMemoryDraftRepository,
    InMemoryPublicationRepository,
    InMemorySuggestionRepository,
)
from rhosocial.cms.services import Clock, FixedClock
from rhosocial.cms.settings import Settings

ALL_SCOPES = frozenset(
    {
        "cms.collections:read",
        "cms.collections:write",
        "cms.documents:read",
        "cms.documents:write",
        "cms.drafts:write",
        "cms.publications:write",
        "cms.suggestions:write",
    }
)
FORBIDDEN_MCP_FIELDS = frozenset(
    {"user_id", "tenant_id", "subject", "sub", "token", "credential", "password"}
)


class NoopStorage:
    """A storage seam that opens nothing, for the in-memory shells."""

    def __init__(self) -> None:
        self.opened = False
        self.closed = False

    async def open(self) -> None:
        self.opened = True

    async def close(self) -> None:
        self.closed = True

    async def ping(self, timeout_seconds: float = 2.0) -> bool:
        return True

    @asynccontextmanager
    async def connection(self, timeout: float | None = None) -> AsyncIterator[None]:
        yield None


class FakeIdentity:
    """One token maps to one principal; everything else is refused.

    A test that needs several callers (the audience tests do) passes its own
    token table; the default is the single author used by the surface tests.
    """

    def __init__(self, tokens: dict[str, Principal] | None = None) -> None:
        self._tokens = tokens or {
            "alice-token": Principal(subject="alice", scopes=ALL_SCOPES),
        }

    async def resolve_bearer(self, token: str) -> Principal | None:
        return self._tokens.get((token or "").strip())

    async def resolve_request(
        self, cookies: dict[str, str], headers: dict[str, str]
    ) -> Principal | None:
        return None


class Environments:
    """Settings builders shared by the shell tests."""

    @staticmethod
    def settings(tmp_path: Path, **overrides: str) -> Settings:
        values = {
            "CMS_IDENTITY_SYSTEM": "agentplane",
            "CMS_IDENTITY_OAUTH_ISSUER": "https://keycloak.example.com/realms/rhosocial",
            "CMS_IDENTITY_RESOURCE": "https://cms.example.com",
            "CMS_PUBLIC_URL": "https://cms.example.com",
            "CMS_MEDIA_LOCAL_ROOT": str(tmp_path / "media"),
            "CMS_MEDIA_LOCAL_URL_BASE": "/media",
            **overrides,
        }
        return Settings.from_env(values)


def memory_repositories(
    *,
    documents: InMemoryDocumentRepository | None = None,
    publications: InMemoryPublicationRepository | None = None,
) -> Repositories:
    """Every port backed by an in-memory fake."""
    return Repositories(
        collections=InMemoryCollectionRepository(),
        collection_members=InMemoryCollectionMemberRepository(),
        documents=documents or InMemoryDocumentRepository(),
        drafts=InMemoryDraftRepository(),
        publications=publications or InMemoryPublicationRepository(),
        suggestions=InMemorySuggestionRepository(),
    )


def memory_shell(settings: Settings, *, clock: Clock | None = None) -> Shell:
    """A shell over the in-memory ports, for surface behaviour."""
    return Shell(settings, repositories=memory_repositories(), clock=clock)


class Shell:
    """One assembled CMS: container, applications and a REST client."""

    def __init__(
        self,
        settings: Settings,
        *,
        storage: Any = None,
        repositories: Repositories | None = None,
        identity: FakeIdentity | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.settings = settings
        self.identity = identity if identity is not None else FakeIdentity()
        self.storage = storage if storage is not None else NoopStorage()
        self.container = Container.from_settings(
            settings,
            storage=self.storage,
            identity=self.identity,
            repositories=repositories,
            clock=clock,
        )
        self.applications = CmsApplications.from_container(self.container)
        self.app = FastAPI()
        self.applications.mount_rest(self.app, prefix=settings.base_path, probes=False)

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer alice-token"}

    def headers_for(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver",
        )


class SqliteShell:
    """A :class:`Shell` over a real SQLite backend, opened around one test.

    The environment is prepared on entry and released on exit, so a test body
    only sees the assembled shell -- the same ActiveRecord repositories the
    PostgreSQL deployment uses, with the two test-only model adaptations.
    """

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        identity: FakeIdentity | None = None,
        clock: Clock | None = None,
        **settings: str,
    ) -> None:
        self._database = tmp_path / "cms.sqlite3"
        self._tmp_path = tmp_path
        self._monkeypatch = monkeypatch
        self._identity = identity
        self._clock = clock
        self._settings = settings
        self._environment: SqliteEnvironment | None = None

    async def __aenter__(self) -> Shell:
        environment = SqliteEnvironment(self._database)
        environment.adapt(self._monkeypatch)
        storage = await environment.prepare()
        self._environment = environment
        return Shell(
            Environments.settings(self._tmp_path, **self._settings),
            storage=storage,
            repositories=Container.repositories_from(storage),
            identity=self._identity,
            clock=self._clock,
        )

    async def __aexit__(self, *exc_info: object) -> None:
        if self._environment is not None:
            await self._environment.release()


class TestAssembly:
    """The specs, the surfaces and the container agree on one declaration."""

    async def test_the_container_selects_the_production_storage(self, tmp_path: Path) -> None:
        from rhosocial.cms.storage import PostgresStorage

        container = Container.from_settings(
            Environments.settings(tmp_path),
            identity=FakeIdentity(),
        )

        assert isinstance(container.storage, PostgresStorage)
        assert container.manages_identity_backend is False

    async def test_the_postgres_storage_carries_the_schema_as_default_schema(
        self, tmp_path: Path
    ) -> None:
        """``CMS_DB_SCHEMA`` is a connection setting, not a model constant."""
        from rhosocial.cms.storage import PostgresStorage

        settings = Environments.settings(tmp_path, CMS_DB_SCHEMA="tenant_cms")

        config = PostgresStorage(settings).connection_config()

        assert config.default_schema == "tenant_cms"
        # The schema qualifies object references; the session's search_path is
        # never set by the CMS (a backend that still has the field leaves it
        # unset).
        assert getattr(config, "search_path", None) is None

    async def test_the_local_identity_backend_carries_the_cms_schema(self, tmp_path: Path) -> None:
        """The standalone identity tables live in the CMS schema, not a second one."""
        from rhosocial.cms.container import LocalIdentityBootstrap

        settings = Environments.settings(
            tmp_path,
            CMS_IDENTITY_SYSTEM="local",
            CMS_IDENTITY_OAUTH_ISSUER="",
            CMS_IDENTITY_RESOURCE="",
            CMS_IDENTITY_SESSION_SECRET="the-standalone-session-secret",
            CMS_DB_SCHEMA="tenant_cms",
        )

        config = LocalIdentityBootstrap(settings).connection_config()

        assert config.default_schema == "tenant_cms"
        assert config.database == settings.database.name
        assert getattr(config, "search_path", None) is None

    async def test_the_surfaces_carry_the_declared_actions(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        rest_ids = {row["id"] for row in shell.applications.inventory("rest")}
        mcp_ids = {row["id"] for row in shell.applications.inventory("mcp")}

        assert rest_ids == {
            "collection.create",
            "collection.list",
            "document.autosave",
            "document.begin_edit",
            "document.create",
            "document.diff",
            "document.discard_edit",
            "document.editing_sessions",
            "document.get",
            "document.list",
            "document.narration",
            "document.publish",
            "document.restore",
            "document.save",
            "document.share",
            "document.tags",
            "document.takeover_edit",
            "document.unpublish",
            "document.version",
            "document.versions",
            "suggestion.accept",
            "suggestion.create",
            "suggestion.list",
            "suggestion.reject",
            "tag.cleanup",
            "tag.list",
            "tag.merge",
            "tag.rename",
            "tag.update",
            "site.route.bind",
            "site.route.list",
            "site.route.unbind",
        }
        assert mcp_ids == {
            "collection.create",
            "collection.list",
            "document.autosave",
            "document.begin_edit",
            "document.create",
            "document.create_draft",
            "document.discard_edit",
            "document.editing_sessions",
            "document.get",
            "document.list",
            "document.section",
            "document.tags",
            "document.takeover_edit",
            "search.query",
            "search.suggest",
            "suggestion.create",
            "tag.cleanup",
            "tag.list",
            "tag.merge",
            "tag.rename",
            "tag.update",
            "site.route.bind",
            "site.route.list",
            "site.route.unbind",
        }

    async def test_every_declared_surface_has_its_binding(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        for spec in shell.applications.specs:
            if "rest" in spec.surfaces:
                assert spec.rest is not None, spec.id
            if "mcp" in spec.surfaces:
                assert spec.mcp is not None, spec.id

    async def test_every_rest_binding_is_a_route(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))
        paths = shell.app.openapi()["paths"]

        for spec in shell.applications.specs:
            if spec.rest is None:
                continue
            path = f"/api/v1{spec.rest.path}"
            assert path in paths, spec.id
            assert spec.rest.method.lower() in paths[path], spec.id

    async def test_every_mcp_binding_is_a_tool(self, tmp_path: Path) -> None:
        from mcp.server.mcpserver import MCPServer

        shell = memory_shell(Environments.settings(tmp_path))
        server = MCPServer("test")
        shell.applications.mount_mcp(server)

        tools = set(server._tool_manager._tools)
        expected = {spec.mcp.tool for spec in shell.applications.specs if spec.mcp is not None}
        assert tools == expected
        assert "cms_documents_publish" not in tools
        assert "cms_documents_save" not in tools
        assert "cms_documents_version" not in tools

    async def test_the_mcp_schema_carries_no_credential_or_identity_field(
        self, tmp_path: Path
    ) -> None:
        from mcp.server.mcpserver import MCPServer

        shell = memory_shell(Environments.settings(tmp_path))
        server = MCPServer("test")
        shell.applications.mount_mcp(server)

        for name, tool in server._tool_manager._tools.items():
            properties = set(tool.parameters.get("properties", {}))
            assert not properties & FORBIDDEN_MCP_FIELDS, name

    async def test_a_disabled_surface_is_not_mounted(self, tmp_path: Path) -> None:
        shell = Shell(Environments.settings(tmp_path, CMS_ENABLE_MCP="0"))

        assert shell.applications.mcp is None
        assert shell.applications.rest is not None

    async def test_the_same_action_answers_on_both_surfaces(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        async with shell.client() as client:
            created = await client.post(
                "/api/v1/documents",
                json={"slug": "notes", "title": "Notes"},
                headers=shell.headers,
            )
        document_id = created.json()["document"]["id"]
        ctx = ActionContext(
            identity=FrameworkPrincipal(subject="alice", scopes=ALL_SCOPES),
            input={"document_id": document_id},
        )

        view = await shell.applications.dispatch_on("mcp", "document.get", ctx)

        assert view.document.id == UUID(document_id)
        assert view.head is not None
        assert view.head.version_no == 1


class TestUnsupportedSurface:
    """An action asked for on a surface it does not carry says so explicitly."""

    async def test_a_rest_only_action_on_mcp_is_unsupported(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        with pytest.raises(UnsupportedSurfaceError) as caught:
            await shell.applications.dispatch_on(
                "mcp",
                "document.publish",
                ActionContext(),
            )

        assert caught.value.code == "unsupported"
        assert caught.value.surface == "mcp"

    async def test_the_web_surface_is_unsupported_in_this_slice(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        with pytest.raises(UnsupportedSurfaceError) as caught:
            await shell.applications.dispatch_on(
                "web",
                "collection.list",
                ActionContext(),
            )

        assert caught.value.code == "unsupported"


class TestRestSurface:
    """The REST adapter over the in-memory ports."""

    async def test_unauthenticated_is_401(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        async with shell.client() as client:
            response = await client.get(f"/api/v1/documents/{Identifiers.DOCUMENT}")

        assert response.status_code == 401

    async def test_collections_create_then_list(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        async with shell.client() as client:
            created = await client.post(
                "/api/v1/collections",
                json={"slug": "handbook", "name": "Handbook"},
                headers=shell.headers,
            )
            listed = await client.get("/api/v1/collections", headers=shell.headers)

        assert created.status_code == 201
        assert created.json()["slug"] == "handbook"
        assert created.json()["created_by"] == "alice"
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()["items"]] == [created.json()["id"]]

    async def test_documents_create_then_get(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        async with shell.client() as client:
            created = await client.post(
                "/api/v1/collections",
                json={"slug": "handbook", "name": "Handbook"},
                headers=shell.headers,
            )
            document = await client.post(
                "/api/v1/documents",
                json={
                    "slug": "getting-started",
                    "title": "Getting started",
                    "collection_id": created.json()["id"],
                },
                headers=shell.headers,
            )
            fetched = await client.get(
                f"/api/v1/documents/{document.json()['document']['id']}",
                headers=shell.headers,
            )

        assert document.status_code == 201
        assert document.json()["document"]["created_by"] == "alice"
        assert document.json()["head"]["version_no"] == 1
        assert fetched.status_code == 200
        assert fetched.json()["document"]["id"] == document.json()["document"]["id"]

    async def test_autosave_upserts_the_working_copy(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        async with shell.client() as client:
            document = await client.post(
                "/api/v1/documents",
                json={"slug": "notes", "title": "Notes"},
                headers=shell.headers,
            )
            document_id = document.json()["document"]["id"]
            first = await client.put(
                f"/api/v1/documents/{document_id}/draft",
                json={
                    "title": "Notes",
                    "blocks": [{"id": "b1", "type": "paragraph", "text": "First."}],
                },
                headers=shell.headers,
            )
            second = await client.put(
                f"/api/v1/documents/{document_id}/draft",
                json={
                    "title": "Notes",
                    "blocks": [{"id": "b1", "type": "paragraph", "text": "Second."}],
                    "expected_revision": first.json()["revision"],
                },
                headers=shell.headers,
            )
            fetched = await client.get(
                f"/api/v1/documents/{document_id}",
                headers=shell.headers,
            )

        assert first.status_code == 200
        assert first.json()["revision"] == 1
        assert second.status_code == 200
        assert second.json()["revision"] == 2
        # Autosave never moves the head: still exactly one version.
        assert fetched.json()["document"]["revision"] == 1
        assert fetched.json()["head"]["version_no"] == 1

    async def test_a_stale_autosave_is_a_conflict(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        async with shell.client() as client:
            document = await client.post(
                "/api/v1/documents",
                json={"slug": "notes", "title": "Notes"},
                headers=shell.headers,
            )
            document_id = document.json()["document"]["id"]
            await client.put(
                f"/api/v1/documents/{document_id}/draft",
                json={"title": "Notes", "blocks": []},
                headers=shell.headers,
            )
            stale = await client.put(
                f"/api/v1/documents/{document_id}/draft",
                json={"title": "Notes", "blocks": [], "expected_revision": 7},
                headers=shell.headers,
            )

        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "autosave_conflict"

    async def test_empty_metadata_is_validated_against_the_collection_schema(
        self, tmp_path: Path
    ) -> None:
        shell = memory_shell(Environments.settings(tmp_path))
        schema = {
            "type": "object",
            "properties": {"clause": {"type": "string"}},
            "required": ["clause"],
        }

        async with shell.client() as client:
            collection = await client.post(
                "/api/v1/collections",
                json={"slug": "handbook", "name": "Handbook", "metadata_schema": schema},
                headers=shell.headers,
            )
            collection_id = collection.json()["id"]
            explicit_empty = await client.post(
                "/api/v1/documents",
                json={
                    "slug": "explicit-empty",
                    "title": "Explicit empty",
                    "collection_id": collection_id,
                    "metadata": {},
                },
                headers=shell.headers,
            )
            absent = await client.post(
                "/api/v1/documents",
                json={
                    "slug": "absent",
                    "title": "Absent",
                    "collection_id": collection_id,
                },
                headers=shell.headers,
            )

        assert explicit_empty.status_code == 422
        assert explicit_empty.json()["error"]["code"] == "metadata_invalid"
        assert "clause" in explicit_empty.json()["error"]["message"]
        # Absent metadata is not a way around the required fields either.
        assert absent.status_code == 422
        assert absent.json()["error"]["code"] == "metadata_invalid"

    async def test_missing_document_is_404(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        async with shell.client() as client:
            response = await client.get(
                f"/api/v1/documents/{Identifiers.OTHER_DOCUMENT}",
                headers=shell.headers,
            )

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "document_not_found"

    async def test_the_base_url_prefix_is_kept(self, tmp_path: Path) -> None:
        shell = memory_shell(
            Environments.settings(tmp_path, CMS_PUBLIC_URL="http://testserver/cms")
        )

        async with shell.client() as client:
            prefixed = await client.get("/cms/api/v1/collections", headers=shell.headers)
            bare = await client.get("/api/v1/collections", headers=shell.headers)

        assert prefixed.status_code == 200
        assert bare.status_code == 404
        assert shell.container.site.url("a/x") == "http://testserver/cms/a/x"


class McpCalls:
    """Helpers shared by the MCP surface tests: a mounted server and its token."""

    @staticmethod
    def server(shell: Shell) -> Any:
        """The MCP kernel with this shell's tools mounted."""
        from mcp.server.mcpserver import MCPServer

        server = MCPServer("test")
        shell.applications.mount_mcp(server)
        return server

    @staticmethod
    def token() -> Any:
        """The SDK access token the MCP tools read from the auth context."""
        from mcp.server.auth.provider import AccessToken

        return AccessToken(
            token="alice-token",
            client_id="test-client",
            subject="alice",
            scopes=sorted(ALL_SCOPES),
        )

    @staticmethod
    def text_of(result: Any) -> str:
        """The concatenated text content of one tool result."""
        return " ".join(getattr(block, "text", "") for block in result.content)

    @staticmethod
    def json_of(result: Any) -> Any:
        """The JSON payload of a successful tool result's first text block."""
        return json.loads(result.content[0].text)


class TestMcpSurface(McpCalls):
    """Calls over the MCP tool schema and results, not just the internal dispatch."""

    async def test_a_rest_only_action_answers_unsupported_over_mcp(self, tmp_path: Path) -> None:
        from mcp import Client

        shell = memory_shell(Environments.settings(tmp_path))
        async with Client(self.server(shell)) as client:
            result = await client.call_tool("cms_documents_publish", {})

        assert result.is_error
        assert result.structured_content == {
            "error": {
                "code": "unsupported",
                "action": "document.publish",
                "surface": "mcp",
            }
        }
        assert "unsupported" in self.text_of(result)
        assert "document.publish" in self.text_of(result)

    async def test_the_refused_tool_keeps_its_scope_for_the_transport(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        scopes = shell.applications.mcp_tool_scopes()

        # The transport must let the call reach the refusal instead of
        # answering 403 for a tool it has never heard of.
        assert scopes["cms_documents_publish"] == "cms.publications:write"
        assert scopes["cms_documents_unpublish"] == "cms.publications:write"
        assert scopes["cms_documents_save"] == "cms.documents:write"
        assert scopes["cms_documents_version"] == "cms.documents:read"

    async def test_autosave_accepts_blocks_and_reports_the_conflict_over_mcp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import rhosocial.agentplane.shell.mcp.async_ as mcp_shell
        from mcp import Client

        shell = memory_shell(Environments.settings(tmp_path))
        async with shell.client() as http:
            created = await http.post(
                "/api/v1/documents",
                json={"slug": "notes", "title": "Notes"},
                headers=shell.headers,
            )
        document_id = created.json()["document"]["id"]
        monkeypatch.setattr(mcp_shell, "get_access_token", self.token)

        async with Client(self.server(shell)) as client:
            tools = await client.list_tools()
            autosave = next(tool for tool in tools.tools if tool.name == "cms_documents_autosave")
            first = await client.call_tool(
                "cms_documents_autosave",
                {"document_id": document_id, "title": "Notes", "blocks": []},
            )
            stale = await client.call_tool(
                "cms_documents_autosave",
                {
                    "document_id": document_id,
                    "title": "Notes",
                    "blocks": [],
                    "expected_revision": 9,
                },
            )

        # The args model follows the ActionSpec input: blocks is the same JSON
        # array REST accepts, not an opaque string.
        assert autosave.input_schema["properties"]["blocks"]["type"] == "array"
        assert not first.is_error
        assert stale.is_error
        assert "autosave_conflict" in self.text_of(stale)


class TestPublicationPointer:
    """Publishing through REST moves one pointer and never a version."""

    async def test_publish_switches_the_active_pointer_and_unpublish_stops_it(
        self, tmp_path: Path
    ) -> None:
        editor = Editors.with_versions(2)
        repositories = memory_repositories(
            documents=InMemoryDocumentRepository(
                [DocumentDetail(document=editor.document, head=editor.history.latest())],
                editors=[editor],
            ),
            publications=InMemoryPublicationRepository(editors=[editor]),
        )
        shell = Shell(
            Environments.settings(tmp_path),
            repositories=repositories,
            clock=FixedClock(datetime(2026, 12, 21, 10, 0, tzinfo=UTC)),
        )
        first, second = editor.history.versions
        base = f"/api/v1/documents/{editor.document.id}/publications"

        async with shell.client() as client:
            published_first = await client.post(
                base,
                json={"version_id": str(first.id)},
                headers=shell.headers,
            )
            published_second = await client.post(
                base,
                json={"version_id": str(second.id)},
                headers=shell.headers,
            )
            active = await repositories.publications.get_active(editor.document.id, "web")
            history = await repositories.publications.history(editor.document.id)
            unpublished = await client.delete(f"{base}/web", headers=shell.headers)
            after = await repositories.publications.get_active(editor.document.id, "web")

        assert published_first.status_code == 201
        assert published_first.json()["version_id"] == str(first.id)
        assert published_second.status_code == 201
        assert active is not None and active.version_id == second.id
        assert [item.active for item in history] == [False, True]
        assert unpublished.status_code == 200
        assert unpublished.json()["active"] is False
        assert after is None


class TestSqliteStorage:
    """A real ActiveRecord backend, over SQLite, behind the same actions."""

    async def test_rest_round_trip_on_sqlite(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        environment = SqliteEnvironment(tmp_path / "cms.sqlite3")
        environment.adapt(monkeypatch)
        storage: SqliteStorage = await environment.prepare()
        try:
            shell = Shell(
                Environments.settings(tmp_path),
                storage=storage,
                repositories=Container.repositories_from(storage),
            )
            async with shell.client() as client:
                collection = await client.post(
                    "/api/v1/collections",
                    json={
                        "slug": "handbook",
                        "name": "Handbook",
                        "metadata_schema": {
                            "type": "object",
                            "properties": {"clause": {"type": "string"}},
                            "required": ["clause"],
                        },
                    },
                    headers=shell.headers,
                )
                document = await client.post(
                    "/api/v1/documents",
                    json={
                        "slug": "clause-1",
                        "title": "Clause 1",
                        "collection_id": collection.json()["id"],
                        "metadata": {"clause": "1.1"},
                    },
                    headers=shell.headers,
                )
                fetched = await client.get(
                    f"/api/v1/documents/{document.json()['document']['id']}",
                    headers=shell.headers,
                )
                listed = await client.get("/api/v1/collections", headers=shell.headers)

            assert collection.status_code == 201
            assert document.status_code == 201
            assert document.json()["document"]["metadata"] == {"clause": "1.1"}
            assert document.json()["document"]["metadata_schema_version"] == 1
            assert fetched.status_code == 200
            assert fetched.json()["head"]["id"] == document.json()["head"]["id"]
            assert [item["slug"] for item in listed.json()["items"]] == ["handbook"]
        finally:
            await environment.release()


class TestContainerLifecycle:
    """Opening and closing belongs to the container, not to a request."""

    async def test_start_opens_and_stop_closes(self, tmp_path: Path) -> None:
        from rhosocial.cms.container import AsyncContainer

        storage = NoopStorage()
        async_container = AsyncContainer.from_settings(
            Environments.settings(tmp_path),
            storage=storage,
            identity=FakeIdentity(),
        )

        container = await async_container.start()
        await async_container.stop()

        assert storage.opened
        assert storage.closed
        assert container.settings.surfaces.rest

    async def test_media_registry_registers_local_always(self, tmp_path: Path) -> None:
        shell = memory_shell(Environments.settings(tmp_path))

        assert shell.container.media.names == ("local",)

    async def test_media_registry_adds_s3_when_enabled(self, tmp_path: Path) -> None:
        shell = Shell(
            Environments.settings(
                tmp_path,
                CMS_MEDIA_PROVIDERS="local,s3",
                CMS_MEDIA_S3_BUCKET="cms-media",
            )
        )

        assert shell.container.media.names == ("local", "s3")


class TestExplicitSave:
    """R5/R6: save promotes the draft; a stale base or revision is a 409."""

    async def test_saving_the_draft_appends_an_immutable_version(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with SqliteShell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await client.post(
                    "/api/v1/documents",
                    json={"slug": "notes", "title": "Notes"},
                    headers=shell.headers,
                )
                document_id = created.json()["document"]["id"]
                autosaved = await client.put(
                    f"/api/v1/documents/{document_id}/draft",
                    json={
                        "title": "Notes",
                        "blocks": [{"id": "b1", "type": "paragraph", "text": "Committed."}],
                    },
                    headers=shell.headers,
                )
                saved = await client.post(
                    f"/api/v1/documents/{document_id}/versions",
                    json={"expected_revision": 1},
                    headers=shell.headers,
                )
                fetched = await client.get(
                    f"/api/v1/documents/{document_id}",
                    headers=shell.headers,
                )
                again = await client.post(
                    f"/api/v1/documents/{document_id}/versions",
                    json={},
                    headers=shell.headers,
                )

            assert autosaved.status_code == 200
            assert saved.status_code == 201
            assert saved.json()["head"]["version_no"] == 2
            assert saved.json()["document"]["revision"] == 2
            assert saved.json()["head"]["blocks"][0]["content"][0]["text"] == "Committed."
            assert fetched.json()["head"]["version_no"] == 2
            # The working copy became the version; there is nothing left to commit.
            assert again.status_code == 404
            assert again.json()["error"]["code"] == "draft_not_found"

    async def test_a_stale_base_or_revision_is_a_conflict(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with SqliteShell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await client.post(
                    "/api/v1/documents",
                    json={"slug": "notes", "title": "Notes"},
                    headers=shell.headers,
                )
                document_id = created.json()["document"]["id"]
                first_version = created.json()["head"]["id"]
                await client.put(
                    f"/api/v1/documents/{document_id}/draft",
                    json={"title": "Notes", "blocks": []},
                    headers=shell.headers,
                )
                # The draft matches head 1, but the caller saw revision 0.
                stale_revision = await client.post(
                    f"/api/v1/documents/{document_id}/versions",
                    json={"expected_revision": 0},
                    headers=shell.headers,
                )
                await client.post(
                    f"/api/v1/documents/{document_id}/versions",
                    json={"expected_revision": 1},
                    headers=shell.headers,
                )
                # A working copy still derived from version 1 cannot overwrite head 2.
                await client.put(
                    f"/api/v1/documents/{document_id}/draft",
                    json={
                        "title": "Notes",
                        "blocks": [],
                        "base_version_id": first_version,
                    },
                    headers=shell.headers,
                )
                stale_base = await client.post(
                    f"/api/v1/documents/{document_id}/versions",
                    json={},
                    headers=shell.headers,
                )

            assert stale_revision.status_code == 409
            assert stale_revision.json()["error"]["code"] == "revision_conflict"
            assert stale_base.status_code == 409
            assert stale_base.json()["error"]["code"] == "stale_version"

    async def test_a_suggestion_is_stored_without_touching_the_head(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with SqliteShell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await client.post(
                    "/api/v1/documents",
                    json={"slug": "notes", "title": "Notes"},
                    headers=shell.headers,
                )
                document_id = created.json()["document"]["id"]
                head = created.json()["head"]["id"]
                proposed = await client.post(
                    f"/api/v1/documents/{document_id}/suggestions",
                    json={
                        "base_version_id": head,
                        "proposed_blocks": [{"id": "b1", "type": "paragraph", "text": "Proposed."}],
                        "note": "Tighten this.",
                    },
                    headers=shell.headers,
                )
                fetched = await client.get(
                    f"/api/v1/documents/{document_id}",
                    headers=shell.headers,
                )
                no_second_version = await client.get(
                    f"/api/v1/documents/{document_id}/versions/2",
                    headers=shell.headers,
                )

            assert proposed.status_code == 201
            assert proposed.json()["status"] == "open"
            assert proposed.json()["base_version_id"] == head
            assert proposed.json()["applied_version_id"] is None
            assert fetched.json()["document"]["revision"] == 1
            assert fetched.json()["head"]["id"] == head
            assert no_second_version.status_code == 404


class TestVersionPermalink:
    """R10: one immutable version is served by number and by id."""

    async def test_a_version_is_served_by_number_and_by_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with SqliteShell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await client.post(
                    "/api/v1/documents",
                    json={"slug": "notes", "title": "Notes"},
                    headers=shell.headers,
                )
                document_id = created.json()["document"]["id"]
                await client.put(
                    f"/api/v1/documents/{document_id}/draft",
                    json={"title": "Notes", "blocks": []},
                    headers=shell.headers,
                )
                saved = await client.post(
                    f"/api/v1/documents/{document_id}/versions",
                    json={"expected_revision": 1},
                    headers=shell.headers,
                )
                head_id = saved.json()["head"]["id"]
                by_number = await client.get(
                    f"/api/v1/documents/{document_id}/versions/1",
                    headers=shell.headers,
                )
                by_id = await client.get(
                    f"/api/v1/documents/{document_id}/versions/{head_id}",
                    headers=shell.headers,
                )
                missing = await client.get(
                    f"/api/v1/documents/{document_id}/versions/99",
                    headers=shell.headers,
                )
                malformed = await client.get(
                    f"/api/v1/documents/{document_id}/versions/not-a-version",
                    headers=shell.headers,
                )

            assert by_number.status_code == 200
            assert by_number.json()["version_no"] == 1
            assert by_id.status_code == 200
            assert by_id.json()["id"] == head_id
            assert by_id.json()["version_no"] == 2
            assert missing.status_code == 404
            assert missing.json()["error"]["code"] == "version_not_found"
            assert malformed.status_code == 404
            assert malformed.json()["error"]["code"] == "version_not_found"


class TestSubjectAwareReads:
    """R11: list/get only return documents the caller's audience admits."""

    @staticmethod
    def identity() -> FakeIdentity:
        return FakeIdentity(
            {
                "alice-token": Principal(subject="alice", scopes=ALL_SCOPES),
                "bob-token": Principal(
                    subject="bob",
                    scopes=ALL_SCOPES,
                    groups=frozenset({"editors"}),
                ),
                "carol-token": Principal(subject="carol", scopes=ALL_SCOPES),
            }
        )

    @staticmethod
    def audiences() -> dict[str, dict[str, object]]:
        return {
            "private": {},
            "users": {"audience": "users", "subjects": ["bob"]},
            "groups": {"audience": "groups", "subjects": ["editors"]},
            "org": {"audience": "organization"},
            "public": {"audience": "public"},
            "expired": {
                "audience": "public",
                "expires_at": "2020-01-01T00:00:00Z",
            },
        }

    async def test_list_and_get_return_only_the_caller_audience(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        expected = {
            # audience: (bob may read, carol may read)
            "private": (False, False),
            "users": (True, False),
            "groups": (True, False),
            "org": (True, True),
            "public": (True, True),
            "expired": (False, False),
        }
        async with SqliteShell(tmp_path, monkeypatch, identity=self.identity()) as shell:
            async with shell.client() as client:
                ids: dict[str, str] = {}
                for name, visibility in self.audiences().items():
                    response = await client.post(
                        "/api/v1/documents",
                        json={
                            "slug": name,
                            "title": name.title(),
                            "visibility": visibility,
                        },
                        headers=shell.headers,
                    )
                    assert response.status_code == 201, response.text
                    ids[name] = response.json()["document"]["id"]

                alice_gets = {
                    name: await client.get(
                        f"/api/v1/documents/{document_id}", headers=shell.headers
                    )
                    for name, document_id in ids.items()
                }
                bob_gets = {
                    name: await client.get(
                        f"/api/v1/documents/{document_id}",
                        headers=shell.headers_for("bob-token"),
                    )
                    for name, document_id in ids.items()
                }
                carol_gets = {
                    name: await client.get(
                        f"/api/v1/documents/{document_id}",
                        headers=shell.headers_for("carol-token"),
                    )
                    for name, document_id in ids.items()
                }
                alice_list = await client.get("/api/v1/documents", headers=shell.headers)
                bob_list = await client.get(
                    "/api/v1/documents", headers=shell.headers_for("bob-token")
                )
                carol_list = await client.get(
                    "/api/v1/documents", headers=shell.headers_for("carol-token")
                )
                named_user = await client.get(
                    "/api/v1/documents?user_id=bob", headers=shell.headers
                )
                named_subject = await client.get(
                    "/api/v1/documents?subject=bob", headers=shell.headers
                )

            # The owner keeps its own documents, expired or not.
            assert all(response.status_code == 200 for response in alice_gets.values())
            for name, (bob, carol) in expected.items():
                assert bob_gets[name].status_code == (200 if bob else 404), name
                assert carol_gets[name].status_code == (200 if carol else 404), name
            assert len(alice_list.json()["items"]) == 6
            assert len(bob_list.json()["items"]) == 4
            assert len(carol_list.json()["items"]) == 2
            # Identity is a property of the credential, never a query field.
            assert named_user.status_code == 422
            assert named_subject.status_code == 422


class TestMcpContentTools(McpCalls):
    """M2/M3/M4: section reads, draft creation and suggestions over MCP."""

    async def test_section_reads_one_bounded_slice(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import rhosocial.agentplane.shell.mcp.async_ as mcp_shell
        from mcp import Client

        async with SqliteShell(tmp_path, monkeypatch) as shell:
            async with shell.client() as http:
                created = await http.post(
                    "/api/v1/documents",
                    json={
                        "slug": "long",
                        "title": "Long",
                        "blocks": [
                            {"id": "h1", "type": "heading", "level": 1, "text": "Intro"},
                            {"id": "p1", "type": "paragraph", "text": "A" * 5_000},
                            {"id": "h2", "type": "heading", "level": 1, "text": "Next"},
                            {"id": "p2", "type": "paragraph", "text": "Short."},
                        ],
                    },
                    headers=shell.headers,
                )
            document_id = created.json()["document"]["id"]
            monkeypatch.setattr(mcp_shell, "get_access_token", self.token)
            async with Client(self.server(shell)) as client:
                cut = await client.call_tool(
                    "cms_documents_section",
                    {"document_id": document_id, "anchor": "h1", "max_chars": 300},
                )
                whole = await client.call_tool(
                    "cms_documents_section",
                    {"document_id": document_id, "anchor": "h2"},
                )
                missing = await client.call_tool(
                    "cms_documents_section",
                    {"document_id": document_id, "anchor": "no-such-block"},
                )

        bounded = self.json_of(cut)
        assert bounded["anchor"] == "h1"
        assert bounded["title"] == "Intro"
        assert bounded["truncated"] is True
        assert len(bounded["text"]) == 300
        # The section stops at the next heading of the same level.
        assert "Next" not in bounded["text"]
        assert self.json_of(whole)["truncated"] is False
        assert missing.is_error
        assert "block_not_found" in self.text_of(missing)

    async def test_create_draft_returns_links_from_the_configured_base(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import rhosocial.agentplane.shell.mcp.async_ as mcp_shell
        from mcp import Client

        async with SqliteShell(tmp_path, monkeypatch) as shell:
            monkeypatch.setattr(mcp_shell, "get_access_token", self.token)
            async with Client(self.server(shell)) as client:
                created = await client.call_tool(
                    "cms_documents_create_draft",
                    {"slug": "mcp-notes", "title": "MCP notes"},
                )
            payload = self.json_of(created)
            async with shell.client() as http:
                fetched = await http.get(
                    f"/api/v1/documents/{payload['article_id']}",
                    headers=shell.headers,
                )

        assert payload["version"] == 1
        assert payload["url"] == "https://cms.example.com/en/a/mcp-notes"
        assert payload["edit_url"] == f"https://cms.example.com/edit/{payload['article_id']}"
        assert fetched.status_code == 200
        assert fetched.json()["document"]["id"] == payload["article_id"]

    async def test_suggestions_create_never_publishes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import rhosocial.agentplane.shell.mcp.async_ as mcp_shell
        from mcp import Client

        async with SqliteShell(tmp_path, monkeypatch) as shell:
            async with shell.client() as http:
                created = await http.post(
                    "/api/v1/documents",
                    json={"slug": "notes", "title": "Notes"},
                    headers=shell.headers,
                )
            document_id = created.json()["document"]["id"]
            head = created.json()["head"]["id"]
            monkeypatch.setattr(mcp_shell, "get_access_token", self.token)
            async with Client(self.server(shell)) as client:
                proposed = await client.call_tool(
                    "cms_suggestions_create",
                    {
                        "document_id": document_id,
                        "base_version_id": head,
                        "proposed_blocks": [{"id": "b1", "type": "paragraph", "text": "Proposed."}],
                        "note": "Tighten this.",
                    },
                )
                fetched = await client.call_tool(
                    "cms_documents_get",
                    {"document_id": document_id, "format": "blocks"},
                )
            async with shell.client() as http:
                no_second_version = await http.get(
                    f"/api/v1/documents/{document_id}/versions/2",
                    headers=shell.headers,
                )

        suggestion = self.json_of(proposed)
        detail = self.json_of(fetched)
        assert suggestion["status"] == "open"
        assert suggestion["base_version_id"] == head
        assert suggestion["applied_version_id"] is None
        assert detail["document"]["revision"] == 1
        assert detail["head"]["id"] == head
        assert no_second_version.status_code == 404
