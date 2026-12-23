# src/rhosocial/cms/schema/__init__.py
"""The CMS schema: hand-written SQL DDL for every CMS table.

Everything is ``IF NOT EXISTS``. There is no migration path: the DDL is the
schema, and a database carrying an older shape is not upgraded in place by this
package. Order matters -- a referenced table is created before the table
pointing at it, and dropped after it.

The statements are unqualified. The schema is a deployment value handed in by
the caller (``CMS_DB_SCHEMA``) and applied to the connection as
``search_path``; :meth:`CmsSchema.create_statements` also creates it when it is
absent. No statement names a schema of its own.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rhosocial.activerecord.backend.expression import CreateSchemaStatement
from rhosocial.activerecord.backend.expression.objects import Schema

from ..tables import ALL_TABLES, DROP_ORDER
from ._ddl import CmsDdl, TableDdl
from .accessibility_acks import AccessibilityAcksTable
from .blocks import BlocksTable, VersionBlocksTable
from .collection_members import CollectionMembersTable
from .collections import CollectionsTable
from .copilot_sessions import CopilotMessagesTable, CopilotSessionsTable
from .copilot_turns import CopilotTurnEventsTable, CopilotTurnsTable
from .document_search import DocumentSearchTable
from .document_tags import DocumentTagsTable
from .document_versions import DocumentVersionsTable
from .documents import DocumentsTable
from .drafts import DraftsTable
from .publications import PublicationsTable
from .search_embedding import SearchEmbeddingJobTable, SearchEmbeddingTable
from .suggestions import SuggestionsTable
from .tags import TagsTable

if TYPE_CHECKING:
    from rhosocial.activerecord.backend.dialect.base import SQLDialectBase
    from rhosocial.activerecord.backend.impl.postgres.backend import AsyncPostgresBackend


class CmsSchema:
    """The CMS schema as one ordered DDL assembly.

    ``TABLES`` is the single dependency order: creation walks it forward,
    ``DROP_ORDER`` walks it backward. The schema name is always an argument,
    never a constant of this module.
    """

    TABLES: tuple[type[TableDdl], ...] = (
        CollectionsTable,
        DocumentsTable,
        DocumentVersionsTable,
        BlocksTable,
        VersionBlocksTable,
        DocumentSearchTable,
        SearchEmbeddingTable,
        SearchEmbeddingJobTable,
        CollectionMembersTable,
        SuggestionsTable,
        TagsTable,
        DocumentTagsTable,
        DraftsTable,
        CopilotSessionsTable,
        CopilotMessagesTable,
        CopilotTurnsTable,
        CopilotTurnEventsTable,
        PublicationsTable,
        AccessibilityAcksTable,
    )

    @classmethod
    def create_statements(
        cls,
        dialect: SQLDialectBase,
        schema: str,
    ) -> tuple[tuple[str, tuple[Any, ...]], ...]:
        """Every ``CREATE`` statement, schema first, in dependency order.

        ``schema`` is the deployment's namespace: it is created when absent,
        and it is handed to the raw SQL that must name objects itself (a
        function body cannot rely on a session ``search_path``). Generated
        statements stay unqualified and are qualified by the backend.
        """
        ddl = CmsDdl(dialect)
        statements: list[tuple[str, tuple[Any, ...]]] = [
            CreateSchemaStatement(
                dialect,
                Schema(dialect, schema),
                if_not_exists=True,
            ).to_sql()
        ]
        for table in cls.TABLES:
            statements.append(table.create_table(ddl).to_sql())
            statements.extend(index.to_sql() for index in table.create_indexes(ddl))
            statements.extend(table.extra_statements(ddl, schema))
        return tuple(statements)

    @classmethod
    def drop_statements(
        cls,
        dialect: SQLDialectBase,
    ) -> tuple[tuple[str, tuple[Any, ...]], ...]:
        """Every ``DROP TABLE`` statement, children before parents, unqualified."""
        ddl = CmsDdl(dialect)
        return tuple(ddl.drop_table(name).to_sql() for name in DROP_ORDER)

    @classmethod
    def schema_of(cls, backend: AsyncPostgresBackend) -> str:
        """The schema this connection is deployed in.

        Read from the connection config -- ``default_schema`` first, then the
        first ``search_path`` entry -- so the DDL names the same namespace as
        the connection instead of a module constant.
        """
        config = backend.config
        default_schema = getattr(config, "default_schema", None)
        if default_schema:
            return str(default_schema)
        search_path = getattr(config, "search_path", None)
        if search_path:
            first = str(search_path).split(",")[0].strip().strip('"').strip("'")
            if first:
                return first
        return "public"

    @classmethod
    async def create_all(cls, backend: AsyncPostgresBackend) -> list[str]:
        """Execute the DDL. Returns the table names that now exist."""
        for sql, params in cls.create_statements(backend.dialect, cls.schema_of(backend)):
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
    "BlocksTable",
    "CollectionMembersTable",
    "CollectionsTable",
    "CopilotMessagesTable",
    "CopilotSessionsTable",
    "CopilotTurnEventsTable",
    "CopilotTurnsTable",
    "DocumentTagsTable",
    "DocumentSearchTable",
    "DocumentVersionsTable",
    "DocumentsTable",
    "DraftsTable",
    "PublicationsTable",
    "SearchEmbeddingJobTable",
    "SearchEmbeddingTable",
    "SuggestionsTable",
    "TableDdl",
    "TagsTable",
    "VersionBlocksTable",
]
