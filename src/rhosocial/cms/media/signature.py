# src/rhosocial/cms/media/signature.py
"""Content-signature checking for uploaded media.

A declared content type is caller-supplied text; the bytes are the fact. This
module recognises the few signatures the CMS can verify without a dependency
(PNG, JPEG, GIF, WebP, PDF), and treats everything else as opaque
``application/octet-stream``. A provider calls :meth:`MediaSignature.checked`
before writing, so a payload labelled as one type but shaped as another is
refused with the typed media rejection instead of being stored under a lie.
"""

from __future__ import annotations

from typing import ClassVar

from .contracts import MediaRejectedError, MimeTypeRules

__all__ = ["MediaSignature"]


class MediaSignature:
    """Magic-byte recognition and the declared-type check around it."""

    #: The honest answer when no signature matches.
    FALLBACK: ClassVar[str] = "application/octet-stream"

    #: ``(prefix, media type)`` pairs, checked in order.
    SIGNATURES: ClassVar[tuple[tuple[bytes, str], ...]] = (
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"\xff\xd8\xff", "image/jpeg"),
        (b"GIF87a", "image/gif"),
        (b"GIF89a", "image/gif"),
        (b"%PDF-", "application/pdf"),
    )

    #: WebP is a RIFF container: the marker sits at offset 8, not at the start.
    RIFF_PREFIX: ClassVar[bytes] = b"RIFF"
    RIFF_WEBP_MARKER: ClassVar[bytes] = b"WEBP"
    RIFF_WEBP_OFFSET: ClassVar[int] = 8
    WEBP_MIME: ClassVar[str] = "image/webp"

    @classmethod
    def sniff(cls, data: bytes) -> str:
        """Return the media type the bytes declare, or the fallback."""
        if (
            data.startswith(cls.RIFF_PREFIX)
            and data[cls.RIFF_WEBP_OFFSET : cls.RIFF_WEBP_OFFSET + len(cls.RIFF_WEBP_MARKER)]
            == cls.RIFF_WEBP_MARKER
        ):
            return cls.WEBP_MIME
        for prefix, media_type in cls.SIGNATURES:
            if data.startswith(prefix):
                return media_type
        return cls.FALLBACK

    @classmethod
    def checked(
        cls,
        data: bytes,
        content_type: str | None,
        *,
        provider: str | None = None,
        key: str | None = None,
    ) -> str:
        """Return the effective content type, rejecting a contradiction.

        No declared type means the sniffed one is stored. A declared generic
        type yields to a recognised signature, and an unrecognised payload
        keeps the caller's declared type: absence of evidence is not a
        mismatch. Only a *known* signature that disagrees with a *specific*
        declaration is refused.
        """
        declared: str | None = None
        if content_type is not None:
            try:
                declared = MimeTypeRules.validate(content_type)
            except ValueError as error:
                raise MediaRejectedError(
                    f"declared content type {content_type!r} is not a MIME type ({error})",
                    provider=provider,
                    key=key,
                ) from None
        detected = cls.sniff(data)
        if declared is None:
            return detected
        if declared == cls.FALLBACK:
            return detected
        if detected == cls.FALLBACK:
            return declared
        if declared != detected:
            raise MediaRejectedError(
                f"declared content type {declared!r} does not match the uploaded "
                f"bytes, which are {detected!r}",
                provider=provider,
                key=key,
            )
        return detected
