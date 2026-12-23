# src/rhosocial/cms/domain/rendering.py
"""Render request and rendered fragment: the projection layer's value objects.

A projection is determined by four values -- what to render (scope), in which
syntax (format), for which target (profile) and with which presentation
choices (options) -- plus the immutable version being rendered. This module
owns only those values: it traverses no blocks, generates no HTML and touches
no database or protocol. A renderer consumes a :class:`RenderRequest` and
returns a :class:`RenderedFragment`, the single output shape of every format
(decision D12).

Decisions recorded here:

- The fragment carries no format, so an empty ``body`` is legal for every
  format: an empty scope projects to an empty body, and a fragment cannot tell
  which syntax produced it. Consumers that require content check for it.
- ``plain_text`` is required, not derived. Stripping HTML or Markdown inside
  the fragment would be a second, worse renderer; the renderer is the
  authority. :meth:`RenderedFragment.for_text` covers the one exact case,
  where the body already is the plain projection.
- Cache keys hash a canonical JSON material of (version id, format, scope,
  profile, options). Versions are immutable, so equal input means equal key.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from enum import StrEnum
from typing import ClassVar, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)

from .blocks import BlockId
from .documents import Locale
from .naming import Name, NameRules


class RenderFormat(StrEnum):
    """The output syntax of one projection.

    ``blocks`` is the structured JSON form, ``jsonld`` the linked-data form;
    ``feed`` is the syndication subset of HTML. Everything is a projection of
    the same content model, never a second source of truth.
    """

    HTML = "html"
    FEED = "feed"
    MARKDOWN = "markdown"
    TEXT = "text"
    BLOCKS = "blocks"
    JSONLD = "jsonld"


class RenderModality(StrEnum):
    """A kind of content a target can express natively.

    ``text`` is plain prose, ``rich_text`` adds inline emphasis and links,
    ``image`` covers raster and vector media, ``math`` formulas, ``diagram``
    diagram source or its native rendering, ``embed`` external content and
    ``interactive`` anything that needs a live client (scripts, widgets).
    """

    TEXT = "text"
    RICH_TEXT = "rich_text"
    IMAGE = "image"
    MATH = "math"
    DIAGRAM = "diagram"
    EMBED = "embed"
    INTERACTIVE = "interactive"


class RenderScopeKind(StrEnum):
    """What a render request selects from a document or collection."""

    DOCUMENT = "document"
    SECTION = "section"
    BLOCKS = "blocks"
    COLLECTION_COMPILATION = "collection_compilation"


class RenderScope(BaseModel):
    """The content a request covers, discriminated by :attr:`kind`.

    Exactly the fields of one kind may be set:

    - ``document``: nothing else -- the whole document;
    - ``section``: one section name;
    - ``blocks``: block names or block ids, exactly one of the two, at most
      :attr:`MAX_BLOCK_REFS` entries;
    - ``collection_compilation``: both the collection and the immutable
      compilation id.

    Human-readable names reuse the shared name alphabet of
    :mod:`rhosocial.cms.domain.naming`, so a name valid here is valid
    everywhere else. A selection is a set: duplicate names (compared
    case-insensitively) or ids are rejected.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_BLOCK_REFS: ClassVar[int] = 100

    kind: RenderScopeKind
    section: Name | None = None
    block_names: tuple[Name, ...] = Field(default=(), max_length=MAX_BLOCK_REFS)
    block_ids: tuple[BlockId, ...] = Field(default=(), max_length=MAX_BLOCK_REFS)
    collection_id: UUID | None = None
    compilation_id: UUID | None = None

    @model_validator(mode="after")
    def enforce_kind(self) -> Self:
        """Each kind names exactly its own target and nothing else."""
        if self.kind is RenderScopeKind.DOCUMENT:
            if self.section is not None:
                raise ValueError("a document scope names no section")
            if self.block_names or self.block_ids:
                raise ValueError("a document scope selects no blocks")
            if self.collection_id is not None or self.compilation_id is not None:
                raise ValueError("a document scope carries no collection or compilation id")
        elif self.kind is RenderScopeKind.SECTION:
            if self.section is None:
                raise ValueError("a section scope needs a section name")
            if self.block_names or self.block_ids:
                raise ValueError("a section scope selects no blocks")
            if self.collection_id is not None or self.compilation_id is not None:
                raise ValueError("a section scope carries no collection or compilation id")
        elif self.kind is RenderScopeKind.BLOCKS:
            if self.section is not None:
                raise ValueError("a blocks scope names no section")
            if self.collection_id is not None or self.compilation_id is not None:
                raise ValueError("a blocks scope carries no collection or compilation id")
            if bool(self.block_names) == bool(self.block_ids):
                raise ValueError("a blocks scope selects blocks by name or by id, exactly one")
        else:
            if self.section is not None:
                raise ValueError("a collection compilation scope names no section")
            if self.block_names or self.block_ids:
                raise ValueError("a collection compilation scope selects no blocks")
            if self.collection_id is None or self.compilation_id is None:
                raise ValueError("a collection compilation scope needs both ids")
        folded = [NameRules.uniqueness_key(name) for name in self.block_names]
        if len(set(folded)) != len(folded):
            raise ValueError("block names in a scope are unique, compared case-insensitively")
        if len(set(self.block_ids)) != len(self.block_ids):
            raise ValueError("block ids in a scope are unique")
        return self

    @classmethod
    def document(cls) -> Self:
        """A scope covering the whole document."""
        return cls(kind=RenderScopeKind.DOCUMENT)

    @classmethod
    def for_section(cls, name: str) -> Self:
        """A scope covering one named section."""
        return cls(kind=RenderScopeKind.SECTION, section=name)

    @classmethod
    def for_blocks(cls, names: Iterable[str] = (), ids: Iterable[str] = ()) -> Self:
        """A scope covering selected blocks, by name or by id (exactly one)."""
        return cls(kind=RenderScopeKind.BLOCKS, block_names=tuple(names), block_ids=tuple(ids))

    @classmethod
    def for_collection(cls, collection_id: UUID, compilation_id: UUID) -> Self:
        """A scope covering one immutable compilation of a collection."""
        return cls(
            kind=RenderScopeKind.COLLECTION_COMPILATION,
            collection_id=collection_id,
            compilation_id=compilation_id,
        )


class RenderCapability(BaseModel):
    """A bounded, canonical set of output modalities.

    Stored as a tuple sorted in :class:`RenderModality` declaration order so
    equal sets are equal values and serialise identically. The universe is the
    enum, and duplicates are rejected, so the set is bounded by construction.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    ORDER: ClassVar[tuple[RenderModality, ...]] = tuple(RenderModality)

    modalities: tuple[RenderModality, ...] = ()

    @field_validator("modalities", mode="after")
    @classmethod
    def canonicalize(cls, value: tuple[RenderModality, ...]) -> tuple[RenderModality, ...]:
        """Reject duplicates and order the set by modality declaration."""
        if len(set(value)) != len(value):
            raise ValueError("a capability declares each modality at most once")
        return tuple(sorted(value, key=cls.ORDER.index))

    def supports(self, modality: RenderModality) -> bool:
        """Whether ``modality`` is part of this capability set."""
        return modality in self.modalities


class RenderProfile(BaseModel):
    """What one output target can express and how much media it may carry.

    ``capability`` is the native modality set, ``max_inline_bytes`` the total
    byte budget for inline media and ``allows_inline_media`` whether bytes may
    be embedded at all. The budget must be positive whenever inline media is
    allowed; a profile without image capability can still declare the flag,
    and the request rejects the combination.

    Named profiles are defaults, not policy: a caller builds its own profile
    when a target differs.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_INLINE_BYTES: ClassVar[int] = 256 * 1024 * 1024

    capability: RenderCapability = Field(default_factory=RenderCapability)
    max_inline_bytes: int = Field(default=0, ge=0, le=MAX_INLINE_BYTES)
    allows_inline_media: bool = False

    @model_validator(mode="after")
    def enforce_budget(self) -> Self:
        """Inline media without any byte budget is a contradiction."""
        if self.allows_inline_media and self.max_inline_bytes == 0:
            raise ValueError("a profile that allows inline media needs an inline byte budget")
        return self

    def supports(self, modality: RenderModality) -> bool:
        """Whether the target expresses ``modality`` natively."""
        return self.capability.supports(modality)

    def modalities(self) -> tuple[RenderModality, ...]:
        """The canonical modality tuple of the underlying capability."""
        return self.capability.modalities

    @classmethod
    def html(cls) -> Self:
        """A web reading page: everything, with a generous inline budget."""
        return cls(
            capability=RenderCapability(modalities=tuple(RenderModality)),
            max_inline_bytes=64 * 1024 * 1024,
            allows_inline_media=True,
        )

    @classmethod
    def feed(cls) -> Self:
        """A syndication target: whitelisted subset, no diagrams or scripting."""
        return cls(
            capability=RenderCapability(
                modalities=(
                    RenderModality.TEXT,
                    RenderModality.RICH_TEXT,
                    RenderModality.IMAGE,
                    RenderModality.MATH,
                    RenderModality.EMBED,
                )
            ),
            max_inline_bytes=8 * 1024 * 1024,
            allows_inline_media=True,
        )

    @classmethod
    def markdown(cls) -> Self:
        """Native Markdown: media by link, diagrams as fenced source."""
        return cls(
            capability=RenderCapability(
                modalities=(
                    RenderModality.TEXT,
                    RenderModality.RICH_TEXT,
                    RenderModality.IMAGE,
                    RenderModality.MATH,
                    RenderModality.DIAGRAM,
                    RenderModality.EMBED,
                )
            ),
        )

    @classmethod
    def text(cls) -> Self:
        """Plain text only: every rich element is linearised."""
        return cls(capability=RenderCapability(modalities=(RenderModality.TEXT,)))

    @classmethod
    def blocks(cls) -> Self:
        """Structured JSON: every payload survives, media stays a reference."""
        return cls(
            capability=RenderCapability(
                modalities=(
                    RenderModality.TEXT,
                    RenderModality.RICH_TEXT,
                    RenderModality.IMAGE,
                    RenderModality.MATH,
                    RenderModality.DIAGRAM,
                    RenderModality.EMBED,
                )
            ),
        )


class NumberingScope(StrEnum):
    """Where display numbers restart: a fragment, a document or a collection."""

    LOCAL = "local"
    DOCUMENT = "document"
    COLLECTION = "collection"


class MediaMode(StrEnum):
    """How media reaches the output: as bytes, as links or not at all."""

    INLINE = "inline"
    LINKED = "linked"
    OMIT = "omit"


class RenderOptions(BaseModel):
    """Presentation choices that never change what the content is.

    ``numbering`` selects the counter scope, ``media`` the delivery of media,
    ``language`` the BCP 47 tag of the output and ``toc_depth`` the deepest
    heading level included in a table of contents (``0`` disables it).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_TOC_DEPTH: ClassVar[int] = 6

    numbering: NumberingScope = NumberingScope.DOCUMENT
    media: MediaMode = MediaMode.LINKED
    language: Locale | None = None
    toc_depth: int = Field(default=0, ge=0, le=MAX_TOC_DEPTH)

    def check_profile(self, profile: RenderProfile) -> None:
        """Reject options the profile cannot serve.

        Inline media needs a profile that permits it and has image capability:
        a text-only or link-only target cannot carry bytes, however willing.
        """
        if self.media is not MediaMode.INLINE:
            return
        if not profile.allows_inline_media:
            raise ValueError("the profile does not allow inline media")
        if not profile.supports(RenderModality.IMAGE):
            raise ValueError("inline media needs a profile with image capability")


class RenderRequest(BaseModel):
    """One projection request: what to render, for which target, how.

    ``format`` names the output syntax, ``scope`` selects the content, and
    ``profile`` plus ``options`` describe the target's abilities and the
    presentation choices. The profile and options are validated together: the
    options may only ask for what the profile can express.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    CACHE_KEY_VERSION: ClassVar[str] = "render-request-v1"

    format: RenderFormat = RenderFormat.BLOCKS
    scope: RenderScope = Field(default_factory=RenderScope.document)
    profile: RenderProfile = Field(default_factory=RenderProfile.blocks)
    options: RenderOptions = Field(default_factory=RenderOptions)

    @model_validator(mode="after")
    def enforce_profile(self) -> Self:
        """The options must fit the profile they are rendered with."""
        self.options.check_profile(self.profile)
        return self

    def cache_material(self, version_id: UUID | str) -> str:
        """The canonical material a cache key hashes.

        Content is immutable per version, so the key is (version id, format,
        scope, profile, options) serialised with sorted keys: the same input
        gives the same string and any changed component changes it.
        """
        token = str(version_id)
        if not token:
            raise ValueError("a version id must not be empty")
        payload = {
            "cache_key_version": self.CACHE_KEY_VERSION,
            "version_id": token,
            "request": self.model_dump(mode="json"),
        }
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)

    def cache_key(self, version_id: UUID | str) -> str:
        """A stable SHA-256 hex digest of :meth:`cache_material`."""
        return hashlib.sha256(self.cache_material(version_id).encode("utf-8")).hexdigest()


class MediaRequirement(BaseModel):
    """One media asset a fragment depends on.

    Media is referenced by id (project rule 6); ``url`` is the resolved
    absolute location used when the fragment is packaged (feed, offline
    export), and ``content_type`` is the declared media type, normalised to
    lowercase. ``alt`` is the accessible description when one exists.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_CONTENT_TYPE_LENGTH: ClassVar[int] = 255
    MAX_ALT_LENGTH: ClassVar[int] = 1_000

    media_id: UUID
    url: HttpUrl
    content_type: str = Field(
        min_length=3,
        max_length=MAX_CONTENT_TYPE_LENGTH,
        pattern=r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$",
    )
    alt: str | None = Field(default=None, max_length=MAX_ALT_LENGTH)

    @field_validator("content_type", mode="before")
    @classmethod
    def normalize_content_type(cls, value: object) -> object:
        """Fold case and trim, so ``Image/PNG`` is the same declaration as ``image/png``."""
        if isinstance(value, str):
            return value.strip().lower()
        return value


class RenderedFragment(BaseModel):
    """The single output shape of every projection (decision D12).

    ``body`` is the projection in the requested syntax, ``media`` the assets it
    depends on (bounded and unique by media id), ``warnings`` every explicit
    degradation ("Mermaid rendered as code") and ``plain_text`` the readable
    projection the renderer produced.

    ``body`` may be empty: an empty scope projects to an empty body in every
    format, and the fragment does not carry its format, so emptiness cannot be
    attributed to one syntax. Consumers that require content check for it.
    ``plain_text`` is required rather than derived -- stripping markup here
    would be a second, worse renderer -- and may be empty only when the content
    has no readable text (a decorative image, an empty scope).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_MEDIA: ClassVar[int] = 500
    MAX_WARNINGS: ClassVar[int] = 200
    MAX_WARNING_LENGTH: ClassVar[int] = 500

    body: str
    media: tuple[MediaRequirement, ...] = Field(default=(), max_length=MAX_MEDIA)
    warnings: tuple[str, ...] = Field(default=(), max_length=MAX_WARNINGS)
    plain_text: str

    @field_validator("warnings")
    @classmethod
    def validate_warnings(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Each warning is a non-blank, bounded message."""
        for warning in value:
            if not warning.strip():
                raise ValueError("a warning must not be blank")
            if len(warning) > cls.MAX_WARNING_LENGTH:
                raise ValueError(f"a warning holds at most {cls.MAX_WARNING_LENGTH} characters")
        return value

    @model_validator(mode="after")
    def enforce_unique_media(self) -> Self:
        """A fragment lists each media asset once."""
        seen: set[UUID] = set()
        for requirement in self.media:
            if requirement.media_id in seen:
                raise ValueError(f"media {requirement.media_id} is listed twice")
            seen.add(requirement.media_id)
        return self

    @classmethod
    def for_text(
        cls,
        body: str,
        *,
        media: Iterable[MediaRequirement] = (),
        warnings: Iterable[str] = (),
    ) -> Self:
        """A text-format fragment: the body already is the plain projection."""
        return cls(
            body=body,
            media=tuple(media),
            warnings=tuple(warnings),
            plain_text=body,
        )

    def has_plain_text(self) -> bool:
        """Whether the readable projection carries anything."""
        return bool(self.plain_text)
