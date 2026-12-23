# src/rhosocial/cms/media/contracts.py
"""Typed media values, ports and errors shared by every media provider.

Non-text content is an asset of its own: the article body only references it
(``media_id`` for managed assets, :class:`ExternalAssetRef` for content hosted
elsewhere). Storage and delivery are two narrow ports owned by the CMS, so a
provider can be swapped at the composition root without touching the article
model. Nothing here knows about a protocol adapter or the ``cms`` schema.
"""

from __future__ import annotations

import hashlib
import re
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Annotated, Protocol, Self, runtime_checkable
from urllib.parse import quote, urlsplit
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue, model_validator


class MediaKind(StrEnum):
    """Coarse category of an asset, independent of its MIME type."""

    IMAGE = "image"
    PDF = "pdf"
    AUDIO = "audio"
    VIDEO = "video"
    FILE = "file"


class ProviderNameRules:
    """Portable names for providers registered in one registry."""

    MAX_LENGTH = 64
    PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$")

    @classmethod
    def validate(cls, value: str) -> str:
        """Normalise and validate one provider name."""
        text = value.strip()
        if len(text) > cls.MAX_LENGTH or not cls.PATTERN.fullmatch(text):
            raise ValueError(
                "a provider name is lowercase letters and digits separated by "
                "'.', '_' or '-', starting with a letter"
            )
        return text


type ProviderName = Annotated[str, AfterValidator(ProviderNameRules.validate)]


class MimeTypeRules:
    """Canonical ``type/subtype`` media types without parameters."""

    PATTERN = re.compile(r"^[a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*$")

    @classmethod
    def validate(cls, value: str) -> str:
        """Lowercase a MIME type and reject parameters or malformed values."""
        text = value.strip().lower()
        if not cls.PATTERN.fullmatch(text):
            raise ValueError("a media MIME type is 'type/subtype' in lowercase")
        return text


type MimeType = Annotated[str, AfterValidator(MimeTypeRules.validate)]


class Sha256Rules:
    """Content addresses are lowercase SHA-256 hex digests."""

    PATTERN = re.compile(r"^[0-9a-f]{64}$")

    @classmethod
    def validate(cls, value: str) -> str:
        """Normalise a digest to lowercase hex and validate its length."""
        text = value.strip().lower()
        if not cls.PATTERN.fullmatch(text):
            raise ValueError("a sha256 digest is 64 hexadecimal characters")
        return text

    @classmethod
    def of(cls, data: bytes) -> str:
        """Return the digest of ``data``."""
        return hashlib.sha256(data).hexdigest()


type Sha256 = Annotated[str, AfterValidator(Sha256Rules.validate)]


class StorageKeyRules:
    """Portable rules for a logical storage key.

    A key is a relative POSIX path: forward slashes, no empty or dot segments,
    no drive letters, backslashes or NUL. Providers map it to their own
    namespace (a directory below the media root, an object key below a
    prefix). Rejecting the dangerous forms here means no provider can be
    tricked into escaping its root by the key alone.
    """

    MAX_LENGTH = 1024
    RESERVED_NAMES = frozenset(
        {"CON", "PRN", "AUX", "NUL"}
        | {f"COM{number}" for number in range(1, 10)}
        | {f"LPT{number}" for number in range(1, 10)}
    )

    @classmethod
    def validate(cls, value: str) -> str:
        """Validate a canonical relative key and return it unchanged."""
        if not value or len(value) > cls.MAX_LENGTH:
            raise ValueError(f"a storage key is 1 to {cls.MAX_LENGTH} characters long")
        if "\\" in value:
            raise ValueError("a storage key uses '/' as its only separator")
        if "\x00" in value:
            raise ValueError("a storage key contains no NUL character")
        path = PurePosixPath(value)
        if path.is_absolute():
            raise ValueError("a storage key is relative to its provider root")
        if path.as_posix() != value:
            raise ValueError("a storage key is already in canonical form")
        for part in path.parts:
            if part in {"", ".", ".."}:
                raise ValueError("a storage key contains no empty or dot segments")
            if ":" in part:
                raise ValueError("a storage key contains no drive or stream separator")
            if part.endswith((".", " ")):
                raise ValueError("a storage key segment does not end with '.' or ' '")
            if part.split(".")[0].upper() in cls.RESERVED_NAMES:
                raise ValueError("a storage key avoids reserved device names")
        return value

    @classmethod
    def checked(cls, value: str, *, provider: str | None = None) -> str:
        """Validate at a provider boundary, raising a typed rejection.

        Pydantic fields call :meth:`validate` and turn its ``ValueError`` into
        a ``ValidationError``; a storage provider calls this method instead
        so its callers always see a media error.
        """
        try:
            return cls.validate(value)
        except ValueError as error:
            raise MediaRejectedError(
                str(error),
                provider=provider,
                key=value[:256],
            ) from None


type StorageKey = Annotated[str, AfterValidator(StorageKeyRules.validate)]


class UrlRules:
    """Validation shared by every base URL and external asset URL."""

    SCHEMES = frozenset({"http", "https"})

    @classmethod
    def validate_base(cls, value: str) -> str:
        """Accept an absolute http(s) base or a root-relative path."""
        text = value.strip()
        if not text:
            raise ValueError("a base URL must not be empty")
        parsed = urlsplit(text)
        if parsed.scheme:
            if parsed.scheme.lower() not in cls.SCHEMES or not parsed.netloc:
                raise ValueError("a base URL is absolute http(s) or starts with '/'")
        elif not text.startswith("/"):
            raise ValueError("a relative base URL must start with '/'")
        if parsed.query or parsed.fragment:
            raise ValueError("a base URL carries no query or fragment")
        return text.rstrip("/") or "/"

    @classmethod
    def validate_optional_base(cls, value: str | None) -> str | None:
        """Validate a base URL when one is present."""
        return None if value is None else cls.validate_base(value)

    @classmethod
    def validate_absolute(cls, value: str) -> str:
        """Require an absolute http(s) URL."""
        text = value.strip()
        parsed = urlsplit(text)
        if parsed.scheme.lower() not in cls.SCHEMES or not parsed.netloc:
            raise ValueError("a URL must be absolute http(s)")
        return text


type BaseUrl = Annotated[str, AfterValidator(UrlRules.validate_base)]
type AbsoluteUrl = Annotated[str, AfterValidator(UrlRules.validate_absolute)]


class MediaUrl:
    """Build public URLs from a base URL and a storage key."""

    @classmethod
    def join(cls, base: str, key: str) -> str:
        """Join a validated base and key, quoting every key segment."""
        validated_key = StorageKeyRules.validate(key)
        validated_base = UrlRules.validate_base(base)
        segments = (quote(part, safe="") for part in PurePosixPath(validated_key).parts)
        encoded = "/".join(segments)
        trimmed = validated_base.rstrip("/")
        return f"{trimmed}/{encoded}" if trimmed else f"/{encoded}"


class AssetLocation(BaseModel):
    """One stored copy of an asset, at one named provider.

    ``key`` is the logical key, identical for replicas of the same object;
    ``url_base`` optionally overrides the provider's configured public base
    for this copy. Exactly one location of an asset is primary.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: ProviderName
    key: StorageKey
    url_base: Annotated[str | None, AfterValidator(UrlRules.validate_optional_base)] = None
    is_primary: bool = False


class MediaAsset(BaseModel):
    """Metadata row of one immutable media object.

    Bytes are content addressed by ``sha256`` and never change; metadata
    (alt text, dimensions, arbitrary namespaced data) may. Thumbnails and
    transcodes are separate derived assets in the persistence layer, linked
    by a ``parent_asset_id`` outside this value.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    kind: MediaKind
    mime: MimeType
    bytes: int = Field(ge=0)
    sha256: Sha256
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)
    duration: float | None = Field(default=None, ge=0, description="Seconds for audio/video.")
    alt: str = Field(default="", max_length=2_000)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)
    locations: tuple[AssetLocation, ...] = ()

    @model_validator(mode="after")
    def enforce_single_primary(self) -> Self:
        """An asset either has no location yet or exactly one primary."""
        primaries = sum(1 for location in self.locations if location.is_primary)
        if primaries > 1:
            raise ValueError("an asset has at most one primary location")
        if self.locations and primaries == 0:
            raise ValueError("an asset with locations needs one primary location")
        return self

    def primary_location(self) -> AssetLocation | None:
        """Return the primary location, if the asset has been stored."""
        for location in self.locations:
            if location.is_primary:
                return location
        return None

    def location_for(self, provider: str) -> AssetLocation | None:
        """Return the first location at ``provider``, if any."""
        for location in self.locations:
            if location.provider == provider:
                return location
        return None


class ExternalAssetRef(BaseModel):
    """A media reference hosted outside the CMS (embedded video, external PDF).

    It carries no key and no provider: rendering resolves it as the URL it
    already is. ``hash`` is an optional integrity hint in whatever format the
    source publishes; it is not interpreted here.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: AbsoluteUrl
    kind: MediaKind
    hash: str | None = Field(default=None, min_length=1, max_length=128)


class StoredObject(BaseModel):
    """What a storage provider can report about one stored object."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: StorageKey
    size: int = Field(ge=0)
    etag: str | None = Field(default=None, max_length=256)
    content_type: str | None = Field(default=None, max_length=255)


class MediaError(Exception):
    """Base class of every media provider error.

    ``code`` is a stable token a protocol adapter can map without parsing the
    message. Messages name the provider and key at most; credentials and raw
    provider responses never reach them.
    """

    code = "media_error"

    def __init__(
        self,
        message: str,
        *,
        provider: str | None = None,
        key: str | None = None,
    ) -> None:
        self.detail = message
        self.provider = provider
        self.key = key
        super().__init__(message)


class MediaUnavailableError(MediaError):
    """The provider is missing, misconfigured or unreachable (``Unavailable``)."""

    code = "media_unavailable"


class MediaNotFoundError(MediaError):
    """No object exists under the requested key or location (``NotFound``)."""

    code = "media_not_found"


class MediaTooLargeError(MediaError):
    """The payload exceeds the configured limit (``TooLarge``)."""

    code = "media_too_large"

    def __init__(
        self,
        *,
        key: str | None,
        limit: int,
        actual: int,
        provider: str | None = None,
    ) -> None:
        self.limit = limit
        self.actual = actual
        super().__init__(
            f"object {key!r} is {actual} bytes, above the {limit}-byte limit",
            provider=provider,
            key=key,
        )


class MediaRejectedError(MediaError):
    """The provider or policy refused the request (``Rejected``).

    Examples: a key that escapes the root, an unknown provider name, a MIME
    type outside the allow list or a signing request a public provider cannot
    satisfy.
    """

    code = "media_rejected"


@runtime_checkable
class MediaStoragePort(Protocol):
    """Byte storage over logical keys.

    Implementations are content agnostic: the caller has already generated
    the key and computed the digest. ``put`` is idempotent for a key (an
    identical upload overwrites the same object); ``delete`` is idempotent as
    well, while ``get`` and ``head`` raise :class:`MediaNotFoundError`.
    """

    async def put(
        self,
        key: StorageKey,
        data: bytes,
        *,
        content_type: str | None = None,
    ) -> StoredObject: ...

    def object_key(self, key: StorageKey) -> str:
        """Map a logical key to the provider's physical object key.

        The mapping is pure, so delivery can resolve a URL even while the
        provider itself is marked unavailable: an S3 provider prepends its
        configured prefix, a local one returns the validated key unchanged.
        """
        ...

    async def get(self, key: StorageKey) -> bytes: ...

    async def delete(self, key: StorageKey) -> None: ...

    async def head(self, key: StorageKey) -> StoredObject: ...

    async def exists(self, key: StorageKey) -> bool: ...


@runtime_checkable
class MediaDeliveryPort(Protocol):
    """Resolve a stored location to an accessible URL.

    ``expires_in`` asks for a short-lived URL when the provider can sign;
    public providers may return the stable public URL instead.
    """

    async def url(
        self,
        asset_location: AssetLocation,
        *,
        expires_in: int | None = None,
    ) -> str: ...
