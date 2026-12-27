# src/rhosocial/cms/models/site_route.py
"""Row model of ``cms.site_routes``: one site slot bound to one page."""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import SITE_ROUTES
from .base import CmsRowModel


class SiteRouteModel(CmsRowModel):
    """One row of ``cms.site_routes``."""

    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    purpose: str
    locale: str
    route: str | None = None
    document_id: UUID
    created_by: str
    created_at: datetime
    updated_by: str | None = None
    updated_at: datetime | None = None

    @classmethod
    def table_name(cls) -> str:
        return SITE_ROUTES
