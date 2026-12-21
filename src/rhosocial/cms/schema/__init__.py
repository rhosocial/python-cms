# src/rhosocial/cms/schema/__init__.py
"""The CMS schema: hand-written PostgreSQL DDL for every ``cms`` table.

Everything is ``IF NOT EXISTS``. There is no migration path: the DDL is the
schema, and a database carrying an older shape is not upgraded in place by this
package. Order matters -- a referenced table is created before the table
pointing at it, and dropped after it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rhosocial.activerecord.backend.expression import CreateSchemaStatement
from rhosocial.activerecord.backend.expression.objects import Schema

from ..tables import ALL_TABLES, DROP_ORDER, SCHEMA
from ._ddl import CmsDdl, TableDdl
from .collections import CollectionsTable
from .document_tags import DocumentTagsTable
from .document_versions import DocumentVersionsTable
from .documents import DocumentsTable
from .drafts import DraftsTable
from .publications import PublicationsTable
from .suggestions import SuggestionsTable
from .tags import TagsTable

if TYPE_CHECKING:
    from rhosocial.activerecord.backend.dialect.base import SQLDialectBase
    from rhosocial.activerecord.backend.impl.postgres.backend import AsyncPostgresBackend


class CmsSchema:
    """The CMS schema as one ordered DDL assembly.

    ``TABLES`` is the single dependency order: creation walks it forward,
    ``DROP_ORDER`` walks it backward. Every statement is schema-qualified with
    ``cms``.
    """

    TABLES: tuple[type[TableDdl], ...] = (
        CollectionsTable,
        DocumentsTable,
        DocumentVersionsTable,
        SuggestionsTable,
        TagsTable,
        DocumentTagsTable,
        DraftsTable,
        PublicationsTable,
    )

    @classmethod
    def create_statements(
        cls,
        dialect: SQLDialectBase,
    ) -> tuple[tuple[str, tuple[Any, ...]], ...]:
        """Every ``CREATE`` statement, schema first, in dependency order."""
        ddl = CmsDdl(dialect)
        statements: list[tuple[str, tuple[Any, ...]]] = [
            CreateSchemaStatement(
                dialect,
                Schema(dialect, SCHEMA),
                if_not_exists=True,
            ).to_sql()
        ]
        for table in cls.TABLES:
            statements.append(table.create_table(ddl).to_sql())
            statements.extend(index.to_sql() for index in table.create_indexes(ddl))
        return tuple(statements)

    @classmethod
    def drop_statements(
        cls,
        dialect: SQLDialectBase,
    ) -> tuple[tuple[str, tuple[Any, ...]], ...]:
        """Every ``DROP TABLE`` statement, children before parents."""
        ddl = CmsDdl(dialect)
        return tuple(ddl.drop_table(name).to_sql() for name in DROP_ORDER)

    @classmethod
    async def create_all(cls, backend: AsyncPostgresBackend) -> list[str]:
        """Execute the DDL. Returns the table names that now exist."""
        for sql, params in cls.create_statements(backend.dialect):
            await backend.execute(sql, params)
        return list(ALL_TABLES)

    @classmethod
    async def drop_all(cls, backend: AsyncPostgresBackend) -> None:
        """Drop every CMS table, children before parents.

        Never drops the schema itself: another application may share the
        database, and the schema name is the CMS's own namespace only by
        convention, not by ownership of the database.
        """
        for sql, params in cls.drop_statements(backend.dialect):
            await backend.execute(sql, params)


__all__ = [
    "CmsDdl",
    "CmsSchema",
    "CollectionsTable",
    "DocumentTagsTable",
    "DocumentVersionsTable",
    "DocumentsTable",
    "DraftsTable",
    "PublicationsTable",
    "SuggestionsTable",
    "TableDdl",
    "TagsTable",
]
