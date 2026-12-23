# src/rhosocial/cms/media/registry.py
"""Named media providers enabled side by side, with graceful degradation.

A registry holds every provider the deployment enabled (for example
``local`` and ``s3``), the policy that picks the default for new uploads, and
the availability of each optional provider. Reading an asset always follows
the asset's own recorded locations, never the current default: an asset
uploaded to S3 yesterday stays readable from S3 after the default moves.

``local`` is the intrinsic provider. When ``s3`` or ``cdn`` is missing, local
reads and writes keep working; a replica that could not be written is
reported as pending so the caller can replay it later.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from .contracts import (
    AssetLocation,
    MediaAsset,
    MediaDeliveryPort,
    MediaError,
    MediaNotFoundError,
    MediaRejectedError,
    MediaStoragePort,
    MediaUnavailableError,
    MediaUrl,
    ProviderName,
    ProviderNameRules,
    StorageKey,
)


class MediaProvider:
    """One named provider pair: storage plus optional delivery."""

    __slots__ = ("delivery", "name", "storage")

    def __init__(
        self,
        name: str,
        storage: MediaStoragePort,
        delivery: MediaDeliveryPort | None = None,
    ) -> None:
        self.name = ProviderNameRules.validate(name)
        self.storage = storage
        self.delivery = delivery

    def __repr__(self) -> str:
        return f"MediaProvider(name={self.name!r}, storage={type(self.storage).__name__})"


class MediaUploadPolicy:
    """Which provider receives a new upload, and which get replicas."""

    __slots__ = ("_default_provider", "_replica_providers")

    def __init__(
        self,
        default_provider: str,
        replica_providers: Iterable[str] = (),
    ) -> None:
        default = ProviderNameRules.validate(default_provider)
        replicas: list[str] = []
        for name in replica_providers:
            replica = ProviderNameRules.validate(name)
            if replica == default:
                raise MediaRejectedError("the default provider cannot also be a replica")
            if replica in replicas:
                raise MediaRejectedError(f"duplicate replica provider {replica!r}")
            replicas.append(replica)
        self._default_provider = default
        self._replica_providers = tuple(replicas)

    def __repr__(self) -> str:
        return (
            f"MediaUploadPolicy(default_provider={self._default_provider!r}, "
            f"replica_providers={self._replica_providers!r})"
        )

    @property
    def default_provider(self) -> str:
        """Provider that receives new uploads."""
        return self._default_provider

    @property
    def replica_providers(self) -> tuple[str, ...]:
        """Providers that receive a replica after the primary write."""
        return self._replica_providers


class ReplicaState(StrEnum):
    """Outcome of one replica write."""

    REPLICATED = "replicated"
    PENDING = "pending"


class ReplicaOutcome(BaseModel):
    """What happened to one replica provider during an upload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: ProviderName
    state: ReplicaState
    location: AssetLocation | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def enforce_state(self) -> Self:
        """A replicated copy has a location; a pending one has none."""
        if self.state is ReplicaState.REPLICATED and self.location is None:
            raise ValueError("a replicated replica carries its location")
        if self.state is ReplicaState.PENDING and self.location is not None:
            raise ValueError("a pending replica has no location yet")
        return self

    @property
    def pending(self) -> bool:
        """Whether this replica still has to be replayed."""
        return self.state is ReplicaState.PENDING


class StoreOutcome(BaseModel):
    """Locations produced by one upload, including pending replicas."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    primary: AssetLocation
    replicas: tuple[ReplicaOutcome, ...] = ()

    @model_validator(mode="after")
    def enforce_primary(self) -> Self:
        """The primary location must be flagged as primary."""
        if not self.primary.is_primary:
            raise ValueError("the primary location must be marked primary")
        return self

    @property
    def locations(self) -> tuple[AssetLocation, ...]:
        """Every stored location, primary first, for a ``MediaAsset``."""
        replicas = tuple(
            replica.location for replica in self.replicas if replica.location is not None
        )
        return (self.primary, *replicas)

    @property
    def pending_providers(self) -> tuple[str, ...]:
        """Names of replica providers that still need a replay."""
        return tuple(replica.provider for replica in self.replicas if replica.pending)


class LoadedMedia(BaseModel):
    """Bytes read back from one of an asset's locations."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    location: AssetLocation
    data: bytes


class MediaRegistry:
    """Resolve provider names and degrade instead of losing local data."""

    def __init__(
        self,
        providers: Iterable[MediaProvider],
        policy: MediaUploadPolicy,
    ) -> None:
        registered: dict[str, MediaProvider] = {}
        for provider in providers:
            if provider.name in registered:
                raise MediaRejectedError(f"duplicate media provider {provider.name!r}")
            registered[provider.name] = provider
        self._providers = registered
        self._policy = policy
        self._unavailable: dict[str, str] = {}
        self.provider(policy.default_provider)
        for name in policy.replica_providers:
            self.provider(name)

    def __repr__(self) -> str:
        return (
            f"MediaRegistry(providers={tuple(self._providers)!r}, "
            f"default={self._policy.default_provider!r})"
        )

    @property
    def policy(self) -> MediaUploadPolicy:
        """The upload policy this registry enforces."""
        return self._policy

    @property
    def names(self) -> tuple[str, ...]:
        """Every registered provider name, in insertion order."""
        return tuple(self._providers)

    @property
    def available_names(self) -> tuple[str, ...]:
        """Registered providers that are not marked unavailable."""
        return tuple(name for name in self._providers if name not in self._unavailable)

    def provider(self, name: str) -> MediaProvider:
        """Return one registered provider or reject an unknown name."""
        validated = ProviderNameRules.validate(name)
        provider = self._providers.get(validated)
        if provider is None:
            raise MediaRejectedError(f"unknown media provider {validated!r}")
        return provider

    def is_available(self, name: str) -> bool:
        """Whether a provider is registered and currently usable."""
        provider = self.provider(name)
        return provider.name not in self._unavailable

    def unavailable_reason(self, name: str) -> str | None:
        """Why a provider is marked unavailable, if it is."""
        provider = self.provider(name)
        return self._unavailable.get(provider.name)

    def mark_unavailable(self, name: str, reason: str) -> None:
        """Disable an optional provider until it is marked available again."""
        provider = self.provider(name)
        text = reason.strip()
        if not text:
            raise MediaRejectedError("an unavailable provider needs a reason")
        self._unavailable[provider.name] = text

    def mark_available(self, name: str) -> None:
        """Re-enable a provider after an operator fixed it."""
        provider = self.provider(name)
        self._unavailable.pop(provider.name, None)

    def storage(self, name: str, *, key: str | None = None) -> MediaStoragePort:
        """Return a provider's storage, refusing one marked unavailable."""
        provider = self.provider(name)
        reason = self._unavailable.get(provider.name)
        if reason is not None:
            raise MediaUnavailableError(
                f"media provider {provider.name!r} is unavailable: {reason}",
                provider=provider.name,
                key=key,
            )
        return provider.storage

    def storage_for(self, location: AssetLocation) -> MediaStoragePort:
        """Resolve one asset location to the storage that holds it."""
        return self.storage(location.provider, key=location.key)

    def delivery_for(self, location: AssetLocation) -> MediaDeliveryPort:
        """Resolve one asset location to the delivery that serves it."""
        provider = self.provider(location.provider)
        if provider.delivery is None:
            raise MediaUnavailableError(
                f"media provider {provider.name!r} has no delivery",
                provider=provider.name,
                key=location.key,
            )
        return provider.delivery

    @staticmethod
    def read_order(locations: tuple[AssetLocation, ...]) -> tuple[AssetLocation, ...]:
        """Primary locations first, keeping the recorded order otherwise."""
        return tuple(sorted(locations, key=lambda location: not location.is_primary))

    async def store(
        self,
        key: StorageKey,
        data: bytes,
        *,
        content_type: str | None = None,
        provider: str | None = None,
    ) -> StoreOutcome:
        """Write to the chosen (or default) provider, then replicate.

        A failing replica never fails the upload: the primary copy is already
        durable and the replica is reported pending. A failing primary does
        fail, and an unreachable provider is marked unavailable so later
        calls skip it instead of waiting on it again.
        """
        target = (
            ProviderNameRules.validate(provider)
            if provider is not None
            else self._policy.default_provider
        )
        primary_storage = self.storage(target, key=key)
        try:
            await primary_storage.put(key, data, content_type=content_type)
        except MediaUnavailableError as error:
            self.mark_unavailable(target, error.detail)
            raise
        primary = AssetLocation(provider=target, key=key, is_primary=True)
        replicas: list[ReplicaOutcome] = []
        for name in self._policy.replica_providers:
            if name == target:
                continue
            try:
                replica_storage = self.storage(name, key=key)
            except MediaUnavailableError as error:
                replicas.append(
                    ReplicaOutcome(
                        provider=name,
                        state=ReplicaState.PENDING,
                        reason=error.detail,
                    )
                )
                continue
            try:
                await replica_storage.put(key, data, content_type=content_type)
            except MediaUnavailableError as error:
                self.mark_unavailable(name, error.detail)
                replicas.append(
                    ReplicaOutcome(
                        provider=name,
                        state=ReplicaState.PENDING,
                        reason=error.detail,
                    )
                )
            except MediaError as error:
                replicas.append(
                    ReplicaOutcome(
                        provider=name,
                        state=ReplicaState.PENDING,
                        reason=error.detail,
                    )
                )
            else:
                replicas.append(
                    ReplicaOutcome(
                        provider=name,
                        state=ReplicaState.REPLICATED,
                        location=AssetLocation(provider=name, key=key),
                    )
                )
        return StoreOutcome(primary=primary, replicas=tuple(replicas))

    async def load(self, asset: MediaAsset) -> LoadedMedia:
        """Read the first readable location of an asset.

        A location whose provider is unavailable is skipped; a location that
        answers not-found is skipped in favour of its replicas. Only when no
        location can serve the bytes is the last typed error raised.
        """
        last_error: MediaError | None = None
        for location in self.read_order(asset.locations):
            try:
                storage = self.storage_for(location)
            except MediaUnavailableError as error:
                last_error = error
                continue
            try:
                data = await storage.get(location.key)
            except MediaUnavailableError as error:
                self.mark_unavailable(location.provider, error.detail)
                last_error = error
                continue
            except MediaError as error:
                last_error = error
                continue
            return LoadedMedia(location=location, data=data)
        if last_error is not None:
            raise last_error
        raise MediaNotFoundError(f"asset {asset.id} has no stored location")

    def delivery_location(self, location: AssetLocation) -> AssetLocation:
        """Return the location with its key mapped through storage.

        Delivery addresses physical objects, so an S3 location must carry
        ``prefix/key``. The mapping is pure: when the provider is marked
        unavailable the logical key is kept, so a URL can still be produced
        without requiring the storage to answer.
        """
        provider = self.provider(location.provider)
        if provider.name in self._unavailable:
            return location
        mapped = provider.storage.object_key(location.key)
        if mapped == location.key:
            return location
        return AssetLocation(
            provider=location.provider,
            key=mapped,
            url_base=location.url_base,
            is_primary=location.is_primary,
        )

    async def url(
        self,
        location: AssetLocation,
        *,
        expires_in: int | None = None,
    ) -> str:
        """Resolve one location to a URL through its delivery provider.

        The key is first mapped by the provider's storage (an S3 prefix, for
        example). A provider without a delivery port can still be addressed
        when the location records its own ``url_base``; asking for an
        expiring URL in that case is rejected because nothing can sign it.
        """
        provider = self.provider(location.provider)
        delivery_location = self.delivery_location(location)
        if provider.delivery is not None:
            return await provider.delivery.url(delivery_location, expires_in=expires_in)
        if delivery_location.url_base is not None and expires_in is None:
            return MediaUrl.join(delivery_location.url_base, delivery_location.key)
        raise MediaUnavailableError(
            f"media provider {provider.name!r} has no delivery for {location.key!r}",
            provider=provider.name,
            key=location.key,
        )

    async def url_for_asset(
        self,
        asset: MediaAsset,
        *,
        expires_in: int | None = None,
    ) -> str:
        """Resolve an asset to the first location that can produce a URL."""
        last_error: MediaError | None = None
        for location in self.read_order(asset.locations):
            try:
                return await self.url(location, expires_in=expires_in)
            except MediaUnavailableError as error:
                last_error = error
        if last_error is not None:
            raise last_error
        raise MediaNotFoundError(f"asset {asset.id} has no stored location")
