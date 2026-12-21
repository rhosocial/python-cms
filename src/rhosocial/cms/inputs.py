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

from .domain import BlockList, Collection, Document, Visibility

InputT = TypeVar("InputT", bound="CmsInput")


class CmsInput(PydanticInput):
    """Base of every CMS input model.

    Adds ``coerce`` to the framework's Pydantic contract: machine shells parse
    the model before building the context, while the web shell leaves the raw
    mapping in ``ctx.input``. Either shape is accepted -- the model still owns
    every rule, the action only names the model it expects.
    """

    @classmethod
    def coerce(cls: type[InputT], value: Any) -> InputT:
        """Return ``value`` as this model, parsing a raw mapping if needed."""
        if isinstance(value, cls):
            return value
        return cast(InputT, cls.from_protocol_data(value or {}))


class DocumentGetInput(CmsInput):
    """Input of ``document.get``: which document to read."""

    document_id: UUID = Field(description="The document to read.")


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
