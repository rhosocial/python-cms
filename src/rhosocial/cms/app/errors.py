# src/rhosocial/cms/app/errors.py
"""Translate CMS domain errors into the framework's semantic vocabulary.

The domain knows nothing about protocols and raises its own errors; the shells
only map ``AgentplaneError`` subclasses to status codes and tool errors. One
translation, in the application layer, keeps both halves honest.
"""

from __future__ import annotations

from rhosocial.agentplane.errors import (
    AgentplaneError,
    NotFound,
    ServiceUnavailable,
    StateConflict,
    ValidationError,
)

from ..errors import (
    AutosaveConflictError,
    BlockNotFoundError,
    CmsError,
    CollectionNotFoundError,
    DocumentNotFoundError,
    DomainError,
    DraftNotFoundError,
    MetadataError,
    MetadataSchemaError,
    PublicationConflictError,
    PublicationNotFoundError,
    PublicationStateError,
    RevisionConflictError,
    StaleSuggestionError,
    StaleVersionError,
    SuggestionNotFoundError,
    SuggestionStateError,
    TagLimitError,
    TagNameConflictError,
    TagNotFoundError,
    TagStateError,
    VersionNotFoundError,
)

__all__ = ["CmsErrorMapping", "CmsInvalidError", "CmsNotFoundError", "CmsConflictError"]


class _MappedError:
    """Carry the CMS stable code onto the framework error instance."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)  # type: ignore[call-arg]
        self.code = code


class CmsNotFoundError(_MappedError, NotFound):
    """A CMS object named by the request does not exist (404)."""


class CmsConflictError(_MappedError, StateConflict):
    """The request contradicts the object's current state (409)."""


class CmsInvalidError(_MappedError, ValidationError):
    """The request is malformed or violates a domain rule (422)."""


class CmsUnavailableError(_MappedError, ServiceUnavailable):
    """The CMS cannot answer right now (503)."""


class CmsErrorMapping:
    """The one table from a CMS error to a protocol-neutral framework error."""

    NOT_FOUND: tuple[type[BaseException], ...] = (
        DocumentNotFoundError,
        CollectionNotFoundError,
        PublicationNotFoundError,
        VersionNotFoundError,
        DraftNotFoundError,
        BlockNotFoundError,
        SuggestionNotFoundError,
        TagNotFoundError,
    )
    CONFLICT: tuple[type[BaseException], ...] = (
        RevisionConflictError,
        AutosaveConflictError,
        PublicationConflictError,
        PublicationStateError,
        StaleVersionError,
        StaleSuggestionError,
        SuggestionStateError,
        TagNameConflictError,
        TagStateError,
    )
    INVALID: tuple[type[BaseException], ...] = (
        MetadataError,
        MetadataSchemaError,
        TagLimitError,
    )

    @classmethod
    def to_agentplane(cls, error: CmsError) -> AgentplaneError:
        """Map one CMS error, preserving its stable ``code``."""
        code = getattr(error, "code", None) or "cms_error"
        message = str(error)
        if isinstance(error, cls.NOT_FOUND):
            return CmsNotFoundError(code, message)
        if isinstance(error, cls.CONFLICT):
            return CmsConflictError(code, message)
        if isinstance(error, cls.INVALID):
            return CmsInvalidError(code, message)
        if isinstance(error, DomainError):
            return CmsInvalidError(code, message)
        return CmsUnavailableError(code, message)
