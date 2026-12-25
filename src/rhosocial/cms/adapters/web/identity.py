# src/rhosocial/cms/adapters/web/identity.py
"""Browser identity for the two identity systems, through their own mechanisms.

Neither class verifies a credential itself:

* ``local`` verifies the HMAC-signed session cookie with the identity library's
  :class:`~rhosocial.user.identity.session.AsyncLocalSessionVerifier` (through
  the CMS resolver); the cookie has no server-side CSRF digest, so the page's
  CSRF token is the double-submit cookie the login surface issues;
* ``agentplane`` reads the access-token cookie the identity app already set and
  verifies it with the same Keycloak/JWKS resolver the MCP transport uses.

The standalone system never reads the Keycloak access cookie, and agentplane
never reads the standalone session cookie: each deployment carries exactly the
cookie its selected system issues.
"""

from __future__ import annotations

from collections.abc import Mapping

from ..identity.agentplane import AgentplaneIdentityResolver
from ..identity.base import Principal
from ..identity.local import LocalIdentityResolver
from .base import BrowserIdentity

__all__ = ["AgentplaneBrowserIdentity", "LocalBrowserIdentity"]


class LocalBrowserIdentity:
    """The standalone signed session cookie plus the double-submit token.

    Both cookie names are deployment values and are injected: the session
    cookie because the identity library writes it on every mounted surface,
    the CSRF cookie because this deployment's pages must agree with the login
    surface that issues it. The session cookie is host-only (the login surface
    is mounted on this origin), so no access cookie is involved.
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
        session = await self._identity.resolve_session(cookies)
        if session is None:
            return None
        return BrowserIdentity(
            principal=Principal(subject=session.subject),
            csrf_token=(cookies.get(self._csrf_cookie) or "").strip() or None,
            # The standalone cookie carries the session epoch, not a server-side
            # CSRF digest; the double submit is the whole binding, exactly as
            # the login surface's own check is.
            csrf_digest=None,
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
