# src/rhosocial/cms/settings.py
"""Typed deployment settings, read once from ``CMS_*`` environment values.

Every setting is validated when the object is constructed, so the rest of the
process never re-checks the environment. The identity selector is the strict
one: ``CMS_IDENTITY_SYSTEM`` names exactly one system, and supplying the
coordinates of the other is an error rather than something to ignore. A process
that can reach both systems can be switched per request by accident -- and no
request may choose its identity system.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar

__all__ = [
    "ConfigurationError",
    "DatabaseSettings",
    "Environment",
    "IdentityDatabaseSettings",
    "IdentitySettings",
    "IdentitySystem",
    "OAuthSettings",
    "Settings",
]


class ConfigurationError(ValueError):
    """The environment describes a deployment that cannot exist."""


class IdentitySystem(StrEnum):
    """The identity system a deployment selected for its whole lifetime."""

    LOCAL = "local"
    AGENTPLANE = "agentplane"

    @classmethod
    def parse(cls, value: str) -> IdentitySystem:
        selected = (value or "").strip().lower()
        try:
            return cls(selected)
        except ValueError as exc:
            allowed = ", ".join(member.value for member in cls)
            raise ConfigurationError(
                f"CMS_IDENTITY_SYSTEM={value!r} is not a registered identity "
                f"system; choose one of: {allowed}"
            ) from exc


class Environment:
    """Typed reads from one mapping of environment values."""

    def __init__(self, values: Mapping[str, str]) -> None:
        self._values = values

    def text(self, name: str, default: str = "") -> str:
        """The raw value, because a password may legitimately contain spaces."""
        raw = self._values.get(name)
        return default if raw is None or raw == "" else raw

    def optional(self, name: str) -> str | None:
        """A stripped value, or ``None`` when it is unset or blank."""
        raw = (self._values.get(name) or "").strip()
        return raw or None

    def integer(self, name: str, default: int | None = None) -> int:
        raw = self.optional(name)
        if raw is None:
            if default is None:
                raise ConfigurationError(f"{name} is required")
            return default
        try:
            return int(raw)
        except ValueError as exc:
            raise ConfigurationError(f"{name}={raw!r} is not an integer") from exc


@dataclass(frozen=True)
class DatabaseSettings:
    """One PostgreSQL database this process may connect to."""

    host: str
    port: int
    name: str
    user: str
    password: str = ""
    schema: str = "public"

    label: ClassVar[str] = "database"

    def __post_init__(self) -> None:
        for attribute in ("host", "name", "user", "schema"):
            value = getattr(self, attribute)
            if not value or not value.strip():
                raise ConfigurationError(f"{self.label} {attribute} must not be empty")
        if isinstance(self.port, bool) or not isinstance(self.port, int):
            raise ConfigurationError(f"{self.label} port must be an integer")
        if not 1 <= self.port <= 65535:
            raise ConfigurationError(f"{self.label} port must be 1..65535, got {self.port}")


@dataclass(frozen=True)
class IdentityDatabaseSettings(DatabaseSettings):
    """The read-only coordinates of the identity application's database."""

    schema: str = "public"

    label: ClassVar[str] = "identity database"


@dataclass(frozen=True)
class OAuthSettings:
    """What verifying a Keycloak JWT needs in ``agentplane`` mode."""

    issuer: str
    audience: str | None = None
    jwks_uri: str | None = None
    resource: str = ""

    def __post_init__(self) -> None:
        if not self.issuer or not self.issuer.strip():
            raise ConfigurationError(
                "CMS_IDENTITY_OAUTH_ISSUER is required when CMS_IDENTITY_SYSTEM=agentplane"
            )
        if self.jwks_uri is not None and not self.jwks_uri.strip():
            raise ConfigurationError("CMS_IDENTITY_OAUTH_JWKS_URI must not be blank when set")
        if self.audience is not None and not self.audience.strip():
            raise ConfigurationError("CMS_IDENTITY_OAUTH_AUDIENCE must not be blank when set")
        if not self.resource or not self.resource.strip():
            raise ConfigurationError(
                "CMS_IDENTITY_RESOURCE (or CMS_PUBLIC_URL) is required when "
                "CMS_IDENTITY_SYSTEM=agentplane"
            )


@dataclass(frozen=True)
class IdentitySettings:
    """The selected identity system and only that system's coordinates."""

    system: IdentitySystem
    database: IdentityDatabaseSettings | None = None
    oauth: OAuthSettings | None = None
    session_cookie: str = "RHOSOCIAL_SESSION"

    def __post_init__(self) -> None:
        if not self.session_cookie or not self.session_cookie.strip():
            raise ConfigurationError("CMS_IDENTITY_SESSION_COOKIE must not be empty")
        if self.system is IdentitySystem.LOCAL:
            if self.database is None:
                raise ConfigurationError(
                    "CMS_IDENTITY_SYSTEM=local needs the identity database "
                    "coordinates (CMS_IDENTITY_DB_*)"
                )
            if self.oauth is not None:
                raise ConfigurationError(
                    "CMS_IDENTITY_SYSTEM=local cannot be combined with "
                    "CMS_IDENTITY_OAUTH_*; one deployment selects exactly one "
                    "identity system"
                )
            return
        if self.oauth is None:
            raise ConfigurationError(
                "CMS_IDENTITY_SYSTEM=agentplane needs CMS_IDENTITY_OAUTH_ISSUER"
            )
        if self.database is not None:
            raise ConfigurationError(
                "CMS_IDENTITY_SYSTEM=agentplane cannot be combined with "
                "CMS_IDENTITY_DB_*; one deployment selects exactly one identity system"
            )

    @classmethod
    def from_values(cls, values: Mapping[str, str]) -> IdentitySettings:
        """Read the identity block; the selector decides which parts apply."""
        env = Environment(values)
        system = IdentitySystem.parse(env.text("CMS_IDENTITY_SYSTEM", "local"))
        return cls(
            system=system,
            database=cls.database_from(env, system=system),
            oauth=cls.oauth_from(env, system=system),
            session_cookie=env.text("CMS_IDENTITY_SESSION_COOKIE", "RHOSOCIAL_SESSION"),
        )

    @classmethod
    def database_from(
        cls, env: Environment, *, system: IdentitySystem
    ) -> IdentityDatabaseSettings | None:
        names = {
            "host": "CMS_IDENTITY_DB_HOST",
            "port": "CMS_IDENTITY_DB_PORT",
            "name": "CMS_IDENTITY_DB_NAME",
            "user": "CMS_IDENTITY_DB_USER",
            "password": "CMS_IDENTITY_DB_PASSWORD",
            "schema": "CMS_IDENTITY_DB_SCHEMA",
        }
        if not any(env.optional(name) for name in names.values()):
            return None
        if system is IdentitySystem.AGENTPLANE:
            raise ConfigurationError(
                "CMS_IDENTITY_DB_* is only used by the local identity system; "
                "CMS_IDENTITY_SYSTEM=agentplane selects Keycloak JWTs instead"
            )
        missing = [
            names[key] for key in ("host", "port", "name", "user") if not env.optional(names[key])
        ]
        if missing:
            raise ConfigurationError(
                "incomplete identity database configuration; missing: " + ", ".join(missing)
            )
        return IdentityDatabaseSettings(
            host=env.text(names["host"]),
            port=env.integer(names["port"]),
            name=env.text(names["name"]),
            user=env.text(names["user"]),
            password=env.text(names["password"]),
            schema=env.text(names["schema"], "public"),
        )

    @classmethod
    def oauth_from(cls, env: Environment, *, system: IdentitySystem) -> OAuthSettings | None:
        names = (
            "CMS_IDENTITY_OAUTH_ISSUER",
            "CMS_IDENTITY_OAUTH_AUDIENCE",
            "CMS_IDENTITY_OAUTH_JWKS_URI",
            "CMS_IDENTITY_RESOURCE",
        )
        if not any(env.optional(name) for name in names):
            return None
        if system is IdentitySystem.LOCAL:
            raise ConfigurationError(
                "CMS_IDENTITY_OAUTH_* is only used by the agentplane identity "
                "system; CMS_IDENTITY_SYSTEM=local validates the bundled user app "
                "credentials instead -- one deployment selects exactly one identity system"
            )
        return OAuthSettings(
            issuer=env.optional("CMS_IDENTITY_OAUTH_ISSUER") or "",
            audience=env.optional("CMS_IDENTITY_OAUTH_AUDIENCE"),
            jwks_uri=env.optional("CMS_IDENTITY_OAUTH_JWKS_URI"),
            resource=env.optional("CMS_IDENTITY_RESOURCE") or env.optional("CMS_PUBLIC_URL") or "",
        )


@dataclass(frozen=True)
class Settings:
    """The whole deployment configuration of one CMS process."""

    identity: IdentitySettings
    database: DatabaseSettings
    public_url: str = "http://localhost:8000"
    bind_host: str = "127.0.0.1"
    bind_port: int = 8000
    log_level: str = "WARNING"

    def __post_init__(self) -> None:
        if not self.public_url or not self.public_url.strip():
            raise ConfigurationError("CMS_PUBLIC_URL must not be empty")
        if not 1 <= self.bind_port <= 65535:
            raise ConfigurationError(f"CMS_BIND_PORT must be 1..65535, got {self.bind_port}")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Read and validate one deployment's configuration."""
        source = os.environ if environ is None else environ
        env = Environment(source)
        return cls(
            identity=IdentitySettings.from_values(source),
            database=DatabaseSettings(
                host=env.text("CMS_DB_HOST", "127.0.0.1"),
                port=env.integer("CMS_DB_PORT", 5432),
                name=env.text("CMS_DB_NAME", "cms_db"),
                user=env.text("CMS_DB_USER", "postgres"),
                password=env.text("CMS_DB_PASSWORD"),
                schema=env.text("CMS_DB_SCHEMA", "cms"),
            ),
            public_url=env.text("CMS_PUBLIC_URL", "http://localhost:8000"),
            bind_host=env.text("CMS_BIND_HOST", "127.0.0.1"),
            bind_port=env.integer("CMS_BIND_PORT", 8000),
            log_level=env.text("CMS_LOG_LEVEL", "WARNING"),
        )
