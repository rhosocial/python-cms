# src/rhosocial/cms/inputs.py
"""Protocol-neutral input models.

Validation lives here, in the Pydantic models, never in an Action (project
rule 13). No model has a field naming the caller: identity is a property of the
credential and reaches an action through ``ActionContext`` (project rule 1).
"""

from __future__ import annotations

from typing import Any, TypeVar, cast
from uuid import UUID

from pydantic import Field
from rhosocial.agentplane.extras.pydantic import PydanticInput

from .domain import BlockList, Collection, Document, Locale, Slug, Visibility

InputT = TypeVar("InputT", bound="CmsInput")


class JsonSchemaInliner:
    """Resolve local ``$ref`` pointers so every node carries its own shape.

    Pydantic emits a reference for a nested model or a constrained alias (a
    block list, a validated string), and a consumer that only reads a
    property's ``type`` sees no type at all and falls back to ``string``. The
    MCP argument-model generator is exactly such a consumer, so the tool schema
    must describe ``blocks`` as the array it is rather than as an opaque
    reference. Inlining keeps the meaning of the schema without requiring the
    consumer to implement a resolver.
    """

    #: A reference chain in these models is short; the bound only stops a
    #: malformed self-referential schema from looping forever.
    MAX_DEPTH = 32

    @classmethod
    def inline(cls, schema: dict[str, Any]) -> dict[str, Any]:
        """Return ``schema`` with its local definitions substituted."""
        definitions = schema.get("$defs", {})
        resolved: Any = cls._resolve(schema, definitions, depth=0)
        if isinstance(resolved, dict):
            resolved.pop("$defs", None)
        return cast(dict[str, Any], resolved)

    @classmethod
    def _resolve(cls, node: Any, definitions: dict[str, Any], *, depth: int) -> Any:
        if depth > cls.MAX_DEPTH:
            return node
        if isinstance(node, dict):
            reference = node.get("$ref")
            if isinstance(reference, str) and reference.startswith("#/$defs/"):
                target = definitions.get(reference[len("#/$defs/") :])
                if target is not None:
                    resolved = cls._resolve(target, definitions, depth=depth + 1)
                    if isinstance(resolved, dict):
                        resolved = dict(resolved)
                        for name, value in node.items():
                            if name != "$ref":
                                resolved[name] = cls._resolve(value, definitions, depth=depth + 1)
                    return resolved
            return {
                name: cls._resolve(value, definitions, depth=depth + 1)
                for name, value in node.items()
                if name != "$defs"
            }
        if isinstance(node, list):
            return [cls._resolve(item, definitions, depth=depth + 1) for item in node]
        return node


class CmsInput(PydanticInput):
    """Base of every CMS input model.

    Adds ``coerce`` to the framework's Pydantic contract: machine shells parse
    the model before building the context, while the web shell leaves the raw
    mapping in ``ctx.input``. Either shape is accepted -- the model still owns
    every rule, the action only names the model it expects.

    ``protocol_schema`` inlines local references: the MCP argument model is
    generated from a property's ``type``, so a ``$ref`` would otherwise be read
    as a string and reject the very payload the action accepts.
    """

    @classmethod
    def coerce(cls: type[InputT], value: Any) -> InputT:
        """Return ``value`` as this model, parsing a raw mapping if needed."""
        if isinstance(value, cls):
            return value
        return cast(InputT, cls.from_protocol_data(value or {}))

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        """The input schema with local references resolved."""
        return JsonSchemaInliner.inline(super().protocol_schema())


class DocumentGetInput(CmsInput):
    """Input of ``document.get``: which document to read."""

    document_id: UUID = Field(description="The document to read.")


class DocumentCreateInput(CmsInput):
    """Input of ``document.create``: a document and its first version.

    There is no author field: the caller's identity comes from the credential
    and is stamped by the action, never accepted as input (project rule 1).
    """

    slug: Slug
    locale: Locale = Locale("en")
    title: str = Field(min_length=1, max_length=Document.MAX_TITLE_LENGTH)
    summary: str | None = Field(default=None, max_length=Document.MAX_SUMMARY_LENGTH)
    collection_id: UUID | None = Field(
        default=None,
        description="Collection whose metadata schema validates this document.",
    )
    metadata: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Article metadata; absent and empty are distinct -- an empty mapping is "
            "validated against the collection schema like any other value."
        ),
    )
    tags: tuple[str, ...] = ()
    visibility: Visibility = Field(default_factory=Visibility)
    translation_group: UUID | None = Field(
        default=None,
        description="Shared by locale variants; a new one is generated when empty.",
    )
    blocks: BlockList = Field(default_factory=BlockList.empty)


class DocumentListInput(CmsInput):
    """Input of ``document.list``: one bounded page of live documents."""

    collection_id: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


class CollectionCreateInput(CmsInput):
    """Input of ``collection.create``: one node of the collection tree."""

    slug: str = Field(
        min_length=1,
        max_length=200,
        pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$",
        description="Stable URL fragment, unique among siblings.",
    )
    name: str = Field(
        min_length=1,
        max_length=Collection.MAX_NAME_LENGTH,
        description="Human-readable collection name.",
    )
    parent_id: UUID | None = Field(
        default=None,
        description="Parent collection; empty means a root.",
    )
    description: str | None = Field(
        default=None,
        max_length=Collection.MAX_DESCRIPTION_LENGTH,
    )
    metadata_schema: dict[str, Any] = Field(
        default_factory=dict,
        description="JSON Schema subset for article metadata.",
    )
    schema_version: int = Field(
        default=1,
        ge=1,
        description="Version of metadata_schema; articles record it at write time.",
    )
    visibility: Visibility = Field(default_factory=Visibility)


class CollectionListInput(CmsInput):
    """Input of ``collection.list``: one bounded page of the collection tree."""

    parent_id: UUID | None = Field(
        default=None,
        description="Only the direct children of this collection; empty lists roots.",
    )
    limit: int = Field(default=50, ge=1, le=100)


class DocumentMetadataInput(CmsInput):
    """Input of ``document.metadata``: the article-level metadata write."""

    document_id: UUID
    collection_id: UUID | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    expected_revision: int | None = Field(default=None, ge=0)


class DraftAutosaveInput(CmsInput):
    """Input of ``document.autosave``: the mutable working copy of a document.

    This never creates a version: the action upserts ``cms.drafts``.
    """

    document_id: UUID
    base_version_id: UUID | None = Field(
        default=None,
        description="Immutable version this draft was derived from.",
    )
    title: str = Field(min_length=1, max_length=Document.MAX_TITLE_LENGTH)
    summary: str | None = Field(default=None, max_length=Document.MAX_SUMMARY_LENGTH)
    blocks: BlockList
    expected_revision: int | None = Field(
        default=None,
        ge=0,
        description="Autosave revision the caller last saw, for optimistic locking.",
    )


class PublishInput(CmsInput):
    """Input of ``publication.publish``: bind a chosen immutable version."""

    document_id: UUID
    version_id: UUID = Field(
        description="The immutable version the channel should point at.",
    )
    channel: str = Field(
        default="web",
        min_length=1,
        max_length=50,
        pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$",
    )


class UnpublishInput(CmsInput):
    """Input of ``publication.unpublish``: deactivate the active pointer."""

    document_id: UUID
    channel: str = Field(
        default="web",
        min_length=1,
        max_length=50,
        pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$",
    )
