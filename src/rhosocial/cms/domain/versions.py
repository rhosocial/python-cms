# src/rhosocial/cms/domain/versions.py
"""Immutable document versions and the append-only version history.

A version is a snapshot: once created it is never updated or deleted (project
rule 2). The document owns the head pointer and the ``revision`` counter;
this module owns the snapshots themselves and the chain they form.
"""

from __future__ import annotations

from enum import StrEnum
from typing import ClassVar, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from ..errors import VersionChainError, VersionNotFoundError
from .blocks import BlockList, BlockSchema
from .documents import Document


class VersionSource(StrEnum):
    """Why a version exists; every content change creates one."""

    EDIT = "edit"
    SUGGESTION = "suggestion"
    ROLLBACK = "rollback"
    IMPORT = "import"
    PUBLISH = "publish"


class DocumentVersion(BaseModel):
    """One immutable snapshot of a document.

    Invariants:

    - the first version has no base; every later version names one;
    - a version is never its own base;
    - ``suggestion_id`` is set exactly when ``source`` is ``suggestion``;
    - the model is frozen, so there is no update path by design.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_NOTE_LENGTH: ClassVar[int] = 2_000

    id: UUID
    document_id: UUID
    version_no: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=Document.MAX_TITLE_LENGTH)
    summary: str | None = Field(default=None, max_length=Document.MAX_SUMMARY_LENGTH)
    blocks: BlockList
    block_schema_version: int = Field(default=BlockSchema.VERSION, ge=1)
    note: str | None = Field(default=None, max_length=MAX_NOTE_LENGTH)
    source: VersionSource = VersionSource.EDIT
    base_version_id: UUID | None = None
    suggestion_id: UUID | None = None
    created_by: str = Field(min_length=1, max_length=255)
    created_at: AwareDatetime

    @model_validator(mode="after")
    def enforce_snapshot_rules(self) -> Self:
        if self.version_no == 1 and self.base_version_id is not None:
            raise ValueError("the first version cannot have a base version")
        if self.version_no > 1 and self.base_version_id is None:
            raise ValueError("versions after the first must name a base version")
        if self.base_version_id == self.id:
            raise ValueError("a version cannot be its own base")
        has_suggestion = self.suggestion_id is not None
        if (self.source is VersionSource.SUGGESTION) != has_suggestion:
            raise ValueError("suggestion_id is required exactly when source is 'suggestion'")
        return self

    @classmethod
    def successor(
        cls,
        *,
        document: Document,
        version_no: int,
        blocks: BlockList,
        title: str,
        summary: str | None,
        note: str | None,
        source: VersionSource,
        base_version_id: UUID | None,
        suggestion_id: UUID | None,
        actor: str,
        at: AwareDatetime,
    ) -> DocumentVersion:
        """Create the next snapshot with a fresh id.

        The caller decides the base: the current head for a save, an older
        version for a rollback, or the suggestion's base when accepting one.
        """
        return cls(
            id=uuid4(),
            document_id=document.id,
            version_no=version_no,
            title=title,
            summary=summary,
            blocks=blocks,
            note=note,
            source=source,
            base_version_id=base_version_id,
            suggestion_id=suggestion_id,
            created_by=actor,
            created_at=at,
        )


class VersionHistory(BaseModel):
    """The append-only chain of versions of one document.

    Version numbers are contiguous from 1, ids are unique and every base is
    an earlier version. ``append`` returns a new history; it never mutates
    this one.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    versions: tuple[DocumentVersion, ...] = ()

    @model_validator(mode="after")
    def enforce_chain(self) -> Self:
        ids: set[UUID] = set()
        numbers: set[int] = set()
        for version in self.versions:
            if version.document_id != self.document_id:
                raise ValueError(
                    f"version {version.id} belongs to document "
                    f"{version.document_id}, not {self.document_id}"
                )
            if version.id in ids:
                raise ValueError(f"duplicate version id {version.id}")
            if version.version_no in numbers:
                raise ValueError(f"duplicate version number {version.version_no}")
            if version.base_version_id is not None and version.base_version_id not in ids:
                raise ValueError(
                    f"version {version.version_no} has a base that is not an " "earlier version"
                )
            ids.add(version.id)
            numbers.add(version.version_no)
        expected = set(range(1, len(self.versions) + 1))
        if numbers != expected:
            raise ValueError("version numbers must be contiguous starting at 1")
        return self

    def __len__(self) -> int:
        return len(self.versions)

    def latest(self) -> DocumentVersion | None:
        """Return the highest version, or None for an empty history."""
        return self.versions[-1] if self.versions else None

    def next_version_no(self) -> int:
        """Return the version number the next snapshot must carry."""
        return len(self.versions) + 1

    def get(self, version_id: UUID) -> DocumentVersion:
        """Return the version with ``version_id`` or raise."""
        for version in self.versions:
            if version.id == version_id:
                return version
        raise VersionNotFoundError(document_id=self.document_id, version_id=version_id)

    def by_number(self, version_no: int) -> DocumentVersion:
        """Return the version carrying ``version_no`` or raise."""
        for version in self.versions:
            if version.version_no == version_no:
                return version
        raise VersionNotFoundError(document_id=self.document_id, version_id=version_no)

    def find(self, reference: str) -> DocumentVersion:
        """Resolve a permalink reference: a version number or a version id."""
        text = (reference or "").strip()
        if text.isdigit():
            return self.by_number(int(text))
        try:
            version_id = UUID(text)
        except ValueError:
            raise VersionNotFoundError(document_id=self.document_id, version_id=text) from None
        return self.get(version_id)

    def append(self, version: DocumentVersion) -> VersionHistory:
        """Return a new history with ``version`` appended at the end."""
        if version.document_id != self.document_id:
            raise VersionChainError(
                f"version {version.id} belongs to document {version.document_id}, "
                f"not {self.document_id}"
            )
        if version.version_no != self.next_version_no():
            raise VersionChainError(
                f"expected version number {self.next_version_no()}, " f"got {version.version_no}"
            )
        if any(existing.id == version.id for existing in self.versions):
            raise VersionChainError(f"version {version.id} is already in the history")
        return VersionHistory(
            document_id=self.document_id,
            versions=(*self.versions, version),
        )
