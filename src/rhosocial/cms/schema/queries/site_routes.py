# src/rhosocial/cms/schema/queries/site_routes.py
"""Named queries for site_routes.

Every function is one provisioning statement: the backend CLI resolves the
dotted path and renders it on the PostgreSQL dialect.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..site_routes import SiteRoutesTable


def site_routes_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The ``cms.site_routes`` table."""
    return SiteRoutesTable.create_table(dialect)


def ux_site_routes_purpose_locale(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ux_site_routes_purpose_locale`` index."""
    return SiteRoutesTable.ux_site_routes_purpose_locale(dialect)


def ix_site_routes_locale_route(dialect: PostgresDialect) -> CreateIndexStatement:
    """The ``ix_site_routes_locale_route`` index."""
    return SiteRoutesTable.ix_site_routes_locale_route(dialect)
