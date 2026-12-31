# src/rhosocial/cms/models/impl/postgres/schema.py
"""The CMS schema: declarations, named queries and the provisioning order.

The row models live in :mod:`rhosocial.cms.models`; the PostgreSQL declarations
live beside them in this one vendor directory, which is the ActiveRecord side
of the package. PostgreSQL is the only backend this release implements, so the
declarations sit in ``models/impl/postgres``; a second vendor would be a
sibling package (``models/impl/<vendor>``) with its own declarations, and
nothing outside a vendor directory names one.

One module here owns one table's declaration -- its columns, constraints and
indexes -- over the base in :mod:`rhosocial.cms.models.impl.postgres.ddl`. The
standalone identity tables are the exception: their declarations belong to
``rhosocial.user``, and their named queries
(:mod:`rhosocial.cms.models.impl.postgres.queries.identity`) delegate to that
library. The statements a deployment runs are the named queries in
:mod:`rhosocial.cms.models.impl.postgres.queries`, ordered by
:mod:`rhosocial.cms.models.impl.postgres.migration`. A deployment applies them
with the backend CLI:

    python -m rhosocial.activerecord.backend.impl.postgres \
        named-expression \
        rhosocial.cms.models.impl.postgres.queries.documents.documents_table

Runtime code does not issue DDL: the application never creates or drops its
tables, that is the deploy step's job. :meth:`CmsSchema.create_statements` /
:meth:`CmsSchema.drop_statements` resolve the same named queries for callers
that need the rendered text (description, tests) -- they are not a second
definition.

Everything is ``IF NOT EXISTS``. There is no migration path: the DDL is the
schema, and a database carrying an older shape is not upgraded in place by this
package. Order matters -- a referenced table is created before the table
pointing at it, and dropped after it.

The content statements are unqualified: the schema is a deployment value handed
in by the caller (``CMS_DB_SCHEMA``) and applied to the connection as
``search_path``; :meth:`CmsSchema.create_statements` also creates it when it is
absent. The identity statements are the one exception: they are the identity
library's declarations and take the deployment schema as a parameter, so they
name the namespace themselves (``CREATE TABLE "cms"."users"``) and their
foreign keys follow it. No content statement names a schema of its own.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rhosocial.activerecord.backend.named_expression import NamedExpressionResolver

from ....tables import ALL_TABLES, DROP_ORDER, IDENTITY_TABLES
from .accessibility_acks import AccessibilityAcksTable
from .blocks import BlocksTable, VersionBlocksTable
from .collection_members import CollectionMembersTable
from .collections import CollectionsTable
from .copilot_sessions import CopilotMessagesTable, CopilotSessionsTable
from .copilot_turns import CopilotTurnEventsTable, CopilotTurnsTable
from .ddl import TableDdl
from .document_search import DocumentSearchTable
from .document_tags import DocumentTagsTable
from .document_versions import DocumentVersionsTable
from .documents import DocumentsTable
from .drafts import DraftsTable
from .migration import CREATE_QUERIES, CREATE_SCHEMA_QUERY, DROP_QUERIES
from .publications import PublicationsTable
from .search_embedding import SearchEmbeddingJobTable, SearchEmbeddingTable
from .suggestions import SuggestionsTable
from .tags import TagsTable

if TYPE_CHECKING:
    from rhosocial.activerecord.backend.dialect.base import SQLDialectBase
    from rhosocial.activerecord.backend.impl.postgres.backend import AsyncPostgresBackend


class CmsSchema:
    """The CMS schema as one ordered set of named queries.

    ``TABLES`` is the declaration order; the provisioning order is
    :data:`rhosocial.cms.models.impl.postgres.migration.CREATE_QUERIES`, and ``DROP_ORDER`` walks
    it backward. The schema name is always an argument, never a constant of
    this module.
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

        The statements are the named queries' rendered form, so describing or
        testing the schema never restates it. ``schema`` is the deployment's
        namespace: it is created when absent, and it is handed to the function
        bodies that must name objects themselves (a body cannot rely on a
        session ``search_path``). Content statements stay unqualified and are
        qualified by the backend; the identity statements take it as a
        parameter and qualify their own tables and foreign keys.
        """
        names = (CREATE_SCHEMA_QUERY, *CREATE_QUERIES)
        return tuple(cls.rendered(name, dialect, schema) for name in names)

    @classmethod
    def drop_statements(
        cls,
        dialect: SQLDialectBase,
        schema: str | None = None,
    ) -> tuple[tuple[str, tuple[Any, ...]], ...]:
        """Every ``DROP TABLE`` statement, children before parents.

        ``schema`` qualifies the identity statements when given; ``None``
        leaves every statement unqualified for a schema-qualified connection,
        which is what the content tables already rely on.
        """
        return tuple(cls.rendered(name, dialect, schema) for name in DROP_QUERIES)

    @classmethod
    def rendered(
        cls,
        name: str,
        dialect: SQLDialectBase,
        schema: str | None = None,
    ) -> tuple[str, tuple[Any, ...]]:
        """Resolve one named query and render it on ``dialect``.

        The query declares a ``schema`` parameter only when its SQL names an
        object itself (the search functions); the deployment namespace is
        passed to exactly those.
        """
        resolver = NamedExpressionResolver(name).load()
        user_params = {"schema": schema} if "schema" in resolver.get_user_params() else None
        return resolver.execute(dialect, user_params).to_sql()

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


__all__ = [
    "CmsSchema",
    "TableDdl",
    "ALL_TABLES",
    "IDENTITY_TABLES",
    "DROP_ORDER",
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
    "TagsTable",
    "AccessibilityAcksTable",
]
