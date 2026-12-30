# src/rhosocial/cms/repositories/embeddings.py
"""The embedding port, its ActiveRecord implementation and its in-memory fake.

The port is domain-typed: callers claim :class:`EmbeddingJob` values, ask for
an already stored :class:`EmbeddingVector` and store an :class:`EmbeddingRecord`
-- never a row model, never SQL.

Both implementations enforce the design's three invariants:

- **idempotent target**: one vector per (version, block, part, model, width);
  storing the same content digest again is a no-op, so a re-run never
  duplicates a row;
- **content reuse**: a vector already embedded for the same (digest, model,
  width) is returned for a new target, so the same text is never sent to a
  provider twice;
- **bounded retry**: only pending or failed jobs under the attempt cap are
  claimable; the cap itself is the domain's (``EmbeddingJob.failed``).

The ActiveRecord implementation builds its outbox and vector statements with
the expression layer: the claim is one ``UPDATE ... WHERE id IN (SELECT ... FOR
UPDATE SKIP LOCKED) RETURNING *``, the write is a probe of the target key plus
a plain insert (versions are immutable, so an existing row is the same content)
and an update when a stale digest must be replaced. Idempotence is the
transaction's: no statement asks the server to skip a duplicate row. The
nearest-neighbour scan is the one hand-written statement
(:meth:`EmbeddingQuery.nearest`): pgvector's cosine operator and the ``::vector``
cast are outside the expression vocabulary, so that statement keeps the same
discipline by hand -- fixed text, every value a bind parameter, and the audience
predicate inside the query.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, cast
from uuid import UUID, uuid4

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)
from rhosocial.activerecord.backend.expression import (
    AllColumnsWildcard,
    AnyPredicate,
    Column,
    ComparisonPredicate,
    ForUpdateClause,
    InPredicate,
    InsertStatement,
    IsNullPredicate,
    JoinClause,
    LimitOffsetClause,
    LockStrength,
    LogicalPredicate,
    NamedRelationRef,
    OrderByClause,
    OrderByItem,
    Parameter,
    QueryStatement,
    ReturningClause,
    SQLPredicate,
    Subquery,
    UpdateStatement,
    ValuesSource,
)
from rhosocial.activerecord.backend.expression.functions.cast_expression import (
    CastExpression,
)
from rhosocial.activerecord.backend.expression.objects import Table
from rhosocial.activerecord.backend.expression.types.array import ArrayType
from rhosocial.activerecord.backend.expression.types.integer import SmallIntType
from rhosocial.activerecord.backend.expression.types.numeric import DoubleType
from rhosocial.activerecord.backend.impl.postgres.expression.types import (
    PostgresVectorType,
)
from rhosocial.activerecord.backend.impl.postgres.functions.pgvector import (
    vector_cosine_distance,
)

from ..domain import Document, Viewer
from ..domain.embeddings import (
    EmbeddingJob,
    EmbeddingJobState,
    EmbeddingPart,
    EmbeddingRules,
    EmbeddingVector,
)
from ..models.search_embedding import (
    SEARCH_EMBEDDING,
    SEARCH_EMBEDDING_JOB,
    SearchEmbeddingJobModel,
    SearchEmbeddingModel,
)
from ..storage import ConnectionSource
from .absent_insert import AbsentInsert, KeyProbe
from .search import VisibilityPredicate

__all__ = [
    "ActiveRecordEmbeddingRepository",
    "EmbeddingNeighbour",
    "EmbeddingRecord",
    "EmbeddingRepository",
    "EmbeddingRowMapper",
    "EmbeddingQuery",
    "EmbeddingStatement",
    "EmbeddingTarget",
    "EmbeddingTargetProbe",
    "InMemoryEmbeddingRepository",
]

#: How many nearest versions one recall keeps; the design's vector pool.
NEIGHBOUR_POOL: int = 200


class EmbeddingTarget(BaseModel):
    """The unique identity of one stored vector.

    The fields are exactly the columns of ``ux_search_embedding_target`` plus
    the document the row hangs off and the digest of the embedded text. A
    target is a value: two targets with the same :attr:`key` are the same row.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    version_id: UUID
    block_id: str = Field(default="", max_length=EmbeddingRules.MAX_BLOCK_ID_CHARS)
    part: EmbeddingPart = EmbeddingPart.TITLE
    model: str = Field(min_length=1, max_length=EmbeddingRules.MAX_MODEL_CHARS)
    dims: int = Field(ge=EmbeddingRules.MIN_DIMS, le=EmbeddingRules.MAX_DIMS)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @property
    def key(self) -> tuple[UUID, str, int, str, int]:
        """The vector unique key, in the index's column order."""
        return EmbeddingRules.target_key(
            version_id=self.version_id,
            block_id=self.block_id,
            part=int(self.part),
            model=self.model,
            dims=self.dims,
        )

    @property
    def content_key(self) -> tuple[str, str, int]:
        """The already-embedded key: same text, model and width."""
        return EmbeddingRules.content_key(
            self.content_hash,
            model=self.model,
            dims=self.dims,
        )


class EmbeddingRecord(BaseModel):
    """One vector to persist, with the target it belongs to.

    The vector's identity must agree with the target's: a record whose vector
    was produced by another model or width would write a row the index cannot
    serve, so the mismatch is refused here, not in a repository.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID = Field(default_factory=uuid4)
    target: EmbeddingTarget
    vector: EmbeddingVector
    created_at: AwareDatetime

    @model_validator(mode="after")
    def enforce_identity(self) -> EmbeddingRecord:
        if self.vector.model != self.target.model:
            raise ValueError("the vector's model is not the target's")
        if self.vector.dims != self.target.dims:
            raise ValueError("the vector's width is not the target's")
        return self


class EmbeddingNeighbour(BaseModel):
    """One version found by a nearest-neighbour scan, with its distance.

    The identity is the version, not the vector row: a version has a title
    vector and a body vector, and a recall keeps the closest of them. The
    distance is pgvector's cosine distance (``1 - similarity``), so smaller is
    closer; callers that want a similarity convert it as
    ``greatest(0, 1 - distance)``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    version_id: UUID
    distance: float


class EmbeddingRepository(ABC):
    """Persistence port of the vector rows and the outbox."""

    @abstractmethod
    async def enqueue(self, jobs: Sequence[EmbeddingJob]) -> None:
        """Insert outbox rows; an existing (version, block, part) is a no-op."""

    @abstractmethod
    async def nearest(
        self,
        query: EmbeddingVector,
        *,
        viewer: Viewer,
        limit: int = NEIGHBOUR_POOL,
        parts: tuple[EmbeddingPart, ...] = (EmbeddingPart.TITLE, EmbeddingPart.BODY),
    ) -> tuple[EmbeddingNeighbour, ...]:
        """Return the nearest versions the caller may read, closest first.

        Only rows of the query's own model and width are compared -- a vector
        of another identity is not on the same scale -- and the audience rule
        is applied while scanning, never to an already bounded page.
        """

    @abstractmethod
    async def claim(
        self,
        *,
        now: datetime,
        limit: int = EmbeddingRules.BATCH,
        max_attempts: int = EmbeddingRules.MAX_ATTEMPTS,
    ) -> tuple[EmbeddingJob, ...]:
        """Claim up to ``limit`` retryable jobs, moving them to running."""

    @abstractmethod
    async def vector_for(
        self,
        content_hash: str,
        *,
        model: str,
        dims: int,
    ) -> EmbeddingVector | None:
        """A stored vector of the same content, model and width, if any."""

    @abstractmethod
    async def store(self, record: EmbeddingRecord) -> bool:
        """Persist one vector; False when the target already has this digest."""

    @abstractmethod
    async def finish(self, job: EmbeddingJob) -> None:
        """Persist a claimed job's terminal state (done, failed or skipped)."""


class InMemoryEmbeddingRepository(EmbeddingRepository):
    """A dictionary-backed :class:`EmbeddingRepository` for offline tests.

    It applies the same keys as the database indexes: the outbox key without
    the model, the vector key with it, and the content key across targets.
    ``documents`` is optional because vectors alone are enough for the outbox
    tests; a test that exercises the audience rule of :meth:`nearest` hands the
    document values in, and the fake then applies the same rule the SQL does
    (head pointer, soft delete, visibility).
    """

    def __init__(self, documents: Iterable[Document] = ()) -> None:
        self._jobs: dict[int, EmbeddingJob] = {}
        self._records: dict[tuple[UUID, str, int, str, int], EmbeddingRecord] = {}
        self._content: dict[tuple[str, str, int], EmbeddingVector] = {}
        self._documents: dict[UUID, Document] = {document.id: document for document in documents}
        self._sequence = 0

    @property
    def jobs(self) -> tuple[EmbeddingJob, ...]:
        """Every outbox row, in insertion order."""
        return tuple(self._jobs[key] for key in sorted(self._jobs))

    @property
    def records(self) -> tuple[EmbeddingRecord, ...]:
        """Every stored vector row."""
        return tuple(self._records.values())

    async def enqueue(self, jobs: Sequence[EmbeddingJob]) -> None:
        for job in jobs:
            existing = next(
                (row for row in self._jobs.values() if row.job_key == job.job_key),
                None,
            )
            if existing is not None:
                continue
            self._sequence += 1
            self._jobs[self._sequence] = job.model_copy(update={"id": self._sequence})

    async def claim(
        self,
        *,
        now: datetime,
        limit: int = EmbeddingRules.BATCH,
        max_attempts: int = EmbeddingRules.MAX_ATTEMPTS,
    ) -> tuple[EmbeddingJob, ...]:
        claimed: list[EmbeddingJob] = []
        for job_id in sorted(self._jobs):
            if len(claimed) >= limit:
                break
            job = self._jobs[job_id]
            if not job.claimable(max_attempts):
                continue
            running = job.claim(now)
            self._jobs[job_id] = running
            claimed.append(running)
        return tuple(claimed)

    async def nearest(
        self,
        query: EmbeddingVector,
        *,
        viewer: Viewer,
        limit: int = NEIGHBOUR_POOL,
        parts: tuple[EmbeddingPart, ...] = (EmbeddingPart.TITLE, EmbeddingPart.BODY),
    ) -> tuple[EmbeddingNeighbour, ...]:
        closest: dict[UUID, float] = {}
        for record in self._records.values():
            target = record.target
            if target.part not in parts:
                continue
            if target.model != query.model or target.dims != query.dims:
                continue
            if not self.readable(target.document_id, target.version_id, viewer):
                continue
            distance = 1.0 - record.vector.cosine_to(query)
            closest[target.version_id] = min(distance, closest.get(target.version_id, distance))
        ordered = sorted(closest.items(), key=lambda item: (item[1], str(item[0])))
        return tuple(
            EmbeddingNeighbour(version_id=version_id, distance=distance)
            for version_id, distance in ordered[:limit]
        )

    def readable(self, document_id: UUID, version_id: UUID, viewer: Viewer) -> bool:
        """The in-memory twin of the SQL's audience, head and delete filter."""
        if not self._documents:
            return True
        document = self._documents.get(document_id)
        if document is None or document.deleted_at is not None:
            return False
        if document.head_version_id != version_id:
            return False
        return document.is_visible_to(viewer)

    async def vector_for(
        self,
        content_hash: str,
        *,
        model: str,
        dims: int,
    ) -> EmbeddingVector | None:
        return self._content.get(EmbeddingRules.content_key(content_hash, model=model, dims=dims))

    async def store(self, record: EmbeddingRecord) -> bool:
        existing = self._records.get(record.target.key)
        if existing is not None and existing.target.content_hash == record.target.content_hash:
            return False
        self._records[record.target.key] = record
        self._content[record.target.content_key] = record.vector
        return True

    async def finish(self, job: EmbeddingJob) -> None:
        if job.id is None:
            raise ValueError("a job must be stored before it can be finished")
        self._jobs[job.id] = job


class EmbeddingStatement(BaseModel):
    """One parameterised statement: SQL text plus its binds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sql: str
    params: tuple[Any, ...] = ()


class EmbeddingQuery:
    """Compiles the outbox, vector and nearest-neighbour statements.

    One statement per repository operation; every caller value is a bind
    parameter, and only fixed identifiers and the enum vocabulary appear as
    SQL text. All statements but :meth:`nearest` are built with the expression
    layer; the scan needs pgvector's operator and cast, which it writes by
    hand under the same binding discipline.
    """

    @classmethod
    def render(cls, statement: Any) -> EmbeddingStatement:
        """Render one expression into text plus binds."""
        sql, params = statement.to_sql()
        return EmbeddingStatement(sql=sql, params=tuple(params))

    @classmethod
    def claim(
        cls,
        dialect: Any,
        *,
        now: datetime,
        limit: int,
        max_attempts: int,
    ) -> EmbeddingStatement:
        """Claim retryable jobs in one locked statement."""
        table = Table(dialect, SEARCH_EMBEDDING_JOB)
        retryable = LogicalPredicate(
            dialect,
            "AND",
            LogicalPredicate(
                dialect,
                "OR",
                *(
                    ComparisonPredicate(
                        dialect,
                        "=",
                        Column(dialect, "state"),
                        Parameter(dialect, state.value),
                    )
                    for state in (EmbeddingJobState.PENDING, EmbeddingJobState.FAILED)
                ),
            ),
            ComparisonPredicate(
                dialect,
                "<",
                Column(dialect, "attempts"),
                Parameter(dialect, max_attempts),
            ),
        )
        selectable = QueryStatement(
            dialect,
            select=[Column(dialect, "id")],
            from_=table,
            where=retryable,
            order_by=OrderByClause(dialect, [OrderByItem(dialect, Column(dialect, "id"))]),
            limit_offset=LimitOffsetClause(dialect, limit=limit),
            for_update=ForUpdateClause(dialect, LockStrength.UPDATE, skip_locked=True),
        )
        return cls.render(
            UpdateStatement(
                dialect,
                table=table,
                assignments={
                    "state": Parameter(dialect, EmbeddingJobState.RUNNING.value),
                    "updated_at": Parameter(dialect, now),
                },
                where=InPredicate(dialect, Column(dialect, "id"), Subquery(dialect, selectable)),
                returning=ReturningClause(dialect, [AllColumnsWildcard(dialect)]),
            )
        )

    @classmethod
    def vector_for(
        cls,
        dialect: Any,
        content_hash: str,
        *,
        model: str,
        dims: int,
    ) -> EmbeddingStatement:
        """Read one stored vector by content, model and width."""
        return cls.render(
            QueryStatement(
                dialect,
                select=[Column(dialect, "embedding")],
                from_=Table(dialect, SEARCH_EMBEDDING),
                where=LogicalPredicate(
                    dialect,
                    "AND",
                    ComparisonPredicate(
                        dialect,
                        "=",
                        Column(dialect, "content_hash"),
                        Parameter(dialect, content_hash),
                    ),
                    ComparisonPredicate(
                        dialect,
                        "=",
                        Column(dialect, "model"),
                        Parameter(dialect, model),
                    ),
                    ComparisonPredicate(
                        dialect,
                        "=",
                        Column(dialect, "dims"),
                        Parameter(dialect, dims),
                    ),
                ),
                limit_offset=LimitOffsetClause(dialect, limit=1),
            )
        )

    @classmethod
    def nearest(
        cls,
        dialect: Any,
        query: EmbeddingVector,
        *,
        viewer: Viewer,
        schema: str | None = None,
        limit: int = NEIGHBOUR_POOL,
        parts: tuple[EmbeddingPart, ...] = (EmbeddingPart.TITLE, EmbeddingPart.BODY),
    ) -> EmbeddingStatement:
        """The ANN scan of one query vector, narrowed to what the caller may read.

        The pgvector half is an expression too: the cosine-distance operator
        and the ``::vector`` cast of the bound query text come from the
        PostgreSQL function library. The audience predicate is the same
        :class:`VisibilityPredicate` the lexical query uses and is part of this
        statement -- filtering afterwards would page over invisible documents
        -- and ``model``/``dims`` keep the scan to vectors the query can be
        compared with.
        """
        embedding = Column(dialect, "embedding", "e")
        query_vector = CastExpression(
            dialect,
            Parameter(dialect, query.to_text()),
            PostgresVectorType(dialect, dim=query.dims),
        )
        statement = QueryStatement(
            dialect,
            select=[
                Column(dialect, "version_id", "e"),
                CastExpression(
                    dialect,
                    vector_cosine_distance(dialect, embedding, query_vector),
                    DoubleType(dialect),
                ).as_("distance"),
            ],
            from_=JoinClause(
                dialect,
                left_table=NamedRelationRef(
                    dialect,
                    Table(dialect, "search_embedding", schema_name=schema),
                    alias="e",
                ),
                right_table=NamedRelationRef(
                    dialect, Table(dialect, "documents", schema_name=schema), alias="d"
                ),
                join_type="INNER JOIN",
                condition=LogicalPredicate(
                    dialect,
                    "AND",
                    ComparisonPredicate(
                        dialect,
                        "=",
                        Column(dialect, "id", "d"),
                        Column(dialect, "document_id", "e"),
                    ),
                    ComparisonPredicate(
                        dialect,
                        "=",
                        Column(dialect, "head_version_id", "d"),
                        Column(dialect, "version_id", "e"),
                    ),
                ),
            ),
            where=LogicalPredicate(
                dialect,
                "AND",
                ComparisonPredicate(
                    dialect, "=", Column(dialect, "model", "e"), Parameter(dialect, query.model)
                ),
                ComparisonPredicate(
                    dialect, "=", Column(dialect, "dims", "e"), Parameter(dialect, query.dims)
                ),
                AnyPredicate(
                    dialect,
                    Column(dialect, "part", "e"),
                    "=",
                    CastExpression(
                        dialect,
                        Parameter(dialect, [int(part) for part in parts]),
                        ArrayType(dialect, element_type=SmallIntType(dialect)),
                    ),
                ),
                IsNullPredicate(dialect, Column(dialect, "deleted_at", "d")),
                VisibilityPredicate.of(dialect, "d", viewer),
            ),
            order_by=OrderByClause(
                dialect,
                expressions=[(vector_cosine_distance(dialect, embedding, query_vector), "ASC")],
            ),
            limit_offset=LimitOffsetClause(dialect, limit=Parameter(dialect, limit)),
        )
        sql, params = statement.to_sql()
        return EmbeddingStatement(sql=sql, params=tuple(params))

    @classmethod
    def target_predicate(cls, dialect: Any, target: EmbeddingTarget) -> SQLPredicate:
        """The unique target key as a predicate of bound values."""
        pairs = (
            ("version_id", target.version_id),
            ("block_id", target.block_id),
            ("part", int(target.part)),
            ("model", target.model),
            ("dims", target.dims),
        )
        return LogicalPredicate(
            dialect,
            "AND",
            *(
                ComparisonPredicate(dialect, "=", Column(dialect, name), Parameter(dialect, value))
                for name, value in pairs
            ),
        )

    @classmethod
    def stored_hash(cls, dialect: Any, target: EmbeddingTarget) -> EmbeddingStatement:
        """Read the digest already stored for a target, if any."""
        return cls.render(
            QueryStatement(
                dialect,
                select=[Column(dialect, "content_hash")],
                from_=Table(dialect, SEARCH_EMBEDDING),
                where=cls.target_predicate(dialect, target),
                limit_offset=LimitOffsetClause(dialect, limit=1),
            )
        )

    @classmethod
    def insert_vector(cls, dialect: Any, record: EmbeddingRecord) -> EmbeddingStatement:
        """Insert one vector row; the caller has already probed the target."""
        target = record.target
        values = ValuesSource(
            dialect,
            [
                [
                    Parameter(dialect, record.id),
                    Parameter(dialect, target.document_id),
                    Parameter(dialect, target.version_id),
                    Parameter(dialect, target.block_id),
                    Parameter(dialect, int(target.part)),
                    Parameter(dialect, target.model),
                    Parameter(dialect, target.dims),
                    Parameter(dialect, target.content_hash),
                    Parameter(dialect, record.vector.to_text()),
                    Parameter(dialect, record.created_at),
                ]
            ],
        )
        return cls.render(
            InsertStatement(
                dialect,
                into=Table(dialect, SEARCH_EMBEDDING),
                source=values,
                columns=[
                    "id",
                    "document_id",
                    "version_id",
                    "block_id",
                    "part",
                    "model",
                    "dims",
                    "content_hash",
                    "embedding",
                    "created_at",
                ],
            )
        )

    @classmethod
    def update_vector(cls, dialect: Any, record: EmbeddingRecord) -> EmbeddingStatement:
        """Replace the vector of an existing target whose digest changed."""
        return cls.render(
            UpdateStatement(
                dialect,
                table=Table(dialect, SEARCH_EMBEDDING),
                assignments={
                    "content_hash": Parameter(dialect, record.target.content_hash),
                    "embedding": Parameter(dialect, record.vector.to_text()),
                    "created_at": Parameter(dialect, record.created_at),
                },
                where=cls.target_predicate(dialect, record.target),
            )
        )

    @classmethod
    def finish(cls, dialect: Any, job: EmbeddingJob) -> EmbeddingStatement:
        """Write a job's state, attempts, model and error after a claim."""
        if job.id is None:
            raise ValueError("a job must be stored before it can be finished")
        return cls.render(
            UpdateStatement(
                dialect,
                table=Table(dialect, SEARCH_EMBEDDING_JOB),
                assignments={
                    "state": Parameter(dialect, job.state.value),
                    "attempts": Parameter(dialect, job.attempts),
                    "model": Parameter(dialect, job.model),
                    "last_error": Parameter(dialect, job.last_error),
                    "updated_at": Parameter(dialect, job.updated_at),
                },
                where=ComparisonPredicate(
                    dialect,
                    "=",
                    Column(dialect, "id"),
                    Parameter(dialect, job.id),
                ),
            )
        )


class EmbeddingTargetProbe(KeyProbe):
    """One vector target read back before it is written.

    Both questions the write path asks are answered by the same read: whether
    the key is taken at all (:meth:`presents`, the insert's absence probe) and
    which content digest the stored row holds (:meth:`digest`, the choice
    between insert and update). The row models handle plain columns; the
    embedding column is opaque to Python, so this probe reads the digest alone.
    """

    def __init__(self, backend: Any, target: EmbeddingTarget) -> None:
        self._backend = backend
        self._target = target

    async def digest(self) -> str | None:
        """The content digest stored for the target, or ``None``."""
        statement = EmbeddingQuery.stored_hash(self._backend.dialect, self._target)
        result = await self._backend.execute(statement.sql, statement.params)
        rows = cast(list[dict[str, Any]], result.data or [])
        return str(rows[0]["content_hash"]) if rows else None

    async def presents(self) -> bool:
        """Whether the target already holds a vector row."""
        return await self.digest() is not None


class EmbeddingRowMapper:
    """Projects an outbox or recall SQL row into the domain value."""

    @classmethod
    def neighbour(cls, row: Mapping[str, Any]) -> EmbeddingNeighbour:
        """One ``(version_id, distance)`` row of the nearest-neighbour scan."""
        return EmbeddingNeighbour(
            version_id=row["version_id"],
            distance=float(row["distance"]),
        )

    @classmethod
    def job(cls, row: Mapping[str, Any]) -> EmbeddingJob:
        """One ``RETURNING *`` row as an :class:`EmbeddingJob`."""
        return EmbeddingJob(
            id=int(row["id"]),
            document_id=row["document_id"],
            version_id=row["version_id"],
            block_id=str(row.get("block_id") or ""),
            part=EmbeddingPart(int(row.get("part") or 0)),
            state=EmbeddingJobState(str(row.get("state") or EmbeddingJobState.PENDING.value)),
            attempts=int(row.get("attempts") or 0),
            model=row.get("model"),
            last_error=row.get("last_error"),
            created_at=row["created_at"],
            updated_at=row.get("updated_at"),
        )


class ActiveRecordEmbeddingRepository(EmbeddingRepository):
    """The vector rows and outbox over the CMS connection pool."""

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def scope(self) -> AsyncIterator[Any]:
        """Yield the backend of this section (pooled or class-level)."""
        if self._connections is None:
            yield SearchEmbeddingModel.backend()
            return
        async with self._connections.connection() as backend:
            yield backend

    async def enqueue(self, jobs: Sequence[EmbeddingJob]) -> None:
        """Create the outbox rows of these jobs; a taken target is left alone.

        One transaction covers the whole batch, so a failed enqueue cannot
        leave half the version's jobs behind. The natural key is
        ``(version_id, block_id, part)``; a target that already has a row is
        returned as it stands, which makes a repeated enqueue -- the trigger's
        Python twin, a re-run, a retried page -- a no-op.
        """
        if not jobs:
            return
        async with self.scope() as backend:
            async with backend.transaction():
                for job in jobs:
                    await SearchEmbeddingJobModel.find_one_or_create(
                        version_id=job.version_id,
                        block_id=job.block_id,
                        part=int(job.part),
                        defaults={
                            "document_id": job.document_id,
                            "created_at": job.created_at,
                        },
                    )

    async def claim(
        self,
        *,
        now: datetime,
        limit: int = EmbeddingRules.BATCH,
        max_attempts: int = EmbeddingRules.MAX_ATTEMPTS,
    ) -> tuple[EmbeddingJob, ...]:
        async with self.scope() as backend:
            statement = EmbeddingQuery.claim(
                backend.dialect,
                now=now,
                limit=limit,
                max_attempts=max_attempts,
            )
            result = await backend.execute(statement.sql, statement.params)
        rows = cast(list[dict[str, Any]], result.data or [])
        return tuple(EmbeddingRowMapper.job(row) for row in rows)

    async def vector_for(
        self,
        content_hash: str,
        *,
        model: str,
        dims: int,
    ) -> EmbeddingVector | None:
        async with self.scope() as backend:
            statement = EmbeddingQuery.vector_for(
                backend.dialect,
                content_hash,
                model=model,
                dims=dims,
            )
            result = await backend.execute(statement.sql, statement.params)
        rows = cast(list[dict[str, Any]], result.data or [])
        if not rows:
            return None
        return EmbeddingVector(
            model=model,
            dims=dims,
            values=EmbeddingRules.parse_values(rows[0]["embedding"]),
        )

    async def nearest(
        self,
        query: EmbeddingVector,
        *,
        viewer: Viewer,
        limit: int = NEIGHBOUR_POOL,
        parts: tuple[EmbeddingPart, ...] = (EmbeddingPart.TITLE, EmbeddingPart.BODY),
    ) -> tuple[EmbeddingNeighbour, ...]:
        async with self.scope() as backend:
            statement = EmbeddingQuery.nearest(
                backend.dialect,
                query,
                viewer=viewer,
                schema=backend.get_default_schema(),
                limit=limit,
                parts=parts,
            )
            result = await backend.execute(statement.sql, statement.params)
        rows = cast(list[dict[str, Any]], result.data or [])
        return tuple(EmbeddingRowMapper.neighbour(row) for row in rows)

    async def store(self, record: EmbeddingRecord) -> bool:
        """Write one vector; an unchanged digest is a no-op.

        The digest read and the write share one transaction, so the decision
        cannot be made on a row that a concurrent writer then replaces. The
        store is a probe of the target key followed by a plain insert; a
        target that already holds the same digest returns ``False`` and one
        whose digest moved is updated, which is what the caller's report
        counts either way.
        """
        async with self.scope() as backend:
            async with backend.transaction():
                probe = EmbeddingTargetProbe(backend, record.target)
                existing = await probe.digest()
                if existing == record.target.content_hash:
                    return False
                if existing is None:
                    statement = EmbeddingQuery.insert_vector(backend.dialect, record)
                    if await AbsentInsert(backend, probe).run(statement.sql, statement.params):
                        return True
                    # A concurrent writer took the key between the probe and the
                    # insert; the row it wrote is the one to reason about now.
                    existing = await probe.digest()
                    if existing == record.target.content_hash:
                        return False
                statement = EmbeddingQuery.update_vector(backend.dialect, record)
                result = await backend.execute(statement.sql, statement.params)
                return (result.affected_rows or 0) > 0

    async def finish(self, job: EmbeddingJob) -> None:
        async with self.scope() as backend:
            statement = EmbeddingQuery.finish(backend.dialect, job)
            await backend.execute(statement.sql, statement.params)
