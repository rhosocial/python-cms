# src/rhosocial/cms/models/search_embedding.py
"""Row models of the optional vector index and its outbox.

``search_embedding`` is one vector per (version, block, part, model, width);
``search_embedding_job`` is the outbox a trigger fills and a worker drains.
Both are optional furniture: a deployment without pgvector never creates the
vector table, and the lexical projection keeps working regardless.

The table names live here until they move into :mod:`rhosocial.cms.tables`
with the rest of the schema's names; the DDL module imports them from this one
so the two sides cannot disagree in the meantime.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..tables import SEARCH_EMBEDDING, SEARCH_EMBEDDING_JOB
from .base import CmsRowModel


class SearchEmbeddingModel(CmsRowModel):
    """One row of ``cms.search_embedding``.

    ``embedding`` is a pgvector value: Python treats it as opaque text (the
    driver has no adapter for the type in this checkout) and only SQL compares
    it. ``content_hash`` is the sha256 of the embedded text, so the same text
    is never sent to a provider twice, and ``model``/``dims`` are row data --
    switching provider re-keys future rows instead of altering the table.
    """

    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: UUID
    document_id: UUID
    version_id: UUID
    block_id: str = ""
    part: int = 0
    model: str
    dims: int
    content_hash: str
    embedding: str
    created_at: datetime

    @classmethod
    def table_name(cls) -> str:
        return SEARCH_EMBEDDING


class SearchEmbeddingJobModel(CmsRowModel):
    """One row of ``cms.search_embedding_job`` (the outbox).

    ``id`` is ``Optional[int]`` on purpose: that is the declaration the
    library reads as "the database generates this key" (identity column).
    ``state`` walks pending -> running -> done, or failed to the retry cap and
    then skipped; ``attempts`` counts failures only.
    """

    __primary_key__: ClassVar[str] = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: int | None = None
    document_id: UUID
    version_id: UUID
    block_id: str = ""
    part: int = 0
    state: str = "pending"
    attempts: int = 0
    model: str | None = None
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime | None = None

    @classmethod
    def table_name(cls) -> str:
        return SEARCH_EMBEDDING_JOB
