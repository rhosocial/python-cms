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

The expression layer can build the two tables and the plain/unique indexes;
it cannot express the HNSW index's operator class and ``WITH`` parameters, so
that statement is raw, unqualified SQL from :class:`SearchEmbeddingDdl`. The
extension itself is an operator step (``CREATE EXTENSION vector`` needs a
superuser), never a CMS setting.

The outbox trigger is deliberately **not** part of :meth:`SearchEmbeddingDdl.statements`:
the existing ``document_search`` trigger already runs on the same event, and
which one enqueues the jobs is an integration decision, so
:attr:`SearchEmbeddingDdl.OUTBOX_TRIGGER` is installed explicitly (or never).
"""

from __future__ import annotations

from typing import Any, ClassVar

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
    RawSQL,
    SQLPredicate,
    TableCheckConstraint,
    TableConstraint,
)

#: The inline value expression was called ``Literal`` and is ``Parameter`` after
#: the parameter refactor; both take ``(dialect, value, inline=...)``.
try:  # pragma: no cover - the branch is the core version, not CMS logic
    from rhosocial.activerecord.backend.expression import Parameter as Literal
except ImportError:  # pragma: no cover
    from rhosocial.activerecord.backend.expression import Literal
from rhosocial.activerecord.backend.expression.column_types import IntegerColumn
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
from ._ddl import CmsDdl, TableDdl


class SearchEmbeddingTable(TableDdl):
    """The ``cms.search_embedding`` vector rows and their target index."""

    NAME = SEARCH_EMBEDDING

    #: The deployment's embedding width (``CMS_SEARCH_EMBEDDING_DIMS``).
    #: It is a constant of the column, not of the model: the model is row data.
    DIMS: ClassVar[int] = 1024

    @classmethod
    def between(cls, dialect: Any, column: str, low: int, high: int) -> SQLPredicate:
        """``"<column>" BETWEEN <low> AND <high>`` with inline literals.

        A CHECK clause accepts no bind parameters, so the bounds are rendered
        inline; both are internal integers, never caller input.
        """
        return BetweenPredicate(
            dialect,
            IntegerColumn(dialect, column),
            Literal(dialect, low, inline=True),
            Literal(dialect, high, inline=True),
        )

    @classmethod
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        dialect = ddl.dialect
        return ddl.create_table(
            cls.NAME,
            [
                ddl.column("id", UUIDType(dialect), primary_key=True),
                ddl.column(
                    "document_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                ddl.column(
                    "version_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                # '' means the whole version, so the target key is unique:
                # NULLs are distinct in a unique index and would let duplicates in.
                ddl.column("block_id", VarCharType(dialect, 80), not_null=True, default=""),
                ddl.column(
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
                ddl.column(
                    "model",
                    VarCharType(dialect, EmbeddingRules.MAX_MODEL_CHARS),
                    not_null=True,
                ),
                ddl.column(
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
                ddl.column(
                    "content_hash",
                    CharType(dialect, EmbeddingRules.HASH_CHARS),
                    not_null=True,
                ),
                # Native pgvector type: the width is the deployment's, and the
                # extension must be installed before this table is created.
                ddl.column(
                    "embedding",
                    CustomType(dialect, raw=f"vector({cls.DIMS})"),
                    not_null=True,
                ),
                ddl.column("created_at", TimestampTzType(dialect), not_null=True),
            ],
            table_constraints=[
                TableConstraint(
                    dialect,
                    branch=TableCheckConstraint(dialect, ddl.equals("dims", cls.DIMS)),
                    name="ck_search_embedding_dims",
                )
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (
            ddl.index(
                UX_SEARCH_EMBEDDING_TARGET,
                cls.NAME,
                ["version_id", "block_id", "part", "model", "dims"],
                unique=True,
            ),
            ddl.index(IX_SEARCH_EMBEDDING_DOCUMENT, cls.NAME, ["document_id"]),
        )

    @classmethod
    def extra_statements(
        cls,
        ddl: CmsDdl,
        schema: str | None = None,
    ) -> tuple[tuple[str, tuple[Any, ...]], ...]:
        """The HNSW index (the adopted one; see the class for the alternative)."""
        return SearchEmbeddingDdl.statements()


class SearchEmbeddingJobTable(TableDdl):
    """The ``cms.search_embedding_job`` outbox and its two indexes."""

    NAME = SEARCH_EMBEDDING_JOB

    @classmethod
    def state_check(cls, dialect: Any) -> SQLPredicate:
        """``state IN (...`` over the domain enum's members, as ORed equalities."""
        return LogicalPredicate(
            dialect,
            "OR",
            *(
                ComparisonPredicate(
                    dialect,
                    "=",
                    Column(dialect, "state"),
                    Literal(dialect, state.value, inline=True),
                )
                for state in EmbeddingJobState
            ),
        )

    @classmethod
    def retryable_check(cls, dialect: Any) -> SQLPredicate:
        """The partial index's predicate: the states a worker may claim."""
        return LogicalPredicate(
            dialect,
            "OR",
            *(
                ComparisonPredicate(
                    dialect,
                    "=",
                    Column(dialect, "state"),
                    Literal(dialect, state.value, inline=True),
                )
                for state in (EmbeddingJobState.PENDING, EmbeddingJobState.FAILED)
            ),
        )

    @classmethod
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        dialect = ddl.dialect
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
        return ddl.create_table(
            cls.NAME,
            [
                identity,
                ddl.column(
                    "document_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                ddl.column(
                    "version_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                ddl.column("block_id", VarCharType(dialect, 80), not_null=True, default=""),
                ddl.column(
                    "part",
                    SmallIntType(dialect),
                    not_null=True,
                    default=int(EmbeddingPart.TITLE),
                ),
                ddl.column(
                    "state",
                    VarCharType(dialect, 16),
                    not_null=True,
                    default=EmbeddingJobState.PENDING.value,
                    check=cls.state_check(dialect),
                ),
                ddl.column(
                    "attempts",
                    SmallIntType(dialect),
                    not_null=True,
                    default=0,
                    check=ddl.at_least("attempts", 0),
                ),
                ddl.column("model", VarCharType(dialect, EmbeddingRules.MAX_MODEL_CHARS)),
                ddl.column("last_error", TextType(dialect)),
                ddl.column(
                    "created_at",
                    TimestampTzType(dialect),
                    not_null=True,
                    default=RawSQL(dialect, "now()"),
                ),
                ddl.column("updated_at", TimestampTzType(dialect)),
            ],
        )

    @classmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        return (
            ddl.index(
                UX_SEARCH_EMBEDDING_JOB_TARGET,
                cls.NAME,
                ["version_id", "block_id", "part"],
                unique=True,
            ),
            ddl.index(
                IX_SEARCH_EMBEDDING_JOB_PENDING,
                cls.NAME,
                ["state", "id"],
                where=cls.retryable_check(ddl.dialect),
            ),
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
    def hnsw_index(cls) -> str:
        """The adopted cosine HNSW index over the dimensioned column.

        Partial on the deployment's width, so a future second width could add
        its own index. Production builds it with ``CONCURRENTLY`` as an
        operator step; this form is transaction-safe and idempotent.
        """
        return f"""
CREATE INDEX IF NOT EXISTS "hnsw_search_embedding_{SearchEmbeddingTable.DIMS}"
    ON "search_embedding" USING hnsw ("embedding" vector_cosine_ops)
    WITH (m = 16, ef_construction = 64)
    WHERE "dims" = {SearchEmbeddingTable.DIMS}
"""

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
    #: NOT executed by the schema assembly. The lexical projection trigger
    #: already runs on the same event and the design enqueues the jobs from
    #: one of them only; ``ON CONFLICT`` makes a double enqueue harmless, but
    #: the second trigger is still an explicit integration choice.
    OUTBOX_TRIGGER = r"""
CREATE OR REPLACE FUNCTION "document_versions_enqueue_embedding"() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO "search_embedding_job" ("document_id", "version_id", "block_id", "part")
    VALUES (NEW."document_id", NEW."id", '', 0), (NEW."document_id", NEW."id", '', 1)
    ON CONFLICT ("version_id", "block_id", "part") DO NOTHING;
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS "document_versions_enqueue_embedding" ON "document_versions";

CREATE TRIGGER "document_versions_enqueue_embedding"
    AFTER INSERT ON "document_versions"
    FOR EACH ROW EXECUTE FUNCTION "document_versions_enqueue_embedding"();
"""

    @classmethod
    def statements(cls) -> tuple[tuple[str, tuple[Any, ...]], ...]:
        """The statements the schema assembly executes (HNSW only)."""
        return ((cls.hnsw_index().strip(), ()),)
