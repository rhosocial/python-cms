# src/rhosocial/cms/adapters/identity/access.py
"""Adapters between the CMS identity seam and agentplane's two shapes.

Agentplane asks for identity in two different places and the shapes differ:

* the Access feature wants ``resolve(credential) -> Principal``;
* the MCP transport wants a ``CredentialSource`` with ``verify()``,
  ``verify_token()`` and ``metadata()``.

Both are protocol plumbing, so they live in the adapter layer and the layers
above keep seeing the CMS ``IdentityResolver`` only.
"""

from __future__ import annotations

from typing import Any

from rhosocial.agentplane.security.base import Principal as AgentplanePrincipal

from .base import IdentityResolver, Principal

__all__ = ["BearerAccessResolver", "LocalCredentialSource"]


class BearerAccessResolver:
    """The Access feature's resolver over any CMS identity resolver."""

    def __init__(self, identity: IdentityResolver) -> None:
        self._identity = identity

    @staticmethod
    def project(principal: Principal) -> AgentplanePrincipal:
        """Convert the CMS principal into the framework's value object."""
        return AgentplanePrincipal(
            subject=principal.subject,
            scopes=principal.scopes,
            claims={"kind": principal.kind, "groups": sorted(principal.groups)},
        )

    async def resolve(self, credential: str) -> AgentplanePrincipal | None:
        """Resolve one bearer credential, or ``None`` if it is refused."""
        principal = await self._identity.resolve_bearer(credential)
        return None if principal is None else self.project(principal)


class LocalCredentialSource:
    """The MCP transport's credential source for a custom identity resolver.

    The two selected systems hand the transport their own verifier (the library's
    ``AsyncLocalTokenVerifier`` / the JWKS-backed one); this adapter is what an
    injected resolver uses, so every credential still passes through the CMS
    seam. The standalone system issues its own credentials, so ``metadata()``
    answers ``None``: the RFC 9728 document is then a 404, which is the honest
    answer when there is no authorization server to discover.
    """

    def __init__(self, identity: IdentityResolver) -> None:
        self._identity = identity

    def metadata(self) -> None:
        """No authorization server to advertise."""
        return None

    async def verify(self, token: str) -> AgentplanePrincipal | None:
        """Resolve a bearer credential to the framework principal."""
        principal = await self._identity.resolve_bearer(token)
        return None if principal is None else BearerAccessResolver.project(principal)

    async def verify_token(self, token: str) -> Any:
        """The MCP SDK's view of :meth:`verify`."""
        from rhosocial.agentplane.security.verifier import resolve_for_sdk

        return await resolve_for_sdk(self, token)
