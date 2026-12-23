# src/rhosocial/cms/services/embeddings.py
"""Embedding providers and the service that drains the outbox.

The provider is an injected port, never a client inside the schema: one
protocol carries the model identity, the width and the provider revision, and
returns :class:`EmbeddingVector` values -- no transport, no credential, no
provider name in any table. A deployment without a provider is not an error:
the service reports ``degraded`` with the reason and leaves the outbox
untouched, so the lexical half keeps working and a later run can drain it.

:class:`EmbeddingService` is the worker's use case in one method: claim
retryable jobs, resolve each job's text through an injected
:class:`EmbeddingTextSource`, embed every distinct digest once, store the
vector idempotently and record the outcome -- success, failure (counted
against the retry cap) or a retirement when there is nothing to embed.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import ClassVar, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..domain.embeddings import (
    EmbeddingJob,
    EmbeddingJobState,
    EmbeddingPart,
    EmbeddingRules,
    EmbeddingVector,
)
from ..domain.search import SearchTextProjector
from ..errors import VersionNotFoundError
from ..repositories.documents import DocumentRepository
from ..repositories.embeddings import (
    EmbeddingRecord,
    EmbeddingRepository,
    EmbeddingTarget,
)
from .content import Clock

__all__ = [
    "AsyncEmbeddingProvider",
    "EmbeddingBatchReport",
    "EmbeddingDegradeReason",
    "EmbeddingOutcome",
    "EmbeddingService",
    "EmbeddingText",
    "EmbeddingTextSource",
    "HashingEmbeddingProvider",
    "VersionEmbeddingTextSource",
]


class AsyncEmbeddingProvider(Protocol):
    """One embedding backend; no transport and no credential in the contract.

    ``model`` is what a stored row records (provider/model identity), ``dims``
    is the width the deployment's vector column was created with, and
    ``version`` names the provider revision so a re-run after a model change is
    distinguishable from the same model embedding again. The synchronous twin
    arrives with the CLI track (rule 12); this release is async-only.
    """

    model: str
    dims: int
    version: str

    async def embed(self, texts: Sequence[str]) -> tuple[EmbeddingVector, ...]:
        """Embed a batch, one vector per text, in the order given."""


class EmbeddingText(BaseModel):
    """The bounded text of one job target and the document it belongs to.

    The source resolves it from the version row (the outbox itself stores no
    text), applying the design's bound: title plus 2,000 body characters for a
    version, the block's own text for a block.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    text: str

    @field_validator("text")
    @classmethod
    def validate_text(cls, text: str) -> str:
        """A blank text is no work, not a vector of nothing."""
        if EmbeddingRules.is_blank(text):
            raise ValueError("the text to embed is blank")
        return text


class EmbeddingTextSource(Protocol):
    """Resolves the text of one claimed job (the integration seam).

    ``None`` means the version or block is gone (or the block carries no
    text): the job is retired rather than retried forever.
    """

    async def text_of(self, job: EmbeddingJob) -> EmbeddingText | None: ...


class VersionEmbeddingTextSource:
    """Resolves a job's text from its immutable version.

    The outbox stores targets, not text. The version is read through the
    document's version history (keyed by the document, which the job carries)
    rather than by a raw version-id lookup, and only the design's bounded slice
    is returned: the title, the first :attr:`BODY_CHARS` characters of the
    projected body, or one block's own text. A missing document, a version that
    is no longer in the history, or an empty slice answers ``None``, which
    retires the job instead of failing it forever.
    """

    #: The design's body bound: a version embeds its title plus this much body.
    BODY_CHARS: ClassVar[int] = 2_000

    def __init__(self, documents: DocumentRepository) -> None:
        self._documents = documents

    async def text_of(self, job: EmbeddingJob) -> EmbeddingText | None:
        """One target's text, bounded, or ``None`` when there is nothing to embed."""
        editor = await self._documents.editor(job.document_id)
        if editor is None:
            return None
        try:
            version = editor.history.get(job.version_id)
        except VersionNotFoundError:
            return None
        if job.part is EmbeddingPart.TITLE:
            text = version.title.strip()
        elif job.part is EmbeddingPart.BODY:
            text = SearchTextProjector.text_of(version.blocks)[: self.BODY_CHARS].strip()
        else:
            block = next(
                (candidate for candidate in version.blocks.walk() if candidate.id == job.block_id),
                None,
            )
            text = SearchTextProjector.block_text(block).strip() if block is not None else ""
        if not text:
            return None
        return EmbeddingText(document_id=job.document_id, text=text)


class HashingEmbeddingProvider:
    """Deterministic offline provider: same text, same vector, no network.

    Tokens are hashed into a fixed number of buckets with a signed count and
    the result is L2-normalised, so cosine comparisons behave like a real
    embedding's. It exists for tests and local demos, not for quality.
    """

    def __init__(
        self,
        *,
        model: str = "hashing",
        dims: int = 8,
        version: str = "1",
    ) -> None:
        if not EmbeddingRules.dims_valid(dims):
            raise ValueError(f"dims must be within 1..{EmbeddingRules.MAX_DIMS}")
        self.model = model
        self.dims = dims
        self.version = version

    async def embed(self, texts: Sequence[str]) -> tuple[EmbeddingVector, ...]:
        return tuple(self.vector(text) for text in texts)

    def vector(self, text: str) -> EmbeddingVector:
        """One reproducible unit vector for ``text``."""
        values = [0.0] * self.dims
        for token in self.tokens(text):
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dims
            values[index] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(value * value for value in values))
        if norm == 0.0:
            values[0] = 1.0
            norm = 1.0
        return EmbeddingVector(
            model=self.model,
            dims=self.dims,
            values=tuple(value / norm for value in values),
        )

    @classmethod
    def tokens(cls, text: str) -> tuple[str, ...]:
        """Whitespace tokens, lowercased; empty text still hashes once."""
        return tuple(text.casefold().split()) or (text.casefold(),)


class EmbeddingDegradeReason(StrEnum):
    """Why a run produced no vectors instead of failing the request."""

    PROVIDER_ABSENT = "provider_absent"
    PROVIDER_INVALID = "provider_invalid"


class EmbeddingOutcome(BaseModel):
    """What happened to one claimed job."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    job: EmbeddingJob
    written: bool = False
    reused: bool = False


class EmbeddingBatchReport(BaseModel):
    """The bounded result of one drain: counts plus every outcome."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    degraded: bool = False
    reason: EmbeddingDegradeReason | None = None
    claimed: int = Field(default=0, ge=0)
    written: int = Field(default=0, ge=0)
    reused: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    skipped: int = Field(default=0, ge=0)
    outcomes: tuple[EmbeddingOutcome, ...] = ()

    @property
    def completed(self) -> int:
        """Jobs that now have a vector (written or reused)."""
        return self.written + self.reused


class EmbeddingService:
    """Drains the embedding outbox and degrades explicitly without a provider."""

    def __init__(
        self,
        repository: EmbeddingRepository,
        clock: Clock,
        provider: AsyncEmbeddingProvider | None = None,
    ) -> None:
        self._repository = repository
        self._clock = clock
        self._provider = provider

    @property
    def available(self) -> bool:
        """Whether vector search can run at all in this deployment."""
        return self._provider is not None

    async def materialize(
        self,
        document_id: UUID,
        version_id: UUID,
        *,
        parts: tuple[EmbeddingPart, ...] = (EmbeddingPart.TITLE, EmbeddingPart.BODY),
    ) -> None:
        """Create the outbox rows of one version (the trigger's Python twin)."""
        now = self._clock.now()
        await self._repository.enqueue(
            tuple(
                EmbeddingJob(
                    document_id=document_id,
                    version_id=version_id,
                    part=part,
                    created_at=now,
                )
                for part in parts
            )
        )

    async def run(
        self,
        texts: EmbeddingTextSource,
        *,
        limit: int = EmbeddingRules.BATCH,
    ) -> EmbeddingBatchReport:
        """Claim, embed, store and record one bounded batch."""
        provider = self._provider
        if provider is None:
            return EmbeddingBatchReport(
                degraded=True,
                reason=EmbeddingDegradeReason.PROVIDER_ABSENT,
            )
        if not EmbeddingRules.model_valid(provider.model) or not EmbeddingRules.dims_valid(
            provider.dims
        ):
            return EmbeddingBatchReport(
                degraded=True,
                reason=EmbeddingDegradeReason.PROVIDER_INVALID,
            )
        now = self._clock.now()
        jobs = await self._repository.claim(now=now, limit=limit)
        if not jobs:
            return EmbeddingBatchReport()
        outcomes: list[EmbeddingOutcome] = []
        materials: dict[int, EmbeddingText] = {}
        for job in jobs:
            material = await texts.text_of(job)
            if material is None:
                finished = job.skipped("no text", now)
                await self._repository.finish(finished)
                outcomes.append(EmbeddingOutcome(job=finished))
            else:
                materials[job.require_id()] = material
        groups: dict[str, list[EmbeddingJob]] = {}
        text_by_hash: dict[str, str] = {}
        for job in jobs:
            material = materials.get(job.require_id())
            if material is None:
                continue
            content_hash = EmbeddingRules.digest(material.text)
            groups.setdefault(content_hash, []).append(job)
            text_by_hash.setdefault(content_hash, material.text)
        vectors: dict[str, EmbeddingVector] = {}
        unknown: list[str] = []
        for content_hash in groups:
            known = await self._repository.vector_for(
                content_hash,
                model=provider.model,
                dims=provider.dims,
            )
            if known is None:
                unknown.append(content_hash)
            else:
                vectors[content_hash] = known
        embedded_now: set[str] = set()
        if unknown:
            try:
                returned = await provider.embed(
                    tuple(text_by_hash[content_hash] for content_hash in unknown)
                )
            except Exception as error:  # a provider failure is data, never a crash
                await self.failed(groups, unknown, str(error), now, outcomes)
            else:
                if len(returned) != len(unknown):
                    message = f"provider returned {len(returned)} vectors for {len(unknown)} texts"
                    await self.failed(groups, unknown, message, now, outcomes)
                else:
                    for content_hash, vector in zip(unknown, returned, strict=True):
                        try:
                            EmbeddingRules.check(
                                vector,
                                model=provider.model,
                                dims=provider.dims,
                            )
                        except ValueError as error:
                            await self.failed(groups, [content_hash], str(error), now, outcomes)
                        else:
                            vectors[content_hash] = vector
                            embedded_now.add(content_hash)
        for content_hash, group in groups.items():
            vector = vectors.get(content_hash)
            if vector is None:
                continue
            for job in group:
                material = materials[job.require_id()]
                written = await self._repository.store(
                    EmbeddingRecord(
                        target=EmbeddingTarget(
                            document_id=material.document_id,
                            version_id=job.version_id,
                            block_id=job.block_id,
                            part=job.part,
                            model=provider.model,
                            dims=provider.dims,
                            content_hash=content_hash,
                        ),
                        vector=vector,
                        created_at=now,
                    )
                )
                finished = job.succeeded(now)
                await self._repository.finish(finished)
                outcomes.append(
                    EmbeddingOutcome(
                        job=finished,
                        written=written,
                        reused=content_hash not in embedded_now,
                    )
                )
        return self.report(jobs, outcomes)

    async def failed(
        self,
        groups: Mapping[str, Sequence[EmbeddingJob]],
        hashes: Sequence[str],
        error: str,
        now: datetime,
        outcomes: list[EmbeddingOutcome],
    ) -> None:
        """Count one failed attempt for every job of the given digests."""
        for content_hash in hashes:
            for job in groups[content_hash]:
                finished = job.failed(error, now)
                await self._repository.finish(finished)
                outcomes.append(EmbeddingOutcome(job=finished))

    @classmethod
    def report(
        cls,
        claimed: Sequence[EmbeddingJob],
        outcomes: Sequence[EmbeddingOutcome],
    ) -> EmbeddingBatchReport:
        """Summarise one drain from its outcomes."""
        return EmbeddingBatchReport(
            claimed=len(claimed),
            written=sum(1 for outcome in outcomes if outcome.written),
            reused=sum(1 for outcome in outcomes if outcome.reused),
            failed=sum(1 for outcome in outcomes if outcome.job.state is EmbeddingJobState.FAILED),
            skipped=sum(
                1 for outcome in outcomes if outcome.job.state is EmbeddingJobState.SKIPPED
            ),
            outcomes=tuple(outcomes),
        )
