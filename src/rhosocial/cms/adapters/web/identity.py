# src/rhosocial/cms/adapters/web/identity.py
"""Browser identity for the two identity systems, through their own mechanisms.

Neither class verifies a credential itself:

* ``local`` delegates to the bundled user app's session helper and reads the
  CSRF digest the identity app stored on that session;
* ``agentplane`` reads the access-token cookie the identity app already set and
  verifies it with the same Keycloak/JWKS resolver the MCP transport uses.
"""

from __future__ import annotations

from collections.abc import Mapping

from ..identity.agentplane import AgentplaneIdentityResolver
from ..identity.base import Principal
from ..identity.local import LocalIdentityResolver
from .base import BrowserIdentity

__all__ = ["AgentplaneBrowserIdentity", "LocalBrowserIdentity"]


class LocalBrowserIdentity:
    """The bundled user app's session cookie plus its CSRF binding.

    Both cookie names are deployment values and are injected: the session cookie
    because the identity application decides it, the CSRF cookie because this
    deployment's pages must agree with it.
    """

    def __init__(
        self,
        identity: LocalIdentityResolver,
        *,
        session_cookie: str,
        csrf_cookie: str,
    ) -> None:
        self._identity = identity
        self._session_cookie = session_cookie
        self._csrf_cookie = csrf_cookie

    async def authenticate(
        self,
        cookies: Mapping[str, str],
        headers: Mapping[str, str],
    ) -> BrowserIdentity | None:
        del headers  # The browser session is the only credential of this mode.
        if not (cookies.get(self._session_cookie) or "").strip():
            return None
        authenticated = await self._identity.resolve_session(cookies)
        if authenticated is None:
            return None
        return BrowserIdentity(
            principal=Principal(subject=str(authenticated.user.id)),
            csrf_token=(cookies.get(self._csrf_cookie) or "").strip() or None,
            csrf_digest=authenticated.session.csrf_hash,
        )


class AgentplaneBrowserIdentity:
    """The Keycloak access token carried by the browser's access cookie."""

    def __init__(
        self,
        identity: AgentplaneIdentityResolver,
        *,
        access_cookie: str,
        csrf_cookie: str,
    ) -> None:
        self._identity = identity
        self._access_cookie = access_cookie
        self._csrf_cookie = csrf_cookie

    async def authenticate(
        self,
        cookies: Mapping[str, str],
        headers: Mapping[str, str],
    ) -> BrowserIdentity | None:
        del headers  # A browser presents the cookie, not a bearer header.
        token = (cookies.get(self._access_cookie) or "").strip()
        if not token:
            return None
        principal = await self._identity.resolve_bearer(token)
        if principal is None:
            return None
        # agentplane's CSRF is the framework's plain double submit: the
        # identity app puts its stable token in the ``csrf_token`` cookie.
        return BrowserIdentity(
            principal=principal,
            csrf_token=(cookies.get(self._csrf_cookie) or "").strip() or None,
        )
