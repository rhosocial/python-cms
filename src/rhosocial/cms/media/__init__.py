# src/rhosocial/cms/media/__init__.py
"""Media assets, storage and delivery providers for rhosocial.cms.

The public surface is the typed value layer (:mod:`contracts`), the intrinsic
local provider, the optional S3 and CDN providers and the registry that wires
them together. See ``README.md`` in this package for configuration examples
and the optional ``boto3`` dependency.
"""

from .block_media import BlockMedia
from .cdn import CdnDelivery, UrlSigner
from .contracts import (
    AssetLocation,
    ExternalAssetRef,
    MediaAsset,
    MediaDeliveryPort,
    MediaError,
    MediaKind,
    MediaNotFoundError,
    MediaRejectedError,
    MediaStoragePort,
    MediaTooLargeError,
    MediaUnavailableError,
    MediaUrl,
    StoredObject,
)
from .local import (
    AsyncLocalMediaStorage,
    AtomicFileWriter,
    LocalDelivery,
    LocalMediaSettings,
    LocalMediaStorage,
    MediaKeyLayout,
)
from .registry import (
    LoadedMedia,
    MediaProvider,
    MediaRegistry,
    MediaUploadPolicy,
    ReplicaOutcome,
    ReplicaState,
    StoreOutcome,
)
from .s3 import (
    AsyncS3MediaStorage,
    S3Client,
    S3ClientFactory,
    S3ErrorTranslator,
    S3MediaSettings,
    S3MediaStorage,
)
from .signature import MediaSignature

__all__ = [
    "AssetLocation",
    "AsyncLocalMediaStorage",
    "AsyncS3MediaStorage",
    "AtomicFileWriter",
    "BlockMedia",
    "CdnDelivery",
    "ExternalAssetRef",
    "LoadedMedia",
    "LocalDelivery",
    "LocalMediaSettings",
    "LocalMediaStorage",
    "MediaAsset",
    "MediaDeliveryPort",
    "MediaError",
    "MediaKeyLayout",
    "MediaKind",
    "MediaNotFoundError",
    "MediaProvider",
    "MediaRejectedError",
    "MediaRegistry",
    "MediaSignature",
    "MediaStoragePort",
    "MediaTooLargeError",
    "MediaUnavailableError",
    "MediaUploadPolicy",
    "MediaUrl",
    "ReplicaOutcome",
    "ReplicaState",
    "S3Client",
    "S3ClientFactory",
    "S3ErrorTranslator",
    "S3MediaSettings",
    "S3MediaStorage",
    "StoreOutcome",
    "StoredObject",
    "UrlSigner",
]
