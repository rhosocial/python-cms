# src/rhosocial/cms/repositories/routes.py
"""Persistence port of the site route bindings."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from pydantic import AwareDatetime

from ..domain import RoutePurpose, SiteRoute
from ..models import SiteRouteModel
from ..storage import ConnectionSource
from .documents import DocumentRowMapper

__all__ = [
    "ActiveRecordSiteRouteRepository",
    "InMemorySiteRouteRepository",
    "SiteRouteRepository",
]


class SiteRouteRepository(ABC):
    """One binding per purpose and locale."""

    @abstractmethod
    async def get(self, purpose: RoutePurpose, locale: str) -> SiteRoute | None:
        """The page bound to this slot, or ``None``."""

    @abstractmethod
    async def list_all(self) -> tuple[SiteRoute, ...]:
        """Every binding, in purpose and locale order."""

    @abstractmethod
    async def set(self, route: SiteRoute, *, actor: str, at: AwareDatetime) -> SiteRoute:
        """Bind or rebind one slot."""

    @abstractmethod
    async def delete(self, purpose: RoutePurpose, locale: str) -> bool:
        """Remove one binding; ``False`` when it was absent."""


class ActiveRecordSiteRouteRepository(SiteRouteRepository):
    """Reads and writes ``cms.site_routes`` through the row model."""

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self, *, write: bool = False) -> AsyncIterator[None]:
        if self._connections is None:
            yield
            return
        async with self._connections.connection() as backend:
            if write:
                async with backend.transaction():
                    yield
            else:
                yield

    @staticmethod
    def _order(routes: tuple[SiteRoute, ...]) -> tuple[SiteRoute, ...]:
        return tuple(sorted(routes, key=lambda item: (item.purpose.value, item.locale.root)))

    async def get(self, purpose: RoutePurpose, locale: str) -> SiteRoute | None:
        async with self._scope():
            rows = cast(
                list[SiteRouteModel],
                await SiteRouteModel.find_all(
                    (SiteRouteModel.c.purpose == purpose.value)
                    & (SiteRouteModel.c.locale == locale)
                ),
            )
        return None if not rows else DocumentRowMapper.to_site_route(rows[0])

    async def list_all(self) -> tuple[SiteRoute, ...]:
        async with self._scope():
            rows = cast(list[SiteRouteModel], await SiteRouteModel.find_all())
        return self._order(tuple(DocumentRowMapper.to_site_route(row) for row in rows))

    async def set(self, route: SiteRoute, *, actor: str, at: AwareDatetime) -> SiteRoute:
        async with self._scope(write=True):
            rows = cast(
                list[SiteRouteModel],
                await SiteRouteModel.find_all(
                    (SiteRouteModel.c.purpose == route.purpose.value)
                    & (SiteRouteModel.c.locale == route.locale.root)
                ),
            )
            if rows:
                row = rows[0]
            else:
                row = DocumentRowMapper.from_site_route(route)
            row.route = route.route
            row.document_id = route.document_id
            row.updated_by = actor
            row.updated_at = at
            await row.save()
        return DocumentRowMapper.to_site_route(row)

    async def delete(self, purpose: RoutePurpose, locale: str) -> bool:
        async with self._scope(write=True):
            rows = cast(
                list[SiteRouteModel],
                await SiteRouteModel.find_all(
                    (SiteRouteModel.c.purpose == purpose.value)
                    & (SiteRouteModel.c.locale == locale)
                ),
            )
            if not rows:
                return False
            await rows[0].delete()
        return True


class InMemorySiteRouteRepository(SiteRouteRepository):
    """A dictionary-backed binding store for service and Web tests."""

    def __init__(self, routes: tuple[SiteRoute, ...] = ()) -> None:
        self._routes: dict[tuple[RoutePurpose, str], SiteRoute] = {
            (route.purpose, route.locale.root): route for route in routes
        }

    async def get(self, purpose: RoutePurpose, locale: str) -> SiteRoute | None:
        return self._routes.get((purpose, locale))

    async def list_all(self) -> tuple[SiteRoute, ...]:
        return tuple(
            sorted(
                self._routes.values(),
                key=lambda item: (item.purpose.value, item.locale.root),
            )
        )

    async def set(self, route: SiteRoute, *, actor: str, at: AwareDatetime) -> SiteRoute:
        updated = route.model_copy(update={"updated_by": actor, "updated_at": at})
        self._routes[(updated.purpose, updated.locale.root)] = updated
        return updated

    async def delete(self, purpose: RoutePurpose, locale: str) -> bool:
        return self._routes.pop((purpose, locale), None) is not None
