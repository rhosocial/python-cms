# src/rhosocial/cms/domain/site_routes.py
"""Site routes: the bindings that answer a site address with a page document.

A route is operational, not content: it names a purpose (``home``, ``posts``,
...) in one locale and the page document that supplies the answer. The content
itself keeps flowing through the document version, publish and audience
pipeline; the route never copies a block.
"""

from __future__ import annotations

from enum import StrEnum
from typing import ClassVar
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from .documents import Locale

__all__ = ["RoutePurpose", "SiteRoute"]


class RoutePurpose(StrEnum):
    """The site slots one page can fill."""

    HOME = "home"
    POSTS = "posts"
    ABOUT = "about"
    CONTACT = "contact"


class SiteRoute(BaseModel):
    """One page bound to one purpose in one locale."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_ROUTE_LENGTH: ClassVar[int] = 200

    id: UUID
    purpose: RoutePurpose
    locale: Locale
    route: str | None = Field(default=None, max_length=MAX_ROUTE_LENGTH)
    document_id: UUID
    created_by: str = Field(min_length=1, max_length=255)
    created_at: AwareDatetime
    updated_by: str | None = Field(default=None, max_length=255)
    updated_at: AwareDatetime | None = None

    @property
    def path(self) -> str:
        """The site path this route answers; the root for ``home``."""
        if self.purpose is RoutePurpose.HOME:
            return "/"
        return f"/{self.route}" if self.route else "/"
