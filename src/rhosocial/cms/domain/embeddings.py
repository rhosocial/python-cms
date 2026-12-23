# src/rhosocial/cms/domain/embeddings.py
"""Embedding values: a vector, its rules and one outbox job.

This module is the protocol-free half of vector search. It knows a vector's
model identity, width and numbers, the content digest that makes embedding
idempotent, and the job state machine of the outbox table -- and nothing about
SQL, HTTP or a provider:

- :class:`EmbeddingVector` is one vector with the model identity it was
  produced by; its :attr:`~EmbeddingVector.digest` is derived, never stored
  separately, so it cannot disagree with the values.
- :class:`EmbeddingRules` is the single place the bounds and keys live: the
  dimension range, the bounded text sent for embedding, the sha256 of that
  text and the two dedupe keys (one vector target, one already-embedded
  content).
- :class:`EmbeddingJob` is one row of the outbox in domain form. Its
  transitions return copies (a job is a frozen value), and the retry cap that
  turns a repeatedly failing job into ``skipped`` is here, not in a worker.

The design's table is the persistence mirror of these values: ``model`` and
``dims`` are row data, never schema identity, and ``content_hash`` is the
digest of the *sent* text, so a truncated body hashes as what the provider
actually saw.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from enum import IntEnum, StrEnum
from typing import ClassVar
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

__all__ = [
    "EmbeddingJob",
    "EmbeddingJobState",
    "EmbeddingPart",
    "EmbeddingRules",
    "EmbeddingVector",
]


class EmbeddingPart(IntEnum):
    """What one embedding covers: the title, the body, or one block's text."""

    TITLE = 0
    BODY = 1
    BLOCK = 2


class EmbeddingJobState(StrEnum):
    """The outbox state machine; the values are the stored column's vocabulary."""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class EmbeddingVector(BaseModel):
    """One embedding: the model identity, its width and the numbers.

    ``dims`` is the width the deployment's vector column was created with and
    must equal ``len(values)``; the identity is ``(model, dims)``, which is what
    a stored row keys on. Values must be finite -- a NaN or an infinity would
    poison every distance computed against the row.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = Field(min_length=1, max_length=200)
    dims: int = Field(ge=1, le=16000)
    values: tuple[float, ...] = Field(min_length=1, max_length=16000)

    @field_validator("values")
    @classmethod
    def validate_finite(cls, values: tuple[float, ...]) -> tuple[float, ...]:
        """Reject NaN and infinities: a distance against them is meaningless."""
        for value in values:
            if not math.isfinite(value):
                raise ValueError("embedding values must be finite")
        return values

    @model_validator(mode="after")
    def enforce_width(self) -> EmbeddingVector:
        """The declared width is the number of values, by construction."""
        if len(self.values) != self.dims:
            raise ValueError(f"dims={self.dims} but {len(self.values)} values were given")
        return self

    @property
    def digest(self) -> str:
        """A stable sha256 over the identity and the values.

        Derived on read, so it can never drift from the vector it names. The
        float hex form is exact and platform-independent.
        """
        parts = (self.model, str(self.dims), *(value.hex() for value in self.values))
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()

    def to_text(self) -> str:
        """The pgvector text form (``[0.1,0.2]``) a driver bind accepts."""
        return "[" + ",".join(repr(value) for value in self.values) + "]"

    def cosine_to(self, other: EmbeddingVector) -> float:
        """Cosine similarity in ``[-1, 1]``; 0 when either vector is zero.

        The design converts pgvector's cosine distance as
        ``greatest(0, 1 - distance)``; this is the same measure without a
        database, used by the in-memory repository and its tests.
        """
        if self.dims != other.dims:
            raise ValueError(f"cannot compare {self.dims} dimensions with {other.dims}")
        dot = sum(left * right for left, right in zip(self.values, other.values, strict=True))
        left_norm = math.sqrt(sum(value * value for value in self.values))
        right_norm = math.sqrt(sum(value * value for value in other.values))
        if left_norm == 0.0 or right_norm == 0.0:
            return 0.0
        return max(-1.0, min(1.0, dot / (left_norm * right_norm)))


class EmbeddingRules:
    """Bounds, digests and keys of the embedding tables.

    Everything a worker, a repository or a test must agree on lives here as
    one classmethod, so a changed bound is one edit. The text rule is the
    design's: a version is embedded as its title plus the first 2,000
    characters of body, a block as its own text.
    """

    MIN_DIMS: ClassVar[int] = 1
    MAX_DIMS: ClassVar[int] = 16000
    MAX_MODEL_CHARS: ClassVar[int] = 200
    MAX_BLOCK_ID_CHARS: ClassVar[int] = 80
    MAX_BODY_CHARS: ClassVar[int] = 2000
    MAX_ERROR_CHARS: ClassVar[int] = 2000
    HASH_CHARS: ClassVar[int] = 64
    MAX_ATTEMPTS: ClassVar[int] = 5
    BATCH: ClassVar[int] = 32

    @classmethod
    def digest(cls, text: str) -> str:
        """The sha256 of the text actually sent for embedding."""
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @classmethod
    def version_text(cls, title: str, body: str) -> str:
        """The bounded text of a whole version: title plus 2,000 body chars."""
        bounded = body[: cls.MAX_BODY_CHARS].strip()
        heading = title.strip()
        if not heading:
            return bounded
        if not bounded:
            return heading
        return f"{heading}\n\n{bounded}"

    @classmethod
    def block_text(cls, text: str) -> str:
        """The bounded text of one block: its own text, nothing else."""
        return text.strip()[: cls.MAX_BODY_CHARS]

    @classmethod
    def is_blank(cls, text: str | None) -> bool:
        """Whether a text carries nothing worth embedding."""
        return text is None or not text.strip()

    @classmethod
    def dims_valid(cls, dims: int) -> bool:
        """Whether a width fits the stored smallint column's documented range."""
        return cls.MIN_DIMS <= dims <= cls.MAX_DIMS

    @classmethod
    def model_valid(cls, model: str) -> bool:
        """Whether a model identity fits its varchar column."""
        return 0 < len(model) <= cls.MAX_MODEL_CHARS

    @classmethod
    def block_id_valid(cls, block_id: str) -> bool:
        """Whether a block id fits its varchar column (``''`` is the version)."""
        return len(block_id) <= cls.MAX_BLOCK_ID_CHARS

    @classmethod
    def job_key(cls, version_id: UUID, block_id: str, part: int) -> tuple[UUID, str, int]:
        """The outbox unique key: one job per version, block and part."""
        return (version_id, block_id, int(part))

    @classmethod
    def target_key(
        cls,
        *,
        version_id: UUID,
        block_id: str,
        part: int,
        model: str,
        dims: int,
    ) -> tuple[UUID, str, int, str, int]:
        """The vector unique key: one row per target and model identity."""
        return (version_id, block_id, int(part), model, dims)

    @classmethod
    def content_key(cls, content_hash: str, *, model: str, dims: int) -> tuple[str, str, int]:
        """The already-embedded key: same text, same model, same width."""
        return (content_hash, model, dims)

    @classmethod
    def check(cls, vector: EmbeddingVector, *, model: str, dims: int) -> None:
        """Refuse a vector a provider returned under the wrong identity.

        A width mismatch is the case that matters: the deployment's vector
        column has one fixed dimension, so a provider that changed its model
        without saying so must fail the job, not write a malformed row.
        """
        if vector.model != model:
            raise ValueError(f"vector model {vector.model!r} is not the provider's {model!r}")
        if vector.dims != dims:
            raise ValueError(f"vector has {vector.dims} dimensions, the deployment expects {dims}")

    @classmethod
    def parse_values(cls, value: str | Sequence[float]) -> tuple[float, ...]:
        """Read a pgvector text form (or a numeric sequence) as a value tuple."""
        if isinstance(value, str):
            parsed = json.loads(value)
            if not isinstance(parsed, list):
                raise ValueError("a vector text must be a JSON array of numbers")
            return tuple(float(item) for item in parsed)
        return tuple(float(item) for item in value)


class EmbeddingJob(BaseModel):
    """One outbox row: a target waiting for (or finished with) its vector.

    ``id`` is the database identity and is absent before the row is inserted;
    ``block_id`` is ``''`` (never NULL) for a whole-version job, so the unique
    key can name it. Transitions are copies: ``claim`` moves to running,
    ``succeeded`` to done, ``failed`` counts an attempt and turns into
    ``skipped`` at the cap, and ``skipped`` retires a job without an attempt.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: int | None = Field(default=None, ge=1)
    document_id: UUID
    version_id: UUID
    block_id: str = Field(default="", max_length=80)
    part: EmbeddingPart = EmbeddingPart.TITLE
    state: EmbeddingJobState = EmbeddingJobState.PENDING
    attempts: int = Field(default=0, ge=0)
    model: str | None = Field(default=None, max_length=200)
    last_error: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime | None = None

    @property
    def job_key(self) -> tuple[UUID, str, int]:
        """The outbox unique key of this job."""
        return EmbeddingRules.job_key(self.version_id, self.block_id, int(self.part))

    def require_id(self) -> int:
        """The stored id; a job that was never inserted has none."""
        if self.id is None:
            raise ValueError("the job has no stored id")
        return self.id

    def claimable(self, max_attempts: int = EmbeddingRules.MAX_ATTEMPTS) -> bool:
        """Whether a worker may claim this job: pending or retryable, under the cap."""
        return self.state in (EmbeddingJobState.PENDING, EmbeddingJobState.FAILED) and (
            self.attempts < max_attempts
        )

    def claim(self, now: AwareDatetime) -> EmbeddingJob:
        """The running copy a worker holds while it embeds."""
        return self.model_copy(update={"state": EmbeddingJobState.RUNNING, "updated_at": now})

    def succeeded(self, now: AwareDatetime) -> EmbeddingJob:
        """The done copy: the vector is stored, the error clears."""
        return self.model_copy(
            update={
                "state": EmbeddingJobState.DONE,
                "last_error": None,
                "updated_at": now,
            }
        )

    def failed(
        self,
        error: str,
        now: AwareDatetime,
        max_attempts: int = EmbeddingRules.MAX_ATTEMPTS,
    ) -> EmbeddingJob:
        """The copy after one failed attempt; the last attempt retires the job.

        A job that reached the cap is ``skipped``, not ``failed``: the lexical
        half keeps working and the outbox stops retrying it forever.
        """
        attempts = self.attempts + 1
        state = EmbeddingJobState.SKIPPED if attempts >= max_attempts else EmbeddingJobState.FAILED
        return self.model_copy(
            update={
                "state": state,
                "attempts": attempts,
                "last_error": error[: EmbeddingRules.MAX_ERROR_CHARS],
                "updated_at": now,
            }
        )

    def skipped(self, reason: str, now: AwareDatetime) -> EmbeddingJob:
        """The retired copy for a job with nothing to embed."""
        return self.model_copy(
            update={
                "state": EmbeddingJobState.SKIPPED,
                "last_error": reason[: EmbeddingRules.MAX_ERROR_CHARS],
                "updated_at": now,
            }
        )
