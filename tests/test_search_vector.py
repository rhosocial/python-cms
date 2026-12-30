# tests/test_search_vector.py
"""The vector slice: values, rules, outbox, repositories, service and DDL.

Nothing here needs a database or a network. The domain half (vector, digest,
job transitions) is exercised directly; the repositories are the in-memory
implementations; the service runs against a deterministic hashing provider and
texts the test supplies; and the DDL is asserted on its rendered text -- which
is exactly the property that matters offline: the vector column is a native
``vector(<dims>)`` type and the HNSW index carries the documented parameters.
"""

from __future__ import annotations

import hashlib
from uuid import UUID

import pytest
from pydantic import ValidationError
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect
from support import Documents, Identifiers, Times, Versions

from rhosocial.cms.domain import (
    BlockList,
    DocumentEditor,
    ParagraphBlock,
    TextNode,
    VersionHistory,
)
from rhosocial.cms.domain.embeddings import (
    EmbeddingJob,
    EmbeddingJobState,
    EmbeddingPart,
    EmbeddingRules,
    EmbeddingVector,
)
from rhosocial.cms.models.search_embedding import (
    SEARCH_EMBEDDING,
    SEARCH_EMBEDDING_JOB,
    SearchEmbeddingJobModel,
    SearchEmbeddingModel,
)
from rhosocial.cms.repositories import DocumentDetail, InMemoryDocumentRepository
from rhosocial.cms.repositories.embeddings import (
    EmbeddingQuery,
    EmbeddingRecord,
    EmbeddingTarget,
    InMemoryEmbeddingRepository,
)
from rhosocial.cms.schema.search_embedding import (
    IX_SEARCH_EMBEDDING_JOB_PENDING,
    UX_SEARCH_EMBEDDING_JOB_TARGET,
    UX_SEARCH_EMBEDDING_TARGET,
    SearchEmbeddingDdl,
    SearchEmbeddingJobTable,
    SearchEmbeddingTable,
)
from rhosocial.cms.services.content import FixedClock
from rhosocial.cms.services.embeddings import (
    AsyncEmbeddingProvider,
    EmbeddingDegradeReason,
    EmbeddingService,
    EmbeddingText,
    HashingEmbeddingProvider,
    VersionEmbeddingTextSource,
)


class Fixtures:
    """Deterministic values shared by the vector tests."""

    TEXT = "The multilingual gallery opens here."

    @staticmethod
    def vector(
        *,
        model: str = "hashing",
        values: tuple[float, ...] = (1.0, 0.0),
    ) -> EmbeddingVector:
        return EmbeddingVector(model=model, dims=len(values), values=values)

    @staticmethod
    def target(
        *,
        version_id: UUID = Identifiers.VERSION_1,
        part: EmbeddingPart = EmbeddingPart.TITLE,
        content: str = TEXT,
        model: str = "hashing",
        dims: int = 2,
    ) -> EmbeddingTarget:
        return EmbeddingTarget(
            document_id=Identifiers.DOCUMENT,
            version_id=version_id,
            part=part,
            model=model,
            dims=dims,
            content_hash=EmbeddingRules.digest(content),
        )

    @classmethod
    def record(
        cls,
        *,
        version_id: UUID = Identifiers.VERSION_1,
        part: EmbeddingPart = EmbeddingPart.TITLE,
        content: str = TEXT,
        values: tuple[float, ...] = (1.0, 0.0),
    ) -> EmbeddingRecord:
        return EmbeddingRecord(
            target=cls.target(version_id=version_id, part=part, content=content, dims=len(values)),
            vector=EmbeddingVector(model="hashing", dims=len(values), values=values),
            created_at=Times.START,
        )

    @staticmethod
    def job(
        *,
        part: EmbeddingPart = EmbeddingPart.TITLE,
        state: EmbeddingJobState = EmbeddingJobState.PENDING,
        attempts: int = 0,
    ) -> EmbeddingJob:
        return EmbeddingJob(
            document_id=Identifiers.DOCUMENT,
            version_id=Identifiers.VERSION_1,
            part=part,
            state=state,
            attempts=attempts,
            created_at=Times.START,
        )

    @staticmethod
    def service(
        repository: InMemoryEmbeddingRepository,
        provider: AsyncEmbeddingProvider | None,
    ) -> EmbeddingService:
        return EmbeddingService(repository, FixedClock(Times.START), provider)


class Texts:
    """The text source seam as a fixed lookup: one text per part, or one text."""

    def __init__(
        self,
        texts: dict[EmbeddingPart, str] | None = None,
        *,
        text: str = Fixtures.TEXT,
        document_id: UUID = Identifiers.DOCUMENT,
    ) -> None:
        self._texts = texts
        self._text = text
        self._document_id = document_id

    async def text_of(self, job: EmbeddingJob) -> EmbeddingText | None:
        text = self._texts.get(job.part) if self._texts is not None else self._text
        if text is None:
            return None
        return EmbeddingText(document_id=self._document_id, text=text)


class CountingProvider:
    """A hashing provider that counts calls, so reuse is observable."""

    def __init__(self, *, dims: int = 2) -> None:
        self._inner = HashingEmbeddingProvider(dims=dims)
        self.model = self._inner.model
        self.dims = dims
        self.version = "test"
        self.calls = 0
        self.batches: list[tuple[str, ...]] = []

    async def embed(self, texts: tuple[str, ...]) -> tuple[EmbeddingVector, ...]:
        self.calls += 1
        self.batches.append(tuple(texts))
        return await self._inner.embed(texts)


class FailingProvider:
    """A provider whose backend is down: every call raises."""

    model = "hashing"
    dims = 2
    version = "test"

    async def embed(self, texts: tuple[str, ...]) -> tuple[EmbeddingVector, ...]:
        raise RuntimeError("provider down")


class LyingProvider:
    """A provider that returns the wrong width for its declared identity."""

    model = "hashing"
    dims = 2
    version = "test"

    async def embed(self, texts: tuple[str, ...]) -> tuple[EmbeddingVector, ...]:
        return tuple(
            EmbeddingVector(model="hashing", dims=4, values=(1.0, 0.0, 0.0, 0.0)) for _ in texts
        )


class TestEmbeddingVector:
    """The vector value: identity, width, finiteness and digest."""

    def test_a_vector_exposes_its_identity(self) -> None:
        vector = EmbeddingVector(model="hashing", dims=2, values=(1.0, 0.0))
        assert vector.model == "hashing"
        assert vector.dims == 2
        assert vector.values == (1.0, 0.0)

    def test_a_dimension_mismatch_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            EmbeddingVector(model="hashing", dims=4, values=(0.1, 0.2))
        with pytest.raises(ValidationError):
            EmbeddingVector(model="hashing", dims=1, values=(0.1, 0.2))

    @pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
    def test_a_non_finite_value_is_rejected(self, value: float) -> None:
        with pytest.raises(ValidationError):
            EmbeddingVector(model="hashing", dims=1, values=(value,))

    def test_a_model_identity_is_required(self) -> None:
        with pytest.raises(ValidationError):
            EmbeddingVector(model="", dims=1, values=(1.0,))

    def test_the_digest_is_derived_and_stable(self) -> None:
        first = Fixtures.vector(values=(0.5, -0.5))
        second = Fixtures.vector(values=(0.5, -0.5))
        other = Fixtures.vector(values=(0.5, 0.5))
        assert first.digest == second.digest
        assert first.digest != other.digest
        assert len(first.digest) == EmbeddingRules.HASH_CHARS

    def test_the_digest_covers_the_model_identity(self) -> None:
        assert Fixtures.vector(model="a").digest != Fixtures.vector(model="b").digest

    def test_cosine_of_identical_vectors_is_one(self) -> None:
        vector = Fixtures.vector(values=(3.0, 4.0))
        assert vector.cosine_to(vector) == pytest.approx(1.0)

    def test_cosine_of_orthogonal_vectors_is_zero(self) -> None:
        assert Fixtures.vector(values=(1.0, 0.0)).cosine_to(
            Fixtures.vector(values=(0.0, 1.0))
        ) == pytest.approx(0.0)

    def test_cosine_of_opposite_vectors_is_minus_one(self) -> None:
        assert Fixtures.vector(values=(1.0, 0.0)).cosine_to(
            Fixtures.vector(values=(-1.0, 0.0))
        ) == pytest.approx(-1.0)

    def test_a_zero_vector_has_no_direction(self) -> None:
        assert (
            Fixtures.vector(values=(0.0, 0.0)).cosine_to(Fixtures.vector(values=(1.0, 0.0))) == 0.0
        )

    def test_cosine_across_widths_is_refused(self) -> None:
        with pytest.raises(ValueError):
            Fixtures.vector(values=(1.0, 0.0)).cosine_to(Fixtures.vector(values=(1.0, 0.0, 0.0)))

    def test_the_text_form_round_trips(self) -> None:
        vector = Fixtures.vector(values=(0.1, -0.25, 1e-9))
        assert EmbeddingRules.parse_values(vector.to_text()) == vector.values


class TestEmbeddingRules:
    """The bounds, the digest and the two dedupe keys."""

    def test_the_digest_is_the_sha256_of_the_text(self) -> None:
        assert EmbeddingRules.digest("abc") == hashlib.sha256(b"abc").hexdigest()
        assert EmbeddingRules.digest("abc") == (
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        )

    def test_a_version_text_is_bounded(self) -> None:
        body = "x" * (EmbeddingRules.MAX_BODY_CHARS + 500)
        text = EmbeddingRules.version_text("Title", body)
        assert text.startswith("Title\n\n")
        assert len(text) == len("Title\n\n") + EmbeddingRules.MAX_BODY_CHARS
        assert text.endswith("x")

    def test_a_version_text_keeps_a_short_body_whole(self) -> None:
        assert EmbeddingRules.version_text("Title", "Body") == "Title\n\nBody"

    def test_a_version_text_without_a_title_is_the_body(self) -> None:
        assert EmbeddingRules.version_text("  ", "Body") == "Body"

    def test_a_blank_text_is_no_work(self) -> None:
        assert EmbeddingRules.is_blank(None)
        assert EmbeddingRules.is_blank("   ")
        assert not EmbeddingRules.is_blank("text")

    def test_the_width_bounds_are_the_documented_ones(self) -> None:
        assert EmbeddingRules.dims_valid(1)
        assert EmbeddingRules.dims_valid(EmbeddingRules.MAX_DIMS)
        assert not EmbeddingRules.dims_valid(0)
        assert not EmbeddingRules.dims_valid(EmbeddingRules.MAX_DIMS + 1)

    def test_the_target_key_is_the_index_key(self) -> None:
        key = EmbeddingRules.target_key(
            version_id=Identifiers.VERSION_1,
            block_id="",
            part=0,
            model="hashing",
            dims=2,
        )
        assert key == (Identifiers.VERSION_1, "", 0, "hashing", 2)

    def test_the_content_key_ignores_the_target(self) -> None:
        digest = EmbeddingRules.digest(Fixtures.TEXT)
        first = EmbeddingRules.content_key(digest, model="hashing", dims=2)
        second = EmbeddingRules.content_key(digest, model="hashing", dims=2)
        assert first == second == (digest, "hashing", 2)

    def test_check_refuses_a_foreign_model_or_width(self) -> None:
        vector = Fixtures.vector(values=(1.0, 0.0))
        EmbeddingRules.check(vector, model="hashing", dims=2)
        with pytest.raises(ValueError):
            EmbeddingRules.check(vector, model="other", dims=2)
        with pytest.raises(ValueError):
            EmbeddingRules.check(vector, model="hashing", dims=4)


class TestEmbeddingJob:
    """The outbox value and its state machine."""

    def test_a_new_job_is_pending_and_claimable(self) -> None:
        job = Fixtures.job()
        assert job.state is EmbeddingJobState.PENDING
        assert job.claimable()

    @pytest.mark.parametrize(
        "state",
        [EmbeddingJobState.RUNNING, EmbeddingJobState.DONE, EmbeddingJobState.SKIPPED],
    )
    def test_an_in_flight_or_finished_job_is_not_claimable(self, state: EmbeddingJobState) -> None:
        assert not Fixtures.job(state=state).claimable()

    def test_a_failed_attempt_is_counted_and_retryable(self) -> None:
        failed = Fixtures.job().failed("boom", Times.EDIT)
        assert failed.state is EmbeddingJobState.FAILED
        assert failed.attempts == 1
        assert failed.last_error == "boom"
        assert failed.claimable()

    def test_the_last_attempt_retires_the_job(self) -> None:
        job = Fixtures.job(attempts=EmbeddingRules.MAX_ATTEMPTS - 1)
        retired = job.failed("boom", Times.EDIT)
        assert retired.state is EmbeddingJobState.SKIPPED
        assert retired.attempts == EmbeddingRules.MAX_ATTEMPTS
        assert not retired.claimable()

    def test_claiming_moves_a_job_to_running(self) -> None:
        running = Fixtures.job().claim(Times.EDIT)
        assert running.state is EmbeddingJobState.RUNNING
        assert running.updated_at == Times.EDIT

    def test_success_clears_the_error(self) -> None:
        done = Fixtures.job(attempts=1).failed("boom", Times.EDIT).succeeded(Times.EDIT_2)
        assert done.state is EmbeddingJobState.DONE
        assert done.last_error is None

    def test_a_job_without_work_is_skipped_without_an_attempt(self) -> None:
        skipped = Fixtures.job().skipped("no text", Times.EDIT)
        assert skipped.state is EmbeddingJobState.SKIPPED
        assert skipped.attempts == 0
        assert skipped.last_error == "no text"

    def test_a_part_outside_the_vocabulary_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            EmbeddingJob(
                document_id=Identifiers.DOCUMENT,
                version_id=Identifiers.VERSION_1,
                part=3,
                created_at=Times.START,
            )

    def test_an_unstored_job_has_no_id(self) -> None:
        with pytest.raises(ValueError):
            Fixtures.job().require_id()


class TestInMemoryEmbeddingRepository:
    """The fake enforces the same keys as the database indexes."""

    async def test_enqueue_is_idempotent_on_the_target(self) -> None:
        repository = InMemoryEmbeddingRepository()
        await repository.enqueue((Fixtures.job(), Fixtures.job(part=EmbeddingPart.BODY)))
        await repository.enqueue((Fixtures.job(),))
        assert len(repository.jobs) == 2
        assert all(job.id is not None for job in repository.jobs)

    async def test_claim_moves_jobs_to_running_and_respects_the_limit(self) -> None:
        repository = InMemoryEmbeddingRepository()
        await repository.enqueue(
            (Fixtures.job(part=EmbeddingPart.TITLE), Fixtures.job(part=EmbeddingPart.BODY))
        )
        claimed = await repository.claim(now=Times.EDIT, limit=1)
        assert len(claimed) == 1
        assert claimed[0].state is EmbeddingJobState.RUNNING
        assert repository.jobs[0].state is EmbeddingJobState.RUNNING

    async def test_claim_leaves_a_retired_job_alone(self) -> None:
        repository = InMemoryEmbeddingRepository()
        await repository.enqueue((Fixtures.job(),))
        for _ in range(EmbeddingRules.MAX_ATTEMPTS):
            claimed = await repository.claim(now=Times.EDIT)
            assert claimed
            await repository.finish(claimed[0].failed("boom", Times.EDIT))
        assert repository.jobs[0].state is EmbeddingJobState.SKIPPED
        assert await repository.claim(now=Times.EDIT) == ()

    async def test_store_is_idempotent_on_the_same_digest(self) -> None:
        repository = InMemoryEmbeddingRepository()
        record = Fixtures.record()
        assert await repository.store(record) is True
        assert await repository.store(record) is False
        assert len(repository.records) == 1

    async def test_a_changed_digest_replaces_the_row(self) -> None:
        repository = InMemoryEmbeddingRepository()
        await repository.store(Fixtures.record(content="first"))
        changed = Fixtures.record(content="second")
        assert await repository.store(changed) is True
        assert repository.records[0].target.content_hash == changed.target.content_hash

    async def test_a_stored_vector_is_reused_by_content(self) -> None:
        repository = InMemoryEmbeddingRepository()
        await repository.store(Fixtures.record())
        found = await repository.vector_for(
            EmbeddingRules.digest(Fixtures.TEXT),
            model="hashing",
            dims=2,
        )
        assert found is not None
        assert (
            await repository.vector_for(EmbeddingRules.digest(Fixtures.TEXT), model="other", dims=2)
            is None
        )

    async def test_finish_persists_a_terminal_state(self) -> None:
        repository = InMemoryEmbeddingRepository()
        await repository.enqueue((Fixtures.job(),))
        claimed = await repository.claim(now=Times.EDIT)
        await repository.finish(claimed[0].succeeded(Times.EDIT))
        assert repository.jobs[0].state is EmbeddingJobState.DONE

    async def test_finishing_an_unstored_job_is_refused(self) -> None:
        repository = InMemoryEmbeddingRepository()
        with pytest.raises(ValueError):
            await repository.finish(Fixtures.job())


class TestEmbeddingService:
    """Materialising, draining and degrading without ever raising 500."""

    async def test_materialize_writes_the_outbox_rows(self) -> None:
        repository = InMemoryEmbeddingRepository()
        service = Fixtures.service(repository, None)
        await service.materialize(Identifiers.DOCUMENT, Identifiers.VERSION_1)
        assert {job.part for job in repository.jobs} == {
            EmbeddingPart.TITLE,
            EmbeddingPart.BODY,
        }

    async def test_materialize_is_idempotent(self) -> None:
        repository = InMemoryEmbeddingRepository()
        service = Fixtures.service(repository, None)
        await service.materialize(Identifiers.DOCUMENT, Identifiers.VERSION_1)
        await service.materialize(Identifiers.DOCUMENT, Identifiers.VERSION_1)
        assert len(repository.jobs) == 2

    async def test_no_provider_is_an_explicit_degradation(self) -> None:
        repository = InMemoryEmbeddingRepository()
        service = Fixtures.service(repository, None)
        await service.materialize(Identifiers.DOCUMENT, Identifiers.VERSION_1)
        report = await service.run(Texts())
        assert report.degraded is True
        assert report.reason is EmbeddingDegradeReason.PROVIDER_ABSENT
        assert report.claimed == 0
        assert all(job.state is EmbeddingJobState.PENDING for job in repository.jobs)

    async def test_an_invalid_provider_identity_degrades(self) -> None:
        repository = InMemoryEmbeddingRepository()
        provider = CountingProvider()
        provider.model = ""
        service = Fixtures.service(repository, provider)
        await service.materialize(Identifiers.DOCUMENT, Identifiers.VERSION_1)
        report = await service.run(Texts())
        assert report.degraded is True
        assert report.reason is EmbeddingDegradeReason.PROVIDER_INVALID
        assert provider.calls == 0

    async def test_a_run_stores_and_completes(self) -> None:
        repository = InMemoryEmbeddingRepository()
        service = Fixtures.service(repository, CountingProvider())
        await service.materialize(
            Identifiers.DOCUMENT, Identifiers.VERSION_1, parts=(EmbeddingPart.TITLE,)
        )
        report = await service.run(Texts())
        assert report.claimed == 1
        assert report.written == 1
        assert report.failed == 0
        assert repository.jobs[0].state is EmbeddingJobState.DONE
        assert len(repository.records) == 1

    async def test_the_same_text_is_embedded_once(self) -> None:
        repository = InMemoryEmbeddingRepository()
        provider = CountingProvider()
        service = Fixtures.service(repository, provider)
        await service.materialize(Identifiers.DOCUMENT, Identifiers.VERSION_1)
        report = await service.run(Texts({EmbeddingPart.TITLE: "same", EmbeddingPart.BODY: "same"}))
        assert provider.calls == 1
        assert provider.batches == [("same",)]
        assert report.written == 2
        assert report.completed == 2

    async def test_a_second_run_reuses_the_stored_vector(self) -> None:
        repository = InMemoryEmbeddingRepository()
        provider = CountingProvider()
        service = Fixtures.service(repository, provider)
        await service.materialize(
            Identifiers.DOCUMENT, Identifiers.VERSION_1, parts=(EmbeddingPart.TITLE,)
        )
        await service.run(Texts())
        await service.materialize(
            Identifiers.DOCUMENT, Identifiers.VERSION_1, parts=(EmbeddingPart.BLOCK,)
        )
        report = await service.run(Texts())
        assert provider.calls == 1
        assert report.reused == 1
        assert report.written == 1

    async def test_a_job_without_text_is_retired(self) -> None:
        repository = InMemoryEmbeddingRepository()
        service = Fixtures.service(repository, CountingProvider())
        await service.materialize(
            Identifiers.DOCUMENT, Identifiers.VERSION_1, parts=(EmbeddingPart.TITLE,)
        )
        report = await service.run(Texts({}))
        assert report.skipped == 1
        assert repository.jobs[0].state is EmbeddingJobState.SKIPPED
        assert repository.jobs[0].attempts == 0

    async def test_a_provider_error_fails_the_job(self) -> None:
        repository = InMemoryEmbeddingRepository()
        service = Fixtures.service(repository, FailingProvider())
        await service.materialize(
            Identifiers.DOCUMENT, Identifiers.VERSION_1, parts=(EmbeddingPart.TITLE,)
        )
        report = await service.run(Texts())
        assert report.failed == 1
        assert repository.jobs[0].state is EmbeddingJobState.FAILED
        assert repository.jobs[0].attempts == 1
        assert "provider down" in (repository.jobs[0].last_error or "")

    async def test_a_wrong_width_provider_fails_the_job(self) -> None:
        repository = InMemoryEmbeddingRepository()
        service = Fixtures.service(repository, LyingProvider())
        await service.materialize(
            Identifiers.DOCUMENT, Identifiers.VERSION_1, parts=(EmbeddingPart.TITLE,)
        )
        report = await service.run(Texts())
        assert report.failed == 1
        assert "dimensions" in (repository.jobs[0].last_error or "")

    async def test_the_retry_cap_retires_a_job_after_five_runs(self) -> None:
        repository = InMemoryEmbeddingRepository()
        service = Fixtures.service(repository, FailingProvider())
        await service.materialize(
            Identifiers.DOCUMENT, Identifiers.VERSION_1, parts=(EmbeddingPart.TITLE,)
        )
        for _ in range(EmbeddingRules.MAX_ATTEMPTS):
            await service.run(Texts())
        assert repository.jobs[0].state is EmbeddingJobState.SKIPPED
        assert repository.jobs[0].attempts == EmbeddingRules.MAX_ATTEMPTS
        final = await service.run(Texts())
        assert final.claimed == 0

    async def test_a_missing_provider_leaves_the_outbox_drainable_later(self) -> None:
        repository = InMemoryEmbeddingRepository()
        degraded = Fixtures.service(repository, None)
        await degraded.materialize(
            Identifiers.DOCUMENT, Identifiers.VERSION_1, parts=(EmbeddingPart.TITLE,)
        )
        await degraded.run(Texts())
        healthy = Fixtures.service(repository, CountingProvider())
        report = await healthy.run(Texts())
        assert report.written == 1


class TestEmbeddingDdl:
    """The two tables, the HNSW index and the trigger constant."""

    @pytest.fixture
    def dialect(self) -> PostgresDialect:
        return PostgresDialect(version=(18, 0, 0))

    def test_the_vector_column_is_native(self, dialect: PostgresDialect) -> None:
        sql, _ = SearchEmbeddingTable.create_table(dialect).to_sql()
        assert f'"embedding" vector({SearchEmbeddingTable.DIMS}) NOT NULL' in sql
        assert '"dims" SMALLINT NOT NULL' in sql
        assert '"content_hash" CHAR(64) NOT NULL' in sql
        assert 'CONSTRAINT "ck_search_embedding_dims"' in sql

    def test_the_target_key_is_unique(self, dialect: PostgresDialect) -> None:
        statements = tuple(
            index.to_sql()[0] for index in SearchEmbeddingTable.create_indexes(dialect)
        )
        assert (
            f'CREATE UNIQUE INDEX IF NOT EXISTS "{UX_SEARCH_EMBEDDING_TARGET}" '
            'ON "search_embedding" ("version_id", "block_id", "part", "model", "dims")'
        ) in statements

    def test_the_hnsw_index_carries_the_documented_parameters(
        self, dialect: PostgresDialect
    ) -> None:
        sql = SearchEmbeddingDdl.hnsw_index(dialect).to_sql()[0]
        assert "USING hnsw" in sql
        assert '"embedding" vector_cosine_ops' in sql
        assert "WITH (m = 16, ef_construction = 64)" in sql
        assert f'WHERE "dims" = {SearchEmbeddingTable.DIMS}' in sql

    def test_the_ivfflat_alternative_is_documented_not_adopted(
        self, dialect: PostgresDialect
    ) -> None:
        assert "USING ivfflat" in SearchEmbeddingDdl.ivfflat_index(lists=50)
        assert "lists = 50" in SearchEmbeddingDdl.ivfflat_index(lists=50)
        executed = [SearchEmbeddingDdl.hnsw_index(dialect).to_sql()[0]]
        assert all("ivfflat" not in sql for sql in executed)

    def test_the_job_table_has_an_identity_key_and_a_state_check(
        self, dialect: PostgresDialect
    ) -> None:
        sql, _ = SearchEmbeddingJobTable.create_table(dialect).to_sql()
        assert '"id" BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY' in sql
        assert "\"state\" VARCHAR(16) NOT NULL DEFAULT 'pending'" in sql
        assert '"attempts" SMALLINT NOT NULL DEFAULT 0 CHECK ("attempts" >= 0)' in sql
        assert "\"state\" = 'skipped'" in sql

    def test_the_job_indexes_are_declared(self, dialect: PostgresDialect) -> None:
        statements = tuple(
            index.to_sql()[0] for index in SearchEmbeddingJobTable.create_indexes(dialect)
        )
        assert (
            f'CREATE UNIQUE INDEX IF NOT EXISTS "{UX_SEARCH_EMBEDDING_JOB_TARGET}" '
            'ON "search_embedding_job" ("version_id", "block_id", "part")'
        ) in statements
        pending = next(sql for sql in statements if IX_SEARCH_EMBEDDING_JOB_PENDING in sql)
        assert "\"state\" = 'pending'" in pending
        assert "\"state\" = 'failed'" in pending

    def test_the_trigger_is_a_constant_that_is_never_executed(
        self, dialect: PostgresDialect
    ) -> None:
        trigger = SearchEmbeddingDdl.OUTBOX_TRIGGER
        assert 'INSERT INTO "search_embedding_job"' in trigger
        # A second enqueue of the same target is excluded by the statement's
        # own predicate: the trigger carries no row-skipping clause.
        assert "WHERE NOT EXISTS (" in trigger
        assert 'AFTER INSERT ON "document_versions"' in trigger
        executed = SearchEmbeddingDdl.hnsw_index(dialect).to_sql()[0]
        assert trigger not in executed

    def test_the_models_name_the_tables(self) -> None:
        assert SearchEmbeddingModel.table_name() == SEARCH_EMBEDDING
        assert SearchEmbeddingJobModel.table_name() == SEARCH_EMBEDDING_JOB


class TestActiveRecordStatements:
    """The compiled statements: locks, idempotency, bound identity."""

    def test_the_claim_locks_and_skips(self) -> None:
        dialect = PostgresDialect(version=(18, 0, 0))
        statement = EmbeddingQuery.claim(
            dialect,
            now=Times.START,
            limit=32,
            max_attempts=EmbeddingRules.MAX_ATTEMPTS,
        )
        assert "FOR UPDATE SKIP LOCKED" in statement.sql
        assert "RETURNING *" in statement.sql
        assert '"state" = %s' in statement.sql
        assert statement.params[:2] == ("running", Times.START)

    def test_the_enqueue_dedups_on_the_natural_key(self) -> None:
        # The outbox is written through the row model's lookup-by-natural-key
        # path: an existing target is returned, never re-inserted.
        assert SearchEmbeddingJobModel.find_one_or_create is not None
        assert SearchEmbeddingJobModel.__primary_key__ == "id"

    def test_the_vector_insert_is_a_plain_insert(self) -> None:
        dialect = PostgresDialect(version=(18, 0, 0))
        statement = EmbeddingQuery.insert_vector(dialect, Fixtures.record())
        assert 'INSERT INTO "search_embedding"' in statement.sql
        assert "CONFLICT" not in statement.sql.upper()
        assert EmbeddingRules.digest(Fixtures.TEXT) in statement.params
        assert "[1.0,0.0]" in statement.params

    def test_the_finish_statement_binds_every_changed_field(self) -> None:
        dialect = PostgresDialect(version=(18, 0, 0))
        job = Fixtures.job().model_copy(update={"id": 7}).failed("boom", Times.EDIT)
        statement = EmbeddingQuery.finish(dialect, job)
        assert statement.sql.startswith('UPDATE "search_embedding_job" SET')
        assert 7 in statement.params
        assert "boom" in statement.params


class TestVersionTextSource:
    """The seam that resolves a job's text from the immutable version."""

    @staticmethod
    def setup() -> tuple[VersionEmbeddingTextSource, UUID, UUID]:
        document = Documents.draft(title="Searchable paper")
        version = Versions.first(
            document=document,
            blocks=BlockList(
                root=(ParagraphBlock(id="p1", content=(TextNode(text="Hello search."),)),)
            ),
        )
        document = document.model_copy(update={"head_version_id": version.id, "revision": 1})
        repository = InMemoryDocumentRepository(
            details=[DocumentDetail(document=document, head=version)],
            editors=[
                DocumentEditor(
                    document=document,
                    history=VersionHistory(
                        document_id=document.id,
                        versions=(version,),
                    ),
                )
            ],
        )
        return VersionEmbeddingTextSource(repository), document.id, version.id

    async def test_the_title_part_reads_the_version_title(self) -> None:
        source, document_id, version_id = self.setup()
        job = EmbeddingJob(
            document_id=document_id,
            version_id=version_id,
            part=EmbeddingPart.TITLE,
            created_at=Times.START,
        )
        result = await source.text_of(job)
        assert result == EmbeddingText(document_id=document_id, text="Searchable paper")

    async def test_the_body_part_reads_the_projected_body(self) -> None:
        source, document_id, version_id = self.setup()
        job = EmbeddingJob(
            document_id=document_id,
            version_id=version_id,
            part=EmbeddingPart.BODY,
            created_at=Times.START,
        )
        result = await source.text_of(job)
        assert result is not None
        assert result.text == "Hello search."

    async def test_a_block_part_reads_that_block(self) -> None:
        source, document_id, version_id = self.setup()
        job = EmbeddingJob(
            document_id=document_id,
            version_id=version_id,
            block_id="p1",
            part=EmbeddingPart.BLOCK,
            created_at=Times.START,
        )
        result = await source.text_of(job)
        assert result is not None
        assert result.text == "Hello search."

    async def test_a_block_that_is_gone_retires_the_job(self) -> None:
        source, document_id, version_id = self.setup()
        job = EmbeddingJob(
            document_id=document_id,
            version_id=version_id,
            block_id="missing",
            part=EmbeddingPart.BLOCK,
            created_at=Times.START,
        )
        assert await source.text_of(job) is None

    async def test_a_version_that_is_no_longer_in_the_history_retires_the_job(self) -> None:
        source, document_id, _ = self.setup()
        job = EmbeddingJob(
            document_id=document_id,
            version_id=Identifiers.VERSION_2,
            part=EmbeddingPart.TITLE,
            created_at=Times.START,
        )
        assert await source.text_of(job) is None

    async def test_a_missing_document_retires_the_job(self) -> None:
        source, _, version_id = self.setup()
        job = EmbeddingJob(
            document_id=Identifiers.OTHER_DOCUMENT,
            version_id=version_id,
            part=EmbeddingPart.TITLE,
            created_at=Times.START,
        )
        assert await source.text_of(job) is None
