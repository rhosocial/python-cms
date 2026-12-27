# src/rhosocial/cms/schema/site_routes.py
"""DDL of ``cms.site_routes``: the bindings that give a page a site address.

A route is an operational binding, not content: a purpose (``home``, ``posts``,
...) names what the route is for, and one document supply the page. One
document may head at most one route per purpose and locale; the route string
itself is optional, because ``home`` is served at the site root.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    Column,
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    TimestampTzType,
    UUIDType,
    VarCharType,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..tables import (
    DOCUMENTS,
    IX_SITE_ROUTES_LOCALE_ROUTE,
    SITE_ROUTES,
    UX_SITE_ROUTES_PURPOSE_LOCALE,
)
from ._ddl import TableDdl


class SiteRoutesTable(TableDdl):
    """The ``cms.site_routes`` table and its indexes."""

    NAME = SITE_ROUTES

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(dialect, "id", UUIDType(dialect), primary_key=True),
                cls.column(dialect, "purpose", VarCharType(dialect, 20), not_null=True),
                cls.column(dialect, "locale", VarCharType(dialect, 35), not_null=True),
                cls.column(dialect, "route", VarCharType(dialect, 200)),
                cls.column(
                    dialect,
                    "document_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(dialect, "created_by", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "created_at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "updated_by", VarCharType(dialect, 255)),
                cls.column(dialect, "updated_at", TimestampTzType(dialect)),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (
            cls.ux_site_routes_purpose_locale(dialect),
            cls.ix_site_routes_locale_route(dialect),
        )

    @classmethod
    def ux_site_routes_purpose_locale(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """One page per purpose and locale."""
        return cls.index(
            dialect,
            UX_SITE_ROUTES_PURPOSE_LOCALE,
            cls.NAME,
            ["purpose", "locale"],
            unique=True,
        )

    @classmethod
    def ix_site_routes_locale_route(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """Lookup by an explicit route path, when one is set."""
        return cls.index(
            dialect,
            IX_SITE_ROUTES_LOCALE_ROUTE,
            cls.NAME,
            ["locale", "route"],
            unique=True,
            where=Column(dialect, "route").is_not_null(),
        )
