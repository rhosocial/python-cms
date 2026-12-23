# src/rhosocial/cms/domain/anchor.py
"""Content anchors: stable references to CMS content and their canonical form.

An anchor is the tuple a second-party domain application persists when it
points at CMS content::

    (collection_id?, document_id, block_id?, version selector)

It is a pure value object. Parsing, validation and serialisation live here;
resolving an anchor against stored documents, versions and publications is a
service outside this module (no database, no protocol).

Two rules shape the design:

- **Ids are identity, names are aliases.** The anchor URI carries UUIDs and
  block ids only, never slugs or block names (a rename never changes an
  anchor).
- **Movable references are not identity.** ``head`` and ``published`` say
  where content is *now*; a persisted anchor must also record the immutable
  version id it resolved to (see :class:`PinnedAnchor`), like a lockfile that
  stores both a branch and the commit hash.

The canonical string form is ``cms://`` followed by either a document form or
a collection-qualified document form::

    cms://document/<document-id>/versions/<selector>
    cms://document/<document-id>/versions/<selector>/blocks/<block-id>
    cms://collection/<collection-id>/documents/<document-id>/versions/<selector>
    cms://collection/<collection-id>/documents/<document-id>/versions/<selector>/blocks/<block-id>

No component ever needs percent-encoding: every terminal is drawn from the
RFC 3986 path-safe alphabet and ``%`` is rejected everywhere, so a ``%`` in
input is an error rather than an escape. See ``docs/design/content-anchor.md``.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from .blocks import BlockId
from .naming import Name
from .naming import NameRules as NameRules

type AnchorName = Name
type BlockName = Name
type ChannelName = Annotated[
    str,
    Field(min_length=1, max_length=50, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$"),
]


class IdentifierRules:
    """Canonical textual form of the UUIDs an anchor URI carries.

    Only the canonical hyphenated lowercase shape is accepted (hex digit case
    is folded), so brace-wrapped, URN-prefixed or unhyphenated UUIDs cannot
    enter through the URI parser.
    """

    @staticmethod
    def parse(text: str) -> UUID:
        """Parse one UUID segment, accepting case but nothing but the canonical shape."""
        try:
            value = UUID(text)
        except ValueError:
            raise ValueError(f"{text!r} is not a UUID") from None
        if text.lower() != str(value):
            raise ValueError(f"{text!r} is not the canonical UUID form {value}")
        return value


class AnchorSelectorKind(StrEnum):
    """The four selector kinds of :class:`AnchorSelector`."""

    HEAD = "head"
    PUBLISHED = "published"
    VERSION = "version"
    DRAFT = "draft"


class AnchorTarget(StrEnum):
    """The level of CMS content an anchor names.

    The values are also the URI discriminators: ``collection`` for a bare
    collection anchor, ``compilation`` for one immutable compilation of a
    collection, ``document`` for a document (optionally block) anchor.
    """

    COLLECTION = "collection"
    COMPILATION = "compilation"
    DOCUMENT = "document"


class AnchorSelector(BaseModel):
    """One version selector: a movable ref, or an immutable version id.

    Semantics (resolution is the service's job, not this model's):

    - ``head`` -- the document's current head version; the default.
    - ``published`` -- the version most recently published on a channel
      (``published@channel``) or the default channel when none is named.
    - ``version`` -- one exact immutable version id; never moves.
    - ``draft`` -- the mutable working copy. Editor contexts only: a domain
      application must never persist or resolve a draft anchor.

    The token form is one URI path segment: ``head``, ``draft``,
    ``published``, ``published@<channel>`` or ``version:<uuid>``. A channel
    can never contain ``:`` or ``@``, so the ``version:`` prefix is the only
    place a colon appears and the first ``@`` is always the channel delimiter.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: AnchorSelectorKind = AnchorSelectorKind.HEAD
    channel: ChannelName | None = None
    version_id: UUID | None = None

    @model_validator(mode="after")
    def enforce_shape(self) -> Self:
        if self.kind is AnchorSelectorKind.PUBLISHED:
            if self.version_id is not None:
                raise ValueError("a published selector carries a channel, never a version id")
            return self
        if self.channel is not None:
            raise ValueError(f"a {self.kind.value} selector carries no channel")
        if self.kind is AnchorSelectorKind.VERSION:
            if self.version_id is None:
                raise ValueError("a version selector requires a version id")
        elif self.version_id is not None:
            raise ValueError(f"a {self.kind.value} selector carries no version id")
        return self

    @classmethod
    def head(cls) -> AnchorSelector:
        """The default selector: the document's current head."""
        return cls(kind=AnchorSelectorKind.HEAD)

    @classmethod
    def published(cls, channel: str | None = None) -> AnchorSelector:
        """A published selector, optionally on one channel."""
        return cls(kind=AnchorSelectorKind.PUBLISHED, channel=channel)

    @classmethod
    def version(cls, version_id: UUID | str) -> AnchorSelector:
        """A selector pinned to one immutable version id."""
        parsed = version_id if isinstance(version_id, UUID) else IdentifierRules.parse(version_id)
        return cls(kind=AnchorSelectorKind.VERSION, version_id=parsed)

    @classmethod
    def draft(cls) -> AnchorSelector:
        """The working copy; only editor contexts may use it."""
        return cls(kind=AnchorSelectorKind.DRAFT)

    @property
    def is_movable(self) -> bool:
        """Whether this selector is a reference that can move."""
        return self.kind is not AnchorSelectorKind.VERSION

    @property
    def is_editor_only(self) -> bool:
        """Whether this selector belongs to editor contexts only."""
        return self.kind is AnchorSelectorKind.DRAFT

    def to_token(self) -> str:
        """The canonical single-segment token of this selector."""
        kind = self.kind
        if kind is AnchorSelectorKind.HEAD:
            return "head"
        if kind is AnchorSelectorKind.DRAFT:
            return "draft"
        if kind is AnchorSelectorKind.PUBLISHED:
            return "published" if self.channel is None else f"published@{self.channel}"
        return f"version:{self.version_id}"

    @classmethod
    def from_token(cls, token: str) -> AnchorSelector:
        """Parse a selector token; keywords are matched case-insensitively."""
        keyword, colon, remainder = token.partition(":")
        if colon:
            if keyword.casefold() != AnchorSelectorKind.VERSION.value:
                raise ValueError(f"unknown selector {token!r}")
            return cls.version(remainder)
        keyword, at_sign, channel = token.partition("@")
        folded = keyword.casefold()
        if folded == AnchorSelectorKind.PUBLISHED.value:
            return cls.published(channel if at_sign else None)
        if at_sign:
            raise ValueError(f"only 'published' takes a channel: {token!r}")
        if folded == AnchorSelectorKind.HEAD.value:
            return cls.head()
        if folded == AnchorSelectorKind.DRAFT.value:
            return cls.draft()
        raise ValueError(f"unknown selector {token!r}")


class ContentAnchor(BaseModel):
    """A stable reference to one level of CMS content.

    Three levels share one shape:

    - **collection**: just the collection id (a collection is content in its
      own right, not a container to be resolved through);
    - **compilation**: a collection plus one immutable compilation id (the
      pinned manifest of member versions);
    - **document**: a document, optionally qualified by its collection and
      optionally pointing at one block, plus a version selector.

    ``collection_id`` qualifies a document with the collection the anchor
    belongs to; it never changes what the selector resolves to. ``block_id``
    names a block that is a member of the *resolved version*: a block can be
    absent from a version while the document is perfectly alive, so absence
    is not "unknown document". Collection and compilation anchors have no
    version to select, so their selector is fixed to ``head`` (it is inert,
    not a second reference).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    SCHEME: ClassVar[str] = "cms://"
    DOCUMENT: ClassVar[str] = "document"
    COLLECTION: ClassVar[str] = "collection"
    DOCUMENTS: ClassVar[str] = "documents"
    COMPILATIONS: ClassVar[str] = "compilations"
    VERSIONS: ClassVar[str] = "versions"
    BLOCKS: ClassVar[str] = "blocks"

    collection_id: UUID | None = None
    compilation_id: UUID | None = None
    document_id: UUID | None = None
    block_id: BlockId | None = None
    selector: AnchorSelector = Field(default_factory=AnchorSelector.head)

    @model_validator(mode="after")
    def enforce_target(self) -> Self:
        """Exactly one target level, and only a document carries a selector."""
        if self.document_id is not None:
            if self.compilation_id is not None:
                raise ValueError("a document anchor cannot also name a compilation")
            return self
        if self.block_id is not None:
            raise ValueError("a block anchor requires a document")
        if self.selector != AnchorSelector.head():
            raise ValueError("collection and compilation anchors carry no version selector")
        if self.compilation_id is not None:
            if self.collection_id is None:
                raise ValueError("a compilation anchor requires its collection")
            return self
        if self.collection_id is None:
            raise ValueError("an anchor names a collection, a compilation or a document")
        return self

    @property
    def target(self) -> AnchorTarget:
        """The level this anchor names."""
        if self.document_id is not None:
            return AnchorTarget.DOCUMENT
        if self.compilation_id is not None:
            return AnchorTarget.COMPILATION
        return AnchorTarget.COLLECTION

    @classmethod
    def for_collection(cls, collection_id: UUID) -> ContentAnchor:
        """An anchor to a collection itself."""
        return cls(collection_id=collection_id)

    @classmethod
    def for_compilation(cls, collection_id: UUID, compilation_id: UUID) -> ContentAnchor:
        """An anchor to one immutable compilation of a collection."""
        return cls(collection_id=collection_id, compilation_id=compilation_id)

    @classmethod
    def for_document(
        cls,
        document_id: UUID,
        *,
        collection_id: UUID | None = None,
        selector: AnchorSelector | None = None,
    ) -> ContentAnchor:
        """An anchor to a whole document."""
        return cls(
            collection_id=collection_id,
            document_id=document_id,
            selector=selector if selector is not None else AnchorSelector.head(),
        )

    @classmethod
    def for_block(
        cls,
        document_id: UUID,
        block_id: str,
        *,
        collection_id: UUID | None = None,
        selector: AnchorSelector | None = None,
    ) -> ContentAnchor:
        """An anchor to one block of whatever version the selector resolves to."""
        return cls(
            collection_id=collection_id,
            document_id=document_id,
            block_id=block_id,
            selector=selector if selector is not None else AnchorSelector.head(),
        )

    @property
    def is_collection_qualified(self) -> bool:
        """Whether the anchor carries its collection context."""
        return self.collection_id is not None

    @property
    def is_editor_only(self) -> bool:
        """Whether this anchor may only be used from an editor context."""
        return self.selector.is_editor_only

    def to_uri(self) -> str:
        """The canonical ``cms://`` form; the inverse of :meth:`from_uri`."""
        if self.document_id is None:
            collection = self.collection_id
            if collection is None:  # pragma: no cover - the validator guarantees it
                raise ValueError("a non-document anchor requires its collection")
            base = f"{self.SCHEME}{self.COLLECTION}/{collection}"
            if self.compilation_id is None:
                return base
            return f"{base}/{self.COMPILATIONS}/{self.compilation_id}"
        if self.collection_id is None:
            prefix = f"{self.SCHEME}{self.DOCUMENT}/{self.document_id}"
        else:
            prefix = (
                f"{self.SCHEME}{self.COLLECTION}/{self.collection_id}"
                f"/{self.DOCUMENTS}/{self.document_id}"
            )
        suffix = f"/{self.VERSIONS}/{self.selector.to_token()}"
        if self.block_id is not None:
            suffix += f"/{self.BLOCKS}/{self.block_id}"
        return prefix + suffix

    @classmethod
    def from_uri(cls, uri: str) -> ContentAnchor:
        """Parse an anchor URI.

        Structural keywords are lowercase; selector keywords and UUID hex
        digits may be any case and are folded into the canonical form. Raises
        ``ValueError`` (including pydantic's ``ValidationError``, a subclass)
        for anything that is not an anchor URI.
        """
        if not uri.startswith(cls.SCHEME):
            raise ValueError(f"an anchor URI starts with {cls.SCHEME!r}: {uri!r}")
        segments = uri[len(cls.SCHEME) :].split("/")
        if any(not segment for segment in segments):
            raise ValueError(f"an anchor URI has no empty segment: {uri!r}")
        collection_id: UUID | None = None
        if segments[0] == cls.DOCUMENT:
            rest = segments[1:]
        elif segments[0] == cls.COLLECTION:
            if len(segments) < 2:
                raise ValueError(f"expected {cls.COLLECTION}/<collection-id>: {uri!r}")
            collection_id = IdentifierRules.parse(segments[1])
            if len(segments) == 2:
                return cls(collection_id=collection_id)
            if segments[2] == cls.COMPILATIONS:
                if len(segments) != 4:
                    raise ValueError(
                        f"expected {cls.COLLECTION}/<collection-id>/"
                        f"{cls.COMPILATIONS}/<compilation-id>: {uri!r}"
                    )
                return cls(
                    collection_id=collection_id,
                    compilation_id=IdentifierRules.parse(segments[3]),
                )
            if segments[2] != cls.DOCUMENTS:
                raise ValueError(
                    f"expected {cls.COLLECTION}/<collection-id>/"
                    f"{cls.DOCUMENTS}/<document-id>/...: {uri!r}"
                )
            rest = segments[3:]
        else:
            raise ValueError(f"unknown anchor target {segments[0]!r}: {uri!r}")
        if len(rest) not in (3, 5) or rest[1] != cls.VERSIONS:
            raise ValueError(
                f"expected <document-id>/{cls.VERSIONS}/<selector>"
                f"[/{cls.BLOCKS}/<block-id>]: {uri!r}"
            )
        document_id = IdentifierRules.parse(rest[0])
        selector = AnchorSelector.from_token(rest[2])
        block_id: str | None = None
        if len(rest) == 5:
            if rest[3] != cls.BLOCKS:
                raise ValueError(f"expected the {cls.BLOCKS} segment: {uri!r}")
            block_id = rest[4]
        return cls(
            collection_id=collection_id,
            document_id=document_id,
            block_id=block_id,
            selector=selector,
        )

    def to_dict(self) -> dict[str, Any]:
        """Structured JSON for MCP-style tool fields (UUIDs as strings)."""
        return self.model_dump(mode="json")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ContentAnchor:
        """Validate a structured JSON field back into an anchor."""
        return cls.model_validate(dict(data))

    def __str__(self) -> str:
        return self.to_uri()


class PinnedAnchor(BaseModel):
    """A persisted anchor: the reference plus the version it resolved to.

    A movable selector is not identity: storing only ``head`` would silently
    re-point after the next save. The pin keeps both, like a lockfile that
    records a branch and the commit hash it resolved to. A ``version``
    selector is already immutable, so its pin must name the same version.
    Collection and compilation anchors are already immutable ids and are not
    pinnable.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    anchor: ContentAnchor
    resolved_version_id: UUID

    @model_validator(mode="after")
    def enforce_pin_matches_selector(self) -> Self:
        if self.anchor.document_id is None:
            raise ValueError("only a document anchor has a version to pin")
        selector = self.anchor.selector
        if (
            selector.kind is AnchorSelectorKind.VERSION
            and selector.version_id != self.resolved_version_id
        ):
            raise ValueError(
                f"version selector {selector.version_id} cannot be pinned to "
                f"{self.resolved_version_id}"
            )
        return self

    @classmethod
    def pin(cls, anchor: ContentAnchor, resolved_version_id: UUID) -> PinnedAnchor:
        """Record an anchor together with the version it resolved to."""
        return cls(anchor=anchor, resolved_version_id=resolved_version_id)

    @property
    def is_movable(self) -> bool:
        """Whether the stored reference can move away from the pin."""
        return self.anchor.selector.is_movable

    def to_dict(self) -> dict[str, Any]:
        """Structured JSON for MCP-style tool fields."""
        return self.model_dump(mode="json")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PinnedAnchor:
        """Validate a structured JSON field back into a pinned anchor."""
        return cls.model_validate(dict(data))


class AnchorStatus(StrEnum):
    """The five distinguishable answers of an anchor resolution."""

    EXISTS = "exists"
    EMPTY = "empty"
    DELETED = "deleted"
    UNPUBLISHED = "unpublished"
    UNKNOWN = "unknown"


class PublicationState(StrEnum):
    """Whether the resolved version is currently an active publication pointer.

    The resolution service owns that check; this value object only records
    the answer. Unpublishing moves the pointer, it never removes a version.
    """

    PUBLISHED = "published"
    UNPUBLISHED = "unpublished"


class AnchorResolution(BaseModel):
    """The outcome of resolving one anchor, field by field.

    A boolean would conflate five different answers: the document exists
    (``exists``), it exists but has no versions yet (``empty``), it was
    soft-deleted (``deleted``), it exists but the ``published`` selector has
    no publication (``unpublished``), or it never existed (``unknown``).
    ``block_present=false`` is only meaningful with ``exists`` (a block is a
    member of one version, not of the document) and is a definite answer with
    ``empty`` (there is no version a block could be in).

    Constructing the mapping from live data is the resolution service's job;
    this model only guarantees each answer carries exactly the fields it can
    honestly carry.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: AnchorStatus
    resolved_version_id: UUID | None = None
    is_head: bool | None = None
    publication: PublicationState | None = None
    block_present: bool | None = None

    @model_validator(mode="after")
    def enforce_matrix(self) -> Self:
        if self.status is AnchorStatus.EXISTS:
            missing = [
                name
                for name, value in (
                    ("resolved_version_id", self.resolved_version_id),
                    ("is_head", self.is_head),
                    ("publication", self.publication),
                )
                if value is None
            ]
            if missing:
                raise ValueError(f"an existing resolution requires {', '.join(missing)}")
            return self
        if self.status is AnchorStatus.EMPTY:
            if self.resolved_version_id is not None or self.is_head is not None:
                raise ValueError("an empty document has no resolved version and no head")
            if self.publication is not PublicationState.UNPUBLISHED:
                raise ValueError("an empty document carries publication='unpublished'")
            if self.block_present is not False:
                raise ValueError("an empty document carries block_present=false")
            return self
        if self.status is AnchorStatus.UNPUBLISHED:
            if self.publication is not PublicationState.UNPUBLISHED:
                raise ValueError("an unpublished resolution carries publication='unpublished'")
        elif self.publication is not None:
            raise ValueError(f"a {self.status.value} resolution carries no publication")
        if (
            self.resolved_version_id is not None
            or self.is_head is not None
            or self.block_present is not None
        ):
            raise ValueError(f"a {self.status.value} resolution carries only its status")
        return self

    @classmethod
    def exists(
        cls,
        *,
        resolved_version_id: UUID,
        is_head: bool,
        publication: PublicationState,
        block_present: bool | None = None,
    ) -> AnchorResolution:
        """The document exists and the selector resolved to a version."""
        return cls(
            status=AnchorStatus.EXISTS,
            resolved_version_id=resolved_version_id,
            is_head=is_head,
            publication=publication,
            block_present=block_present,
        )

    @classmethod
    def deleted(cls) -> AnchorResolution:
        """The document exists but is soft-deleted; true for every selector."""
        return cls(status=AnchorStatus.DELETED)

    @classmethod
    def empty(cls) -> AnchorResolution:
        """The document exists but has no versions (head is None, revision 0).

        Distinct from ``unknown`` (the document is real) and from ``exists``
        (there is no version to resolve). No block can be present because
        there is no version to hold one.
        """
        return cls(
            status=AnchorStatus.EMPTY,
            publication=PublicationState.UNPUBLISHED,
            block_present=False,
        )

    @classmethod
    def unpublished(cls) -> AnchorResolution:
        """A ``published`` selector with no publication record."""
        return cls(
            status=AnchorStatus.UNPUBLISHED,
            publication=PublicationState.UNPUBLISHED,
        )

    @classmethod
    def unknown(cls) -> AnchorResolution:
        """The document never existed."""
        return cls(status=AnchorStatus.UNKNOWN)

    def to_dict(self) -> dict[str, Any]:
        """Structured JSON for MCP-style tool fields."""
        return self.model_dump(mode="json")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AnchorResolution:
        """Validate a structured JSON field back into a resolution."""
        return cls.model_validate(dict(data))
