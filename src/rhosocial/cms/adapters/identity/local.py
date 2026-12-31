# src/rhosocial/cms/adapters/identity/local.py
"""The standalone (``local``) identity system: signed sessions and local tokens.

A CMS deployment with no authorization server still needs to know who is
calling. This adapter answers that question from the identity library that
owns the credentials:

* a **browser session** is the HMAC-signed cookie of
  :mod:`rhosocial.user.identity.session` -- ``{sub, issued_at, expires_at,
  session_epoch}`` -- re-checked against the account row on every request, so a
  password change or a deactivation revokes every outstanding cookie;
* an **MCP/REST credential** is an opaque token of
  :mod:`rhosocial.user.models.identity.token`, whose SHA-256 digest is the only stored
  form and whose expiry, revocation and account state are re-read on every call.

The login form itself is the library's mountable
:class:`rhosocial.user.identity.web.LocalLoginSurface`; :class:`LocalSignIn`
carries the deployment values (cookie names, secret, session shape, paths) that
the Web adapter hands it.

The login name is the profile's, not the account id: the library now ships the
optional profile table (:mod:`rhosocial.user.models.identity.profile`, ``user_infos``)
together with the seam that resolves its ``username`` to the ``users`` row
(:class:`rhosocial.user.identity.web.LocalProfileUsernameLookup`). The CMS
provisioning plan creates that table with the other identity tables, so the
sign-in form asks for a name a person can type, and the surface's own default
lookup is the one this adapter wires in.

The same profile carries ``status``, which makes a deployment able to refuse a
disabled account instead of only a deleted or re-keyed one: the account source
both verifiers read is built with ``status_model=AsyncUserInfo``, so a login,
a session cookie and an opaque token are all refused when the profile row
says anything but ``active``. The credential checks themselves (signature,
epoch, expiry, revocation) remain the library's own, unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from rhosocial.user.models.identity.models import AsyncUser
from rhosocial.user.models.identity.password import AsyncPasswordAuth
from rhosocial.user.models.identity.profile import AsyncUserInfo
from rhosocial.user.identity.session import (
    AsyncLocalSessionVerifier,
    AsyncSessionAccountSource,
    AsyncUserAccountSource,
    LocalSession,
)
from rhosocial.user.models.identity.token import AsyncLocalToken, AsyncLocalTokenVerifier

from ...settings import Settings
from .base import Credentials, Principal

__all__ = [
    "LocalIdentityModels",
    "LocalIdentityResolver",
    "LocalSignIn",
]


class LocalIdentityModels:
    """The models the standalone identity connection binds -- exactly these.

    ``users`` is the account anchor; ``user_infos`` the profile the sign-in
    form resolves a username on and reads the account status from;
    ``password_auths`` the credential the sign-in form checks; ``local_tokens``
    the MCP/REST credentials. They are the library's declarations (one
    definition, no CMS copy): the provisioning plan creates their tables in the
    CMS schema.
    """

    @staticmethod
    def all() -> tuple[type[Any], ...]:
        """The four async models the ``local`` identity system reads."""
        return (AsyncUser, AsyncUserInfo, AsyncPasswordAuth, AsyncLocalToken)

    @staticmethod
    def tables() -> tuple[str, ...]:
        """The table names those models own, in dependency order."""
        return tuple(model.table_name() for model in LocalIdentityModels.all())


class LocalIdentityResolver:
    """Resolve the standalone session cookie and opaque local tokens.

    One account source serves both checks, so the two can never disagree about
    which account row is current. A session cookie wins over a bearer token and
    a rejected session is never re-answered as the token's owner: a request
    that presents a revoked cookie must fail.

    ``sessions`` / ``tokens`` may be injected (tests and embedding); the
    defaults are the library's real verifiers over the account source.

    ``resource`` is the deployment's MCP resource identifier: the library
    stamps it on the principal and on the SDK-shaped access token, which is
    what lets the MCP transport accept this deployment's own tokens without a
    wrapper. Empty means "not declared".
    """

    def __init__(
        self,
        *,
        session_cookie: str,
        session_secret: str,
        accounts: AsyncSessionAccountSource | None = None,
        sessions: Any | None = None,
        tokens: Any | None = None,
        resource: str = "",
    ) -> None:
        if not session_secret:
            raise ValueError("the standalone identity system needs a session secret")
        source = (
            accounts if accounts is not None else AsyncUserAccountSource(status_model=AsyncUserInfo)
        )
        self._session_cookie = session_cookie
        self._accounts = source
        self._sessions = (
            sessions if sessions is not None else AsyncLocalSessionVerifier(session_secret, source)
        )
        self._tokens = (
            tokens if tokens is not None else AsyncLocalTokenVerifier(source, resource=resource)
        )

    @property
    def accounts(self) -> AsyncSessionAccountSource:
        """The account-state source both verifiers read."""
        return self._accounts

    @property
    def token_verifier(self) -> AsyncLocalTokenVerifier:
        """The verifier the MCP transport wires in as its credential source."""
        return self._tokens

    async def resolve_session(self, cookies: Mapping[str, str]) -> LocalSession | None:
        """Verify the configured session cookie, or ``None``."""
        session = Credentials.session(cookies, self._session_cookie)
        if session is None:
            return None
        return await self._sessions.verify(session)

    async def resolve_bearer(self, token: str) -> Principal | None:
        """Resolve an opaque local token to its owner and scopes."""
        raw = (token or "").strip()
        if not raw:
            return None
        verified = await self._tokens.verify(raw)
        if verified is None:
            return None
        return Principal(subject=str(verified.subject), scopes=verified.scopes)

    async def resolve_request(
        self, cookies: Mapping[str, str], headers: Mapping[str, str]
    ) -> Principal | None:
        """A session cookie wins; a bearer token is read only without one."""
        session = await self.resolve_session(cookies)
        if session is not None:
            # The cookie carries no scope vocabulary; RBAC expansion is the
            # authorization layer's job, not this adapter's.
            return Principal(subject=session.subject)
        if Credentials.session(cookies, self._session_cookie) is not None:
            return None
        bearer = Credentials.bearer(headers)
        if bearer is None:
            return None
        return await self.resolve_bearer(bearer)


@dataclass(frozen=True)
class LocalSignIn:
    """The deployment values of the standalone sign-in, ready to mount.

    Every field is a deployment value read by :mod:`rhosocial.cms.settings`
    (rule 5 of the deployment configuration policy): no cookie name, secret,
    ``SameSite`` or domain is defaulted here. The composition root decides
    whether this deployment mounts the surface at all; the Web adapter supplies
    the Jinja source and the host base template it extends.

    ``accounts`` is the resolver's status-aware source, so the surface refuses
    a disabled account at the door with the same rule every later request
    applies.
    """

    secret: str
    session_cookie: str
    session_secure: bool
    session_samesite: str
    session_domain: str
    session_ttl_seconds: int
    csrf_cookie: str
    locale_cookie: str
    login_path: str
    logout_path: str
    logout_redirect: str
    accounts: AsyncSessionAccountSource
    extra_to_clear: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_settings(cls, settings: Settings, accounts: AsyncSessionAccountSource) -> LocalSignIn:
        """Read this deployment's sign-in values; the container calls this once."""
        identity = settings.identity
        return cls(
            secret=identity.require_session_secret(),
            session_cookie=identity.session_cookie,
            session_secure=identity.session_secure,
            session_samesite=identity.session_samesite,
            session_domain=identity.session_domain,
            session_ttl_seconds=identity.session_ttl_seconds,
            csrf_cookie=settings.web_csrf_cookie,
            locale_cookie=settings.locale_cookie,
            login_path=settings.login_path,
            logout_path=settings.logout_path,
            logout_redirect=settings.base_path or "/",
            accounts=accounts,
            # A deployment switching from agentplane may still have the access
            # cookie in the browser; signing out of the local system clears it.
            extra_to_clear=(settings.web_access_cookie,),
        )

    def surface(self, *, templates: Any, base_template: str) -> Any:
        """Build the library's login surface for this deployment."""
        from rhosocial.user.identity.web import (
            LocalLoginCookie,
            LocalLoginCsrf,
            LocalLoginLocale,
            LocalLoginSurface,
            LocalPasswordCheck,
            LocalProfileUsernameLookup,
        )

        return LocalLoginSurface(
            usernames=LocalProfileUsernameLookup(),
            passwords=LocalPasswordCheck(),
            accounts=self.accounts,
            secret=self.secret,
            cookie=LocalLoginCookie(
                name=self.session_cookie,
                secure=self.session_secure,
                samesite=self.session_samesite,
                path="/",
                max_age=self.session_ttl_seconds,
                domain=self.session_domain,
            ),
            csrf=LocalLoginCsrf(
                cookie_name=self.csrf_cookie,
                # The CMS pages' double-submit field, the same one CsrfGuard
                # reads; it is page protocol, not a deployment value.
                form_field="csrf_token",
                same_site="lax",
                secure=self.session_secure,
                domain=self.session_domain,
            ),
            templates=templates,
            base_template=base_template,
            login_path=self.login_path,
            logout_path=self.logout_path,
            logout_redirect=self.logout_redirect,
            extra_to_clear=self.extra_to_clear,
            locale=LocalLoginLocale(cookie_name=self.locale_cookie),
        )

    def mount(self, app: Any, *, templates: Any, base_template: str) -> Any:
        """Serve the form, its submission and its sign-out at the settings path."""
        surface = self.surface(templates=templates, base_template=base_template)
        surface.mount_assets(app)
        app.include_router(surface.router)
        return surface
