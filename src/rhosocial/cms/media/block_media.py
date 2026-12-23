# src/rhosocial/cms/media/block_media.py
"""Addressing of the media that document blocks reference by id.

A block stores a ``media_id``, never a path or URL (project rule 6). This
class owns the one convention that turns that id into a storage key and back,
so every adapter resolves an image reference the same way:

* the id is derived from the content's SHA-256, which keeps the object
  immutable and makes a repeated upload address the same object;
* the key is ``blocks/<media_id>`` below the intrinsic ``local`` provider, so a
  reference needs no side table to be resolvable.

A full media-asset registry (metadata rows, replicas, delivery policies) is a
later slice; when it arrives it replaces the key convention, not the blocks,
which already carry only the id.
"""

from __future__ import annotations

from uuid import UUID, uuid5

from .contracts import AssetLocation, MediaError, Sha256Rules
from .registry import MediaRegistry

__all__ = ["BlockMedia"]


class BlockMedia:
    """The local-provider addressing convention for block media."""

    PROVIDER = "local"
    PREFIX = "blocks"
    #: Fixed namespace so the same bytes always map to the same media id.
    NAMESPACE = UUID("6f1d6f36-6a2f-5d0a-9d8e-2f4b8c1a7e30")

    @classmethod
    def media_id(cls, data: bytes) -> UUID:
        """The content-addressed id of one object's bytes."""
        return uuid5(cls.NAMESPACE, Sha256Rules.of(data))

    @classmethod
    def key(cls, media_id: UUID) -> str:
        """The storage key of one media id (generated, never a file name)."""
        return f"{cls.PREFIX}/{media_id}"

    @classmethod
    def location(cls, media_id: UUID) -> AssetLocation:
        """The local-provider location a block reference resolves to."""
        return AssetLocation(provider=cls.PROVIDER, key=cls.key(media_id), is_primary=True)

    @classmethod
    async def store(
        cls,
        registry: MediaRegistry,
        data: bytes,
        *,
        content_type: str | None = None,
    ) -> UUID:
        """Write the bytes to the local provider and return their media id."""
        media_id = cls.media_id(data)
        await registry.store(
            cls.key(media_id),
            data,
            content_type=content_type,
            provider=cls.PROVIDER,
        )
        return media_id

    @classmethod
    async def url(cls, registry: MediaRegistry, media_id: UUID) -> str | None:
        """The delivery URL of one media id, or ``None`` when unavailable."""
        try:
            return await registry.url(cls.location(media_id))
        except MediaError:
            return None
