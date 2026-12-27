# src/rhosocial/cms/inputs.py
"""Protocol-neutral input models.

Validation lives here, in the Pydantic models, never in an Action (project
rule 13). No model has a field naming the caller: identity is a property of the
credential and reaches an action through ``ActionContext`` (project rule 1).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, ClassVar, Literal, Self, TypeVar, cast
from uuid import UUID

from pydantic import AfterValidator, Field, field_validator, model_validator
from rhosocial.agentplane.extras.pydantic import PydanticInput

from .domain import (
    Actor,
    BlockList,
    Collection,
    CommandBatch,
    Document,
    DocumentKind,
    DocumentVersion,
    EditorCommand,
    FindingCode,
    Locale,
    PageLayout,
    RoutePurpose,
    SearchCursor,
    SearchFilters,
    SearchGranularity,
    SearchMode,
    SearchScope,
    SearchSuggestionKind,
    Slug,
    SuggestionAction,
    SuggestionOrigin,
    Tag,
    TagName,
    TagRules,
    TagSlugRules,
    Visibility,
)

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
        return cls.from_protocol_data(value or {})

    @classmethod
    def from_protocol_data(cls: type[InputT], raw: Mapping[str, Any]) -> InputT:
        """Parse raw data, reading an explicit null of an optional field as absent.

        The MCP argument model is generated from the JSON schema, and a field
        whose default comes from a factory (``default_factory``) has no schema
        default: the generated model then sends ``None`` even when the caller
        omitted the field. Dropping those nulls keeps a transport artefact from
        overriding the model's own default. A required field still rejects
        null, because only optional fields are normalised.
        """
        optional = {name for name, field in cls.model_fields.items() if not field.is_required()}
        cleaned = {
            key: value
            for key, value in dict(raw).items()
            if not (value is None and key in optional)
        }
        return cast(InputT, super().from_protocol_data(cleaned))

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        """The input schema with local references resolved."""
        return JsonSchemaInliner.inline(super().protocol_schema())


class TagNames:
    """The tag-name list of an input: canonical, folded-unique and bounded."""

    @classmethod
    def validate(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """Fold every name, refuse duplicates after folding, keep the bound."""
        if len(values) > Document.MAX_TAGS:
            raise ValueError(f"a document holds at most {Document.MAX_TAGS} tags")
        canonical = tuple(TagRules.validate(value) for value in values)
        folded: dict[str, str] = {}
        for name in canonical:
            key = TagRules.normalize_key(name)
            if key in folded:
                raise ValueError(f"tag names {folded[key]!r} and {name!r} are the same tag")
            folded[key] = name
        return canonical


type TagNameList = Annotated[tuple[str, ...], AfterValidator(TagNames.validate)]

#: One archive slug, validated by the same alphabet the tag table enforces.
type TagSlug = Annotated[str, AfterValidator(TagSlugRules.validate)]


class DocumentGetInput(CmsInput):
    """Input of ``document.get``: which document to read."""

    document_id: UUID = Field(description="The document to read.")


class DocumentNarrationInput(CmsInput):
    """Input of ``document.narration``: which version to speak.

    The version is optional and defaults to the head: a permalink to an older
    version is a legitimate thing to narrate, but the common case is "read me
    what is current".
    """

    document_id: UUID = Field(description="The document to narrate.")
    version_id: UUID | None = Field(
        default=None,
        description="The version to narrate; the head when absent.",
    )


class DocumentCreateInput(CmsInput):
    """Input of ``document.create``: a document and its first version.

    There is no author field: the caller's identity comes from the credential
    and is stamped by the action, never accepted as input (project rule 1).
    """

    slug: Slug
    locale: Locale = Locale("en")
    title: str = Field(min_length=1, max_length=Document.MAX_TITLE_LENGTH)
    summary: str | None = Field(default=None, max_length=Document.MAX_SUMMARY_LENGTH)
    kind: DocumentKind = Field(
        default=DocumentKind.ARTICLE,
        description="An article joins the corpus; a page is a standalone site page.",
    )
    layout: PageLayout = Field(
        default=PageLayout.ARTICLE,
        description="The shell a page asks for; articles ignore it.",
    )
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
    tags: TagNameList = ()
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
    landing_document_id: UUID | None = Field(
        default=None,
        description="A page-type document whose published version heads the collection page.",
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


class CommandBatchInput(CmsInput):
    """Input of ``document.commands``: one atomic change set.

    The batch names the revision it was computed against and an idempotency
    key: a retried autosave is a no-op instead of a second edit, and a stale
    batch is refused instead of being merged behind the author's back.
    """

    document_id: UUID
    base_revision: int = Field(ge=0)
    idempotency_key: str = Field(min_length=1, max_length=64)
    actor_kind: Literal["human", "agent", "system"] = "human"
    commands: tuple[EditorCommand, ...] = Field(min_length=1)

    def to_batch(self, principal: str) -> CommandBatch:
        """Bind the batch to the authenticated principal."""
        return CommandBatch(
            base_revision=self.base_revision,
            idempotency_key=self.idempotency_key,
            actor=Actor(kind=self.actor_kind, principal=principal),
            commands=self.commands,
        )


class DraftAutosaveInput(CmsInput):
    """Input of ``document.autosave``: the mutable working copy of a document.

    This never creates a version: the action upserts ``cms.drafts``.
    """

    document_id: UUID
    session_id: UUID | None = Field(
        default=None,
        description="Editing session that owns the working copy.",
    )
    holder: str | None = Field(
        default=None,
        max_length=128,
        description="The session holder's secret; never logged or stored raw.",
    )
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


class DocumentSaveInput(CmsInput):
    """Input of ``document.save``: commit the current draft as a new version.

    The content is not repeated here: the action reads the autosaved working
    copy and turns it into an immutable version. ``base_version_id`` comes
    from that draft, so a draft derived from an older head is refused (409)
    instead of silently overwriting newer content.
    """

    document_id: UUID
    session_id: UUID | None = Field(
        default=None,
        description="Editing session whose working copy is being committed.",
    )
    holder: str | None = Field(
        default=None,
        max_length=128,
        description="The session holder's secret; never logged or stored raw.",
    )
    expected_draft_revision: int | None = Field(
        default=None,
        ge=0,
        description="Working-copy revision the caller saw on screen.",
    )
    expected_revision: int | None = Field(
        default=None,
        ge=0,
        description="Document head revision the caller last saw, for optimistic locking.",
    )
    note: str | None = Field(
        default=None,
        max_length=DocumentVersion.MAX_NOTE_LENGTH,
        description="Optional note recorded on the new version.",
    )


class EditingSessionBeginInput(CmsInput):
    """Input of ``document.begin_edit``: open an editing session."""

    document_id: UUID
    base_version_id: UUID | None = Field(
        default=None,
        description="Version to edit; defaults to the current head.",
    )
    client_label: str | None = Field(
        default=None,
        max_length=80,
        description="A short recognisable name for this client, never identity.",
    )


class EditingSessionListInput(CmsInput):
    """Input of ``document.editing_sessions``: list the document's sessions."""

    document_id: UUID


class EditingSessionTakeoverInput(CmsInput):
    """Input of ``document.takeover_edit``: take the session over."""

    document_id: UUID
    session_id: UUID
    client_label: str | None = Field(default=None, max_length=80)


class EditingSessionDiscardInput(CmsInput):
    """Input of ``document.discard_edit``: abandon the working copy."""

    document_id: UUID
    session_id: UUID
    client_label: str | None = Field(default=None, max_length=80)


class DocumentVersionGetInput(CmsInput):
    """Input of ``document.version``: one immutable version by number or id."""

    document_id: UUID
    version: str = Field(
        min_length=1,
        max_length=40,
        description="Version number (for example '2') or version id (a UUID).",
    )


class DocumentVersionListInput(CmsInput):
    """Input of ``document.versions``: the immutable history of one document."""

    document_id: UUID


class DocumentDiffInput(CmsInput):
    """Input of ``document.diff``: which two versions to compare.

    ``from_version`` and ``to_version`` are permalink references -- a version
    number or a version id -- the same vocabulary the version read accepts.
    """

    document_id: UUID
    from_version: str = Field(
        min_length=1,
        max_length=40,
        description="Older side of the comparison (version number or id).",
    )
    to_version: str = Field(
        min_length=1,
        max_length=40,
        description="Newer side of the comparison (version number or id).",
    )


class DocumentRestoreInput(CmsInput):
    """Input of ``document.restore``: append an old version as a new one.

    The target is copied, never moved: history is append-only and the restore
    is a new version whose base is the restored snapshot.
    """

    document_id: UUID
    version_id: UUID = Field(description="The old version whose content is restored.")
    expected_revision: int = Field(
        ge=0,
        description="Document revision the caller last saw, for optimistic locking.",
    )
    note: str | None = Field(
        default=None,
        max_length=DocumentVersion.MAX_NOTE_LENGTH,
        description="Optional note recorded on the new version.",
    )


class DocumentShareInput(CmsInput):
    """Input of ``document.share``: replace the visibility policy.

    Audience decides who may see the document; it is not an authorization
    decision, and the RBAC scope of the credential is checked separately.
    """

    document_id: UUID
    visibility: Visibility
    expected_revision: int | None = Field(
        default=None,
        ge=0,
        description="Document revision the caller last saw; a mismatch is refused.",
    )


class TagListInput(CmsInput):
    """Input of ``tag.list``: one bounded page of the vocabulary."""

    prefix: str | None = Field(
        default=None,
        max_length=TagRules.MAX_LENGTH,
        description="Only tags whose folded name starts with this prefix.",
    )
    limit: int = Field(default=20, ge=1, le=100)
    include_empty: bool = Field(
        default=False,
        description="Include tags no admitted document carries.",
    )


class DocumentTagsInput(CmsInput):
    """Input of ``document.tags``: replace one document's tag set.

    ``tags`` are names, not ids: that is what a human, an MCP client and a
    model produce, and the service folds them and creates missing vocabulary
    entries. Replacing the set is operational classification; it creates no
    version.
    """

    document_id: UUID
    tags: TagNameList = ()
    primary: TagName | None = None
    expected_revision: int | None = Field(
        default=None,
        ge=0,
        description="Document revision the caller last saw; a mismatch is refused.",
    )

    @model_validator(mode="after")
    def primary_is_member(self) -> Self:
        """The primary tag must be one of the names the same request sets."""
        if self.primary is None:
            return self
        keys = {TagRules.normalize_key(name) for name in self.tags}
        if TagRules.normalize_key(self.primary) not in keys:
            raise ValueError("the primary tag must be one of the document's tags")
        return self


class TagRenameInput(CmsInput):
    """Input of ``tag.rename``: one vocabulary name changes in place."""

    tag_id: UUID
    name: TagName


class TagUpdateInput(CmsInput):
    """Input of ``tag.update``: replace a tag's archive and SEO fields.

    ``slug`` is the one field ``None`` leaves untouched: renaming a tag keeps
    its archive URL, and a caller that wants a new address sends one. The other
    fields follow replace semantics, like a document's visibility policy.
    """

    tag_id: UUID
    slug: TagSlug | None = None
    description: str | None = Field(default=None, max_length=Tag.MAX_DESCRIPTION_LENGTH)
    cover_media_id: UUID | None = None
    seo_title: str | None = Field(default=None, max_length=200)
    seo_description: str | None = Field(default=None, max_length=300)
    noindex: bool = False
    is_internal: bool = False


class TagMergeInput(CmsInput):
    """Input of ``tag.merge``: fold one tag into another."""

    source_tag_id: UUID
    target_tag_id: UUID


class TagCleanupInput(CmsInput):
    """Input of ``tag.cleanup``: drop tags nothing references."""

    dry_run: bool = Field(
        default=False,
        description="Report what would be deleted without deleting it.",
    )


class SiteRouteBindInput(CmsInput):
    """Input of ``site.route.bind``: one slot answers with one page."""

    purpose: RoutePurpose
    locale: Locale = Locale("en")
    document_id: UUID
    route: str | None = Field(default=None, max_length=200)


class SiteRouteUnbindInput(CmsInput):
    """Input of ``site.route.unbind``: free one purpose in one locale."""

    purpose: RoutePurpose
    locale: Locale = Locale("en")


class DocumentSectionInput(CmsInput):
    """Input of ``document.section``: one bounded section of a version."""

    document_id: UUID
    anchor: str = Field(
        min_length=1,
        max_length=80,
        description="Block id of the section's opening block (a heading opens its section).",
    )
    version: str | None = Field(
        default=None,
        max_length=40,
        description="Version number or id; the document head when absent.",
    )
    max_chars: int = Field(
        default=2_000,
        ge=1,
        le=8_000,
        description="Upper bound of the returned text; the truncated flag says whether it applied.",
    )


class SuggestionCreateInput(CmsInput):
    """Input of ``suggestion.create``: a proposal anchored to one version.

    The proposal is stored, never applied: no field names a version to write,
    because only an explicit acceptance produces a new version.
    """

    document_id: UUID
    base_version_id: UUID = Field(
        description="The immutable version the proposal was written against.",
    )
    proposed_blocks: BlockList
    proposed_title: str | None = Field(default=None, max_length=Document.MAX_TITLE_LENGTH)
    action: SuggestionAction = SuggestionAction.REWRITE
    origin: SuggestionOrigin = SuggestionOrigin.HUMAN
    origin_model: str | None = Field(default=None, max_length=100)
    note: str | None = Field(default=None, max_length=2_000)


class SuggestionListInput(CmsInput):
    """Input of ``suggestion.list``: the pending proposals of one document."""

    document_id: UUID


class SuggestionAcceptInput(CmsInput):
    """Input of ``suggestion.accept``: decide one proposal into a version.

    The document revision is part of the request: accepting advances the head,
    so a caller working from a stale read is refused instead of overwriting it.
    """

    document_id: UUID
    suggestion_id: UUID
    expected_revision: int = Field(
        ge=0,
        description="Document revision the caller last saw, for optimistic locking.",
    )


class SuggestionRejectInput(CmsInput):
    """Input of ``suggestion.reject``: close one proposal without a version."""

    document_id: UUID
    suggestion_id: UUID


class AcknowledgementInput(CmsInput):
    """One warning code the caller accepts, with the reason it accepts it.

    The code vocabulary is closed, so a typo or an unknown code is a validation
    error rather than a silently useless acknowledgement. Whether the version
    actually carries that code is decided by the service, which is the only
    place that knows the snapshot.
    """

    code: FindingCode
    reason: str = Field(
        min_length=1,
        max_length=1_000,
        description="Why publishing despite this warning is acceptable.",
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
    acknowledgements: tuple[AcknowledgementInput, ...] = Field(
        default=(),
        max_length=64,
        description="Warning codes accepted for this exact version.",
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


class SearchQueryInput(CmsInput):
    """Input of ``search.query``: free text plus the narrowing it runs under.

    The query shape rules of the search design live here, not in the action:
    the text is collapsed and bounded (a sub-two-character query is refused
    before any SQL), ``answer`` requires the natural mode, a version scope
    names its version and only it, and channels belong to the published
    scope. The mode is what the caller asked for; the service reports which
    mode actually ran in the envelope, so a degraded answer is explicit.
    """

    MIN_TEXT: ClassVar[int] = 2
    MAX_TEXT: ClassVar[int] = 500

    q: str = Field(
        min_length=MIN_TEXT,
        max_length=MAX_TEXT,
        description="Free text: words, a quoted phrase, OR and a leading - are read.",
    )
    mode: SearchMode = SearchMode.HYBRID
    scope: SearchScope = SearchScope.HEAD
    granularity: SearchGranularity = SearchGranularity.DOCUMENT
    version_id: UUID | None = Field(
        default=None,
        description="The immutable version to search; required by scope=version.",
    )
    filters: SearchFilters = Field(default_factory=SearchFilters)
    answer: bool = Field(
        default=False,
        description="Ask for a synthesized, cited answer; requires mode=natural.",
    )
    limit: int = Field(default=20, ge=1, le=50)
    cursor: str | None = Field(
        default=None,
        max_length=500,
        description="Opaque page cursor of a previous search page.",
    )

    @field_validator("q")
    @classmethod
    def collapse(cls, value: str) -> str:
        """Whitespace is collapsed before the length rule is applied."""
        collapsed = " ".join(value.split())
        if len(collapsed) < cls.MIN_TEXT:
            raise ValueError(f"a query needs at least {cls.MIN_TEXT} characters")
        return collapsed

    @field_validator("cursor")
    @classmethod
    def readable_cursor(cls, value: str | None) -> str | None:
        """A cursor stays opaque, but a token that does not decode is refused."""
        if value:
            SearchCursor.parse(value)
        return value

    @property
    def offset(self) -> int:
        """The page position the cursor names; zero without one."""
        return SearchCursor.parse(self.cursor).offset if self.cursor else 0

    @model_validator(mode="after")
    def validate_combination(self) -> Self:
        """Reject a combination no search could honour."""
        if self.answer and self.mode is not SearchMode.NATURAL:
            raise ValueError("answer requires mode=natural")
        if self.scope is SearchScope.VERSION and self.version_id is None:
            raise ValueError("scope=version requires version_id")
        if self.version_id is not None and self.scope is not SearchScope.VERSION:
            raise ValueError("version_id is only read with scope=version")
        if self.filters.channels and self.scope is not SearchScope.PUBLISHED:
            raise ValueError("channels are only read with scope=published")
        return self


class SearchSuggestInput(CmsInput):
    """Input of completion: a prefix over the title and tag vocabulary."""

    q: str = Field(
        min_length=1,
        max_length=100,
        description="Prefix or near-miss of a title or tag name.",
    )
    kinds: tuple[SearchSuggestionKind, ...] = ()
    limit: int = Field(default=10, ge=1, le=20)

    @field_validator("q")
    @classmethod
    def strip(cls, value: str) -> str:
        """A blank prefix completes nothing, so it is refused."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("a completion prefix is not blank")
        return stripped
