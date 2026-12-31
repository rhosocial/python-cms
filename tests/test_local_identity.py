# tests/test_local_identity.py
"""The standalone identity system end to end, offline.

A real SQLite database (no PostgreSQL), no Keycloak and no browser: the identity
tables are created by the CMS provisioning plan's own named queries on the
SQLite dialect, the library's login surface is mounted on the CMS application,
and the session cookie and local tokens are the library's real values. The
sign-in name is the profile's ``username`` (``user_infos``), a disabled profile
is refused at every door, and the token verifier stamps this deployment's
resource. One Postgres-free slice of the ``agentplane`` path is checked for the
invariant that matters: it builds the JWT verifier and never consults local
tokens.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from rhosocial.activerecord.backend.impl.sqlite.backend.async_backend import (
    AsyncSQLiteBackend,
)
from rhosocial.activerecord.backend.impl.sqlite.config import SQLiteConnectionConfig
from rhosocial.activerecord.backend.named_expression import resolve_named_expression
from rhosocial.activerecord.backend.options import ExecutionOptions
from rhosocial.activerecord.backend.schema import StatementType
from rhosocial.agentplane.security.verifier import JwtTokenVerifier
from rhosocial.user.models.identity.models import AsyncUser
from rhosocial.user.models.identity.password import AsyncPasswordAuth, hash_secret
from rhosocial.user.models.identity.profile import AsyncUserInfo
from rhosocial.user.identity.session import DISABLED_STATUS
from rhosocial.user.models.identity.token import AsyncLocalTokenIssuer, AsyncLocalTokenVerifier
from sqlite_support import SqliteEnvironment, SqliteStorage
from test_app_shell import FakeIdentity, NoopStorage, memory_repositories

from rhosocial.cms.adapters.identity.agentplane import AgentplaneIdentityResolver
from rhosocial.cms.adapters.identity.local import LocalIdentityModels
from rhosocial.cms.adapters.web.identity import AgentplaneBrowserIdentity
from rhosocial.cms.app import CmsApplications
from rhosocial.cms.container import Container
from rhosocial.cms.models.impl.postgres.migration import CREATE_QUERIES
from rhosocial.cms.models.impl.postgres.schema import CmsSchema
from rhosocial.cms.settings import Settings
from rhosocial.cms.tables import IDENTITY_TABLES

SESSION_SECRET = "the-standalone-session-secret"
PASSWORD = "correct horse battery staple"

#: The identity half of the provisioning plan, taken from the one ordered list.
IDENTITY_QUERIES: tuple[str, ...] = tuple(
    query for query in CREATE_QUERIES if "postgres.queries.identity." in query
)


def local_settings(tmp_path: Path, **overrides: str) -> Settings:
    """A standalone deployment: web on, no Keycloak, an HTTP (not Secure) cookie."""
    values = {
        "CMS_IDENTITY_SYSTEM": "local",
        "CMS_IDENTITY_SESSION_SECRET": SESSION_SECRET,
        "CMS_IDENTITY_SESSION_SECURE": "false",
        "CMS_ENABLE_WEB": "1",
        "CMS_PUBLIC_URL": "http://testserver",
        "CMS_MEDIA_LOCAL_ROOT": str(tmp_path / "media"),
        "CMS_MEDIA_LOCAL_URL_BASE": "/media",
        **overrides,
    }
    return Settings.from_env(values)


def agentplane_settings(tmp_path: Path, **overrides: str) -> Settings:
    """The unchanged Keycloak deployment, with the Web surface on."""
    values = {
        "CMS_IDENTITY_SYSTEM": "agentplane",
        "CMS_IDENTITY_OAUTH_ISSUER": "https://keycloak.example.com/realms/rhosocial",
        "CMS_IDENTITY_RESOURCE": "https://cms.example.com",
        "CMS_ENABLE_WEB": "1",
        "CMS_PUBLIC_URL": "https://cms.example.com",
        "CMS_MEDIA_LOCAL_ROOT": str(tmp_path / "media"),
        "CMS_MEDIA_LOCAL_URL_BASE": "/media",
        **overrides,
    }
    return Settings.from_env(values)


class IdentityEnvironment:
    """The standalone identity tables on one SQLite file, built by the plan."""

    def __init__(self, database: Path) -> None:
        self._database = database

    @classmethod
    async def prepare(cls, database: Path) -> IdentityEnvironment:
        """Configure the library's models and apply the plan's identity queries."""
        environment = cls(database)
        config = SQLiteConnectionConfig(database=str(database))
        for model in LocalIdentityModels.all():
            await model.configure(config, AsyncSQLiteBackend)
        backend = AsyncUser.backend()
        await backend.connect()
        options = ExecutionOptions(stmt_type=StatementType.DDL)
        for query in IDENTITY_QUERIES:
            statement = resolve_named_expression(query, backend.dialect, None)
            sql, params = statement.to_sql()
            await backend.execute(sql, params, options=options)
        return environment

    async def create_account(
        self,
        password: str,
        *,
        username: str = "alice",
        status: str = "active",
    ) -> AsyncUser:
        """One account with its profile row and one active password credential."""
        user = AsyncUser()
        await user.save()
        await AsyncUserInfo(
            user_id=user.id,
            username=username,
            email=f"{username}@example.test",
            display_name=username.title(),
            status=status,
        ).save()
        await AsyncPasswordAuth(user_id=user.id, secret_hash=hash_secret(password)).save()
        return user

    async def profile_of(self, user: AsyncUser) -> AsyncUserInfo:
        """The profile row of *user*."""
        profile = await AsyncUserInfo.find_one(user.id)
        assert profile is not None
        return profile

    async def disable(self, user: AsyncUser) -> None:
        """Flip the profile's status; nothing else about the account changes."""
        profile = await self.profile_of(user)
        profile.status = DISABLED_STATUS
        await profile.save()

    async def rename(self, user: AsyncUser, username: str) -> None:
        """Move the login name; the account row itself keeps its id."""
        profile = await self.profile_of(user)
        profile.username = username
        await profile.save()

    async def issue(self, user_id: int, scopes: tuple[str, ...]) -> Any:
        """Mint a local token through the library's issuer."""
        return await AsyncLocalTokenIssuer.issue(user_id, scopes)

    async def revoke(self, raw: str) -> int:
        """Mark one issued token revoked."""
        return await AsyncLocalTokenIssuer.revoke(token=raw)

    async def release(self) -> None:
        """Disconnect every model backend so the event loop can close."""
        for model in LocalIdentityModels.all():
            try:
                await model.backend().disconnect()
            except Exception:  # noqa: BLE001 - best-effort teardown
                pass


class LocalShell:
    """One standalone CMS deployment: REST, Web and the mounted sign-in page."""

    def __init__(self, settings: Settings, storage: SqliteStorage, identity: Any) -> None:
        self.settings = settings
        self.container = Container.from_settings(
            settings,
            storage=storage,
            identity=identity,
            repositories=Container.repositories_from(storage),
        )
        self.applications = CmsApplications.from_container(self.container)
        self.app = FastAPI()
        self.applications.mount_rest(self.app, prefix=settings.base_path, probes=False)
        self.applications.mount_web(self.app, prefix=settings.base_path)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver",
            follow_redirects=False,
        )


@asynccontextmanager
async def local_shell(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    settings: Settings | None = None,
) -> AsyncIterator[tuple[LocalShell, IdentityEnvironment, SqliteStorage]]:
    """A standalone CMS on one SQLite file, plus its identity tables."""
    resolved = settings or local_settings(tmp_path)
    database = tmp_path / "cms.sqlite3"
    cms = SqliteEnvironment(database)
    cms.adapt(monkeypatch)
    storage = await cms.prepare()
    identity = await IdentityEnvironment.prepare(database)
    try:
        shell = LocalShell(resolved, storage, Container.identity_from(resolved))
        yield shell, identity, storage
    finally:
        await identity.release()
        await cms.release()


class Requests:
    """The login flow's requests, parsed from the rendered form."""

    CSRF_FIELD = re.compile(r'name="csrf_token" value="([^"]+)"')

    @staticmethod
    async def form(client: httpx.AsyncClient, settings: Settings) -> httpx.Response:
        return await client.get(settings.login_path)

    @classmethod
    def token(cls, response: httpx.Response) -> str:
        found = cls.CSRF_FIELD.search(response.text)
        assert found is not None, response.text
        return found.group(1)

    @staticmethod
    async def login(
        client: httpx.AsyncClient,
        settings: Settings,
        *,
        username: str,
        password: str = PASSWORD,
        token: str | None = None,
        next_path: str = "/documents",
    ) -> httpx.Response:
        form = await Requests.form(client, settings)
        return await client.post(
            settings.login_path,
            data={
                "csrf_token": token if token is not None else Requests.token(form),
                "next": next_path,
                "username": username,
                "password": password,
            },
        )


class DocumentPayloads:
    """One minimal document body for the REST calls."""

    @staticmethod
    def body(slug: str) -> dict[str, Any]:
        return {
            "slug": slug,
            "title": "Notes",
            "blocks": [{"id": "b1", "type": "paragraph", "text": "Body."}],
        }


# -- the plan ------------------------------------------------------------------


class TestProvisioningPlan:
    """The identity tables are the library's DDL, in the CMS's one ordered list."""

    def test_the_plan_carries_the_identity_statements(self) -> None:
        names = {query.rsplit(".", 1)[-1] for query in IDENTITY_QUERIES}

        assert names == {
            "users_table",
            "user_infos_table",
            "ix_user_infos_status",
            "password_auths_table",
            "local_tokens_table",
            "ix_local_tokens_user",
        }
        # The names are the library's models', not a second list of literals.
        assert LocalIdentityModels.tables() == IDENTITY_TABLES
        assert IDENTITY_TABLES == ("users", "user_infos", "password_auths", "local_tokens")

    def test_the_identity_statements_are_ordered_parent_first(self) -> None:
        """A referenced table is created before the table pointing at it."""
        tables = [query.rsplit(".", 1)[-1] for query in IDENTITY_QUERIES]

        assert tables.index("users_table") < tables.index("user_infos_table")
        assert tables.index("user_infos_table") < tables.index("ix_user_infos_status")
        assert tables.index("users_table") < tables.index("password_auths_table")
        assert tables.index("users_table") < tables.index("local_tokens_table")

    def test_the_rendered_schema_creates_every_identity_table(self) -> None:
        from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

        statements = tuple(
            sql
            for sql, _ in CmsSchema.create_statements(PostgresDialect(version=(18, 0, 0)), "cms")
        )

        for table in IDENTITY_TABLES:
            prefix = f'CREATE TABLE IF NOT EXISTS "cms"."{table}"'
            assert any(sql.startswith(prefix) for sql in statements), table
        table_statements = [sql for sql in statements if sql.startswith("CREATE TABLE")]
        assert all('"public".' not in sql for sql in table_statements)

    def test_every_identity_statement_names_the_cms_schema(self) -> None:
        """The qualified DDL: the tables and every foreign key carry the schema."""
        from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

        statements = tuple(
            sql
            for sql, _ in CmsSchema.create_statements(PostgresDialect(version=(18, 0, 0)), "cms")
        )
        # Only the identity statements name a schema of their own.
        identity = tuple(sql for sql in statements if '"cms".' in sql)

        assert len(identity) == 6  # four tables and the two declared indexes
        for table in IDENTITY_TABLES:
            assert any(
                sql.startswith(f'CREATE TABLE IF NOT EXISTS "cms"."{table}"') for sql in identity
            ), table
        users = next(sql for sql in identity if '"users" (' in sql)
        assert '"id" SERIAL PRIMARY KEY NOT NULL' in users
        for table in ("user_infos", "password_auths", "local_tokens"):
            sql = next(sql for sql in identity if f'"cms"."{table}" (' in sql)
            assert 'REFERENCES "cms"."users"("id") ON DELETE CASCADE' in sql, table
        assert (
            'CREATE INDEX IF NOT EXISTS "idx_user_infos_status" ' 'ON "cms"."user_infos" ("status")'
        ) == next(sql for sql in identity if "idx_user_infos_status" in sql)
        assert (
            'CREATE INDEX IF NOT EXISTS "idx_local_tokens_user" '
            'ON "cms"."local_tokens" ("user_id")'
        ) == next(sql for sql in identity if "idx_local_tokens_user" in sql)

    def test_the_identity_ddl_is_also_applied_unqualified_to_a_search_path_connection(
        self,
    ) -> None:
        """``schema=None`` keeps the library's previous output for callers without one."""
        from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

        statement = CmsSchema.rendered(
            "rhosocial.cms.models.impl.postgres.queries.identity.password_auths_table",
            PostgresDialect(version=(18, 0, 0)),
        )

        assert statement[0].startswith('CREATE TABLE IF NOT EXISTS "password_auths"')
        assert 'REFERENCES "users"("id")' in statement[0]


# -- the sign-in page ----------------------------------------------------------


class TestSignInSurface:
    """The library's form, mounted at the deployment's login path."""

    async def test_the_form_is_served_by_the_mounted_surface(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, _identity, _storage):
            async with shell.client() as client:
                response = await client.get(shell.settings.login_path)

        assert response.status_code == 200
        assert f'action="{shell.settings.login_path}"' in response.text
        assert 'name="username"' in response.text
        assert 'name="password"' in response.text
        assert 'name="csrf_token"' in response.text
        assert 'href="/static/webui/webui.css"' in response.text

    async def test_the_page_speaks_the_readers_language_and_rtl(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, _identity, _storage):
            async with shell.client() as client:
                response = await client.get(
                    shell.settings.login_path,
                    headers={"accept-language": "ar"},
                )

        assert response.status_code == 200
        assert 'dir="rtl"' in response.text

    async def test_a_username_login_sets_the_session_cookie_and_a_page_resolves_the_principal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            async with shell.client() as client:
                submitted = await Requests.login(client, shell.settings, username="alice")
                page = await client.get(f"{shell.settings.base_path}/documents")
                session_cookie = client.cookies.get(shell.settings.identity.session_cookie)

        assert submitted.status_code == 303
        assert submitted.headers["location"] == "/documents"
        assert session_cookie
        assert page.status_code == 200
        assert 'class="cms-who"' in page.text
        assert str(user.id) in page.text

    async def test_the_account_id_is_not_a_login_name(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The form asks for the profile's username, not the ``users`` row id."""
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            async with shell.client() as client:
                response = await Requests.login(client, shell.settings, username=str(user.id))
                session_cookie = client.cookies.get(shell.settings.identity.session_cookie)

        assert response.status_code == 401
        assert "auth.invalid_credentials" in response.text
        assert not session_cookie

    async def test_a_renamed_username_signs_in_and_the_old_name_does_not(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            await identity.rename(user, "alice.renamed")
            async with shell.client() as client:
                current = await Requests.login(client, shell.settings, username="alice.renamed")
                async with shell.client() as other:
                    stale = await Requests.login(other, shell.settings, username="alice")

        assert current.status_code == 303
        assert stale.status_code == 401
        assert "auth.invalid_credentials" in stale.text

    async def test_a_disabled_account_is_refused_at_the_form(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``status != active`` is the library's ``auth.user_disabled`` answer."""
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            await identity.disable(user)
            async with shell.client() as client:
                response = await Requests.login(client, shell.settings, username="alice")
                session_cookie = client.cookies.get(shell.settings.identity.session_cookie)

        assert response.status_code == 403
        assert "auth.user_disabled" in response.text
        assert not session_cookie

    async def test_a_disabled_account_retires_a_live_session_cookie(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A cookie signed while active does not outlive the status change."""
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            async with shell.client() as client:
                await Requests.login(client, shell.settings, username="alice")
                await identity.disable(user)
                page = await client.get(f"{shell.settings.base_path}/documents")

        assert page.status_code == 303
        assert page.headers["location"].startswith(shell.settings.login_path)

    async def test_a_wrong_password_is_refused_with_the_library_code(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            await identity.create_account(PASSWORD)
            async with shell.client() as client:
                response = await Requests.login(
                    client, shell.settings, username="alice", password="not-the-password"
                )
                session_cookie = client.cookies.get(shell.settings.identity.session_cookie)

        assert response.status_code == 401
        assert "auth.invalid_credentials" in response.text
        assert not session_cookie

    async def test_an_unknown_username_is_refused_the_same_way(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, _identity, _storage):
            async with shell.client() as client:
                response = await Requests.login(client, shell.settings, username="nobody")

        assert response.status_code == 401
        assert "auth.invalid_credentials" in response.text

    async def test_a_missing_csrf_token_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            await identity.create_account(PASSWORD)
            async with shell.client() as client:
                response = await client.post(
                    shell.settings.login_path,
                    data={"username": "alice", "password": PASSWORD},
                )

        assert response.status_code == 403
        assert "auth.csrf_invalid" in response.text

    async def test_the_sign_out_clears_the_session_cookie(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            await identity.create_account(PASSWORD)
            csrf_cookie = shell.settings.web_csrf_cookie
            async with shell.client() as client:
                await Requests.login(client, shell.settings, username="alice")
                response = await client.post(
                    shell.settings.logout_path,
                    data={"csrf_token": client.cookies.get(csrf_cookie)},
                )
                session_cookie = client.cookies.get(shell.settings.identity.session_cookie)

        assert response.status_code == 303
        assert not session_cookie

    async def test_the_browser_identity_never_reads_a_bearer_token(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            issued = await identity.issue(user.id, ("cms.documents:read",))
            async with shell.client() as client:
                response = await client.get(
                    f"{shell.settings.base_path}/documents",
                    headers={"Authorization": f"Bearer {issued.token}"},
                )

        assert response.status_code == 303
        assert response.headers["location"].startswith(shell.settings.login_path)


# -- the local tokens ----------------------------------------------------------


class TestLocalTokens:
    """The opaque credential the MCP and REST surfaces verify."""

    async def test_a_token_authorises_a_rest_call_and_revocation_revokes_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            issued = await identity.issue(user.id, ("cms.documents:read", "cms.documents:write"))
            async with shell.client() as client:
                created = await client.post(
                    f"{shell.settings.base_path}/api/v1/documents",
                    json=DocumentPayloads.body("with-token"),
                    headers={"Authorization": f"Bearer {issued.token}"},
                )
                await identity.revoke(issued.token)
                refused = await client.post(
                    f"{shell.settings.base_path}/api/v1/documents",
                    json=DocumentPayloads.body("after-revoke"),
                    headers={"Authorization": f"Bearer {issued.token}"},
                )

        assert created.status_code == 201
        assert refused.status_code == 401

    async def test_a_token_without_the_write_scope_is_denied(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            read_only = await identity.issue(user.id, ("cms.documents:read",))
            async with shell.client() as client:
                response = await client.post(
                    f"{shell.settings.base_path}/api/v1/documents",
                    json=DocumentPayloads.body("read-only"),
                    headers={"Authorization": f"Bearer {read_only.token}"},
                )

        assert response.status_code == 403

    async def test_the_mcp_credential_source_is_the_library_token_verifier(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            issued = await identity.issue(user.id, ("cms.documents:read",))
            source = shell.container.credential_source
            principal = await source.verify(issued.token)
            sdk_view = await source.verify_token(issued.token)
            await identity.revoke(issued.token)
            after = await source.verify(issued.token)

        assert isinstance(source, AsyncLocalTokenVerifier)
        assert principal is not None
        assert principal.subject == str(user.id)
        assert principal.has_scope("cms.documents:read")
        assert sdk_view.scopes == ["cms.documents:read"]
        assert source.metadata() is None
        assert after is None

    async def test_the_verifier_stamps_this_deployment_s_resource(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The library names the resource server; no wrapper adds it after the fact."""
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            issued = await identity.issue(user.id, ("cms.documents:read",))
            source = shell.container.credential_source
            expected = shell.settings.mcp_resource_url
            principal = await source.verify(issued.token)
            sdk_view = await source.verify_token(issued.token)

        assert f"{shell.settings.public_url.rstrip('/')}/mcp" == expected
        assert source.resource == expected
        assert principal.resource == expected
        assert sdk_view.resource == expected

    async def test_a_disabled_account_cannot_use_its_token(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A token minted while active stops verifying once the profile is disabled."""
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            issued = await identity.issue(user.id, ("cms.documents:read",))
            source = shell.container.credential_source
            await identity.disable(user)
            async with shell.client() as client:
                refused = await client.post(
                    f"{shell.settings.base_path}/api/v1/documents",
                    json=DocumentPayloads.body("after-disable"),
                    headers={"Authorization": f"Bearer {issued.token}"},
                )
            verified = await source.verify(issued.token)
            sdk_view = await source.verify_token(issued.token)

        assert refused.status_code == 401
        assert verified is None
        assert sdk_view is None

    async def test_an_expired_token_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            issued = await AsyncLocalTokenIssuer.issue(
                user.id,
                ("cms.documents:read",),
                expires_at=datetime.now(UTC) - timedelta(seconds=1),
            )
            source = shell.container.credential_source

            assert await source.verify(issued.token) is None

    async def test_the_local_verifier_slots_into_the_mcp_transport(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The library verifier satisfies the SDK's ``token_verifier`` slot."""
        from mcp.server.mcpserver import MCPServer
        from rhosocial.agentplane.security import ServiceConfig
        from rhosocial.agentplane.shell.mcp import auth_settings, build_mcp_app

        async with local_shell(tmp_path, monkeypatch) as (shell, identity, _storage):
            user = await identity.create_account(PASSWORD)
            issued = await identity.issue(user.id, ("cms.documents:read",))
            source = shell.container.credential_source
            resource = shell.settings.mcp_resource_url
            server = MCPServer(
                "RhoSocial CMS",
                auth=auth_settings(shell.settings.public_url, resource),
                token_verifier=source,
            )
            shell.applications.mount_mcp(server)
            config = ServiceConfig(
                scopes={scope for spec in shell.applications.specs for scope in spec.scopes},
                tool_scopes=shell.applications.mcp_tool_scopes(),
                resource=resource,
                service_name="RhoSocial CMS",
            )
            build_mcp_app(
                server,
                config=config,
                verifier=source,
                resolve_projection=False,
            )
            access = await source.verify_token(issued.token)

        assert access is not None
        assert access.scopes == ["cms.documents:read"]
        assert access.subject == str(user.id)
        assert access.resource == resource

    def test_the_token_scope_vocabulary_is_the_declared_cms_scopes(self, tmp_path: Path) -> None:
        """A local token carries the CMS scopes; the adapter invents none."""
        settings = local_settings(tmp_path)
        container = Container.from_settings(
            settings,
            storage=NoopStorage(),
            repositories=memory_repositories(),
        )
        declared = {
            scope
            for spec in CmsApplications.from_container(container).specs
            for scope in spec.scopes
        }

        assert {"cms.documents:read", "cms.documents:write"} <= declared


# -- agentplane stays as it is -------------------------------------------------


class FakeVerified:
    """A verified principal shaped like the security kernel's."""

    def __init__(self, subject: str, scopes: set[str]) -> None:
        self.subject = subject
        self.scopes = scopes
        self.claims: dict[str, Any] = {}


class FakeVerifier:
    """A JWT verifier: one token maps to one verified principal."""

    def __init__(self, answer: FakeVerified | None) -> None:
        self._answer = answer
        self.calls: list[str] = []

    async def verify(self, token: str) -> FakeVerified | None:
        self.calls.append(token)
        return self._answer


class TestAgentplaneUnchanged:
    """``agentplane`` builds its JWT verifier and never touches local tokens."""

    def test_the_jwt_verifier_is_built(self, tmp_path: Path) -> None:
        settings = agentplane_settings(tmp_path)
        identity = Container.identity_from(settings)

        assert isinstance(identity, AgentplaneIdentityResolver)
        assert isinstance(identity.verifier, JwtTokenVerifier)
        assert Container.credential_source_from(settings, identity) is identity.verifier

    def test_no_local_sign_in_is_mounted_and_no_identity_tables_are_expected(
        self, tmp_path: Path
    ) -> None:
        settings = agentplane_settings(tmp_path)
        container = Container.from_settings(
            settings,
            storage=NoopStorage(),
            identity=AgentplaneIdentityResolver(FakeVerifier(None)),
            repositories=memory_repositories(),
        )

        assert container.sign_in is None
        assert container.manages_identity_backend is False
        assert isinstance(container.browser, AgentplaneBrowserIdentity)
        assert not set(container.schema_state().tables) & set(IDENTITY_TABLES)

    async def test_a_local_token_is_never_a_keycloak_credential(self, tmp_path: Path) -> None:
        settings = agentplane_settings(tmp_path)
        identity = AgentplaneIdentityResolver(FakeVerifier(None))

        assert Container.credential_source_from(settings, identity) is identity.verifier
        assert await identity.resolve_bearer("rs_t_a_local_token") is None

    async def test_the_access_cookie_is_what_agentplane_reads(self, tmp_path: Path) -> None:
        settings = agentplane_settings(tmp_path)
        verifier = FakeVerifier(FakeVerified("kc-123", {"cms.documents:read"}))
        identity = AgentplaneIdentityResolver(verifier)
        container = Container.from_settings(
            settings,
            storage=NoopStorage(),
            identity=identity,
            repositories=memory_repositories(),
        )

        assert isinstance(container.browser, AgentplaneBrowserIdentity)
        assert container.sign_in is None
        found = await container.browser.authenticate(
            {settings.web_access_cookie: "keycloak-jwt"}, {}
        )
        assert found is not None
        assert found.principal.subject == "kc-123"
        assert verifier.calls == ["keycloak-jwt"]


class TestLocalWithoutWeb:
    """A REST/MCP-only standalone deployment mounts no form."""

    def test_no_sign_in_value_is_built(self, tmp_path: Path) -> None:
        settings = local_settings(tmp_path, CMS_ENABLE_WEB="0")
        identity = Container.identity_from(settings)

        assert Container.sign_in_from(settings, identity) is None

    def test_the_wired_credentials_are_the_library_verifiers(self, tmp_path: Path) -> None:
        settings = local_settings(tmp_path, CMS_ENABLE_WEB="0")

        container = Container.from_settings(
            settings,
            storage=NoopStorage(),
            repositories=memory_repositories(),
        )

        assert isinstance(container.credential_source, AsyncLocalTokenVerifier)
        assert container.browser is None
        assert container.manages_identity_backend is True


class TestInjectedResolver:
    """A host-injected resolver keeps the adapter source; the CMS never guesses."""

    def test_an_injected_identity_keeps_the_adapter_credential_source(self, tmp_path: Path) -> None:
        settings = local_settings(tmp_path)
        identity = FakeIdentity()

        container = Container.from_settings(
            settings,
            storage=NoopStorage(),
            identity=identity,
            repositories=memory_repositories(),
        )

        assert container.credential_source is not None
        assert container.sign_in is None
        assert container.browser is None
