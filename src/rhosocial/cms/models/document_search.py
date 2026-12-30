# src/rhosocial/cms/models/document_search.py
"""Row model of ``cms.document_search``: the lexical projection of a version.

One row per immutable version, written by the database trigger that fires
after a version is inserted (or by the backfill statement). It is a derived
read model: nothing in the CMS updates it, and a projection change is a new
``extractor_version`` plus a re-projection, never an in-place edit of content.
The text-search columns are PostgreSQL types the Python side treats as opaque
strings; ranking happens in SQL, not here.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy

from ..domain.search import SEARCH_EXTRACTOR_VERSION
from ..tables import DOCUMENT_SEARCH
from .base import CmsRowModel


class DocumentSearchModel(CmsRowModel):
    """One row of ``cms.document_search``.

    ``version_id`` is both the primary key and the foreign key to the version,
    so a hard delete of a version (or its document) removes the projection.
    ``tsv`` is the weighted vector of title (A), summary (B) and body (C), with
    the CJK character bigrams of the same three fields folded into the same
    weights; text without Han/Kana/Hangul contributes no bigram lexemes.
    """

    __primary_key__: ClassVar[str] = "version_id"

    c: ClassVar[FieldProxy] = FieldProxy()

    version_id: UUID
    document_id: UUID
    locale: str
    lang: str
    title: str
    body: str
    index_text: str = ""
    tsv: str
    summary: str
    tags: str = ""
    headings: str = ""
    diagram: str = ""
    formula: str = ""
    chemistry: str = ""
    code: str = ""
    code_languages: str = ""
    block_count: int = 0
    extractor_version: int = SEARCH_EXTRACTOR_VERSION
    created_at: datetime

    @classmethod
    def table_name(cls) -> str:
        return DOCUMENT_SEARCH
