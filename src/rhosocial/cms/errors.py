# src/rhosocial/cms/errors.py
"""Domain errors raised by rhosocial.cms.

Each error carries the identifiers that caused it, so protocol adapters can
map it to a stable error code without parsing the message. Malformed payloads
are a different category: the Pydantic models raise ``ValidationError`` before
any domain transition runs.
"""

from collections.abc import Mapping
from enum import StrEnum
from typing import ClassVar
from uuid import UUID


class CmsError(Exception):
    """Base class of every error raised by rhosocial.cms."""


class DomainError(CmsError):
    """A domain rule was violated by the caller's data or transition."""


class RevisionConflictError(DomainError):
    """The expected revision does not match the document's current revision."""

    code = "revision_conflict"

    def __init__(self, document_id: UUID, expected: int, actual: int) -> None:
        self.document_id = document_id
        self.expected = expected
        self.actual = actual
        super().__init__(f"document {document_id}: expected revision {expected}, found {actual}")


class DocumentNotFoundError(DomainError):
    """No live document with this id exists.

    ``code`` is the stable token a protocol adapter maps to its own answer
    (REST 404, MCP tool error); it never changes with the message.
    """

    code = "document_not_found"

    def __init__(self, document_id: UUID) -> None:
        self.document_id = document_id
        super().__init__(f"document {document_id} was not found")


class BlockNotFoundError(DomainError):
    """A block id was looked up in a block list that does not contain it."""

    code = "block_not_found"

    def __init__(self, block_id: str) -> None:
        self.block_id = block_id
        super().__init__(f"block {block_id!r} is not part of this block list")


class VersionNotFoundError(DomainError):
    """A version was looked up in a history that does not contain it.

    ``version_id`` is whatever the caller named: a UUID, a version number or
    an unparsable permalink segment. The message keeps it verbatim.
    """

    code = "version_not_found"

    def __init__(self, document_id: UUID, version_id: UUID | int | str) -> None:
        self.document_id = document_id
        self.version_id = version_id
        super().__init__(f"document {document_id} has no version {version_id}")


class TurnNotFoundError(DomainError):
    """No turn with this id is visible to the caller.

    Another user's turn answers exactly like a missing one: the adapter maps
    it to 404 and the message never confirms that an id exists elsewhere.
    """

    code = "turn_not_found"

    def __init__(self, turn_id: UUID) -> None:
        self.turn_id = turn_id
        super().__init__(f"turn {turn_id} was not found")


class VersionChainError(DomainError):
    """A version cannot be appended to a history (wrong document, number or id)."""


class TranslationGroupMismatchError(DomainError):
    """A document belongs to a different translation group than the set."""

    def __init__(self, expected: UUID, actual: UUID) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(f"document belongs to translation group {actual}, not {expected}")


class DuplicateLocaleError(DomainError):
    """A translation group already has a document for this locale."""

    def __init__(self, translation_group: UUID, locale: str) -> None:
        self.translation_group = translation_group
        self.locale = locale
        super().__init__(f"translation group {translation_group} already has a {locale!r} document")


class SuggestionError(DomainError):
    """Base class of suggestion lifecycle errors."""

    def __init__(self, suggestion_id: UUID, message: str) -> None:
        self.suggestion_id = suggestion_id
        super().__init__(f"suggestion {suggestion_id}: {message}")


class SuggestionNotFoundError(SuggestionError):
    """No stored suggestion with this id exists."""

    code = "suggestion_not_found"

    def __init__(self, suggestion_id: UUID) -> None:
        super().__init__(suggestion_id, "it was not found")


class SuggestionStateError(SuggestionError):
    """The suggestion status does not allow the requested transition."""

    code = "suggestion_state"

    def __init__(self, suggestion_id: UUID, current: str, requested: str) -> None:
        self.current = current
        self.requested = requested
        super().__init__(suggestion_id, f"cannot {requested} while it is {current}")


class StaleSuggestionError(SuggestionError):
    """The suggestion's base version is no longer the document head."""

    code = "stale_suggestion"

    def __init__(
        self,
        suggestion_id: UUID,
        base_version_id: UUID,
        head_version_id: UUID | None,
    ) -> None:
        self.base_version_id = base_version_id
        self.head_version_id = head_version_id
        super().__init__(
            suggestion_id,
            f"it is stale: base version {base_version_id} is not the current head "
            f"{head_version_id}; reject it or rebase it explicitly",
        )


class SuggestionDocumentMismatchError(SuggestionError):
    """The suggestion belongs to a different document than the editor's."""

    def __init__(
        self,
        suggestion_id: UUID,
        document_id: UUID,
        actual_document_id: UUID,
    ) -> None:
        self.document_id = document_id
        self.actual_document_id = actual_document_id
        super().__init__(
            suggestion_id,
            f"it belongs to document {actual_document_id}, not {document_id}",
        )


class CollectionNotFoundError(DomainError):
    """No live collection with this id exists."""

    code = "collection_not_found"

    def __init__(self, collection_id: UUID) -> None:
        self.collection_id = collection_id
        super().__init__(f"collection {collection_id} was not found")


class CollectionSlugConflictError(DomainError):
    """Another live root collection already uses this slug."""

    code = "collection_slug_conflict"

    def __init__(self, slug: str, collection_id: UUID) -> None:
        self.slug = slug
        self.collection_id = collection_id
        super().__init__(f"collection slug {slug!r} is already used by {collection_id}")


class CollectionMemberError(DomainError):
    """Base class of collection-membership errors."""

    code = "collection_member"

    def __init__(self, collection_id: UUID, message: str) -> None:
        self.collection_id = collection_id
        super().__init__(f"collection {collection_id}: {message}")


class CollectionMemberLimitError(CollectionMemberError):
    """A collection holds more than the bounded maximum of members."""

    code = "collection_member_limit"

    def __init__(self, collection_id: UUID, limit: int) -> None:
        self.limit = limit
        super().__init__(collection_id, f"a collection holds at most {limit} members")


class DuplicateCollectionMemberError(CollectionMemberError):
    """The same document appears twice in one collection."""

    code = "duplicate_collection_member"

    def __init__(self, collection_id: UUID, document_id: UUID) -> None:
        self.document_id = document_id
        super().__init__(collection_id, f"document {document_id} is already a member")


class CollectionMemberNotFoundError(CollectionMemberError):
    """A document is not a member of the collection."""

    code = "collection_member_not_found"

    def __init__(self, collection_id: UUID, document_id: UUID) -> None:
        self.document_id = document_id
        super().__init__(collection_id, f"document {document_id} is not a member")


class CollectionPositionError(CollectionMemberError):
    """Member positions are not a contiguous permutation from zero."""

    code = "collection_position"


class CollectionRoleConflictError(CollectionMemberError):
    """A singleton role (cover, front matter, references, back matter) repeats."""

    code = "collection_role_conflict"

    def __init__(self, collection_id: UUID, role: str) -> None:
        self.role = role
        super().__init__(collection_id, f"role {role!r} may appear only once")


class NestedCollectionError(CollectionMemberError):
    """A collection was used as a member of another collection (D4 forbids it)."""

    code = "nested_collection"

    def __init__(self, collection_id: UUID, nested_id: UUID) -> None:
        self.nested_id = nested_id
        super().__init__(collection_id, f"{nested_id} is a collection, not an article")


class UnpinnedCollectionMemberError(CollectionMemberError):
    """An included member has no pinned version, so compilation cannot proceed."""

    code = "unpinned_collection_member"

    def __init__(self, collection_id: UUID, document_id: UUID) -> None:
        self.document_id = document_id
        super().__init__(
            collection_id,
            f"document {document_id} has no pinned version; pin it or exclude it",
        )


class TagError(DomainError):
    """Base class of tag-vocabulary and tag-membership errors."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


class TagNotFoundError(TagError):
    """No live tag with this id (or folded name) exists."""

    code = "tag_not_found"

    def __init__(self, tag_id: UUID | str) -> None:
        self.tag_id = tag_id
        super().__init__(f"tag {tag_id!r} was not found")


class TagNameConflictError(TagError):
    """Another tag already carries this folded name."""

    code = "tag_name_conflict"

    def __init__(self, name: str, tag_id: UUID) -> None:
        self.name = name
        self.tag_id = tag_id
        super().__init__(f"tag name {name!r} is already used by {tag_id}")


class TagStateError(TagError):
    """The tag's state does not allow the requested transition."""

    code = "tag_state"

    def __init__(self, tag_id: UUID, requested: str) -> None:
        self.tag_id = tag_id
        self.requested = requested
        super().__init__(f"tag {tag_id}: cannot {requested}")


class TagLimitError(TagError):
    """A document or a listing names more tags than the bound allows."""

    code = "tag_limit"

    def __init__(self, limit: int, requested: int) -> None:
        self.limit = limit
        self.requested = requested
        super().__init__(f"at most {limit} tags are allowed, not {requested}")


class MetadataError(DomainError):
    """Article metadata does not satisfy its collection schema."""

    code = "metadata_invalid"

    def __init__(self, path: str, reason: str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(f"metadata at {path} is invalid: {reason}")


class MetadataSchemaError(DomainError):
    """A collection schema change breaks existing articles."""

    def __init__(self, current: int, requested: int, reason: str) -> None:
        self.current = current
        self.requested = requested
        self.reason = reason
        super().__init__(f"schema version {requested} is not compatible with {current}: {reason}")


class AutosaveConflictError(DomainError):
    """An autosave expected an older draft revision than the stored one."""

    code = "autosave_conflict"

    def __init__(self, document_id: UUID, expected: int, actual: int) -> None:
        self.document_id = document_id
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"autosave of document {document_id}: expected revision {expected}, " f"found {actual}"
        )


class DraftNotFoundError(DomainError):
    """A document has no autosave row to commit."""

    code = "draft_not_found"

    def __init__(self, document_id: UUID) -> None:
        self.document_id = document_id
        super().__init__(f"document {document_id} has no autosaved draft")


class EditingSessionError(DomainError):
    """Base class of editing-session errors."""


class EditingSessionNotFoundError(EditingSessionError):
    """No editing session has that id."""

    code = "editing_session_not_found"

    def __init__(self, session_id: UUID) -> None:
        self.session_id = session_id
        super().__init__(f"editing session {session_id} does not exist")


class EditingSessionClosedError(EditingSessionError):
    """The session is no longer open for writing."""

    code = "editing_session_closed"

    def __init__(self, session_id: UUID, status: str) -> None:
        self.session_id = session_id
        self.status = status
        super().__init__(f"editing session {session_id} is {status}, not open")


class EditingSessionSupersededError(EditingSessionError):
    """Another holder took the session over; this client's secret is stale."""

    code = "editing_session_superseded"

    def __init__(self, session_id: UUID) -> None:
        self.session_id = session_id
        super().__init__(
            f"editing session {session_id} is held by another client; "
            "reload the session or keep your local copy"
        )


class EditingSessionConflictError(EditingSessionError):
    """The document already has a live editing session."""

    code = "editing_session_conflict"

    def __init__(self, document_id: UUID) -> None:
        self.document_id = document_id
        super().__init__(
            f"document {document_id} already has an open editing session; "
            "take it over or discard it"
        )


class StaleVersionError(DomainError):
    """The draft was derived from a version that is no longer the head."""

    code = "stale_version"

    def __init__(
        self,
        document_id: UUID,
        base_version_id: UUID | None,
        head_version_id: UUID | None,
    ) -> None:
        self.document_id = document_id
        self.base_version_id = base_version_id
        self.head_version_id = head_version_id
        super().__init__(
            f"document {document_id}: the draft is based on version {base_version_id}, "
            f"but the head is {head_version_id}; rebase or discard it"
        )


class PublicationError(DomainError):
    """Base class of publication-pointer errors."""


class PublicationNotFoundError(PublicationError):
    """No active publication pointer exists for the document and channel."""

    code = "publication_not_found"

    def __init__(self, document_id: UUID, channel: str) -> None:
        self.document_id = document_id
        self.channel = channel
        super().__init__(f"document {document_id} has no active publication on channel {channel!r}")


class PublicationStateError(PublicationError):
    """The publication pointer does not allow the requested transition."""

    code = "publication_state"

    def __init__(self, publication_id: UUID, current: str, requested: str) -> None:
        self.publication_id = publication_id
        self.current = current
        self.requested = requested
        super().__init__(f"publication {publication_id}: cannot {requested} while it is {current}")


class PublicationConflictError(PublicationError):
    """Another active pointer already exists for the document and channel."""

    code = "publication_conflict"

    def __init__(self, document_id: UUID, channel: str, publication_id: UUID) -> None:
        self.document_id = document_id
        self.channel = channel
        self.publication_id = publication_id
        super().__init__(
            f"document {document_id} already has an active publication "
            f"{publication_id} on channel {channel!r}"
        )


class AccessibilityGateError(PublicationError):
    """The ``block`` gate refused a version until warnings are acknowledged.

    ``codes`` is the set of finding codes the caller did not acknowledge, in
    report order. Codes are values, not sentences: translation is the
    adapter's job.
    """

    code = "accessibility_gate"

    def __init__(
        self,
        document_id: UUID,
        version_id: UUID,
        codes: tuple[str, ...],
    ) -> None:
        self.document_id = document_id
        self.version_id = version_id
        self.codes = codes
        named = ", ".join(codes) if codes else "none"
        super().__init__(
            f"version {version_id} of document {document_id} has unacknowledged "
            f"accessibility warnings: {named}"
        )


class AccessibilityAcknowledgementError(DomainError):
    """An acknowledgement names a code this version does not carry."""

    code = "accessibility_acknowledgement"

    def __init__(self, version_id: UUID, codes: tuple[str, ...]) -> None:
        self.version_id = version_id
        self.codes = codes
        named = ", ".join(codes)
        super().__init__(f"version {version_id} has no accessibility finding {named}")


class EmbeddingProviderError(DomainError):
    """The embeddings endpoint refused, or answered something unusable.

    The message names the endpoint and the status, never the credential:
    ``token`` lives on the connection settings and must not leak into logs or
    error pages.
    """

    code = "embedding_provider"

    def __init__(self, url: str, status: int, detail: str = "") -> None:
        self.url = url
        self.status = status
        self.detail = detail
        suffix = f" ({detail})" if detail else ""
        super().__init__(f"the embeddings provider at {url} answered {status}{suffix}")


class CompletionFailure(StrEnum):
    """Why one completion turn produced no answer.

    The vocabulary is closed and local: it is what the CMS can act on, not
    llm-center's own error codes. ``provider_code`` on the error keeps the
    upstream token (``quota_exceeded``, ``upstream_timeout``...) for the log,
    and the endpoint's status keeps the one number every deployment shares.
    """

    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    REJECTED = "rejected"
    MALFORMED = "malformed"


class CopilotCompletionError(DomainError):
    """One completion turn failed, in a category the caller can act on.

    ``status`` is the HTTP status the endpoint answered with, or ``0`` when
    there was no answer at all (a timeout, a refused connection). The message
    names the endpoint and the category, never the credential: the service
    account's secret and the bearer token stay on the client.
    """

    code = "copilot_completion"

    #: The turn-event code of each category. The panel and the stored event
    #: read this one vocabulary, so a rate limit is distinguishable from a
    #: refusal without parsing the error message.
    EVENT_CODES: ClassVar[Mapping[CompletionFailure, str]] = {
        CompletionFailure.UNAUTHORIZED: "copilot_unauthorized",
        CompletionFailure.FORBIDDEN: "copilot_forbidden",
        CompletionFailure.RATE_LIMITED: "copilot_rate_limited",
        CompletionFailure.TIMEOUT: "copilot_timeout",
        CompletionFailure.UNAVAILABLE: "copilot_upstream_unavailable",
        CompletionFailure.REJECTED: "copilot_rejected",
    }

    @property
    def event_code(self) -> str:
        """The stable turn-event code of this failure's category."""
        return self.EVENT_CODES[self.failure]

    def __init__(
        self,
        url: str,
        failure: CompletionFailure,
        *,
        status: int = 0,
        provider_code: str = "",
        detail: str = "",
    ) -> None:
        self.url = url
        self.failure = failure
        self.status = status
        self.provider_code = provider_code
        self.detail = detail
        named = f" {provider_code}" if provider_code else ""
        suffix = f": {detail}" if detail else ""
        super().__init__(
            f"the completion endpoint at {url} answered {failure.value}"
            f"{named} ({status}){suffix}"
        )
