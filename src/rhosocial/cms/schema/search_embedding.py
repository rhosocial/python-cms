# src/rhosocial/cms/schema/search_embedding.py
"""DDL of the optional vector index and its outbox.

Two tables, both optional furniture of the search feature:

- ``search_embedding`` stores one vector per (version, block, part, model,
  width). The vector column is a native ``vector(<dims>)`` type, so the
  deployment needs the pgvector extension before this table can be created;
  a deployment without it simply never registers these tables. ``model`` and
  ``dims`` are row data, never schema identity.
- ``search_embedding_job`` is the outbox: a trigger on ``document_versions``
  enqueues one job per embedded part, and a worker drains it outside the
  writing transaction (an embedding is an HTTP call).

The expression layer builds the two tables, the plain/unique indexes and the
HNSW index: its operator class and ``WITH`` parameters are the PostgreSQL
index node's typed fields. The extension itself is an operator step
(``CREATE EXTENSION vector`` needs a superuser), never a CMS setting.

The outbox trigger is deliberately **not** provisioned: the existing
``document_search`` trigger already runs on the same event, and which one
enqueues the jobs is an integration decision, so
:attr:`SearchEmbeddingDdl.OUTBOX_TRIGGER` is installed explicitly (or never).
"""

from __future__ import annotations

from typing import ClassVar

from rhosocial.activerecord.backend.expression import (
    BetweenPredicate,
    Column,
    ColumnConstraint,
    ColumnDefinition,
    ColumnPrimaryKeyConstraint,
    ComparisonPredicate,
    CreateIndexStatement,
    CreateTableStatement,
    IdentityClause,
    LogicalPredicate,
    Parameter,
    SQLPredicate,
    TableCheckConstraint,
    TableConstraint,
)
from rhosocial.activerecord.backend.expression.column_types import IntegerColumn
from rhosocial.activerecord.backend.expression.functions import FunctionCall
from rhosocial.activerecord.backend.expression.objects import Index, Table
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    BigIntType,
    CharType,
    CustomType,
    SmallIntType,
    TextType,
    TimestampTzType,
    UUIDType,
    VarCharType,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect
from rhosocial.activerecord.backend.impl.postgres.expression import (
    PostgresCreateIndexExpression,
)

from ..domain.embeddings import EmbeddingJobState, EmbeddingPart, EmbeddingRules
from ..tables import (
    DOCUMENT_VERSIONS,
    DOCUMENTS,
    IX_SEARCH_EMBEDDING_DOCUMENT,
    IX_SEARCH_EMBEDDING_JOB_PENDING,
    SEARCH_EMBEDDING,
    SEARCH_EMBEDDING_JOB,
    UX_SEARCH_EMBEDDING_JOB_TARGET,
    UX_SEARCH_EMBEDDING_TARGET,
)
from ._ddl import TableDdl


class SearchEmbeddingTable(TableDdl):
    """The ``cms.search_embedding`` vector rows and their target index."""

    NAME = SEARCH_EMBEDDING

    #: The deployment's embedding width (``CMS_SEARCH_EMBEDDING_DIMS``).
    #: It is a constant of the column, not of the model: the model is row data.
    DIMS: ClassVar[int] = 1024

    @classmethod
    def between(cls, dialect: PostgresDialect, column: str, low: int, high: int) -> SQLPredicate:
        """``"<column>" BETWEEN <low> AND <high>`` with inline values.

        A CHECK clause accepts no bind parameters, so the bounds are rendered
        inline; both are internal integers, never caller input.
        """
        return BetweenPredicate(
            dialect,
            IntegerColumn(dialect, column),
            Parameter(dialect, low, inline=True),
            Parameter(dialect, high, inline=True),
        )

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(dialect, "id", UUIDType(dialect), primary_key=True),
                cls.column(
                    dialect,
                    "document_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(
                    dialect,
                    "version_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                # '' means the whole version, so the target key is unique:
                # NULLs are distinct in a unique index and would let duplicates in.
                cls.column(
                    dialect, "block_id", VarCharType(dialect, 80), not_null=True, default=""
                ),
                cls.column(
                    dialect,
                    "part",
                    SmallIntType(dialect),
                    not_null=True,
                    default=int(EmbeddingPart.TITLE),
                    check=cls.between(
                        dialect,
                        "part",
                        int(EmbeddingPart.TITLE),
                        int(EmbeddingPart.BLOCK),
                    ),
                ),
                cls.column(
                    dialect,
                    "model",
                    VarCharType(dialect, EmbeddingRules.MAX_MODEL_CHARS),
                    not_null=True,
                ),
                cls.column(
                    dialect,
                    "dims",
                    SmallIntType(dialect),
                    not_null=True,
                    check=cls.between(
                        dialect,
                        "dims",
                        EmbeddingRules.MIN_DIMS,
                        EmbeddingRules.MAX_DIMS,
                    ),
                ),
                cls.column(
                    dialect,
                    "content_hash",
                    CharType(dialect, EmbeddingRules.HASH_CHARS),
                    not_null=True,
                ),
                # Native pgvector type: the width is the deployment's, and the
                # extension must be installed before this table is created.
                cls.column(
                    dialect,
                    "embedding",
                    CustomType(dialect, raw=f"vector({cls.DIMS})"),
                    not_null=True,
                ),
                cls.column(dialect, "created_at", TimestampTzType(dialect), not_null=True),
            ],
            table_constraints=[
                TableConstraint(
                    dialect,
                    branch=TableCheckConstraint(dialect, cls.equals(dialect, "dims", cls.DIMS)),
                    name="ck_search_embedding_dims",
                )
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (
            cls.ux_search_embedding_target(dialect),
            cls.ix_search_embedding_document(dialect),
        )

    @classmethod
    def ux_search_embedding_target(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ux_search_embedding_target`` index."""
        return cls.index(
            dialect,
            UX_SEARCH_EMBEDDING_TARGET,
            cls.NAME,
            ["version_id", "block_id", "part", "model", "dims"],
            unique=True,
        )

    @classmethod
    def ix_search_embedding_document(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_search_embedding_document`` index."""
        return cls.index(dialect, IX_SEARCH_EMBEDDING_DOCUMENT, cls.NAME, ["document_id"])


class SearchEmbeddingJobTable(TableDdl):
    """The ``cms.search_embedding_job`` outbox and its two indexes."""

    NAME = SEARCH_EMBEDDING_JOB

    @classmethod
    def state_check(cls, dialect: PostgresDialect) -> SQLPredicate:
        """``state IN (...`` over the domain enum's members, as ORed equalities."""
        return LogicalPredicate(
            dialect,
            "OR",
            *(
                ComparisonPredicate(
                    dialect,
                    "=",
                    Column(dialect, "state"),
                    Parameter(dialect, state.value, inline=True),
                )
                for state in EmbeddingJobState
            ),
        )

    @classmethod
    def retryable_check(cls, dialect: PostgresDialect) -> SQLPredicate:
        """The partial index's predicate: the states a worker may claim."""
        return LogicalPredicate(
            dialect,
            "OR",
            *(
                ComparisonPredicate(
                    dialect,
                    "=",
                    Column(dialect, "state"),
                    Parameter(dialect, state.value, inline=True),
                )
                for state in (EmbeddingJobState.PENDING, EmbeddingJobState.FAILED)
            ),
        )

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        identity = ColumnDefinition(
            dialect,
            "id",
            BigIntType(dialect),
            constraints=[
                ColumnConstraint(
                    dialect,
                    branch=ColumnPrimaryKeyConstraint(dialect),
                )
            ],
            attributes=[IdentityClause(dialect, "ALWAYS")],
        )
        return cls.table_statement(
            dialect,
            [
                identity,
                cls.column(
                    dialect,
                    "document_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(
                    dialect,
                    "version_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(
                    dialect, "block_id", VarCharType(dialect, 80), not_null=True, default=""
                ),
                cls.column(
                    dialect,
                    "part",
                    SmallIntType(dialect),
                    not_null=True,
                    default=int(EmbeddingPart.TITLE),
                ),
                cls.column(
                    dialect,
                    "state",
                    VarCharType(dialect, 16),
                    not_null=True,
                    default=EmbeddingJobState.PENDING.value,
                    check=cls.state_check(dialect),
                ),
                cls.column(
                    dialect,
                    "attempts",
                    SmallIntType(dialect),
                    not_null=True,
                    default=0,
                    check=cls.at_least(dialect, "attempts", 0),
                ),
                cls.column(dialect, "model", VarCharType(dialect, EmbeddingRules.MAX_MODEL_CHARS)),
                cls.column(dialect, "last_error", TextType(dialect)),
                cls.column(
                    dialect,
                    "created_at",
                    TimestampTzType(dialect),
                    not_null=True,
                    default=FunctionCall(dialect, "now"),
                ),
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
            cls.ux_search_embedding_job_target(dialect),
            cls.ix_search_embedding_job_pending(dialect),
        )

    @classmethod
    def ux_search_embedding_job_target(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ux_search_embedding_job_target`` index."""
        return cls.index(
            dialect,
            UX_SEARCH_EMBEDDING_JOB_TARGET,
            cls.NAME,
            ["version_id", "block_id", "part"],
            unique=True,
        )

    @classmethod
    def ix_search_embedding_job_pending(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_search_embedding_job_pending`` index."""
        return cls.index(
            dialect,
            IX_SEARCH_EMBEDDING_JOB_PENDING,
            cls.NAME,
            ["state", "id"],
            where=cls.retryable_check(dialect),
        )


class SearchEmbeddingDdl:
    """Raw SQL of the vector index and the outbox trigger.

    These statements are only meaningful in a deployment that installed
    pgvector (the vector column cannot exist otherwise). The HNSW parameters
    are pgvector's defaults, adopted by the design: no training step, and the
    index works before any vector exists (IVFFlat needs data to choose
    ``lists``). Query-time recall is a session setting, not DDL:
    ``SET LOCAL hnsw.ef_search = 40`` per request (100 for evaluation runs),
    never globally.
    """

    @classmethod
    def hnsw_index(cls, dialect: PostgresDialect) -> PostgresCreateIndexExpression:
        """The adopted cosine HNSW index over the dimensioned column.

        Partial on the deployment's width, so a future second width could add
        its own index. Production builds it with ``CONCURRENTLY`` as an
        operator step; this form is transaction-safe and idempotent. The
        operator class and the graph parameters are PostgreSQL typed fields,
        not a dialect option bag.
        """
        return PostgresCreateIndexExpression(
            dialect,
            index=Index(dialect, cls.index_name()),
            table=Table(dialect, SearchEmbeddingTable.NAME),
            columns=["embedding"],
            if_not_exists=True,
            index_type="hnsw",
            where=ComparisonPredicate(
                dialect,
                "=",
                Column(dialect, "dims"),
                Parameter(dialect, SearchEmbeddingTable.DIMS, inline=True),
            ),
            opclasses={"embedding": "vector_cosine_ops"},
            with_options={"m": 16, "ef_construction": 64},
        )

    @classmethod
    def index_name(cls) -> str:
        """The HNSW index's name, keyed by the deployment's width."""
        return f"hnsw_search_embedding_{SearchEmbeddingTable.DIMS}"

    @classmethod
    def ivfflat_index(cls, *, lists: int = 100) -> str:
        """The documented alternative; not adopted, not auto-executed.

        IVFFlat needs rows (and an ``ANALYZE``) before it can choose its
        centroids, and ``lists`` is a starting point that must be measured.
        Create at most one of HNSW and IVFFlat.
        """
        return f"""
CREATE INDEX IF NOT EXISTS "ivfflat_search_embedding_{SearchEmbeddingTable.DIMS}"
    ON "search_embedding" USING ivfflat ("embedding" vector_cosine_ops)
    WITH (lists = {lists})
    WHERE "dims" = {SearchEmbeddingTable.DIMS}
"""

    #: Enqueues the title and body jobs of every inserted version.
    #:
    #: NOT executed by the schema assembly. The lexical projection is written
    #: application-side and the design enqueues the jobs from that same write
    #: only; the trigger is an explicit integration choice, and its inserts
    #: carry a ``NOT EXISTS`` predicate so a second enqueue of the same target
    #: cannot reach the server.
    OUTBOX_TRIGGER = r"""
CREATE OR REPLACE FUNCTION "document_versions_enqueue_embedding"() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO "search_embedding_job" ("document_id", "version_id", "block_id", "part")
    SELECT NEW."document_id", NEW."id", '', 0
     WHERE NOT EXISTS (
         SELECT 1 FROM "search_embedding_job" j
          WHERE j."version_id" = NEW."id" AND j."block_id" = '' AND j."part" = 0
     );
    INSERT INTO "search_embedding_job" ("document_id", "version_id", "block_id", "part")
    SELECT NEW."document_id", NEW."id", '', 1
     WHERE NOT EXISTS (
         SELECT 1 FROM "search_embedding_job" j
          WHERE j."version_id" = NEW."id" AND j."block_id" = '' AND j."part" = 1
     );
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS "document_versions_enqueue_embedding" ON "document_versions";

CREATE TRIGGER "document_versions_enqueue_embedding"
    AFTER INSERT ON "document_versions"
    FOR EACH ROW EXECUTE FUNCTION "document_versions_enqueue_embedding"();
"""
