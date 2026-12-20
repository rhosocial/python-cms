# src/rhosocial/cms/errors.py
"""Domain errors raised by rhosocial.cms.

Each error carries the identifiers that caused it, so protocol adapters can
map it to a stable error code without parsing the message. Malformed payloads
are a different category: the Pydantic models raise ``ValidationError`` before
any domain transition runs.
"""

from uuid import UUID


class CmsError(Exception):
    """Base class of every error raised by rhosocial.cms."""


class DomainError(CmsError):
    """A domain rule was violated by the caller's data or transition."""


class RevisionConflictError(DomainError):
    """The expected revision does not match the document's current revision."""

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

    def __init__(self, block_id: str) -> None:
        self.block_id = block_id
        super().__init__(f"block {block_id!r} is not part of this block list")


class VersionNotFoundError(DomainError):
    """A version id was looked up in a history that does not contain it."""

    def __init__(self, document_id: UUID, version_id: UUID) -> None:
        self.document_id = document_id
        self.version_id = version_id
        super().__init__(f"document {document_id} has no version {version_id}")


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


class SuggestionStateError(SuggestionError):
    """The suggestion status does not allow the requested transition."""

    def __init__(self, suggestion_id: UUID, current: str, requested: str) -> None:
        self.current = current
        self.requested = requested
        super().__init__(suggestion_id, f"cannot {requested} while it is {current}")


class StaleSuggestionError(SuggestionError):
    """The suggestion's base version is no longer the document head."""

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
