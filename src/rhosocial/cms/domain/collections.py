# src/rhosocial/cms/domain/collections.py
"""Collections, their metadata schema and the collection tree.

A collection is a nestable grouping of articles that may declare its own
article-metadata schema. The schema is a typed, forward-compatible subset of
JSON Schema: within one version line changes are additive only, and every
article records the schema version it was written against, so an old article
stays readable after the collection schema grows.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, ClassVar, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from ..errors import CollectionNotFoundError, MetadataError, MetadataSchemaError
from .documents import Slug
from .visibility import Visibility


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
    """One node of the collection tree.

    ``parent_id`` makes the tree: a collection with no parent is a root. The
    cycle and sibling-uniqueness rules need the whole tree and live in
    :class:`CollectionTree`.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_NAME_LENGTH: ClassVar[int] = 200
    MAX_DESCRIPTION_LENGTH: ClassVar[int] = 2_000

    id: UUID
    parent_id: UUID | None = None
    slug: Slug
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)
    metadata_schema: CollectionSchema = Field(default_factory=CollectionSchema)
    visibility: Visibility = Field(default_factory=Visibility)
    created_by: str = Field(min_length=1, max_length=255)
    updated_by: str = Field(min_length=1, max_length=255)
    created_at: AwareDatetime
    updated_at: AwareDatetime
    deleted_at: AwareDatetime | None = None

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


class Tag(BaseModel):
    """A cross-collection classification word.

    The name is the vocabulary entry; an article joins it through
    :class:`TagAssignment` (the ``cms.document_tags`` membership row).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_NAME_LENGTH: ClassVar[int] = 100

    id: UUID
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    created_by: str = Field(min_length=1, max_length=255)
    created_at: AwareDatetime


class TagAssignment(BaseModel):
    """One article's membership in one tag."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    document_id: UUID
    tag_id: UUID
    assigned_by: str = Field(min_length=1, max_length=255)
    assigned_at: AwareDatetime
