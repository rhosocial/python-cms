# src/rhosocial/cms/adapters/identity/local.py
"""The ``local`` identity system: the bundled user application.

Browser calls carry the ``RHOSOCIAL_SESSION`` cookie; machine calls carry an
opaque personal access token. Both are checked by the user app's own public
helpers -- the same code the identity app runs -- so revocation, expiry and a
disabled account are honoured without CMS reimplementing them. CMS never issues
SQL against those tables; the dedicated identity connection binds exactly the
models listed in :class:`LocalIdentityModels`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from rhosocial.user.app.local.auth import (
    AsyncUserAccessToken,
    AsyncUserSession,
    AuthenticatedAccessToken,
    AuthenticatedSession,
    authenticate_access_token_async,
    authenticate_session_async,
    split_scopes,
)
from rhosocial.user.app.local.profile import AsyncUserInfo
from rhosocial.user.identity.models import AsyncUser

from .base import Credentials, Principal

__all__ = ["LocalIdentityModels", "LocalIdentityResolver"]


class LocalIdentityModels:
    """The exact models the identity connection may bind -- no others."""

    @staticmethod
    def all() -> tuple[type[Any], ...]:
        return (AsyncUser, AsyncUserInfo, AsyncUserSession, AsyncUserAccessToken)


class LocalIdentityResolver:
    """Resolve sessions and opaque access tokens of the bundled user app."""

    def __init__(
        self,
        *,
        authenticate_session: Callable[
            [str], Awaitable[AuthenticatedSession | None]
        ] = authenticate_session_async,
        authenticate_token: Callable[
            [str], Awaitable[AuthenticatedAccessToken | None]
        ] = authenticate_access_token_async,
    ) -> None:
        self._authenticate_session = authenticate_session
        self._authenticate_token = authenticate_token

    async def resolve_bearer(self, token: str) -> Principal | None:
        raw = (token or "").strip()
        if not raw:
            return None
        authenticated = await self._authenticate_token(raw)
        if authenticated is None:
            return None
        return Principal(
            subject=str(authenticated.user.id),
            scopes=frozenset(split_scopes(authenticated.token.scopes)),
        )

    async def resolve_request(
        self, cookies: Mapping[str, str], headers: Mapping[str, str]
    ) -> Principal | None:
        """A session cookie wins; a bearer token is read only without one.

        Deliberately no fallback from a rejected session to a bearer token: a
        request that presents a revoked cookie must fail, not be re-answered as
        the token's owner.
        """
        authenticated = await self.resolve_session(cookies)
        if authenticated is not None:
            # The session cookie carries no scope vocabulary; RBAC expansion is
            # the authorization layer's job, not this adapter's.
            return Principal(subject=str(authenticated.user.id))
        if Credentials.session(cookies) is not None:
            return None
        bearer = Credentials.bearer(headers)
        if bearer is None:
            return None
        return await self.resolve_bearer(bearer)

    async def resolve_session(self, cookies: Mapping[str, str]) -> AuthenticatedSession | None:
        """Validate the browser session cookie through the user app's helper.

        The returned row is the identity app's own value: the Web adapter reads
        the stored CSRF digest from it and never issues SQL itself.
        """
        session = Credentials.session(cookies)
        if session is None:
            return None
        return await self._authenticate_session(session)
