# src/rhosocial/cms/domain/tags.py
"""Tags: the cross-cutting classification vocabulary and its rules.

A tag is a word, not a path: it may carry spaces, punctuation and any script
(``"cms & more"``, ``"指南"``), so its alphabet is the whole of Unicode rather
than :class:`~rhosocial.cms.domain.naming.NameRules`' path-safe subset. What it
shares with that module is the folding discipline: display names keep the
authored case, while uniqueness compares an NFC-normalised, case-folded key, so
``"Rust"`` and ``"rust"`` are one vocabulary entry.

Tags belong to documents, never to versions: a membership is an operational
classification, and a version is an immutable content snapshot (project rule
2). The vocabulary and the membership are modelled here; their persistence and
their use cases live in the repository and service layers.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Annotated, Any, ClassVar, Self
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .naming import NameRules

__all__ = ["Tag", "TagAssignment", "TagName", "TagRules", "TagSlugRules"]


class TagRules:
    """The canonical form, the bound and the uniqueness key of a tag name.

    ``normalize`` produces the display name: NFC, trimmed, runs of whitespace
    collapsed to one space, at most one leading ``#`` removed, no control
    characters. ``normalize_key`` folds that name for comparison through
    :meth:`NameRules.uniqueness_key`, the house discipline shared with block
    names: the same word in another case or composition is the same tag.
    """

    MAX_LENGTH: ClassVar[int] = 50
    CONTROL: ClassVar[re.Pattern[str]] = re.compile(r"[\x00-\x1f\x7f]")
    WHITESPACE: ClassVar[re.Pattern[str]] = re.compile(r"\s+")

    @classmethod
    def normalize(cls, value: Any) -> str:
        """Return the canonical display name of ``value`` or raise ``ValueError``."""
        if not isinstance(value, str):
            raise ValueError(f"a tag name must be a string, not {type(value).__name__}")
        name = value.strip()
        if not name:
            raise ValueError("a tag name must not be empty")
        name = unicodedata.normalize("NFC", name)
        if cls.CONTROL.search(name):
            raise ValueError(f"tag name {value!r} contains a control character")
        name = cls.WHITESPACE.sub(" ", name)
        if name.startswith("#"):
            name = name[1:].strip()
        if not name:
            raise ValueError("a tag name must not be empty")
        return name

    @classmethod
    def normalize_key(cls, value: Any) -> str:
        """The folded key a uniqueness check compares: NFC, then case-folded."""
        return NameRules.uniqueness_key(cls.normalize(value))

    @classmethod
    def validate(cls, value: Any) -> str:
        """Apply every tag rule: canonical form and the display bound."""
        normalized = cls.normalize(value)
        if len(normalized) > cls.MAX_LENGTH:
            raise ValueError(f"a tag name holds at most {cls.MAX_LENGTH} characters")
        return normalized


type TagName = Annotated[str, AfterValidator(TagRules.validate)]


class TagSlugRules:
    """The URL-safe slug of a tag: a stable address, not a second name.

    A slug is derived from the display name when a tag is created (letters and
    digits kept in any script, every other run folded to one ``-``), but it is
    its own value afterwards: renaming a tag changes ``name`` and never the
    slug, so an archive URL keeps working. Pure-symbol names have no letters to
    derive from; the service gives them a generated fallback and a numeric
    suffix on collision.
    """

    MAX_LENGTH: ClassVar[int] = 160
    EXTRA: ClassVar[frozenset[str]] = frozenset({"-", "_"})
    RUN: ClassVar[re.Pattern[str]] = re.compile(r"-+")

    @classmethod
    def from_name(cls, name: str, *, fallback: str = "tag") -> str:
        """Derive the first slug candidate of ``name``."""
        characters = [
            character if character.isalnum() else "-"
            for character in unicodedata.normalize("NFKC", name).casefold()
        ]
        slug = cls.RUN.sub("-", "".join(characters)).strip("-")
        return slug[: cls.MAX_LENGTH].strip("-") or fallback

    @classmethod
    def validate(cls, value: Any) -> str:
        """NFC-normalise a slug and enforce its alphabet and bound."""
        if not isinstance(value, str):
            raise ValueError(f"a tag slug must be a string, not {type(value).__name__}")
        slug = unicodedata.normalize("NFKC", value)
        if not slug:
            raise ValueError("a tag slug must not be empty")
        if len(slug) > cls.MAX_LENGTH:
            raise ValueError(f"a tag slug holds at most {cls.MAX_LENGTH} characters")
        for character in slug:
            if character.isalnum() or character in cls.EXTRA:
                continue
            raise ValueError(
                f"tag slug {value!r} contains {character!r}; "
                "only letters, digits, '-' and '_' are allowed"
            )
        if not any(character.isalnum() for character in slug):
            raise ValueError("a tag slug needs at least one letter or digit")
        return slug


class Tag(BaseModel):
    """One entry of the classification vocabulary.

    ``normalized_name`` is the uniqueness key: it is required to equal
    :meth:`TagRules.normalize_key` of ``name`` and carries the unique index, so
    a rename cannot leave the two disagreeing. ``merged_into_id`` is the
    one-hop tombstone: a merged source keeps its row (and its key) so a snapshot
    that stored its id still resolves, and it names the surviving tag.

    The archive fields (``slug``, ``description``, ``cover_media_id``) and the
    SEO fields (``seo_title``, ``seo_description``, ``noindex``) describe the
    tag's own page; ``is_internal`` keeps a working label out of the public
    index and feeds.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_NAME_LENGTH: ClassVar[int] = 50
    MAX_DESCRIPTION_LENGTH: ClassVar[int] = 2000

    id: UUID
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    normalized_name: str = Field(default="", min_length=1, max_length=MAX_NAME_LENGTH * 2)
    slug: str = Field(default="", max_length=TagSlugRules.MAX_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)
    cover_media_id: UUID | None = None
    seo_title: str | None = Field(default=None, max_length=200)
    seo_description: str | None = Field(default=None, max_length=300)
    noindex: bool = False
    is_internal: bool = False
    merged_into_id: UUID | None = None
    created_by: str = Field(min_length=1, max_length=255)
    created_at: AwareDatetime
    updated_by: str | None = Field(default=None, max_length=255)
    updated_at: AwareDatetime | None = None

    @model_validator(mode="before")
    @classmethod
    def derive_key(cls, value: Any) -> Any:
        """Fill the key and the first slug candidate when a caller omits them."""
        if isinstance(value, dict):
            filled = dict(value)
            if not filled.get("normalized_name") and filled.get("name"):
                filled["normalized_name"] = TagRules.normalize_key(filled["name"])
            if not filled.get("slug") and filled.get("name"):
                filled["slug"] = TagSlugRules.from_name(str(filled["name"]))
            return filled
        return value

    @model_validator(mode="after")
    def canonical_name(self) -> Self:
        """The display name is canonical and the stored key is its fold."""
        if TagRules.normalize(self.name) != self.name:
            raise ValueError(f"tag name {self.name!r} is not canonical")
        if TagRules.validate(self.name) != self.name:
            raise ValueError(f"tag name {self.name!r} is outside the tag rules")
        if self.normalized_name != TagRules.normalize_key(self.name):
            raise ValueError("normalized_name must equal the folded form of the name")
        if TagSlugRules.validate(self.slug) != self.slug:
            raise ValueError(f"tag slug {self.slug!r} is outside the slug rules")
        return self

    def renamed(self, name: str, *, actor: str, at: AwareDatetime) -> Tag:
        """Return a copy with a new display name and its folded key.

        The id never changes, so every membership and every stored reference
        keeps pointing at this tag; a collision is checked by the service
        before this value is persisted.
        """
        canonical = TagRules.validate(name)
        return Tag.model_validate(
            {
                **self.model_dump(),
                "name": canonical,
                "normalized_name": TagRules.normalize_key(canonical),
                "updated_by": actor,
                "updated_at": at,
            }
        )

    def merged_into(self, target_id: UUID, *, actor: str, at: AwareDatetime) -> Tag:
        """Return the tombstone that names the surviving tag."""
        if self.merged_into_id is not None:
            raise ValueError("a tag is a tombstone already")
        if target_id == self.id:
            raise ValueError("a tag cannot be merged into itself")
        return Tag.model_validate(
            {
                **self.model_dump(),
                "merged_into_id": target_id,
                "updated_by": actor,
                "updated_at": at,
            }
        )

    @property
    def is_tombstone(self) -> bool:
        """Whether this tag was merged into another one."""
        return self.merged_into_id is not None


class TagAssignment(BaseModel):
    """One document's membership in one tag.

    The pair ``(document_id, tag_id)`` is the whole identity: a membership has
    no state beyond the audit stamp, so it needs no surrogate key.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    tag_id: UUID
    assigned_by: str = Field(min_length=1, max_length=255)
    assigned_at: AwareDatetime
    position: int = Field(default=0, ge=0)
    is_primary: bool = False
