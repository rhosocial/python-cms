# src/rhosocial/cms/serve.py
"""Zero-argument deployment factories, driven by ``CMS_*`` environment values.

``create_app`` is what ``uvicorn rhosocial.cms.serve:create_app --factory``
calls: it reads the settings once, assembles the object graph and returns the
FastAPI application with the REST routes mounted below the deployment prefix.

The MCP surface has its own ASGI factory (``create_mcp_asgi``) because its
RFC 9728 discovery document has to live at the origin root, not below the
REST deployment prefix. Both factories share the same container and action
declarations.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI

from .app import CmsApplications
from .container import AsyncContainer, Container
from .settings import Settings

__all__ = [
    "ContainerLifespan",
    "configure_event_loop",
    "create_app",
    "create_mcp_asgi",
    "create_mcp_server",
    "main",
    "mcp_resource_url",
]


def configure_event_loop() -> None:
    """Use the selector loop on Windows, which psycopg's async driver needs.

    Called by the factories and by :func:`main`; idempotent, and a no-op off
    Windows or on the synchronous track.
    """
    if os.name != "nt":
        return
    policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
    if policy is not None:
        asyncio.set_event_loop_policy(policy())


def _container_from_environment() -> Container:
    return Container.from_settings(Settings.from_env())


def mcp_resource_url(settings: Settings) -> str:
    """The RFC 8707 resource identifier of the MCP endpoint."""
    return f"{settings.public_url.rstrip('/')}/mcp"


class McpTransportSecurity:
    """The Host/Origin allowlist the MCP SDK's DNS-rebinding guard checks.

    The SDK default accepts loopback only, which is right for a local test
    listener and wrong for a deployment behind its public name: the guard would
    answer 421 to every real client. The deployment already declares its public
    origin in ``CMS_PUBLIC_URL``, so that origin -- plus the loopback forms
    used by local tooling -- is exactly the allowlist.
    """

    @staticmethod
    def settings(settings: Settings) -> Any:
        """A ``TransportSecuritySettings`` for this deployment."""
        from mcp.server.transport_security import TransportSecuritySettings

        parsed = urlsplit(settings.public_url)
        hostname = parsed.hostname or "localhost"
        origin = f"{parsed.scheme}://{parsed.netloc}"
        hosts = {
            parsed.netloc,
            f"{hostname}:*",
            "127.0.0.1:*",
            "localhost:*",
            "[::1]:*",
        }
        origins = {origin, "http://127.0.0.1:*", "http://localhost:*"}
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=sorted(hosts),
            allowed_origins=sorted(origins),
        )


def create_app() -> FastAPI:
    """The REST and Web application, ready for uvicorn."""
    configure_event_loop()
    async_container = AsyncContainer.from_settings(Settings.from_env())
    container = async_container.container
    applications = CmsApplications.from_container(container)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await async_container.start()
        if container.turns is not None:
            await container.turns.startup()
        app.state.cms = container
        try:
            yield
        finally:
            if container.turns is not None:
                await container.turns.shutdown()
            await async_container.stop()

    app = FastAPI(title="RhoSocial CMS", lifespan=lifespan)
    if container.settings.surfaces.rest:
        applications.mount_rest(app, prefix=container.settings.base_path)
    if container.settings.surfaces.web:
        applications.mount_web(app, prefix=container.settings.base_path)
    app.state.cms = container
    return app


def _build_mcp_server(container: Container, applications: CmsApplications) -> Any:
    from mcp.server.mcpserver import MCPServer
    from rhosocial.agentplane.shell.mcp import auth_settings

    settings = container.settings
    resource = mcp_resource_url(settings)
    if settings.identity.oauth is not None:
        issuer = settings.identity.oauth.issuer
    else:
        # Self-issued credentials: there is no authorization server, so the
        # issuer slot only has to be a valid URL for the SDK's 401 challenge.
        issuer = settings.public_url.rstrip("/")
    server = MCPServer(
        name="RhoSocial CMS",
        auth=auth_settings(issuer, resource),
        token_verifier=container.credential_source,
    )
    applications.mount_mcp(server)
    return server


def create_mcp_server() -> Any:
    """The MCP kernel with every MCP-bound CMS action registered as a tool."""
    configure_event_loop()
    container = _container_from_environment()
    return _build_mcp_server(container, CmsApplications.from_container(container))


class ContainerLifespan:
    """Open the container around an ASGI application's lifespan.

    The MCP transport owns its own Starlette lifespan (the session manager),
    so the storage pool cannot be opened by the factory itself. Wrapping the
    two lifespan messages is the smallest seam that keeps the pool's lifetime
    with the container instead of a tool call.
    """

    def __init__(self, app: Any, container: AsyncContainer) -> None:
        self._app = app
        self._container = container

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "lifespan":
            await self._app(scope, receive, send)
            return

        async def receive_wrapper() -> Any:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await self._container.start()
                turns = self._container.container.turns
                if turns is not None:
                    await turns.startup()
            return message

        async def send_wrapper(message: Any) -> None:
            await send(message)
            if message["type"] in {
                "lifespan.shutdown.complete",
                "lifespan.shutdown.failed",
                "lifespan.startup.failed",
            }:
                turns = self._container.container.turns
                if turns is not None:
                    await turns.shutdown()
                await self._container.stop()

        await self._app(scope, receive_wrapper, send_wrapper)


def create_mcp_asgi() -> Any:
    """The MCP ASGI transport, authenticated by the selected identity system.

    A deployment serves this at the origin root (``/mcp``), separately from
    the REST app, because the protected-resource metadata must be reachable at
    ``/.well-known/oauth-protected-resource``.
    """
    configure_event_loop()
    async_container = AsyncContainer.from_settings(Settings.from_env())
    container = async_container.container
    applications = CmsApplications.from_container(container)
    server = _build_mcp_server(container, applications)

    from rhosocial.agentplane.security import ServiceConfig
    from rhosocial.agentplane.shell.mcp import build_mcp_app

    scopes = {scope for spec in applications.specs for scope in spec.scopes}
    config = ServiceConfig(
        scopes=scopes,
        tool_scopes=applications.mcp_tool_scopes(),
        resource=mcp_resource_url(container.settings),
        service_name="RhoSocial CMS",
    )
    app = build_mcp_app(
        server,
        config=config,
        verifier=container.credential_source,
        resolve_projection=False,
        transport_security=McpTransportSecurity.settings(container.settings),
    )
    return ContainerLifespan(app, async_container)


def main() -> None:
    """Run the REST/Web deployment under uvicorn."""
    import uvicorn

    configure_event_loop()
    settings = Settings.from_env()
    uvicorn.run(
        create_app(),
        host=settings.bind_host,
        port=settings.bind_port,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
