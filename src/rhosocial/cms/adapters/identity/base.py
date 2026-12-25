# src/rhosocial/cms/adapters/identity/base.py
"""The identity seam shared by every identity system.

One :class:`Principal` shape and one :class:`IdentityResolver` protocol, so the
layers above never learn which system authenticated the caller. An adapter only
answers "who is this credential?" -- it does not authorize, and it never issues
SQL itself: the standalone system goes through the identity library's verifiers
and the agentplane system through the security kernel.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

__all__ = ["Credentials", "IdentityResolver", "Principal"]


@dataclass(frozen=True)
class Principal:
    """An authenticated caller: the subject plus what the credential grants.

    ``subject`` is always a string -- ``str(user id)`` for the local identity
    system, Keycloak's ``sub`` for agentplane -- because CMS stores it in opaque
    string columns and must never compare it as a number.

    ``kind`` says who presented the credential. For a ``"service"`` the subject
    is the client id, not the service-account user the token's ``sub`` names:
    the client is the party that acts, and the account user is its
    implementation detail. A ``"user"`` credential keeps its ``sub``.

    ``groups`` is the group membership the credential states. Audience
    evaluation reads it; no request parameter can add to it.
    """

    subject: str
    scopes: frozenset[str] = frozenset()
    display_name: str | None = None
    kind: Literal["user", "service"] = "user"
    groups: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.subject, str) or not self.subject.strip():
            raise ValueError("a principal needs a non-empty subject")
        if self.kind not in ("user", "service"):
            raise ValueError(f"unknown principal kind: {self.kind!r}")
        object.__setattr__(self, "scopes", frozenset(self.scopes))
        object.__setattr__(
            self,
            "groups",
            frozenset(str(group).strip() for group in self.groups if str(group).strip()),
        )

    def has_scope(self, scope: str) -> bool:
        """Whether the credential itself carries *scope*."""
        return scope in self.scopes


class Credentials:
    """Read a request's credential without interpreting or trusting it.

    The session cookie name is a deployment value (``CMS_IDENTITY_SESSION_COOKIE``),
    so no default lives here: the adapter is handed the configured name and this
    value object only reads it.
    """

    AUTHORIZATION = "authorization"

    @staticmethod
    def header(headers: Mapping[str, str], name: str) -> str | None:
        """One header value, matched case-insensitively."""
        direct = headers.get(name)
        if direct is not None:
            return direct
        folded = name.casefold()
        for key, value in headers.items():
            if key.casefold() == folded:
                return value
        return None

    @staticmethod
    def session(cookies: Mapping[str, str], name: str) -> str | None:
        """The browser session cookie named by the deployment, when present."""
        raw = cookies.get(name) or ""
        return raw.strip() or None

    @staticmethod
    def bearer(headers: Mapping[str, str]) -> str | None:
        """The ``Bearer`` token of the Authorization header, when present."""
        raw = Credentials.header(headers, Credentials.AUTHORIZATION) or ""
        scheme, separator, token = raw.strip().partition(" ")
        if not separator or scheme.lower() != "bearer":
            return None
        return token.strip() or None


class IdentityResolver(Protocol):
    """What an identity adapter must answer for the layers above it."""

    async def resolve_bearer(self, token: str) -> Principal | None:
        """Resolve an opaque bearer credential, or ``None`` if it is refused."""
        ...

    async def resolve_request(
        self, cookies: Mapping[str, str], headers: Mapping[str, str]
    ) -> Principal | None:
        """Resolve the credential a request presents, preferring a session."""
        ...
