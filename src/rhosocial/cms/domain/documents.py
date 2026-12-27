# src/rhosocial/cms/domain/documents.py
"""Documents: one locale variant of a piece of content.

A document carries its identity and metadata, the head pointer to its current
version and the ``revision`` optimistic-lock counter. Locale variants of the
same content share a ``translation_group`` and are managed together through
:class:`TranslationSet` (open decision O8).
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    field_validator,
    model_validator,
)

from ..errors import (
    DuplicateLocaleError,
    RevisionConflictError,
    TranslationGroupMismatchError,
)
from .tags import TagRules
from .visibility import Viewer, Visibility

if TYPE_CHECKING:
    from .collections import CollectionSchema


class Locale(RootModel[str]):
    """A BCP 47 language tag normalised to canonical case.

    Validation is pragmatic rather than exhaustive: it accepts language,
    script, region, variant and extension subtags. Grandfathered tags are out
    of scope for v0.1.
    """

    model_config = ConfigDict(frozen=True)

    MAX_LENGTH: ClassVar[int] = 35

    root: str = Field(
        min_length=2,
        max_length=MAX_LENGTH,
        pattern=r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$",
    )

    @field_validator("root")
    @classmethod
    def normalize(cls, value: str) -> str:
        """Canonicalise subtag case, so ``zh-cn`` becomes ``zh-CN``."""
        primary, *rest = value.split("-")
        normalized = [primary.lower()]
        for subtag in rest:
            if len(subtag) == 4 and subtag.isalpha():
                normalized.append(subtag.title())
            elif (len(subtag) == 2 and subtag.isalpha()) or (len(subtag) == 3 and subtag.isdigit()):
                normalized.append(subtag.upper())
            else:
                normalized.append(subtag.lower())
        return "-".join(normalized)

    def __str__(self) -> str:
        return self.root


type Slug = Annotated[
    str,
    Field(min_length=1, max_length=200, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$"),
]


class DocumentStatus(StrEnum):
    """Lifecycle states of a document (fixed workflow, not configurable)."""

    DRAFT = "draft"
    REVIEW = "review"
    SCHEDULED = "scheduled"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class DocumentKind(StrEnum):
    """Whether a document is an article or a site page.

    A page shares the version/publish/audience pipeline but is not part of the
    article corpus: it does not appear in article lists, tag pages or feeds.
    """

    ARTICLE = "article"
    PAGE = "page"


class PageLayout(StrEnum):
    """The presentation a page document asks the shell for.

    Articles ignore it; a page picks the plain page shell or the landing shell
    a home route binds to.
    """

    ARTICLE = "article"
    PAGE = "page"
    LANDING = "landing"


class Document(BaseModel):
    """Metadata and head state of one locale variant.

    Invariants:

    - ``head_version_id`` is set exactly when ``revision`` is positive.
    - ``revision`` counts head changes and is the optimistic-lock token.
    - timestamps are timezone-aware and never move backwards.
    - tags are non-empty, bounded and unique.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_TITLE_LENGTH: ClassVar[int] = 500
    MAX_SUMMARY_LENGTH: ClassVar[int] = 5_000
    MAX_TAG_LENGTH: ClassVar[int] = TagRules.MAX_LENGTH
    MAX_TAGS: ClassVar[int] = 32

    id: UUID
    slug: Slug
    locale: Locale
    translation_group: UUID
    title: str = Field(min_length=1, max_length=MAX_TITLE_LENGTH)
    summary: str | None = Field(default=None, max_length=MAX_SUMMARY_LENGTH)
    kind: DocumentKind = DocumentKind.ARTICLE
    layout: PageLayout = PageLayout.ARTICLE
    status: DocumentStatus = DocumentStatus.DRAFT
    tags: tuple[str, ...] = ()
    collection_id: UUID | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    metadata_schema_version: int | None = Field(default=None, ge=1)
    visibility: Visibility = Field(default_factory=Visibility)
    head_version_id: UUID | None = None
    revision: int = Field(default=0, ge=0)
    created_by: str = Field(min_length=1, max_length=255)
    updated_by: str = Field(min_length=1, max_length=255)
    created_at: AwareDatetime
    updated_at: AwareDatetime
    deleted_at: AwareDatetime | None = None

    @field_validator("metadata")
    @classmethod
    def metadata_must_be_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        try:
            json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("metadata must be a JSON-serialisable object") from exc
        return value

    @model_validator(mode="after")
    def enforce_consistency(self) -> Self:
        if (self.head_version_id is None) != (self.revision == 0):
            raise ValueError("revision must be 0 exactly when the document has no head version")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot precede created_at")
        if self.deleted_at is not None and self.deleted_at < self.created_at:
            raise ValueError("deleted_at cannot precede created_at")
        if len(set(self.tags)) != len(self.tags):
            raise ValueError("tags must be unique")
        if len(self.tags) > self.MAX_TAGS:
            raise ValueError(f"a document holds at most {self.MAX_TAGS} tags")
        folded: dict[str, str] = {}
        for tag in self.tags:
            canonical = TagRules.validate(tag)
            if canonical != tag:
                raise ValueError(f"tag {tag!r} is not in canonical form ({canonical!r})")
            key = TagRules.normalize_key(tag)
            if key in folded:
                raise ValueError(
                    f"tags {folded[key]!r} and {tag!r} differ only by case or composition"
                )
            folded[key] = tag
        if self.metadata and self.metadata_schema_version is None:
            raise ValueError("metadata requires the schema version it was written with")
        return self

    @property
    def language(self) -> str:
        """The BCP 47 language tag of this variant (stored as ``locale``)."""
        return self.locale.root

    @property
    def is_page(self) -> bool:
        """Whether this document is a site page rather than an article."""
        return self.kind is DocumentKind.PAGE

    def check_revision(self, expected: int) -> None:
        """Raise ``RevisionConflictError`` unless ``expected`` is current."""
        if expected != self.revision:
            raise RevisionConflictError(
                document_id=self.id,
                expected=expected,
                actual=self.revision,
            )

    def is_visible_to(self, viewer: Viewer, at: AwareDatetime | None = None) -> bool:
        """Whether this document's audience admits ``viewer``.

        The owner is ``created_by``: a private document is readable by the
        subject that created it. This is not an authorization check -- the
        credential's scope is enforced by the access feature.
        """
        return self.visibility.grants(viewer, owner=self.created_by, at=at)

    def advance_head(
        self,
        version_id: UUID,
        expected_revision: int,
        at: AwareDatetime,
    ) -> Document:
        """Return the next state after the head moves to ``version_id``.

        The optimistic lock is checked first, so a stale caller gets a
        ``RevisionConflictError`` and no updated state.
        """
        self.check_revision(expected_revision)
        if at < self.updated_at:
            raise ValueError("a head change cannot move time backwards")
        return Document.model_validate(
            {
                **self.model_dump(),
                "head_version_id": version_id,
                "revision": self.revision + 1,
                "updated_at": at,
            }
        )

    def with_visibility(
        self,
        visibility: Visibility,
        at: AwareDatetime,
        *,
        actor: str | None = None,
    ) -> Document:
        """Return the document carrying a new visibility policy.

        Visibility is metadata, not content: the revision and the head do not
        move, so this is not a versioned change. ``actor``, when given, becomes
        the new ``updated_by``.
        """
        if at < self.updated_at:
            raise ValueError("a visibility change cannot move time backwards")
        changes: dict[str, Any] = {"visibility": visibility, "updated_at": at}
        if actor is not None:
            changes["updated_by"] = actor
        return Document.model_validate({**self.model_dump(), **changes})

    def with_metadata(
        self,
        metadata: dict[str, Any],
        schema: CollectionSchema,
        at: AwareDatetime,
    ) -> Document:
        """Validate ``metadata`` against ``schema`` and stamp its version.

        The stamped ``metadata_schema_version`` is the schema version in force
        at write time, not whatever the collection declares when the article is
        read later: a schema change never re-interprets stored metadata.
        """
        if at < self.updated_at:
            raise ValueError("a metadata change cannot move time backwards")
        validated = schema.validate_metadata(metadata)
        return Document.model_validate(
            {
                **self.model_dump(),
                "metadata": validated,
                "metadata_schema_version": schema.version,
                "updated_at": at,
            }
        )


class TranslationSet(BaseModel):
    """The locale variants of one content item.

    Variants are linked by a shared ``translation_group`` and there is at most
    one document per locale.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    translation_group: UUID
    documents: tuple[Document, ...] = ()

    @model_validator(mode="after")
    def enforce_one_per_locale(self) -> Self:
        locales: set[str] = set()
        ids: set[UUID] = set()
        for document in self.documents:
            if document.translation_group != self.translation_group:
                raise ValueError(
                    f"document {document.id} belongs to translation group "
                    f"{document.translation_group}, not {self.translation_group}"
                )
            if document.locale.root in locales:
                raise ValueError(f"duplicate locale {document.locale.root!r} in translation group")
            if document.id in ids:
                raise ValueError(f"duplicate document id {document.id}")
            locales.add(document.locale.root)
            ids.add(document.id)
        return self

    def for_locale(self, locale: Locale) -> Document | None:
        """Return the variant for ``locale``, if any."""
        for document in self.documents:
            if document.locale == locale:
                return document
        return None

    def add(self, document: Document) -> TranslationSet:
        """Return a new set with ``document`` added.

        Raises:
            TranslationGroupMismatchError: the document belongs elsewhere.
            DuplicateLocaleError: the locale already has a document.
        """
        if document.translation_group != self.translation_group:
            raise TranslationGroupMismatchError(
                expected=self.translation_group,
                actual=document.translation_group,
            )
        if self.for_locale(document.locale) is not None:
            raise DuplicateLocaleError(
                translation_group=self.translation_group,
                locale=document.locale.root,
            )
        return TranslationSet(
            translation_group=self.translation_group,
            documents=(*self.documents, document),
        )
