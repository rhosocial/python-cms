# tests/test_media.py
"""Media contracts, providers and registry, exercised with tmp_path and fakes.

No network, no boto3 and no database: the S3 provider receives an in-memory
client, delivery signers are plain callables, and local storage writes below
``tmp_path``. Each test states one behaviour the design requires (section 3.4
of the knowledge-platform design): a local round trip, mixed providers in one
article reference set, signed and unsigned delivery, graceful degradation when
S3 is unavailable, rejection of traversal and oversize payloads, and absence
of credentials from reprs and errors.
"""

from __future__ import annotations

import hashlib
import io
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
from uuid import UUID

import pytest
from pydantic import SecretStr, ValidationError

from rhosocial.cms.media import (
    AssetLocation,
    AsyncLocalMediaStorage,
    AsyncS3MediaStorage,
    CdnDelivery,
    ExternalAssetRef,
    LocalDelivery,
    LocalMediaSettings,
    LocalMediaStorage,
    MediaAsset,
    MediaKeyLayout,
    MediaKind,
    MediaNotFoundError,
    MediaProvider,
    MediaRegistry,
    MediaRejectedError,
    MediaTooLargeError,
    MediaUnavailableError,
    MediaUploadPolicy,
    ReplicaState,
    S3MediaSettings,
    S3MediaStorage,
    StoreOutcome,
)

PNG_MIME = "image/png"
BINARY_MIME = "application/octet-stream"

#: Minimal payloads with a real leading signature for each recognised type.
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"payload"
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"payload"
GIF_BYTES = b"GIF89a" + b"payload"
WEBP_BYTES = b"RIFF" + (12).to_bytes(4, "little") + b"WEBP" + b"payload"
PDF_BYTES = b"%PDF-1.7\n" + b"payload"


class FakeS3Error(Exception):
    """A boto3-shaped client error carrying only a response code."""

    def __init__(self, code: str) -> None:
        self.response: dict[str, Any] = {"Error": {"Code": code}}
        super().__init__(f"fake s3 error {code}")


class FakeS3Client:
    """In-memory stand-in for the boto3 S3 client surface."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}
        self.calls: list[str] = []
        self.unavailable = False
        self.failure: BaseException | None = None

    def check(self) -> None:
        """Raise the configured failure, if any."""
        if self.failure is not None:
            raise self.failure
        if self.unavailable:
            raise FakeS3Error("EndpointConnectionError")

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("put")
        self.check()
        key = str(kwargs["Key"])
        body = kwargs["Body"]
        assert isinstance(body, bytes)
        self.objects[key] = body
        content_type = kwargs.get("ContentType")
        if isinstance(content_type, str):
            self.content_types[key] = content_type
        return {"ETag": '"' + hashlib.sha256(body).hexdigest() + '"'}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("get")
        self.check()
        key = str(kwargs["Key"])
        if key not in self.objects:
            raise FakeS3Error("NoSuchKey")
        payload = self.objects[key]
        return {
            "Body": io.BytesIO(payload),
            "ContentLength": len(payload),
            "ContentType": self.content_types.get(key),
        }

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("head")
        self.check()
        key = str(kwargs["Key"])
        if key not in self.objects:
            raise FakeS3Error("NoSuchKey")
        payload = self.objects[key]
        return {
            "ContentLength": len(payload),
            "ETag": '"' + hashlib.sha256(payload).hexdigest() + '"',
            "ContentType": self.content_types.get(key),
        }

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("delete")
        self.check()
        self.objects.pop(str(kwargs["Key"]), None)
        return {}


class FakeSigner:
    """Deterministic CloudFront-style signer that records its inputs."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def __call__(self, url: str, expires_in: int) -> str:
        self.calls.append((url, expires_in))
        return f"{url}?Signature=fake&Expires={expires_in}"


class MediaSamples:
    """Deterministic locations, assets and registry wiring."""

    KEY = "2026/12/0123456789abcdef-cover.png"
    DATA = b"\x89PNG\r\n\x1a\n fake png"
    SHA = hashlib.sha256(DATA).hexdigest()
    ASSET = UUID("018f4a1e-0000-7000-8000-000000000301")

    @staticmethod
    def location(
        provider: str = "local",
        *,
        key: str | None = None,
        url_base: str | None = None,
        is_primary: bool = True,
    ) -> AssetLocation:
        return AssetLocation(
            provider=provider,
            key=key if key is not None else MediaSamples.KEY,
            url_base=url_base,
            is_primary=is_primary,
        )

    @staticmethod
    def asset(
        *locations: AssetLocation,
        asset_id: UUID | None = None,
        data: bytes | None = None,
    ) -> MediaAsset:
        payload = data if data is not None else MediaSamples.DATA
        return MediaAsset(
            id=asset_id if asset_id is not None else MediaSamples.ASSET,
            kind=MediaKind.IMAGE,
            mime=PNG_MIME,
            bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
            width=640,
            height=480,
            alt="A cover image",
            locations=locations,
        )


class RegistryParts(NamedTuple):
    """Everything a registry test needs to assert on each provider."""

    registry: MediaRegistry
    s3_client: FakeS3Client
    local_storage: AsyncLocalMediaStorage
    local_delivery: LocalDelivery
    cdn_delivery: CdnDelivery


class RegistrySamples:
    """Build a registry with local as primary and S3 as replica."""

    @staticmethod
    def build(tmp_path: Path) -> RegistryParts:
        settings = LocalMediaSettings(
            root=tmp_path / "media",
            base_url="https://cms.test/media",
        )
        local_storage = AsyncLocalMediaStorage.from_settings(settings)
        local_delivery = LocalDelivery(settings.base_url)
        s3_client = FakeS3Client()
        s3_storage = AsyncS3MediaStorage.from_settings(
            S3MediaSettings(bucket="media-bucket", prefix="cms"),
            client=s3_client,
        )
        cdn_delivery = CdnDelivery("https://cdn.test/assets")
        registry = MediaRegistry(
            (
                MediaProvider("local", local_storage, local_delivery),
                MediaProvider("s3", s3_storage, cdn_delivery),
            ),
            MediaUploadPolicy(default_provider="local", replica_providers=("s3",)),
        )
        return RegistryParts(
            registry=registry,
            s3_client=s3_client,
            local_storage=local_storage,
            local_delivery=local_delivery,
            cdn_delivery=cdn_delivery,
        )


# --- contracts -----------------------------------------------------------


def test_key_layout_is_content_addressed_and_slugged() -> None:
    key = MediaKeyLayout.build(
        sha256="AB" * 32,
        slug="Hello, Wörld!",
        extension=".PNG",
        created_at=datetime(2026, 12, 21, 23, 30, tzinfo=UTC),
    )
    assert key == "2026/12/abababababababab-hello-world.png"


def test_key_layout_treats_naive_time_as_utc() -> None:
    aware = MediaKeyLayout.build(
        sha256="0" * 64,
        slug="cover",
        extension="png",
        created_at=datetime(2026, 12, 21, 12, tzinfo=UTC),
    )
    naive = MediaKeyLayout.build(
        sha256="0" * 64,
        slug="cover",
        extension="png",
        created_at=datetime(2026, 12, 21, 12),
    )
    assert aware == naive


@pytest.mark.parametrize(
    "key",
    [
        "../escape.png",
        "a/../../escape.png",
        "/absolute.png",
        "C:\\escape.png",
        "a\\b.png",
        "a/./b.png",
        "a//b.png",
        "",
    ],
)
def test_asset_location_rejects_unsafe_keys(key: str) -> None:
    with pytest.raises(ValidationError):
        MediaSamples.location(key=key)


def test_asset_requires_exactly_one_primary_location() -> None:
    with pytest.raises(ValidationError):
        MediaSamples.asset(
            MediaSamples.location("local"),
            MediaSamples.location("s3"),
        )
    with pytest.raises(ValidationError):
        MediaSamples.asset(MediaSamples.location("local", is_primary=False))
    assert MediaSamples.asset().locations == ()


def test_external_asset_ref_requires_an_absolute_url() -> None:
    reference = ExternalAssetRef(url="https://video.test/talk.mp4", kind=MediaKind.VIDEO)
    assert reference.kind is MediaKind.VIDEO
    with pytest.raises(ValidationError):
        ExternalAssetRef(url="/relative.mp4", kind=MediaKind.VIDEO)


# --- local provider ------------------------------------------------------


def test_local_round_trip(tmp_path: Path) -> None:
    settings = LocalMediaSettings(
        root=tmp_path / "media",
        base_url="https://example.test/media/",
    )
    storage = LocalMediaStorage(settings)
    data = b"hello media"
    key = storage.key_for(
        data,
        slug="Hello World",
        extension="txt",
        created_at=datetime(2026, 12, 21, tzinfo=UTC),
    )
    digest = hashlib.sha256(data).hexdigest()
    assert key == f"2026/12/{digest[:16]}-hello-world.txt"
    assert settings.base_url == "https://example.test/media"

    stored = storage.put(key, data, content_type="text/plain")
    assert stored.size == len(data)
    assert stored.content_type == "text/plain"
    assert storage.get(key) == data
    assert storage.head(key).size == len(data)
    assert storage.exists(key)
    assert storage.path_for(key).is_file()

    storage.delete(key)
    assert not storage.exists(key)


def test_local_write_is_atomic_and_leaves_no_temp_files(tmp_path: Path) -> None:
    storage = LocalMediaStorage(LocalMediaSettings(root=tmp_path / "media", base_url="/media"))
    key = "2026/12/aaaaaaaaaaaaaaaa-cover.png"
    storage.put(key, b"old")
    storage.put(key, b"new")
    assert storage.get(key) == b"new"
    leftovers = list((tmp_path / "media").rglob(".media-*"))
    assert leftovers == []


async def test_async_local_round_trip(tmp_path: Path) -> None:
    storage = AsyncLocalMediaStorage.from_settings(
        LocalMediaSettings(root=tmp_path / "media", base_url="/media")
    )
    key = "2026/12/aaaaaaaaaaaaaaaa-cover.png"
    await storage.put(key, b"png", content_type=PNG_MIME)
    assert await storage.get(key) == b"png"
    assert (await storage.head(key)).size == 3
    assert await storage.exists(key)
    await storage.delete(key)
    assert not await storage.exists(key)


def test_local_rejects_path_traversal(tmp_path: Path) -> None:
    root = tmp_path / "media"
    storage = LocalMediaStorage(LocalMediaSettings(root=root, base_url="/media"))
    for key in ("../escape.png", "a/../../escape.png", "/absolute.png", "C:\\escape.png"):
        with pytest.raises(MediaRejectedError):
            storage.put(key, b"x")
    assert not (tmp_path / "escape.png").exists()
    assert not (root / "escape.png").exists()


def test_local_rejects_oversized_payload(tmp_path: Path) -> None:
    storage = LocalMediaStorage(
        LocalMediaSettings(root=tmp_path / "media", base_url="/media", max_bytes=4)
    )
    with pytest.raises(MediaTooLargeError):
        storage.put("2026/12/aaaaaaaaaaaaaaaa-big.bin", b"12345")
    assert not storage.exists("2026/12/aaaaaaaaaaaaaaaa-big.bin")


def test_local_missing_object_is_typed(tmp_path: Path) -> None:
    storage = LocalMediaStorage(LocalMediaSettings(root=tmp_path / "media", base_url="/media"))
    key = "2026/12/aaaaaaaaaaaaaaaa-missing.png"
    with pytest.raises(MediaNotFoundError):
        storage.get(key)
    with pytest.raises(MediaNotFoundError):
        storage.head(key)
    assert storage.exists(key) is False
    storage.delete(key)


@pytest.mark.parametrize(
    ("data", "content_type"),
    [
        (PNG_BYTES, "image/png"),
        (JPEG_BYTES, "image/jpeg"),
        (GIF_BYTES, "image/gif"),
        (WEBP_BYTES, "image/webp"),
        (PDF_BYTES, "application/pdf"),
    ],
)
def test_local_accepts_a_matching_content_signature(
    tmp_path: Path,
    data: bytes,
    content_type: str,
) -> None:
    storage = LocalMediaStorage(LocalMediaSettings(root=tmp_path / "media", base_url="/media"))
    stored = storage.put(
        "2026/12/aaaaaaaaaaaaaaaa-asset.bin",
        data,
        content_type=content_type,
    )
    assert stored.content_type == content_type


def test_local_rejects_a_mismatched_declared_type(tmp_path: Path) -> None:
    storage = LocalMediaStorage(LocalMediaSettings(root=tmp_path / "media", base_url="/media"))
    key = "2026/12/aaaaaaaaaaaaaaaa-fake.pdf"
    with pytest.raises(MediaRejectedError):
        storage.put(key, PNG_BYTES, content_type="application/pdf")
    assert not storage.exists(key)


def test_local_sniffs_the_type_when_none_is_declared(tmp_path: Path) -> None:
    storage = LocalMediaStorage(LocalMediaSettings(root=tmp_path / "media", base_url="/media"))
    assert storage.put("2026/12/aaaaaaaaaaaaaaaa-image.bin", PNG_BYTES).content_type == PNG_MIME
    assert (
        storage.put("2026/12/bbbbbbbbbbbbbbbb-text.bin", b"plain text").content_type == BINARY_MIME
    )


async def test_local_delivery_uses_public_base_and_location_override() -> None:
    delivery = LocalDelivery("https://example.test/media/")
    location = MediaSamples.location("local")
    expected = f"https://example.test/media/{MediaSamples.KEY}"
    assert await delivery.url(location) == expected
    assert await delivery.url(location, expires_in=60) == expected
    override = MediaSamples.location("local", url_base="https://other.test/files")
    assert await delivery.url(override) == f"https://other.test/files/{MediaSamples.KEY}"


# --- S3 provider ---------------------------------------------------------


def test_s3_round_trip_with_injected_client() -> None:
    client = FakeS3Client()
    storage = S3MediaStorage(
        S3MediaSettings(bucket="media-bucket", prefix="cms/media"),
        client=client,
    )
    key = "2026/12/aaaaaaaaaaaaaaaa-cover.png"
    storage.put(key, b"png-bytes", content_type=PNG_MIME)
    assert client.objects[f"cms/media/{key}"] == b"png-bytes"
    assert client.content_types[f"cms/media/{key}"] == PNG_MIME
    assert storage.get(key) == b"png-bytes"
    head = storage.head(key)
    assert head.size == len(b"png-bytes")
    assert head.content_type == PNG_MIME
    assert storage.exists(key)
    storage.delete(key)
    assert not storage.exists(key)


async def test_async_s3_round_trip_with_injected_client() -> None:
    client = FakeS3Client()
    storage = AsyncS3MediaStorage.from_settings(
        S3MediaSettings(bucket="media-bucket", prefix="cms"),
        client=client,
    )
    key = "2026/12/aaaaaaaaaaaaaaaa-cover.png"
    await storage.put(key, b"png-bytes")
    assert await storage.get(key) == b"png-bytes"
    assert await storage.exists(key)
    await storage.delete(key)
    assert not await storage.exists(key)


def test_s3_missing_object_is_not_found() -> None:
    storage = S3MediaStorage(S3MediaSettings(bucket="media-bucket"), client=FakeS3Client())
    with pytest.raises(MediaNotFoundError):
        storage.get("2026/12/aaaaaaaaaaaaaaaa-missing.png")
    assert storage.exists("2026/12/aaaaaaaaaaaaaaaa-missing.png") is False


def test_s3_unavailable_is_typed() -> None:
    client = FakeS3Client()
    client.unavailable = True
    storage = S3MediaStorage(S3MediaSettings(bucket="media-bucket"), client=client)
    with pytest.raises(MediaUnavailableError) as caught:
        storage.put("2026/12/aaaaaaaaaaaaaaaa-cover.png", b"x")
    assert "EndpointConnectionError" in str(caught.value)


def test_s3_rejects_oversized_payload() -> None:
    storage = S3MediaStorage(
        S3MediaSettings(bucket="media-bucket", max_bytes=2),
        client=FakeS3Client(),
    )
    with pytest.raises(MediaTooLargeError):
        storage.put("2026/12/aaaaaaaaaaaaaaaa-big.bin", b"123")


def test_s3_rejects_a_mismatched_declared_type() -> None:
    client = FakeS3Client()
    storage = S3MediaStorage(S3MediaSettings(bucket="media-bucket"), client=client)
    with pytest.raises(MediaRejectedError):
        storage.put(
            "2026/12/aaaaaaaaaaaaaaaa-fake.pdf",
            PNG_BYTES,
            content_type="application/pdf",
        )
    assert client.objects == {}


def test_s3_credentials_never_appear_in_repr_or_errors() -> None:
    secret = "super-secret-key-material"
    access_key = "AKIAFAKEACCESSKEY"
    session_token = "session-token-material"
    settings = S3MediaSettings(
        bucket="media-bucket",
        access_key_id=SecretStr(access_key),
        secret_access_key=SecretStr(secret),
        session_token=SecretStr(session_token),
    )
    client = FakeS3Client()
    storage = S3MediaStorage(settings, client=client)
    wrapped = AsyncS3MediaStorage(storage)
    rendered = " ".join(
        (
            repr(settings),
            str(settings),
            repr(storage),
            repr(wrapped),
            repr(settings.model_dump(mode="json")),
        )
    )
    assert secret not in rendered
    assert access_key not in rendered
    assert session_token not in rendered

    client.failure = RuntimeError(f"provider said {secret}")
    with pytest.raises(MediaUnavailableError) as caught:
        storage.put("2026/12/aaaaaaaaaaaaaaaa-cover.png", b"x")
    assert secret not in str(caught.value)


# --- CDN delivery --------------------------------------------------------


async def test_cdn_public_delivery() -> None:
    delivery = CdnDelivery("https://cdn.example.test/assets/")
    location = MediaSamples.location("cdn")
    assert await delivery.url(location) == f"https://cdn.example.test/assets/{MediaSamples.KEY}"


async def test_cdn_signed_delivery() -> None:
    signer = FakeSigner()
    delivery = CdnDelivery(
        "https://cdn.example.test/assets",
        signer=signer,
        default_expires_in=120,
    )
    location = MediaSamples.location("cdn")
    unsigned = f"https://cdn.example.test/assets/{MediaSamples.KEY}"

    assert await delivery.url(location) == f"{unsigned}?Signature=fake&Expires=120"
    assert signer.calls == [(unsigned, 120)]

    assert await delivery.url(location, expires_in=30) == f"{unsigned}?Signature=fake&Expires=30"
    assert signer.calls[-1] == (unsigned, 30)


async def test_cdn_rejects_non_positive_expiry() -> None:
    delivery = CdnDelivery("https://cdn.example.test/assets", signer=FakeSigner())
    with pytest.raises(MediaRejectedError):
        await delivery.url(MediaSamples.location("cdn"), expires_in=0)


# --- registry ------------------------------------------------------------


async def test_registry_mixes_providers_in_one_article_reference_set(
    tmp_path: Path,
) -> None:
    parts = RegistrySamples.build(tmp_path)
    local_key = "2026/12/aaaaaaaaaaaaaaaa-local.png"
    s3_key = "2026/12/bbbbbbbbbbbbbbbb-s3.png"
    await parts.local_storage.put(local_key, b"local-bytes", content_type=PNG_MIME)
    parts.s3_client.objects[f"cms/{s3_key}"] = b"s3-bytes"

    local_asset = MediaSamples.asset(
        MediaSamples.location("local", key=local_key),
        asset_id=UUID("018f4a1e-0000-7000-8000-000000000401"),
    )
    s3_asset = MediaSamples.asset(
        MediaSamples.location("s3", key=s3_key),
        asset_id=UUID("018f4a1e-0000-7000-8000-000000000402"),
    )
    external = ExternalAssetRef(url="https://video.test/talk.mp4", kind=MediaKind.VIDEO)

    assert await parts.registry.url_for_asset(local_asset) == (
        f"https://cms.test/media/{local_key}"
    )
    assert await parts.registry.url_for_asset(s3_asset) == (f"https://cdn.test/assets/cms/{s3_key}")
    assert (await parts.registry.load(local_asset)).data == b"local-bytes"
    assert (await parts.registry.load(s3_asset)).data == b"s3-bytes"
    assert external.url == "https://video.test/talk.mp4"
    assert parts.registry.storage_for(local_asset.locations[0]) is parts.local_storage


async def test_registry_store_replicates_to_all_enabled_providers(tmp_path: Path) -> None:
    parts = RegistrySamples.build(tmp_path)
    key = "2026/12/cccccccccccccccc-shared.bin"
    outcome = await parts.registry.store(key, b"shared", content_type=BINARY_MIME)
    assert outcome.primary.provider == "local"
    assert outcome.primary.is_primary
    assert outcome.pending_providers == ()
    assert outcome.locations[1].provider == "s3"
    assert outcome.replicas[0].state is ReplicaState.REPLICATED
    assert (parts.local_storage.storage.root / key).read_bytes() == b"shared"
    assert parts.s3_client.objects[f"cms/{key}"] == b"shared"


async def test_unavailable_s3_degrades_without_losing_local_data(tmp_path: Path) -> None:
    parts = RegistrySamples.build(tmp_path)
    parts.s3_client.unavailable = True
    key = "2026/12/dddddddddddddddd-local.bin"

    outcome = await parts.registry.store(key, b"local-first")
    assert outcome.pending_providers == ("s3",)
    assert parts.registry.is_available("s3") is False
    assert (parts.local_storage.storage.root / key).read_bytes() == b"local-first"

    asset = MediaSamples.asset(outcome.primary, data=b"local-first")
    loaded = await parts.registry.load(asset)
    assert loaded.data == b"local-first"
    assert await parts.registry.url_for_asset(asset) == f"https://cms.test/media/{key}"

    calls_before = len(parts.s3_client.calls)
    second = await parts.registry.store("2026/12/eeeeeeeeeeeeeeee-local.bin", b"still-local")
    assert second.pending_providers == ("s3",)
    assert len(parts.s3_client.calls) == calls_before

    parts.registry.mark_available("s3")
    assert parts.registry.is_available("s3") is True


async def test_registry_load_falls_back_from_unavailable_primary(tmp_path: Path) -> None:
    parts = RegistrySamples.build(tmp_path)
    key = "2026/12/ffffffffffffffff-replica.png"
    await parts.local_storage.put(key, b"replica-bytes")
    parts.s3_client.unavailable = True
    asset = MediaSamples.asset(
        MediaSamples.location("s3", key=key),
        MediaSamples.location("local", key=key, is_primary=False),
    )

    loaded = await parts.registry.load(asset)
    assert loaded.location.provider == "local"
    assert loaded.data == b"replica-bytes"
    assert parts.registry.is_available("s3") is False


async def test_registry_rejects_unknown_provider(tmp_path: Path) -> None:
    parts = RegistrySamples.build(tmp_path)
    with pytest.raises(MediaRejectedError):
        parts.registry.storage_for(MediaSamples.location("ghost"))


async def test_registry_delivery_falls_back_to_location_base(tmp_path: Path) -> None:
    parts = RegistrySamples.build(tmp_path)
    registry = MediaRegistry(
        (MediaProvider("archive", parts.local_storage),),
        MediaUploadPolicy(default_provider="archive"),
    )
    location = MediaSamples.location(
        "archive",
        url_base="https://archive.test/files",
    )
    assert await registry.url(location) == f"https://archive.test/files/{MediaSamples.KEY}"
    with pytest.raises(MediaUnavailableError):
        await registry.url(location, expires_in=60)


def test_registry_store_outcome_properties_are_typed() -> None:
    outcome = StoreOutcome(
        primary=MediaSamples.location("local"),
        replicas=(),
    )
    assert outcome.locations == (outcome.primary,)
    assert outcome.pending_providers == ()
    with pytest.raises(ValidationError):
        StoreOutcome(primary=MediaSamples.location("local", is_primary=False))


def test_object_key_mapping_is_on_every_storage_contract(tmp_path: Path) -> None:
    local = AsyncLocalMediaStorage.from_settings(
        LocalMediaSettings(root=tmp_path / "media", base_url="/media")
    )
    s3 = AsyncS3MediaStorage.from_settings(
        S3MediaSettings(bucket="media-bucket", prefix="cms/media"),
        client=FakeS3Client(),
    )
    key = MediaSamples.KEY
    assert local.object_key(key) == key
    assert s3.object_key(key) == f"cms/media/{key}"


async def test_registry_delivery_url_includes_the_storage_prefix(tmp_path: Path) -> None:
    parts = RegistrySamples.build(tmp_path)
    location = MediaSamples.location("s3")
    assert await parts.registry.url(location) == (f"https://cdn.test/assets/cms/{MediaSamples.KEY}")


async def test_registry_local_delivery_url_is_unchanged(tmp_path: Path) -> None:
    parts = RegistrySamples.build(tmp_path)
    location = MediaSamples.location("local")
    assert await parts.registry.url(location) == f"https://cms.test/media/{MediaSamples.KEY}"


async def test_registry_unavailable_provider_still_delivers_a_url(tmp_path: Path) -> None:
    parts = RegistrySamples.build(tmp_path)
    parts.registry.mark_unavailable("s3", "endpoint unreachable")
    location = MediaSamples.location("s3")
    assert await parts.registry.url(location) == f"https://cdn.test/assets/{MediaSamples.KEY}"
