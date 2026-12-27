# src/rhosocial/cms/services/routes.py
"""Bindings between site slots and page documents."""

from __future__ import annotations

from uuid import UUID, uuid4

from ..domain import DocumentKind, Locale, RoutePurpose, SiteRoute
from ..errors import DocumentNotFoundError
from ..repositories import DocumentRepository, SiteRouteRepository
from .content import Clock

__all__ = ["SiteRouteService"]


class SiteRouteService:
    """Resolve, bind and unbind the site's named slots."""

    def __init__(
        self,
        routes: SiteRouteRepository,
        documents: DocumentRepository,
        clock: Clock,
    ) -> None:
        self._routes = routes
        self._documents = documents
        self._clock = clock

    @staticmethod
    def locale_key(locale: str) -> str:
        """The BCP 47 form of a deployment locale (``zh_CN`` and ``zh-CN`` agree)."""
        return str(Locale(locale.replace("_", "-")).root)

    async def route_for(self, purpose: RoutePurpose, locale: str) -> SiteRoute | None:
        """The page bound to one slot in one locale, or ``None``."""
        return await self._routes.get(purpose, self.locale_key(locale))

    async def routes(self) -> tuple[SiteRoute, ...]:
        """Every binding, in purpose and locale order."""
        return await self._routes.list_all()

    async def bind(
        self,
        *,
        purpose: RoutePurpose,
        locale: str,
        document_id: UUID,
        route: str | None,
        actor: str,
    ) -> SiteRoute:
        """Bind one slot to a page document.

        A route binds a page, never an article: a page is a standalone site
        address, and an article keeps its own permalink.
        """
        detail = await self._documents.get(document_id)
        if detail is None:
            raise DocumentNotFoundError(document_id)
        if detail.document.kind is not DocumentKind.PAGE:
            raise ValueError("a site route binds a page document, not an article")
        now = self._clock.now()
        key = self.locale_key(locale)
        existing = await self._routes.get(purpose, key)
        binding = SiteRoute(
            id=existing.id if existing is not None else uuid4(),
            purpose=purpose,
            locale=Locale(key),
            route=route,
            document_id=document_id,
            created_by=existing.created_by if existing is not None else actor,
            created_at=existing.created_at if existing is not None else now,
        )
        return await self._routes.set(binding, actor=actor, at=now)

    async def unbind(self, purpose: RoutePurpose, locale: str) -> bool:
        """Remove one binding; ``False`` when it was absent."""
        return await self._routes.delete(purpose, self.locale_key(locale))
