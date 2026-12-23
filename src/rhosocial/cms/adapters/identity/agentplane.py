# src/rhosocial/cms/adapters/identity/agentplane.py
"""The ``agentplane`` identity system: Keycloak JWTs.

Verification is the agentplane security kernel's job -- signature, issuer,
audience and expiry against cached JWKS keys, with no request-path round trip to
Keycloak. This adapter only projects the verified principal into the CMS shape;
it never parses a JWT itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, Protocol

from ...settings import OAuthSettings
from .base import Credentials, Principal

__all__ = ["AgentplaneIdentityResolver", "TokenVerifier", "VerifiedToken"]


class VerifiedToken(Protocol):
    """The half of agentplane's ``Principal`` this adapter reads.

    ``kind`` and ``effective_subject`` are part of the framework's principal
    since service credentials were distinguished from users; an older verifier
    may lack them, so the projection reads them defensively.
    """

    subject: str
    scopes: frozenset[str]
    client_id: str
    kind: str

    @property
    def effective_subject(self) -> str: ...


class TokenVerifier(Protocol):
    """A verifier shaped like agentplane's ``JwtTokenVerifier``."""

    async def verify(self, token: str) -> VerifiedToken | None: ...


class AgentplaneIdentityResolver:
    """Resolve Keycloak bearer tokens through the security kernel."""

    def __init__(self, verifier: TokenVerifier) -> None:
        self._verifier = verifier

    @property
    def verifier(self) -> TokenVerifier:
        """The security-kernel verifier this adapter projects from.

        Exposed so the MCP transport can reuse the one JWKS-backed verifier
        instead of building a second cache for the same keys.
        """
        return self._verifier

    @classmethod
    def from_oauth(cls, oauth: OAuthSettings) -> AgentplaneIdentityResolver:
        """Build the resolver around agentplane's real JWKS verifier.

        Imported lazily: ``JwtTokenVerifier`` and ``AsyncJwksCache`` live behind
        agentplane's ``[mcp]`` extra (PyJWT + the MCP SDK), which the CMS domain
        core does not need. A deployment that selects the agentplane identity
        system installs that extra.
        """
        from rhosocial.agentplane.security import (
            AsyncJwksCache,
            JwtTokenVerifier,
            OAuthConfig,
        )

        config = OAuthConfig(
            issuer=oauth.issuer,
            jwks_uri=oauth.jwks_uri,
            audience=(oauth.audience,) if oauth.audience else (),
        )
        cache = AsyncJwksCache(config.jwks_uri)
        return cls(
            JwtTokenVerifier(
                cache,
                issuer=config.issuer,
                resource=oauth.resource,
                audience=config.audience or None,
            )
        )

    async def resolve_bearer(self, token: str) -> Principal | None:
        raw = (token or "").strip()
        if not raw:
            return None
        try:
            verified = await self._verifier.verify(raw)
        except Exception:  # noqa: BLE001 - a refused token is a 401, not a crash
            return None
        if verified is None:
            return None
        # A service credential is keyed by the client that acts, not by the
        # service-account user its ``sub`` names. ``effective_subject`` is the
        # framework's projection; the client id is the fallback for an older
        # principal shape. A user credential keeps ``subject`` unchanged.
        raw_kind = getattr(verified, "kind", "user")
        kind: Literal["user", "service"] = "service" if raw_kind == "service" else "user"
        subject = str(verified.subject)
        if kind == "service":
            subject = str(
                getattr(verified, "effective_subject", None)
                or getattr(verified, "client_id", None)
                or subject
            )
        claims = dict(getattr(verified, "claims", {}) or {})
        raw_groups = claims.get("groups", ())
        if isinstance(raw_groups, str):
            raw_groups = (raw_groups,)
        # The token's own name claims, in decreasing specificity; the subject
        # (an opaque UUID) is never a display name.
        raw_name = (
            claims.get("name")
            or claims.get("preferred_username")
            or claims.get("email")
        )
        return Principal(
            subject=subject,
            scopes=frozenset(verified.scopes),
            display_name=str(raw_name) if raw_name else None,
            kind=kind,
            groups=frozenset(str(group) for group in raw_groups),
        )

    async def resolve_request(
        self, cookies: Mapping[str, str], headers: Mapping[str, str]
    ) -> Principal | None:
        """Only a bearer header counts; agentplane has no session cookie."""
        bearer = Credentials.bearer(headers)
        if bearer is None:
            return None
        return await self.resolve_bearer(bearer)
