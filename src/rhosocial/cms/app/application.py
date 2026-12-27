# src/rhosocial/cms/app/application.py
"""Assemble the CMS actions into one agentplane application per surface.

The framework's ``AsyncApplication`` mounts each ActionSpec once, on one named
surface, so a multi-surface deployment is a set of applications sharing one
container rather than one application with duplicated ids. :class:`CmsApplications`
is that set: it owns the specs, the per-surface applications and the explicit
``unsupported`` answer for an action the requested surface does not carry.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from rhosocial.agentplane.actions import ActionSpec
from rhosocial.agentplane.application.async_ import AsyncApplication, AsyncMountedAction
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.errors import ValidationError
from rhosocial.agentplane.features.async_.access import AsyncAccessFeature
from rhosocial.agentplane.features.async_.logging import AsyncLoggingFeature
from rhosocial.agentplane.features.base import AccessConfig, LoggingConfig
from rhosocial.agentplane.surfaces.async_ import AsyncSurface
from rhosocial.agentplane.views import V

from ..container import Container
from ..controllers import (
    CollectionsController,
    DocumentsController,
    DraftsController,
    EditingSessionsController,
    PublicationsController,
    SuggestionsController,
)
from .features import AsyncErrorMappingFeature

__all__ = ["CmsApplications", "UnsupportedSurfaceError"]


class UnsupportedSurfaceError(ValidationError):
    """The action exists, but not on the surface the caller asked for.

    ``code`` is the stable token the acceptance flow looks for: an unbound
    action answers ``unsupported``, never a 404, an unknown tool or a silent
    fallback to another surface.
    """

    code = "unsupported"

    def __init__(self, action_id: str, surface: str) -> None:
        self.action_id = action_id
        self.surface = surface
        super().__init__(
            f"action {action_id!r} is not bound to the {surface!r} surface",
            details={"action": action_id, "surface": surface},
        )


class UnsupportedToolAnswer:
    """Answer a ``tools/call`` for an action the MCP surface does not carry.

    The tool is deliberately not registered: ``tools/list`` must not advertise
    an action that cannot run. A client that asks for the name anyway still
    gets the explicit ``unsupported`` answer -- an MCP tool result carrying the
    stable code and the action/surface -- instead of the SDK's generic
    unknown-tool failure.
    """

    SURFACE = "mcp"

    def __init__(self, tools: Mapping[str, str]) -> None:
        self._tools = dict(tools)

    @property
    def tools(self) -> dict[str, str]:
        """The refused tool names mapped to their action ids."""
        return dict(self._tools)

    def install(self, server: Any) -> None:
        """Answer a declared refusal before the server looks the tool up."""
        original = server.call_tool

        async def call_tool(
            name: str,
            arguments: dict[str, Any],
            context: Any = None,
        ) -> Any:
            action_id = self._tools.get(name)
            if action_id is None:
                return await original(name, arguments, context)
            return self.answer(action_id)

        server.call_tool = call_tool

    @classmethod
    def answer(cls, action_id: str) -> Any:
        """The structured refusal: a tool error, not a JSON-RPC failure."""
        from mcp_types import CallToolResult, TextContent

        error = {"code": "unsupported", "action": action_id, "surface": cls.SURFACE}
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps({"error": error}))],
            structured_content={"error": error},
            is_error=True,
        )


@dataclass(frozen=True)
class CmsApplications:
    """Every surface application of one CMS deployment."""

    rest: AsyncApplication | None
    mcp: AsyncApplication | None
    web: AsyncApplication | None
    _container: Container
    _specs: dict[str, ActionSpec]
    _unsupported_mcp_tools: dict[str, str]

    @classmethod
    def controllers(cls, container: Container) -> tuple[Any, ...]:
        """Every controller of one deployment, in declaration order.

        The one list the specs (and therefore the permission declaration), the
        surface applications and the unsupported-tool answers all read.
        """
        return (
            CollectionsController(container.services.collections),
            DocumentsController(
                container.services.documents,
                container.site,
                container.services.tags,
                container.services.search,
                container.services.site_routes,
            ),
            DraftsController(container.services.drafts),
            EditingSessionsController(container.services.editing_sessions),
            PublicationsController(container.services.publications),
            SuggestionsController(container.services.suggestions),
        )

    @classmethod
    def from_container(cls, container: Container) -> CmsApplications:
        """Build the specs once and mount each on the surfaces it declares."""
        controllers = cls.controllers(container)
        specs = tuple(spec for controller in controllers for spec in controller.actions)
        by_id = {spec.id: spec for spec in specs}
        unsupported = {
            tool: action_id
            for controller in controllers
            for tool, action_id in controller.unsupported_mcp_tools.items()
        }
        surfaces = {
            name: cls._application(container, specs, name)
            for name in container.settings.surfaces.enabled
        }
        return cls(
            rest=surfaces.get("rest"),
            mcp=surfaces.get("mcp"),
            web=surfaces.get("web"),
            _container=container,
            _specs=by_id,
            _unsupported_mcp_tools=unsupported,
        )

    @classmethod
    def _application(
        cls,
        container: Container,
        specs: tuple[ActionSpec, ...],
        surface: str,
    ) -> AsyncApplication:
        mounted = tuple(
            AsyncMountedAction(spec=spec, surface=surface)
            for spec in specs
            if getattr(spec, surface, None) is not None and surface in spec.surfaces
        )
        access = AccessConfig(credential="bearer", resolver=container.access)
        surfaces: dict[str, AsyncSurface] = {
            surface: AsyncSurface(
                name=surface,
                # Outermost first: a domain error is translated before the
                # logging and access features observe the outcome.
                features=(
                    AsyncErrorMappingFeature(),
                    AsyncLoggingFeature(LoggingConfig()),
                    AsyncAccessFeature(access),
                ),
            )
        }
        return AsyncApplication(
            title="RhoSocial CMS",
            settings=container.settings,
            container=container,
            actions=mounted,
            surfaces=surfaces,
        )

    @property
    def specs(self) -> tuple[ActionSpec, ...]:
        """Every declared action, in declaration order."""
        return tuple(self._specs.values())

    def inventory(self, protocol: str | None = None) -> list[dict[str, Any]]:
        """Merged route/tool inventory across the surface applications."""
        rows: list[dict[str, Any]] = []
        for application in self._applications():
            rows.extend(application.inventory(protocol))
        return sorted(rows, key=lambda row: str(row["id"]))

    def _applications(self) -> tuple[AsyncApplication, ...]:
        return tuple(
            application
            for application in (self.rest, self.mcp, self.web)
            if application is not None
        )

    def application_for(self, surface: str) -> AsyncApplication:
        """Return one surface application or refuse explicitly."""
        application = {"rest": self.rest, "mcp": self.mcp, "web": self.web}.get(surface)
        if application is None:
            raise UnsupportedSurfaceError("<all>", surface)
        return application

    async def dispatch_on(self, surface: str, action_id: str, ctx: ActionContext) -> V:
        """Dispatch one action through one surface, or answer ``unsupported``.

        An action that is not bound to the surface is refused before any
        action code runs; it is never silently served by another surface.
        """
        spec = self._specs.get(action_id)
        if spec is None:
            raise ValidationError(
                f"unknown action {action_id!r}",
                details={"action": action_id},
            )
        if surface not in spec.surfaces or getattr(spec, surface, None) is None:
            raise UnsupportedSurfaceError(action_id, surface)
        application = self.application_for(surface)
        return await application.dispatch(action_id, ctx, surface=surface)

    def mount_rest(
        self,
        app: Any,
        *,
        prefix: str = "",
        api_prefix: str = "/api/v1",
        probes: bool = True,
        readiness: Any = None,
    ) -> None:
        """Mount the REST routes below ``prefix + api_prefix``.

        Probes stay directly below the deployment prefix (``/livez`` is not an
        API version), which is also what a base-path deployment expects.
        """
        if self.rest is None:
            raise UnsupportedSurfaceError("<all>", "rest")
        from fastapi import APIRouter
        from rhosocial.agentplane.shell.rest.fastapi import mount_probes

        router = APIRouter(prefix=f"{prefix}{api_prefix}")
        self.rest.mount_rest(router, probes=False)
        from ..adapters.rest import CmsRestRepresentations

        CmsRestRepresentations(self._specs).install(
            router,
            path_prefix=f"{prefix}{api_prefix}",
        )
        app.include_router(router)
        if probes:
            mount_probes(
                app,
                self.rest.title,
                container=self.rest.container,
                readiness=readiness,
            )

    def mount_mcp(self, server: Any) -> None:
        """Register every MCP-bound action as a tool on ``server``.

        Actions that exist only on another surface are not tools, but their
        names are answered with the explicit ``unsupported`` refusal.
        """
        if self.mcp is None:
            raise UnsupportedSurfaceError("<all>", "mcp")
        self.mcp.mount_mcp(server)
        UnsupportedToolAnswer(self._unsupported_mcp_tools).install(server)
        from ..adapters.mcp import CmsMcpRepresentations

        CmsMcpRepresentations(self._specs).install(server)

    def mount_web(self, app: Any, *, prefix: str = "") -> None:
        """Mount the CMS Web pages below the deployment prefix."""
        if self.web is None:
            raise UnsupportedSurfaceError("<all>", "web")
        from ..adapters.web.pages import CmsWebSurface

        CmsWebSurface(self._container, specs=tuple(self._specs.values())).mount(app, prefix=prefix)

    def mcp_tool_scopes(self) -> dict[str, str]:
        """Tool name to required scope, for the transport's scope policy."""
        scopes: dict[str, str] = {}
        if self.mcp is None:
            return scopes
        for mounted in self.mcp.actions:
            spec = mounted.spec
            if spec.mcp is not None and spec.scopes:
                scopes[spec.mcp.tool] = sorted(spec.scopes)[0]
        for tool, action_id in self._unsupported_mcp_tools.items():
            target = self._specs.get(action_id)
            if target is not None and target.scopes:
                scopes[tool] = sorted(target.scopes)[0]
        return scopes
