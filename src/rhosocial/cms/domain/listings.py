# src/rhosocial/cms/domain/listings.py
"""Typed description of a listing block and the rows a page resolves for it.

A listing block stores only the *spec*: which source, which scope, how many and
how to lay them out. The rows are resolved by the page (with the reader's
audience) at render time, so an old version never carries stale titles.
"""

from __future__ import annotations

from enum import StrEnum
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = ["ListingEntry", "ListingLayout", "ListingSort", "ListingSource", "ListingSpec"]


class ListingSource(StrEnum):
    """What a listing lists."""

    ARTICLES = "articles"
    COLLECTIONS = "collections"
    TAGS = "tags"


class ListingSort(StrEnum):
    """The only two orders a listing offers."""

    NEWEST = "newest"
    TITLE = "title"


class ListingLayout(StrEnum):
    """How the resolved rows are laid out; CSS decides the columns."""

    LIST = "list"
    CARDS = "cards"
    GRID = "grid"


class ListingSpec(BaseModel):
    """The persisted description of one listing block."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    MIN_LIMIT: ClassVar[int] = 1
    MAX_LIMIT: ClassVar[int] = 50

    source: ListingSource = ListingSource.ARTICLES
    collection_id: UUID | None = None
    tag_id: UUID | None = None
    sort: ListingSort = ListingSort.NEWEST
    limit: int = Field(default=10, ge=MIN_LIMIT, le=MAX_LIMIT)
    layout: ListingLayout = ListingLayout.LIST

    @model_validator(mode="after")
    def scope_matches_source(self) -> ListingSpec:
        """A scope belongs to its source; tags may be scoped by one tag."""
        if self.source is not ListingSource.ARTICLES:
            if self.collection_id is not None or self.tag_id is not None:
                raise ValueError("only an article listing takes a collection or tag scope")
        if self.tag_id is not None and self.source is ListingSource.TAGS:
            raise ValueError("a tag listing lists the vocabulary, not one tag")
        return self


class ListingEntry(BaseModel):
    """One resolved row: a title, its link and an optional summary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str
    url: str
    summary: str | None = None
    meta: str | None = None
