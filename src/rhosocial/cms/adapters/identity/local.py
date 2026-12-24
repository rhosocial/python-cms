# src/rhosocial/cms/adapters/identity/local.py
"""The ``local`` identity system: unavailable in the current layout.

CMS used to resolve the ``RHOSOCIAL_SESSION`` cookie and opaque personal
access tokens through the bundled user application's own helpers
(``rhosocial.user.app.local``): revocation, expiry and a disabled account were
honoured by the identity app's code rather than reimplemented here. That layout
was never merged. ``rhosocial-user`` main ships the identity library, and the
live application is ``rhosocial.user_app`` (``python-user/apps/user_app``),
which keeps browser sessions in an HMAC-signed cookie and has no server-side
session or personal-access-token models to resolve.

This module therefore imports cleanly and never touches the retired path at
module scope. The provider is loaded only when a deployment selects ``local``;
if it is absent, selection raises :class:`LocalIdentityUnavailableError`, which
names the move. The ``agentplane`` identity system is unaffected.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from importlib import import_module
from types import ModuleType
from typing import Any

from rhosocial.user.identity.models import AsyncUser

from .base import Credentials, Principal

__all__ = [
    "LocalIdentityModels",
    "LocalIdentityProvider",
    "LocalIdentityResolver",
    "LocalIdentityUnavailableError",
]

#: The retired layout and its provider module; named so the refusal explains the move.
RETIRED_LAYOUT = "rhosocial.user.app"
RETIRED_PROVIDER = f"{RETIRED_LAYOUT}.local"


class LocalIdentityUnavailableError(RuntimeError):
    """The ``local`` identity system has no provider in the current layout."""

    def __init__(self) -> None:
        super().__init__(
            f"CMS_IDENTITY_SYSTEM=local is unavailable: {RETIRED_PROVIDER} belonged "
            "to a user-application layout that was never merged. The live "
            "application ships as `rhosocial.user_app` (python-user/apps/user_app) "
            "and keeps browser sessions in an HMAC-signed cookie, so it offers no "
            "server-side session or personal-access-token models. Select "
            "CMS_IDENTITY_SYSTEM=agentplane, or pass authenticate_session and "
            "authenticate_token explicitly."
        )


class LocalIdentityProvider:
    """The retired provider's modules, imported only when ``local`` is selected."""

    PACKAGE = RETIRED_PROVIDER

    @classmethod
    def auth(cls) -> ModuleType:
        """``...local.auth`` (sessions, tokens, helpers), or the named refusal."""
        return cls.module(f"{cls.PACKAGE}.auth")

    @classmethod
    def profile(cls) -> ModuleType:
        """``...local.profile`` (the application's ``AsyncUserInfo``)."""
        return cls.module(f"{cls.PACKAGE}.profile")

    @classmethod
    def module(cls, name: str) -> ModuleType:
        """Import one provider module; a failed import names the refusal."""
        try:
            return import_module(name)
        except ModuleNotFoundError as exc:
            missing = exc.name or ""
            if missing == RETIRED_LAYOUT or missing.startswith(f"{RETIRED_LAYOUT}."):
                raise LocalIdentityUnavailableError() from exc
            raise

    @classmethod
    def authenticators(
        cls,
    ) -> tuple[
        Callable[[str], Awaitable[Any | None]],
        Callable[[str], Awaitable[Any | None]],
    ]:
        """The provider's session and token lookups."""
        auth = cls.auth()
        return (
            auth.authenticate_session_async,
            auth.authenticate_access_token_async,
        )


class LocalIdentityModels:
    """The models the identity connection may bind -- exactly these, no others."""

    @staticmethod
    def all() -> tuple[type[Any], ...]:
        """The provider's models, or :class:`LocalIdentityUnavailableError`."""
        auth = LocalIdentityProvider.auth()
        profile = LocalIdentityProvider.profile()
        return (
            AsyncUser,
            profile.AsyncUserInfo,
            auth.AsyncUserSession,
            auth.AsyncUserAccessToken,
        )


class LocalTokenScopes:
    """The normalized scope names of a stored token value.

    The retired provider's ``split_scopes`` helper went with it, so this value
    object owns the same normalization: whitespace or commas separate names and
    duplicates collapse in first-seen order.
    """

    @staticmethod
    def split(raw: str | Iterable[str] | None) -> tuple[str, ...]:
        """Scope names of a serialized or iterable value."""
        if raw is None:
            return ()
        if isinstance(raw, str):
            parts = raw.replace(",", " ").split()
        else:
            parts = [part for item in raw for part in str(item).replace(",", " ").split()]
        return tuple(dict.fromkeys(parts))


class LocalIdentityResolver:
    """Resolve sessions and opaque access tokens of the retired provider.

    Constructing it needs either both authenticators (tests and embedding) or
    an installed provider. Anything else raises
    :class:`LocalIdentityUnavailableError` instead of leaving a resolver that fails
    on every request. ``session_cookie`` is the deployment's
    ``CMS_IDENTITY_SESSION_COOKIE`` and is required: the resolver reads that name
    and never a built-in one.
    """

    def __init__(
        self,
        *,
        session_cookie: str,
        authenticate_session: Callable[[str], Awaitable[Any | None]] | None = None,
        authenticate_token: Callable[[str], Awaitable[Any | None]] | None = None,
    ) -> None:
        session = authenticate_session
        token = authenticate_token
        if session is None or token is None:
            provider_session, provider_token = LocalIdentityProvider.authenticators()
            session = session or provider_session
            token = token or provider_token
        self._session_cookie = session_cookie
        self._authenticate_session = session
        self._authenticate_token = token

    async def resolve_bearer(self, token: str) -> Principal | None:
        raw = (token or "").strip()
        if not raw:
            return None
        authenticated = await self._authenticate_token(raw)
        if authenticated is None:
            return None
        return Principal(
            subject=str(authenticated.user.id),
            scopes=frozenset(LocalTokenScopes.split(authenticated.token.scopes)),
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
        if Credentials.session(cookies, self._session_cookie) is not None:
            return None
        bearer = Credentials.bearer(headers)
        if bearer is None:
            return None
        return await self.resolve_bearer(bearer)

    async def resolve_session(self, cookies: Mapping[str, str]) -> Any | None:
        """Validate the browser session cookie through the provider's helper.

        The returned row is the provider's own value: the Web adapter reads the
        stored CSRF digest from it and never issues SQL itself.
        """
        session = Credentials.session(cookies, self._session_cookie)
        if session is None:
            return None
        return await self._authenticate_session(session)
