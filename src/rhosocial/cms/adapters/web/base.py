# src/rhosocial/cms/adapters/web/base.py
"""Value objects shared by the CMS Web surface.

The browser identity is the same :class:`~rhosocial.cms.adapters.identity.base.Principal`
the REST and MCP surfaces use, plus the CSRF facts the page needs. CSRF is a
double submit -- the token in a cookie must equal the token echoed by the form --
and, for an identity system that keeps a server-side digest, the echoed token's
digest must also equal that stored value. The standalone ``local`` system keeps
no session digest, so there the double submit is the whole binding; both checks
live in :class:`CsrfGuard`, and the identity adapter only reports what the
identity system already knows.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode, urljoin, urlsplit

from ..identity.base import Principal

__all__ = [
    "BrowserAuthenticator",
    "BrowserIdentity",
    "CsrfGuard",
    "LoginRedirect",
    "WebLinks",
]


@dataclass(frozen=True)
class BrowserIdentity:
    """One authenticated browser request.

    ``csrf_token`` is the token the page should echo (usually the identity
    app's ``csrf_token`` cookie); ``csrf_digest`` is the server-side digest it
    must match when the identity system keeps one. A system that only does the
    double submit leaves the digest ``None``.
    """

    principal: Principal
    csrf_token: str | None = None
    csrf_digest: str | None = None

    def accepts_csrf(self, presented: str) -> bool:
        """Whether the echoed token matches the stored session digest."""
        if self.csrf_digest is None:
            return True
        digest = hashlib.sha256(presented.encode("utf-8")).hexdigest()
        return secrets.compare_digest(digest, self.csrf_digest)


class BrowserAuthenticator(Protocol):
    """Resolve the browser cookies of one request into an identity."""

    async def authenticate(
        self,
        cookies: Mapping[str, str],
        headers: Mapping[str, str],
    ) -> BrowserIdentity | None:
        """Return the caller, or ``None`` for an anonymous request."""
        ...


@dataclass(frozen=True)
class CsrfGuard:
    """The double-submit decision for a write request.

    ``cookie_name`` is the deployment's ``CMS_WEB_CSRF_COOKIE`` and is required;
    ``field_name`` and ``header_name`` are this application's own protocol
    (the form field and header its templates and scripts already use), so the
    page and the guard agree without either being configurable.
    """

    cookie_name: str
    field_name: str = "csrf_token"
    header_name: str = "X-CSRF-Token"

    def issue(self) -> str:
        """A fresh random token for the double submit."""
        return secrets.token_urlsafe(32)

    def accepts(
        self,
        *,
        identity: BrowserIdentity | None,
        cookies: Mapping[str, str],
        form: Mapping[str, str],
        header: str | None,
    ) -> bool:
        """Check cookie against echo, then the echo against the session."""
        cookie = (cookies.get(self.cookie_name) or "").strip()
        presented = (form.get(self.field_name) or header or "").strip()
        if not cookie or not presented:
            return False
        if not secrets.compare_digest(cookie, presented):
            return False
        return identity is not None and identity.accepts_csrf(presented)


@dataclass(frozen=True)
class LoginRedirect:
    """Where an anonymous browser is sent, with the page it wanted.

    The URL is the deployment's ``CMS_WEB_LOGIN_URL``; there is no built-in one,
    because whether the identity application lives beside this CMS or on its own
    origin is a deployment decision.
    """

    login_url: str

    def location(self, next_path: str, *, origin: str = "") -> str:
        """The login URL carrying ``next`` as a query parameter.

        When the login app lives on another origin than the CMS -- the
        deployment maps a CMS host and an identity host, possibly on
        different ports -- a bare path in ``next`` would be resolved against
        the identity host, which has no such page. So the path becomes an
        absolute URL on ``origin`` in that case. When both share an origin,
        the path stays relative, which is what a proxied deployment expects.
        """
        target = next_path
        login_netloc = urlsplit(self.login_url).netloc
        if origin and login_netloc and login_netloc != urlsplit(origin).netloc:
            target = urljoin(origin.rstrip("/") + "/", next_path.lstrip("/"))
        separator = "&" if "?" in self.login_url else "?"
        return f"{self.login_url}{separator}{urlencode({'next': target})}"


@dataclass(frozen=True)
class WebLinks:
    """One place that turns a CMS path into a URL below the deployment prefix."""

    base_path: str = ""

    def url(self, path: str = "", *, query: Mapping[str, str] | None = None) -> str:
        """Resolve ``path`` below the configured prefix (never dropping it)."""
        prefix = self.base_path.rstrip("/")
        target = f"{prefix}/{path.lstrip('/')}" if path else f"{prefix}/"
        if query:
            target = f"{target}?{urlencode(dict(query))}"
        return target
