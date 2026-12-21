# src/rhosocial/cms/media/s3.py
"""S3-compatible object storage with a lazily imported boto3-style client.

The client is a structural protocol, so tests inject a plain fake and the
module never imports boto3 at import time. ``boto3`` is an optional
dependency: when it is missing, operations fail with
:class:`~rhosocial.cms.media.contracts.MediaUnavailableError` while the local
provider keeps working.

Credentials live in :class:`SecretStr` fields and are only unwrapped when the
client is built. They never appear in a ``repr``, a log line or an exception
message: provider errors are translated from a code or an exception class
name, never from the raw provider text.
"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Mapping
from typing import Any, ClassVar, Literal, Protocol, cast, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from .contracts import (
    AbsoluteUrl,
    MediaError,
    MediaNotFoundError,
    MediaRejectedError,
    MediaTooLargeError,
    MediaUnavailableError,
    Sha256Rules,
    StorageKey,
    StorageKeyRules,
    StoredObject,
)


class S3MediaSettings(BaseModel):
    """Typed configuration of the S3 provider.

    ``bucket`` and ``prefix`` name the namespace; ``endpoint_url`` and
    ``region`` select the service (AWS or MinIO). Credentials are optional
    because a deployed client usually gets them from its environment, a
    keyring or a KMS-injected provider chain; when given they stay secret.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    bucket: str = Field(min_length=1, max_length=255)
    prefix: str = ""
    region: str | None = Field(default=None, max_length=64)
    endpoint_url: AbsoluteUrl | None = None
    #: ``path`` is what most S3-compatible gateways (MinIO, NAS appliances,
    #: OpenStack Swift S3) need; ``auto`` lets boto3 decide.
    addressing_style: Literal["auto", "path", "virtual"] = "auto"
    access_key_id: SecretStr | None = None
    secret_access_key: SecretStr | None = None
    session_token: SecretStr | None = None
    max_bytes: int = Field(default=50 * 1024 * 1024, gt=0)

    @field_validator("bucket")
    @classmethod
    def require_bucket(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("an S3 bucket name must not be empty")
        return text

    @field_validator("prefix")
    @classmethod
    def normalize_prefix(cls, value: str) -> str:
        text = value.strip().strip("/")
        return StorageKeyRules.validate(text) if text else ""


@runtime_checkable
class S3Client(Protocol):
    """The boto3 client surface this provider uses.

    boto3 generates methods dynamically, so the protocol is deliberately
    keyword-only and loose; a fake in a test satisfies it the same way.
    """

    def put_object(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def get_object(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def delete_object(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def head_object(self, **kwargs: Any) -> Mapping[str, Any]: ...


class S3ClientFactory:
    """Build a boto3 client on first use, never at import time."""

    @classmethod
    def create(cls, settings: S3MediaSettings) -> S3Client:
        """Return a configured client or raise a typed unavailable error."""
        try:
            module = importlib.import_module("boto3")
        except ImportError:
            raise MediaUnavailableError(
                "the s3 media provider needs the optional 'boto3' package",
                provider=S3MediaStorage.provider_name,
            ) from None
        options: dict[str, Any] = {}
        if settings.endpoint_url is not None:
            options["endpoint_url"] = settings.endpoint_url
        if settings.region is not None:
            options["region_name"] = settings.region
        if settings.access_key_id is not None:
            options["aws_access_key_id"] = settings.access_key_id.get_secret_value()
        if settings.secret_access_key is not None:
            options["aws_secret_access_key"] = settings.secret_access_key.get_secret_value()
        if settings.session_token is not None:
            options["aws_session_token"] = settings.session_token.get_secret_value()
        try:
            from botocore.config import Config as BotoConfig  # type: ignore[import-untyped]
        except ImportError:  # pragma: no cover - boto3 always ships botocore
            pass
        else:
            # Gateways commonly reject botocore's default flexible checksums
            # (InvalidDigest) and need path-style addressing; v4 signing is
            # what every S3-compatible service implements.
            options["config"] = BotoConfig(
                signature_version="s3v4",
                s3={"addressing_style": settings.addressing_style},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            )
        factory = cast(Any, module).client
        try:
            return cast(S3Client, factory("s3", **options))
        except Exception as exc:
            raise MediaUnavailableError(
                f"s3 client could not be created ({type(exc).__name__})",
                provider=S3MediaStorage.provider_name,
            ) from None


class S3ErrorTranslator:
    """Turn provider exceptions into typed, sanitised media errors."""

    NOT_FOUND_CODES: ClassVar[frozenset[str]] = frozenset({"404", "NoSuchKey", "NotFound"})
    REJECTED_CODES: ClassVar[frozenset[str]] = frozenset(
        {"400", "403", "AccessDenied", "InvalidRequest", "InvalidBucketName"}
    )
    UNAVAILABLE_CODES: ClassVar[frozenset[str]] = frozenset(
        {
            "500",
            "502",
            "503",
            "504",
            "ExpiredToken",
            "InternalError",
            "InvalidAccessKeyId",
            "RequestTimeout",
            "RequestTimeoutException",
            "ServiceUnavailable",
            "SignatureDoesNotMatch",
            "SlowDown",
        }
    )
    UNAVAILABLE_TYPES: ClassVar[tuple[type[BaseException], ...]] = (
        OSError,
        TimeoutError,
        ConnectionError,
    )

    @classmethod
    def code_of(cls, error: BaseException) -> str | None:
        """Extract the provider error code without trusting its message."""
        response = getattr(error, "response", None)
        if not isinstance(response, Mapping):
            return None
        details = response.get("Error")
        if not isinstance(details, Mapping):
            return None
        code = details.get("Code")
        return str(code) if code is not None else None

    @classmethod
    def translate(cls, error: BaseException, *, key: str) -> MediaError:
        """Map one provider exception to a typed media error.

        Only the error code or the exception class name is copied into the
        message; the provider's own text is dropped, so credentials embedded
        in a client error cannot leak through us.
        """
        provider = S3MediaStorage.provider_name
        code = cls.code_of(error)
        if code in cls.NOT_FOUND_CODES:
            return MediaNotFoundError(
                f"s3 object {key!r} was not found",
                provider=provider,
                key=key,
            )
        if code in cls.REJECTED_CODES:
            return MediaRejectedError(
                f"s3 refused object {key!r} (code {code})",
                provider=provider,
                key=key,
            )
        if code is not None:
            return MediaUnavailableError(
                f"s3 could not serve object {key!r} (code {code})",
                provider=provider,
                key=key,
            )
        if isinstance(error, cls.UNAVAILABLE_TYPES):
            return MediaUnavailableError(
                f"s3 is unreachable for object {key!r} ({type(error).__name__})",
                provider=provider,
                key=key,
            )
        return MediaUnavailableError(
            f"s3 failed on object {key!r} ({type(error).__name__})",
            provider=provider,
            key=key,
        )


class S3MediaStorage:
    """Blocking S3 storage over one bucket and key prefix."""

    provider_name: ClassVar[str] = "s3"

    def __init__(
        self,
        settings: S3MediaSettings,
        *,
        client: S3Client | None = None,
    ) -> None:
        self._settings = settings
        self._client = client

    def __repr__(self) -> str:
        return (
            f"S3MediaStorage(bucket={self._settings.bucket!r}, "
            f"prefix={self._settings.prefix!r})"
        )

    @property
    def settings(self) -> S3MediaSettings:
        """The typed configuration this provider was built from."""
        return self._settings

    @property
    def client(self) -> S3Client:
        """The injected client, or one created lazily through boto3."""
        if self._client is None:
            self._client = S3ClientFactory.create(self._settings)
        return self._client

    def object_key(self, key: StorageKey) -> str:
        """Map a logical key to the bucket key, adding the configured prefix."""
        validated = StorageKeyRules.checked(key, provider=self.provider_name)
        prefix = self._settings.prefix
        return f"{prefix}/{validated}" if prefix else validated

    def put(
        self,
        key: StorageKey,
        data: bytes,
        *,
        content_type: str | None = None,
    ) -> StoredObject:
        """Upload one object, bounded by ``max_bytes``."""
        object_key = self.object_key(key)
        limit = self._settings.max_bytes
        if len(data) > limit:
            raise MediaTooLargeError(
                key=key,
                limit=limit,
                actual=len(data),
                provider=self.provider_name,
            )
        try:
            if content_type is None:
                self.client.put_object(
                    Bucket=self._settings.bucket,
                    Key=object_key,
                    Body=data,
                )
            else:
                self.client.put_object(
                    Bucket=self._settings.bucket,
                    Key=object_key,
                    Body=data,
                    ContentType=content_type,
                )
        except Exception as exc:
            raise S3ErrorTranslator.translate(exc, key=key) from None
        return StoredObject(
            key=key,
            size=len(data),
            etag=Sha256Rules.of(data),
            content_type=content_type,
        )

    def get(self, key: StorageKey) -> bytes:
        """Download one object as bytes."""
        object_key = self.object_key(key)
        try:
            response = self.client.get_object(
                Bucket=self._settings.bucket,
                Key=object_key,
            )
        except Exception as exc:
            raise S3ErrorTranslator.translate(exc, key=key) from None
        body = response.get("Body")
        if body is None:
            raise MediaUnavailableError(
                f"s3 returned no body for object {key!r}",
                provider=self.provider_name,
                key=key,
            )
        payload = body.read()
        if isinstance(payload, str):
            return payload.encode()
        if isinstance(payload, (bytes, bytearray, memoryview)):
            return bytes(payload)
        raise MediaUnavailableError(
            f"s3 returned an unsupported body for object {key!r}",
            provider=self.provider_name,
            key=key,
        )

    def delete(self, key: StorageKey) -> None:
        """Delete one object; S3 treats a missing key as success."""
        object_key = self.object_key(key)
        try:
            self.client.delete_object(
                Bucket=self._settings.bucket,
                Key=object_key,
            )
        except Exception as exc:
            raise S3ErrorTranslator.translate(exc, key=key) from None

    def head(self, key: StorageKey) -> StoredObject:
        """Return size and metadata of one object."""
        object_key = self.object_key(key)
        try:
            response = self.client.head_object(
                Bucket=self._settings.bucket,
                Key=object_key,
            )
        except Exception as exc:
            raise S3ErrorTranslator.translate(exc, key=key) from None
        size = response.get("ContentLength", 0)
        etag = response.get("ETag")
        content_type = response.get("ContentType")
        return StoredObject(
            key=key,
            size=int(size),
            etag=str(etag).strip('"') if etag else None,
            content_type=str(content_type) if content_type else None,
        )

    def exists(self, key: StorageKey) -> bool:
        """Whether the object exists; other failures still propagate."""
        try:
            self.head(key)
        except MediaNotFoundError:
            return False
        return True


class AsyncS3MediaStorage:
    """The :class:`MediaStoragePort` implementation over S3.

    boto3 is synchronous, so each call runs in a worker thread. The blocking
    logic stays in :class:`S3MediaStorage`; this class only adapts it.
    """

    provider_name: ClassVar[str] = "s3"

    def __init__(self, storage: S3MediaStorage) -> None:
        self._storage = storage

    @classmethod
    def from_settings(
        cls,
        settings: S3MediaSettings,
        *,
        client: S3Client | None = None,
    ) -> AsyncS3MediaStorage:
        """Build the async provider directly from settings."""
        return cls(S3MediaStorage(settings, client=client))

    def __repr__(self) -> str:
        return f"AsyncS3MediaStorage({self._storage!r})"

    @property
    def storage(self) -> S3MediaStorage:
        """The blocking provider this one delegates to."""
        return self._storage

    def object_key(self, key: StorageKey) -> str:
        """Map a logical key exactly as the blocking provider does."""
        return self._storage.object_key(key)

    async def put(
        self,
        key: StorageKey,
        data: bytes,
        *,
        content_type: str | None = None,
    ) -> StoredObject:
        """Upload one object without blocking the event loop."""
        return await asyncio.to_thread(
            self._storage.put,
            key,
            data,
            content_type=content_type,
        )

    async def get(self, key: StorageKey) -> bytes:
        """Download one object without blocking the event loop."""
        return await asyncio.to_thread(self._storage.get, key)

    async def delete(self, key: StorageKey) -> None:
        """Delete one object without blocking the event loop."""
        await asyncio.to_thread(self._storage.delete, key)

    async def head(self, key: StorageKey) -> StoredObject:
        """Inspect one object without blocking the event loop."""
        return await asyncio.to_thread(self._storage.head, key)

    async def exists(self, key: StorageKey) -> bool:
        """Check one object without blocking the event loop."""
        return await asyncio.to_thread(self._storage.exists, key)
