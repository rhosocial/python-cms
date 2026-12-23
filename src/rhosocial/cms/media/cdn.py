# src/rhosocial/cms/media/cdn.py
"""CDN delivery over a public base URL or a signing callable.

The provider only turns a stored location into a URL; it performs no network
I/O, so tests never need a server. With a signer it produces short-lived URLs
(CloudFront-style: the signer receives the unsigned URL and a TTL and returns
the signed form); without one it is a plain public CDN base.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .contracts import AssetLocation, BaseUrl, MediaRejectedError, MediaUrl


@runtime_checkable
class UrlSigner(Protocol):
    """Contract of a URL signer.

    The callable receives the fully qualified unsigned URL and a lifetime in
    seconds and returns the signed URL. It is pure from the provider's point
    of view: keys and policy stay inside the signer, never in this package.
    """

    def __call__(self, url: str, expires_in: int) -> str: ...


class CdnDelivery:
    """Deliver assets through a CDN base URL, optionally signed.

    ``asset_location.url_base`` overrides the configured base for one copy,
    which is how a per-provider CDN hostname is recorded on the location
    itself.
    """

    def __init__(
        self,
        base_url: BaseUrl,
        *,
        signer: UrlSigner | None = None,
        default_expires_in: int = 3600,
    ) -> None:
        if default_expires_in <= 0:
            raise MediaRejectedError("a CDN default expiry must be positive")
        self._base_url = base_url
        self._signer = signer
        self._default_expires_in = default_expires_in

    def __repr__(self) -> str:
        mode = "signed" if self._signer is not None else "public"
        return f"CdnDelivery(base_url={self._base_url!r}, mode={mode!r})"

    async def url(
        self,
        asset_location: AssetLocation,
        *,
        expires_in: int | None = None,
    ) -> str:
        """Return the public URL or a signed URL when a signer is configured."""
        base = asset_location.url_base if asset_location.url_base is not None else self._base_url
        unsigned = MediaUrl.join(base, asset_location.key)
        if self._signer is None:
            return unsigned
        lifetime = expires_in if expires_in is not None else self._default_expires_in
        if lifetime <= 0:
            raise MediaRejectedError(
                "a signed URL needs a positive lifetime",
                key=asset_location.key,
            )
        return self._signer(unsigned, lifetime)
