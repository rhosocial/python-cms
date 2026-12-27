# src/rhosocial/cms/domain/collections.py
"""Collections: their settings, members, compilation manifest and metadata schema.

A collection is an independent entity that groups articles and states how to
combine them (decisions D4/D7): an ordered, bounded member list where every
member carries a role, an optional pinned version and an exclusion flag. A
collection is never an article and never a member of another collection; the
``cms.documents`` foreign key of the membership table makes nesting structurally
impossible, and :meth:`CollectionAggregate.check_not_nested` covers the
in-process check before a row exists.

Compiling a collection turns its included members into an immutable
:class:`CompilationManifest`: ordered, pinned versions only. An unpinned
included member is refused, never silently resolved to the document head, and
the manifest's digest makes equal inputs produce equal output.

The collection also keeps its article-metadata schema (a typed,
forward-compatible subset of JSON Schema): within one version line changes are
additive only, and every article records the schema version it was written
against, so an old article stays readable after the collection schema grows.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from enum import StrEnum
from typing import Any, ClassVar, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from ..errors import (
    CollectionMemberError,
    CollectionMemberLimitError,
    CollectionMemberNotFoundError,
    CollectionNotFoundError,
    CollectionPositionError,
    CollectionRoleConflictError,
    DuplicateCollectionMemberError,
    MetadataError,
    MetadataSchemaError,
    NestedCollectionError,
    UnpinnedCollectionMemberError,
)
from .documents import Slug
from .rendering import MediaMode, NumberingScope
from .tags import Tag, TagAssignment
from .visibility import Viewer, Visibility

# Re-exported for callers that still import the tag values from this module.
__all__ = ["Tag", "TagAssignment"]


class MetadataType(StrEnum):
    """The JSON types the collection metadata subset understands."""

    OBJECT = "object"
    ARRAY = "array"
    STRING = "string"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"
    NULL = "null"

    def matches(self, value: Any) -> bool:
        """Whether ``value`` is of this JSON type.

        ``bool`` is a subclass of ``int`` in Python, so the integer and number
        branches exclude it explicitly; a boolean is never a number here.
        """
        if self is MetadataType.NULL:
            return value is None
        if self is MetadataType.BOOLEAN:
            return isinstance(value, bool)
        if self is MetadataType.INTEGER:
            return isinstance(value, int) and not isinstance(value, bool)
        if self is MetadataType.NUMBER:
            return isinstance(value, (int, float)) and not isinstance(value, bool)
        if self is MetadataType.STRING:
            return isinstance(value, str)
        if self is MetadataType.ARRAY:
            return isinstance(value, list)
        return isinstance(value, dict)


class MetadataRule(BaseModel):
    """One parsed node of the supported JSON Schema subset.

    Supported keywords: ``type``, ``properties``, ``required``,
    ``additionalProperties`` (boolean or nested schema), ``enum``, ``minLength``,
    ``maxLength``, ``minimum``, ``maximum`` and ``items``. Unknown keywords are
    ignored, so a schema written for a fuller JSON Schema validator still loads.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: MetadataType | None = None
    properties: dict[str, MetadataRule] = Field(default_factory=dict)
    required: tuple[str, ...] = ()
    additional_properties: bool | MetadataRule = True
    enum: tuple[Any, ...] = ()
    min_length: int | None = Field(default=None, ge=0)
    max_length: int | None = Field(default=None, ge=0)
    minimum: float | None = None
    maximum: float | None = None
    items: MetadataRule | None = None

    @classmethod
    def from_definition(cls, definition: dict[str, Any]) -> MetadataRule:
        """Parse one schema node, rejecting an unsupported ``type``."""
        if not isinstance(definition, dict):
            raise ValueError("a metadata schema node must be an object")
        raw_type = definition.get("type")
        node_type: MetadataType | None = None
        if raw_type is not None:
            if not isinstance(raw_type, str):
                raise ValueError("'type' must be a string naming one JSON type")
            try:
                node_type = MetadataType(raw_type)
            except ValueError as exc:
                raise ValueError(f"unsupported metadata type {raw_type!r}") from exc
        raw_properties = definition.get("properties", {})
        if not isinstance(raw_properties, dict):
            raise ValueError("'properties' must be an object")
        properties = {
            name: cls.from_definition(subschema) for name, subschema in raw_properties.items()
        }
        raw_required = definition.get("required", ())
        if not isinstance(raw_required, (list, tuple)) or any(
            not isinstance(name, str) for name in raw_required
        ):
            raise ValueError("'required' must be an array of property names")
        raw_additional = definition.get("additionalProperties", True)
        additional: bool | MetadataRule
        if isinstance(raw_additional, bool):
            additional = raw_additional
        elif isinstance(raw_additional, dict):
            additional = cls.from_definition(raw_additional)
        else:
            raise ValueError("'additionalProperties' must be a boolean or an object")
        raw_items = definition.get("items")
        items = cls.from_definition(raw_items) if isinstance(raw_items, dict) else None
        return cls(
            type=node_type,
            properties=properties,
            required=tuple(raw_required),
            additional_properties=additional,
            enum=tuple(definition.get("enum", ())),
            min_length=definition.get("minLength"),
            max_length=definition.get("maxLength"),
            minimum=definition.get("minimum"),
            maximum=definition.get("maximum"),
            items=items,
        )

    def check_value(self, value: Any, path: str = "$") -> None:
        """Validate ``value`` against this node, raising ``MetadataError``."""
        if self.type is not None and not self.type.matches(value):
            raise MetadataError(
                path,
                f"expected {self.type.value}, got {type(value).__name__}",
            )
        if self.enum and value not in self.enum:
            raise MetadataError(path, f"expected one of {list(self.enum)!r}")
        if isinstance(value, str):
            if self.min_length is not None and len(value) < self.min_length:
                raise MetadataError(path, f"expected at least {self.min_length} characters")
            if self.max_length is not None and len(value) > self.max_length:
                raise MetadataError(path, f"expected at most {self.max_length} characters")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if self.minimum is not None and value < self.minimum:
                raise MetadataError(path, f"expected at least {self.minimum}")
            if self.maximum is not None and value > self.maximum:
                raise MetadataError(path, f"expected at most {self.maximum}")
        if isinstance(value, dict):
            for name in self.required:
                if name not in value:
                    raise MetadataError(path, f"missing required property {name!r}")
            for name, item in value.items():
                if name in self.properties:
                    self.properties[name].check_value(item, f"{path}.{name}")
                elif isinstance(self.additional_properties, MetadataRule):
                    self.additional_properties.check_value(item, f"{path}.{name}")
                elif not self.additional_properties:
                    raise MetadataError(f"{path}.{name}", "additional properties are not allowed")
        if isinstance(value, list) and self.items is not None:
            for position, item in enumerate(value):
                self.items.check_value(item, f"{path}[{position}]")

    def is_compatible_with(self, previous: MetadataRule) -> bool:
        """Whether this node only relaxes or extends ``previous``.

        Additive means: no property removed, no existing property's type
        changed, no field stops being required, no new restriction (enum,
        length, range, forbidden extras) introduced.
        """
        if previous.type is not None and self.type is not previous.type:
            return False
        for name, old_property in previous.properties.items():
            new_property = self.properties.get(name)
            if new_property is None or not new_property.is_compatible_with(old_property):
                return False
        if set(previous.required) != set(self.required):
            return False
        if previous.enum:
            if not self.enum or not set(previous.enum).issubset(self.enum):
                return False
        elif self.enum:
            return False
        if self.min_length is not None and (
            previous.min_length is None or self.min_length > previous.min_length
        ):
            return False
        if self.max_length is not None and (
            previous.max_length is None or self.max_length < previous.max_length
        ):
            return False
        if self.minimum is not None and (
            previous.minimum is None or self.minimum > previous.minimum
        ):
            return False
        if self.maximum is not None and (
            previous.maximum is None or self.maximum < previous.maximum
        ):
            return False
        if isinstance(previous.additional_properties, bool):
            if previous.additional_properties and not self.additional_properties:
                return False
            if previous.additional_properties and isinstance(
                self.additional_properties, MetadataRule
            ):
                # Extras used to be unconstrained; typing them now is a
                # restriction even though they are still accepted.
                return False
        elif not isinstance(self.additional_properties, MetadataRule) or not (
            self.additional_properties.is_compatible_with(previous.additional_properties)
        ):
            return False
        if previous.items is not None:
            if self.items is None or not self.items.is_compatible_with(previous.items):
                return False
        return True


class CollectionSchema(BaseModel):
    """A collection's article-metadata schema together with its version.

    ``definition`` is the JSON Schema subset; ``version`` is monotonic. An
    article stores the version it was written against, so growing the schema
    never silently re-interprets existing metadata.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    definition: dict[str, Any] = Field(default_factory=dict)
    version: int = Field(default=1, ge=1)

    def rule(self) -> MetadataRule:
        """The parsed root rule of ``definition``."""
        return MetadataRule.from_definition(self.definition)

    def validate_metadata(self, metadata: dict[str, Any]) -> dict[str, Any]:
        """Validate article metadata and return it unchanged."""
        self.rule().check_value(metadata)
        return metadata

    def is_compatible_with(self, previous: CollectionSchema) -> bool:
        """Whether this version is an additive extension of ``previous``."""
        if self.version < previous.version:
            return False
        return self.rule().is_compatible_with(previous.rule())

    def next_version(self, definition: dict[str, Any]) -> CollectionSchema:
        """The next version carrying ``definition``, if the change is additive."""
        candidate = CollectionSchema(definition=definition, version=self.version + 1)
        if not candidate.is_compatible_with(self):
            raise MetadataSchemaError(
                self.version,
                candidate.version,
                "the change removes or tightens an existing declaration",
            )
        return candidate


class Collection(BaseModel):
    """A collection: an independent grouping of articles, never an article.

    ``parent_id`` is the legacy tree link of the collection-metadata feature;
    the compilation aggregate never uses it and a collection that holds
    members is flat by construction (members are documents, not collections).
    ``numbering_scope``, ``toc_depth`` and ``default_media_mode`` are the
    compilation defaults a manifest records. ``name`` is the stored display
    string; :attr:`title` exposes it under the plan's vocabulary.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_NAME_LENGTH: ClassVar[int] = 200
    MAX_DESCRIPTION_LENGTH: ClassVar[int] = 2_000
    MAX_MEMBERS: ClassVar[int] = 500
    MAX_TOC_DEPTH: ClassVar[int] = 6

    id: UUID
    parent_id: UUID | None = None
    slug: Slug
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)
    landing_document_id: UUID | None = None
    metadata_schema: CollectionSchema = Field(default_factory=CollectionSchema)
    visibility: Visibility = Field(default_factory=Visibility)
    numbering_scope: NumberingScope = NumberingScope.COLLECTION
    toc_depth: int = Field(default=0, ge=0, le=MAX_TOC_DEPTH)
    default_media_mode: MediaMode = MediaMode.LINKED
    created_by: str = Field(min_length=1, max_length=255)
    updated_by: str = Field(min_length=1, max_length=255)
    created_at: AwareDatetime
    updated_at: AwareDatetime
    deleted_at: AwareDatetime | None = None

    @property
    def title(self) -> str:
        """The display title, stored in the ``name`` column."""
        return self.name

    def is_visible_to(self, viewer: Viewer | None, at: AwareDatetime | None = None) -> bool:
        """Whether this collection's audience admits ``viewer``.

        ``None`` is the anonymous reader: only a public, unexpired audience
        admits it, because ``organization`` is a deployment-internal audience
        that needs a verified principal. This answers the audience question
        only, never an authorization decision (project rule 8): the
        credential's scope decides what a caller may do with a collection it
        can see.
        """
        if viewer is None:
            return self.visibility.is_public_at(at)
        return self.visibility.grants(viewer, owner=self.created_by, at=at)

    @model_validator(mode="after")
    def enforce_consistency(self) -> Self:
        if self.parent_id == self.id:
            raise ValueError("a collection cannot be its own parent")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot precede created_at")
        if self.deleted_at is not None and self.deleted_at < self.created_at:
            raise ValueError("deleted_at cannot precede created_at")
        return self

    def child(
        self,
        *,
        collection_id: UUID,
        slug: str,
        name: str,
        actor: str,
        at: AwareDatetime,
    ) -> Collection:
        """Build a nested collection under this one."""
        return Collection(
            id=collection_id,
            parent_id=self.id,
            slug=slug,
            name=name,
            created_by=actor,
            updated_by=actor,
            created_at=at,
            updated_at=at,
        )


class CollectionRole(StrEnum):
    """What one member contributes to the composed collection.

    The declaration order is the canonical reading order used when a role
    sequence is displayed; member order itself always comes from ``position``.
    """

    COVER = "cover"
    FRONT_MATTER = "front_matter"
    CHAPTER = "chapter"
    APPENDIX = "appendix"
    REFERENCES = "references"
    BACK_MATTER = "back_matter"
    CUSTOM = "custom"

    @property
    def rank(self) -> int:
        """Position of this role in the canonical reading order."""
        return tuple(CollectionRole).index(self)

    @property
    def is_singleton(self) -> bool:
        """Whether a collection holds at most one member with this role."""
        return self in (
            CollectionRole.COVER,
            CollectionRole.FRONT_MATTER,
            CollectionRole.REFERENCES,
            CollectionRole.BACK_MATTER,
        )


class CollectionMember(BaseModel):
    """One document's place in one collection.

    ``position`` is the 0-based order inside the collection and is contiguous
    across the whole member list (excluded members keep a slot, they are not
    removed). ``pinned_version_id`` names the immutable version compiled for
    this member; it is never resolved implicitly. ``excluded`` keeps a member
    out of the compilation without losing its place or its pin.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    collection_id: UUID
    document_id: UUID
    position: int = Field(ge=0)
    role: CollectionRole = CollectionRole.CHAPTER
    pinned_version_id: UUID | None = None
    excluded: bool = False

    def revised(self, **changes: object) -> Self:
        """A validated copy with ``changes`` applied (frozen models never mutate)."""
        return type(self).model_validate({**self.model_dump(), **changes})

    def at(self, position: int) -> Self:
        """The same member at another position."""
        return self.revised(position=position)

    def as_role(self, role: CollectionRole) -> Self:
        """The same member under another role."""
        return self.revised(role=role)

    def pinned_to(self, version_id: UUID | None) -> Self:
        """The same member pinned to ``version_id`` (``None`` unpins it)."""
        return self.revised(pinned_version_id=version_id)

    def with_exclusion(self, excluded: bool) -> Self:
        """The same member included or excluded from compilation."""
        return self.revised(excluded=excluded)


class CollectionAggregate(BaseModel):
    """One collection together with its whole member list.

    Invariants, validated whenever the value is built:

    - every member belongs to this collection;
    - one document appears at most once;
    - positions are exactly ``0 .. len(members) - 1`` (contiguous);
    - at most :attr:`MAX_MEMBERS` members;
    - singleton roles (cover, front matter, references, back matter) appear
      at most once.

    Member transitions return a new aggregate, so a caller can validate a
    change before persisting any part of it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    collection: Collection
    members: tuple[CollectionMember, ...] = ()

    @model_validator(mode="after")
    def enforce_members(self) -> Self:
        if len(self.members) > self.collection.MAX_MEMBERS:
            raise CollectionMemberLimitError(self.collection.id, self.collection.MAX_MEMBERS)
        documents: set[UUID] = set()
        positions: set[int] = set()
        singletons: set[CollectionRole] = set()
        for member in self.members:
            if member.collection_id != self.collection.id:
                raise CollectionMemberError(
                    self.collection.id,
                    f"member {member.document_id} belongs to collection {member.collection_id}",
                )
            if member.document_id in documents:
                raise DuplicateCollectionMemberError(self.collection.id, member.document_id)
            documents.add(member.document_id)
            if member.position in positions:
                raise CollectionPositionError(
                    self.collection.id,
                    f"position {member.position} is used twice",
                )
            positions.add(member.position)
            if member.role.is_singleton:
                if member.role in singletons:
                    raise CollectionRoleConflictError(self.collection.id, member.role)
                singletons.add(member.role)
        if positions != set(range(len(self.members))):
            raise CollectionPositionError(
                self.collection.id,
                f"positions must be contiguous from 0, got {sorted(positions)}",
            )
        return self

    def ordered(self) -> tuple[CollectionMember, ...]:
        """Every member in reading order (excluded ones included)."""
        return tuple(sorted(self.members, key=lambda member: member.position))

    def included(self) -> tuple[CollectionMember, ...]:
        """The members a compilation covers, in reading order."""
        return tuple(member for member in self.ordered() if not member.excluded)

    def find(self, document_id: UUID) -> CollectionMember:
        """One member by document id, or :class:`CollectionMemberNotFoundError`."""
        for member in self.members:
            if member.document_id == document_id:
                return member
        raise CollectionMemberNotFoundError(self.collection.id, document_id)

    def appended(self, member: CollectionMember) -> CollectionAggregate:
        """The aggregate with ``member`` added after the last member."""
        return self.inserted(member, len(self.members))

    def inserted(self, member: CollectionMember, at: int) -> CollectionAggregate:
        """The aggregate with ``member`` inserted at ``at``; positions renumber."""
        ordered = list(self.ordered())
        if not 0 <= at <= len(ordered):
            raise CollectionPositionError(
                self.collection.id,
                f"cannot insert at {at}; the list holds {len(ordered)} members",
            )
        if any(existing.document_id == member.document_id for existing in ordered):
            raise DuplicateCollectionMemberError(self.collection.id, member.document_id)
        ordered.insert(at, member)
        return type(self)(
            collection=self.collection,
            members=tuple(item.at(position) for position, item in enumerate(ordered)),
        )

    def removed(self, document_id: UUID) -> CollectionAggregate:
        """The aggregate without one member; the remaining positions close up."""
        self.find(document_id)
        remaining = [member for member in self.ordered() if member.document_id != document_id]
        return type(self)(
            collection=self.collection,
            members=tuple(item.at(position) for position, item in enumerate(remaining)),
        )

    def replaced(self, member: CollectionMember) -> CollectionAggregate:
        """The aggregate with one member's fields replaced (same document)."""
        ordered = list(self.ordered())
        index = next(
            (
                position
                for position, item in enumerate(ordered)
                if item.document_id == member.document_id
            ),
            None,
        )
        if index is None:
            raise CollectionMemberNotFoundError(self.collection.id, member.document_id)
        ordered[index] = member.at(index)
        return type(self)(collection=self.collection, members=tuple(ordered))

    def reordered(self, document_ids: Iterable[UUID]) -> CollectionAggregate:
        """The aggregate with members in the caller's exact order.

        The ids must be a permutation of the current members: reordering never
        adds or drops one, and every position is reassigned from 0.
        """
        requested = tuple(document_ids)
        current = {member.document_id for member in self.members}
        if len(set(requested)) != len(requested):
            raise CollectionPositionError(self.collection.id, "the order repeats a document")
        if set(requested) != current:
            missing = current - set(requested)
            unknown = set(requested) - current
            raise CollectionPositionError(
                self.collection.id,
                f"the order must list every member once; missing {sorted(missing)}, "
                f"unknown {sorted(unknown)}",
            )
        by_document = {member.document_id: member for member in self.members}
        return type(self)(
            collection=self.collection,
            members=tuple(
                by_document[document_id].at(position)
                for position, document_id in enumerate(requested)
            ),
        )

    def check_not_nested(self, collection_ids: Iterable[UUID]) -> None:
        """Refuse a member that is itself a collection (D4: collections never nest).

        The membership table's foreign key to ``cms.documents`` already makes
        this impossible in the database; this covers the check before a row
        exists and in the in-memory ports.
        """
        known = set(collection_ids)
        for member in self.members:
            if member.document_id in known:
                raise NestedCollectionError(self.collection.id, member.document_id)

    def compilation(self) -> CompilationManifest:
        """The immutable manifest of this aggregate.

        Every included member must be pinned: an unpinned member is refused
        with :class:`UnpinnedCollectionMemberError` instead of following the
        document head. Excluded members are skipped entirely.
        """
        entries = []
        for member in self.included():
            if member.pinned_version_id is None:
                raise UnpinnedCollectionMemberError(self.collection.id, member.document_id)
            entries.append(
                CompilationEntry(
                    position=member.position,
                    document_id=member.document_id,
                    version_id=member.pinned_version_id,
                    role=member.role,
                )
            )
        return CompilationManifest(
            collection_id=self.collection.id,
            collection_slug=self.collection.slug,
            numbering_scope=self.collection.numbering_scope,
            toc_depth=self.collection.toc_depth,
            media_mode=self.collection.default_media_mode,
            entries=tuple(entries),
        )


class CompilationEntry(BaseModel):
    """One pinned document version inside a compilation manifest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    position: int = Field(ge=0)
    document_id: UUID
    version_id: UUID
    role: CollectionRole = CollectionRole.CHAPTER


class CompilationManifest(BaseModel):
    """A collection compiled to fixed member versions and render parameters.

    The manifest is the unit later published and cached: it names versions,
    never heads, so advancing a document never changes it. Entries keep the
    member positions in increasing order; excluded members leave gaps, which
    are meaningful (the position is the member's stable slot).

    :meth:`material` is canonical JSON and :attr:`digest` hashes it, so equal
    inputs produce equal manifests; :attr:`compilation_id` is the stable UUID
    a render scope addresses.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    collection_id: UUID
    collection_slug: Slug
    numbering_scope: NumberingScope = NumberingScope.COLLECTION
    toc_depth: int = Field(default=0, ge=0, le=Collection.MAX_TOC_DEPTH)
    media_mode: MediaMode = MediaMode.LINKED
    entries: tuple[CompilationEntry, ...] = ()

    @model_validator(mode="after")
    def enforce_order(self) -> Self:
        positions = [entry.position for entry in self.entries]
        if positions != sorted(positions) or len(set(positions)) != len(positions):
            raise ValueError("manifest entries are ordered by unique position")
        documents = [entry.document_id for entry in self.entries]
        if len(set(documents)) != len(documents):
            raise ValueError("a manifest lists each document once")
        return self

    def material(self) -> str:
        """The canonical JSON the digest is computed over."""
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )

    @property
    def digest(self) -> str:
        """Stable SHA-256 of :meth:`material`."""
        return hashlib.sha256(self.material().encode("utf-8")).hexdigest()

    @property
    def compilation_id(self) -> UUID:
        """Deterministic id of this manifest, usable as a render scope."""
        return uuid5(NAMESPACE_URL, f"cms:compilation:{self.collection_id}:{self.digest}")

    def document_ids(self) -> tuple[UUID, ...]:
        """The compiled documents in reading order."""
        return tuple(entry.document_id for entry in self.entries)

    def roles(self) -> tuple[CollectionRole, ...]:
        """The compiled roles in reading order."""
        return tuple(entry.role for entry in self.entries)


class CollectionTree(BaseModel):
    """All collections of one deployment, validated as a forest.

    Invariants: ids are unique, every parent exists, sibling slugs are unique,
    and no chain of parents forms a cycle.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    collections: tuple[Collection, ...] = ()

    @model_validator(mode="after")
    def enforce_tree(self) -> Self:
        by_id: dict[UUID, Collection] = {}
        for collection in self.collections:
            if collection.id in by_id:
                raise ValueError(f"duplicate collection id {collection.id}")
            by_id[collection.id] = collection
        siblings: set[tuple[UUID | None, str]] = set()
        for collection in self.collections:
            key = (collection.parent_id, collection.slug)
            if key in siblings:
                raise ValueError(f"duplicate collection slug {collection.slug!r} among siblings")
            siblings.add(key)
            seen = {collection.id}
            parent_id = collection.parent_id
            while parent_id is not None:
                if parent_id in seen:
                    raise ValueError("collection nesting contains a cycle")
                parent = by_id.get(parent_id)
                if parent is None:
                    raise ValueError(f"parent {parent_id} is not part of the tree")
                seen.add(parent_id)
                parent_id = parent.parent_id
        return self

    def roots(self) -> tuple[Collection, ...]:
        """The collections without a parent."""
        return tuple(c for c in self.collections if c.parent_id is None)

    def children_of(self, collection_id: UUID | None) -> tuple[Collection, ...]:
        """The direct children of ``collection_id`` (``None``: the roots)."""
        return tuple(c for c in self.collections if c.parent_id == collection_id)

    def path(self, collection_id: UUID) -> tuple[Collection, ...]:
        """The chain from the root down to ``collection_id``."""
        by_id = {collection.id: collection for collection in self.collections}
        target = by_id.get(collection_id)
        if target is None:
            raise CollectionNotFoundError(collection_id)
        chain = [target]
        parent_id = target.parent_id
        while parent_id is not None:
            parent = by_id[parent_id]
            chain.append(parent)
            parent_id = parent.parent_id
        return tuple(reversed(chain))
