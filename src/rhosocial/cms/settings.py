# src/rhosocial/cms/settings.py
"""Typed deployment settings, read once from ``<BRAND>_CMS_*`` environment values.

Every setting is validated when the object is constructed, so the rest of the
process never re-checks the environment. The identity selector is the strict
one: ``<BRAND>_CMS_IDENTITY_SYSTEM`` names exactly one system, and supplying the
coordinates of the other is an error rather than something to ignore. A process
that can reach both systems can be switched per request by accident -- and no
request may choose its identity system.

Names are owned by the platform (rule 5 of the deployment configuration
policy): one bootstrap value, ``APP_BRAND`` (default ``RHOSOCIAL``), is read
once here, and every other name is composed ``<BRAND>_CMS_<FIELD>`` from it.
A deployment running under ``ACME`` therefore reads
``ACME_CMS_WEB_ACCESS_COOKIE`` without patching code. Names shipped before
branding (``CMS_<FIELD>``) are still accepted for one release as an alias: the
branded name wins, the old one is read once and logged.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import ClassVar
from urllib.parse import urlsplit

from .domain.accessibility import AccessibilityGate
from .i18n import LOCALE_COOKIE
from .tables import SCHEMA

__all__ = [
    "ArticleMetaField",
    "ConfigurationError",
    "CopilotSettings",
    "DatabaseSettings",
    "Environment",
    "IdentitySettings",
    "IdentitySystem",
    "MediaSettings",
    "OAuthSettings",
    "Settings",
    "SurfaceSettings",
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
    """Typed reads from one mapping of environment values.

    Every read takes the settings field name (``WEB_ACCESS_COOKIE``) and
    composes the real variable from it: ``<BRAND>_CMS_<FIELD>``, where the
    brand is read from the one bootstrap variable ``APP_BRAND`` (default
    ``RHOSOCIAL``). The field name is therefore never a literal environment
    name, which is what keeps a deployment's brand out of the code.

    The pre-brand name ``CMS_<FIELD>`` remains readable for one release. The
    branded value wins; the old name is read once, logged, and goes away in the
    following release.
    """

    #: The application segment every name in this module carries.
    APP_SEGMENT: ClassVar[str] = "CMS"

    #: The bootstrap variable naming the deployment's brand.
    BRAND_VARIABLE: ClassVar[str] = "APP_BRAND"

    #: The brand a deployment gets when it says nothing.
    DEFAULT_BRAND: ClassVar[str] = "RHOSOCIAL"

    def __init__(self, values: Mapping[str, str], *, brand: str | None = None) -> None:
        self._values = values
        self.brand = brand if brand is not None else self.brand_of(values)
        self._logged_aliases: set[str] = set()

    @classmethod
    def brand_of(cls, values: Mapping[str, str]) -> str:
        """The deployment's brand, read once from ``APP_BRAND``."""
        raw = (values.get(cls.BRAND_VARIABLE) or "").strip()
        return raw or cls.DEFAULT_BRAND

    @classmethod
    def of(cls, source: Mapping[str, str] | Environment) -> Environment:
        """The environment of *source*: itself, or one read of a mapping."""
        if isinstance(source, Environment):
            return source
        return cls(source)

    def name(self, field: str) -> str:
        """The branded name of one settings field, e.g. ``ACME_CMS_BIND_PORT``."""
        return f"{self.brand}_{self.APP_SEGMENT}_{field}"

    def alias(self, field: str) -> str:
        """The pre-brand name of the same field, read for one release."""
        return f"{self.APP_SEGMENT}_{field}"

    def raw(self, field: str) -> str | None:
        """The value under the branded name, else the one-release alias."""
        value = self._values.get(self.name(field))
        if value is not None:
            return value
        legacy = self.alias(field)
        value = self._values.get(legacy)
        if value is not None and legacy not in self._logged_aliases:
            self._logged_aliases.add(legacy)
            logging.getLogger(__name__).warning(
                "%s is the pre-brand name of %s; read for one release, "
                "rename it in the deployment",
                legacy,
                self.name(field),
            )
        return value

    def text(self, field: str, default: str = "") -> str:
        """The raw value, because a password may legitimately contain spaces."""
        raw = self.raw(field)
        return default if raw is None or raw == "" else raw

    def optional(self, field: str) -> str | None:
        """A stripped value, or ``None`` when it is unset or blank."""
        raw = (self.raw(field) or "").strip()
        return raw or None

    def integer(self, field: str, default: int | None = None) -> int:
        raw = self.optional(field)
        name = self.name(field)
        if raw is None:
            if default is None:
                raise ConfigurationError(f"{name} is required")
            return default
        try:
            return int(raw)
        except ValueError as exc:
            raise ConfigurationError(f"{name}={raw!r} is not an integer") from exc

    def number(self, field: str, default: float) -> float:
        """A floating-point value, validated once at construction."""
        raw = self.optional(field)
        if raw is None:
            return default
        try:
            return float(raw)
        except ValueError as exc:
            raise ConfigurationError(f"{self.name(field)}={raw!r} is not a number") from exc

    def boolean(self, field: str, default: bool) -> bool:
        """A switch accepting the usual true/false spellings, nothing else."""
        raw = self.optional(field)
        if raw is None:
            return default
        text = raw.lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off"}:
            return False
        raise ConfigurationError(f"{self.name(field)}={raw!r} is not a boolean")

    def csv(self, field: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
        """A comma-separated list, with blank entries dropped."""
        raw = self.optional(field)
        if raw is None:
            return default
        return tuple(part.strip() for part in raw.split(",") if part.strip())


class ArticleMetaField(StrEnum):
    """One field of the reading page's article metadata row.

    A deployment's ``CMS_ARTICLE_META`` names the fields a reader sees before
    choosing anything; the reader's own choice is kept in the browser. The
    vocabulary is closed: an unknown name is a deployment mistake, refused when
    the settings are read rather than silently ignored.
    """

    UPDATED = "updated"
    WORDS = "words"
    READING_TIME = "reading_time"
    VERSION = "version"
    AUTHOR = "author"

    @classmethod
    def parse(cls, value: str) -> ArticleMetaField:
        """One field name, refused unless it is in the vocabulary."""
        try:
            return cls(value.strip().lower())
        except ValueError as exc:
            allowed = ", ".join(member.value for member in cls)
            raise ConfigurationError(
                f"CMS_ARTICLE_META names an unknown field {value!r}; choose from: {allowed}"
            ) from exc

    @classmethod
    def parse_list(
        cls,
        values: Iterable[str | ArticleMetaField],
    ) -> tuple[ArticleMetaField, ...]:
        """A validated, de-duplicated field list in the caller's order."""
        fields: list[ArticleMetaField] = []
        for value in values:
            field = value if isinstance(value, cls) else cls.parse(str(value))
            if field not in fields:
                fields.append(field)
        return tuple(fields)


#: The fields a reader sees before choosing: every kind the page can offer.
DEFAULT_ARTICLE_META: tuple[ArticleMetaField, ...] = (
    ArticleMetaField.UPDATED,
    ArticleMetaField.WORDS,
    ArticleMetaField.READING_TIME,
    ArticleMetaField.VERSION,
    ArticleMetaField.AUTHOR,
)


@dataclass(frozen=True)
class DatabaseSettings:
    """One PostgreSQL database this process may connect to."""

    host: str
    port: int
    name: str
    user: str
    password: str = ""
    schema: str = SCHEMA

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
    """The selected identity system and only that system's coordinates.

    The two systems need different things, and supplying the other system's
    coordinates is an error rather than something to ignore:

    * ``local`` signs a browser in with the library's HMAC session cookie and
      accepts the library's opaque local tokens. It needs the session secret
      that signs the cookie and the shape of the cookie itself; the identity
      tables live in the CMS database (see :class:`DatabaseSettings`), so it
      takes no database coordinates of its own.
    * ``agentplane`` verifies Keycloak JWTs; it needs the OAuth block and has no
      cookies to sign.

    The cookie *shape* values are the local system's, and are defaulted here so
    a deployment only names what it changes. Names are owned by the platform:
    the environment names are composed ``<BRAND>_CMS_IDENTITY_<FIELD>``.
    """

    system: IdentitySystem
    oauth: OAuthSettings | None = None
    session_cookie: str = "RHOSOCIAL_SESSION"
    session_secret: str | None = None
    session_ttl_seconds: int = 12 * 3600
    session_secure: bool = True
    session_samesite: str = "lax"
    session_domain: str = ""

    #: The ``SameSite`` spellings a browser accepts.
    SAME_SITE_VALUES: ClassVar[frozenset[str]] = frozenset({"lax", "strict", "none"})

    def __post_init__(self) -> None:
        if not self.session_cookie or not self.session_cookie.strip():
            raise ConfigurationError("CMS_IDENTITY_SESSION_COOKIE must not be empty")
        samesite = self.session_samesite.strip().lower()
        if samesite not in self.SAME_SITE_VALUES:
            allowed = ", ".join(sorted(self.SAME_SITE_VALUES))
            raise ConfigurationError(
                f"CMS_IDENTITY_SESSION_SAMESITE={self.session_samesite!r} is not one "
                f"of: {allowed}"
            )
        if samesite == "none" and not self.session_secure:
            raise ConfigurationError(
                "CMS_IDENTITY_SESSION_SAMESITE=none requires " "CMS_IDENTITY_SESSION_SECURE=true"
            )
        if self.session_ttl_seconds <= 0:
            raise ConfigurationError(
                "CMS_IDENTITY_SESSION_TTL must be a positive number of seconds"
            )
        object.__setattr__(self, "session_samesite", samesite)
        if self.system is IdentitySystem.LOCAL:
            if self.oauth is not None:
                raise ConfigurationError(
                    "CMS_IDENTITY_SYSTEM=local cannot be combined with "
                    "CMS_IDENTITY_OAUTH_*; one deployment selects exactly one "
                    "identity system"
                )
            if not self.session_secret or not self.session_secret.strip():
                raise ConfigurationError(
                    "CMS_IDENTITY_SYSTEM=local needs CMS_IDENTITY_SESSION_SECRET: "
                    "the standalone session cookie is HMAC-signed with it"
                )
            return
        if self.oauth is None:
            raise ConfigurationError(
                "CMS_IDENTITY_SYSTEM=agentplane needs CMS_IDENTITY_OAUTH_ISSUER"
            )

    def require_session_secret(self) -> str:
        """The signing secret, or the configuration error that says what is missing."""
        if not self.session_secret or not self.session_secret.strip():
            raise ConfigurationError("CMS_IDENTITY_SYSTEM=local needs CMS_IDENTITY_SESSION_SECRET")
        return self.session_secret

    @classmethod
    def from_values(cls, source: Mapping[str, str] | Environment) -> IdentitySettings:
        """Read the identity block; the selector decides which parts apply."""
        env = Environment.of(source)
        system = IdentitySystem.parse(env.text("IDENTITY_SYSTEM", "local"))
        return cls(
            system=system,
            oauth=cls.oauth_from(env, system=system),
            session_cookie=env.text("IDENTITY_SESSION_COOKIE", "RHOSOCIAL_SESSION"),
            session_secret=env.optional("IDENTITY_SESSION_SECRET"),
            session_ttl_seconds=env.integer("IDENTITY_SESSION_TTL", 12 * 3600),
            session_secure=env.boolean("IDENTITY_SESSION_SECURE", True),
            session_samesite=env.text("IDENTITY_SESSION_SAMESITE", "lax"),
            session_domain=env.text("IDENTITY_SESSION_DOMAIN"),
        )

    @classmethod
    def oauth_from(cls, env: Environment, *, system: IdentitySystem) -> OAuthSettings | None:
        names = (
            "IDENTITY_OAUTH_ISSUER",
            "IDENTITY_OAUTH_AUDIENCE",
            "IDENTITY_OAUTH_JWKS_URI",
            "IDENTITY_RESOURCE",
        )
        if not any(env.optional(name) for name in names):
            return None
        if system is IdentitySystem.LOCAL:
            raise ConfigurationError(
                "CMS_IDENTITY_OAUTH_* is only used by the agentplane identity "
                "system; CMS_IDENTITY_SYSTEM=local validates the standalone "
                "session cookie and local tokens instead -- one deployment "
                "selects exactly one identity system"
            )
        return OAuthSettings(
            issuer=env.optional("IDENTITY_OAUTH_ISSUER") or "",
            audience=env.optional("IDENTITY_OAUTH_AUDIENCE"),
            jwks_uri=env.optional("IDENTITY_OAUTH_JWKS_URI"),
            resource=env.optional("IDENTITY_RESOURCE") or env.optional("PUBLIC_URL") or "",
        )


@dataclass(frozen=True)
class SurfaceSettings:
    """Which protocol surfaces this process serves.

    At least one must be enabled: a process that serves nothing is a
    configuration mistake, not a deployment. The Web surface is off by
    default, so a deployment opts in when it wants the browser pages; REST and
    MCP default to on.
    """

    web: bool = False
    rest: bool = True
    mcp: bool = True

    def __post_init__(self) -> None:
        if not (self.web or self.rest or self.mcp):
            raise ConfigurationError("at least one of CMS_ENABLE_WEB/REST/MCP must be on")

    @property
    def enabled(self) -> tuple[str, ...]:
        """The enabled surface names, in a stable order."""
        names = []
        if self.web:
            names.append("web")
        if self.rest:
            names.append("rest")
        if self.mcp:
            names.append("mcp")
        return tuple(names)

    @classmethod
    def from_values(cls, source: Mapping[str, str] | Environment) -> SurfaceSettings:
        env = Environment.of(source)
        return cls(
            web=env.boolean("ENABLE_WEB", False),
            rest=env.boolean("ENABLE_REST", True),
            mcp=env.boolean("ENABLE_MCP", True),
        )


@dataclass(frozen=True)
class EmbeddingSettings:
    """The embeddings endpoint a deployment may provide.

    ``url`` empty means no provider: the embedding service then degrades
    explicitly (the outbox is drained later, never on a reader's request).
    ``dims`` must equal the width the vector column was created with, and
    ``version`` names the engine build, because both are part of the cache
    identity of every stored vector.
    """

    url: str = ""
    model: str = ""
    dims: int = 1024
    version: str = ""
    token: str | None = None
    timeout: float = 30.0

    @property
    def enabled(self) -> bool:
        """Whether a provider can be built from these values."""
        return bool(self.url.strip() and self.model.strip() and self.version.strip())

    def __post_init__(self) -> None:
        if self.dims < 1 or self.dims > 16_000:
            raise ConfigurationError(f"CMS_SEARCH_EMBEDDING_DIMS must be 1..16000, got {self.dims}")
        if self.timeout <= 0:
            raise ConfigurationError("CMS_SEARCH_EMBEDDING_TIMEOUT must be positive")
        if self.url.strip() and not self.enabled:
            raise ConfigurationError(
                "CMS_SEARCH_EMBEDDING_URL needs CMS_SEARCH_EMBEDDING_MODEL and "
                "CMS_SEARCH_EMBEDDING_VERSION"
            )

    @classmethod
    def from_values(cls, source: Mapping[str, str] | Environment) -> EmbeddingSettings:
        env = Environment.of(source)
        return cls(
            url=env.text("SEARCH_EMBEDDING_URL").strip(),
            model=env.text("SEARCH_EMBEDDING_MODEL").strip(),
            dims=env.integer("SEARCH_EMBEDDING_DIMS", 1024),
            version=env.text("SEARCH_EMBEDDING_VERSION").strip(),
            token=env.optional("SEARCH_EMBEDDING_TOKEN"),
            timeout=env.number("SEARCH_EMBEDDING_TIMEOUT", 30.0),
        )


@dataclass(frozen=True)
class CopilotSettings:
    """The llm-center chat endpoint the copilot runs its turns on.

    ``base_url`` empty means no completion client: the editor answers with its
    explicit capability message and the completion-backed search keeps its own
    "unavailable" answer. The client authenticates as a Keycloak service
    account, so it needs the client credentials and a token endpoint;
    ``token_url`` defaults to the identity issuer's token endpoint, which means
    an ``agentplane`` deployment never repeats the realm's address. ``model``
    empty leaves model selection to llm-center's capability rules.
    """

    base_url: str = ""
    model: str = ""
    client_id: str = ""
    client_secret: str | None = None
    token_url: str = ""
    timeout: float = 60.0
    max_output_tokens: int = 1024
    retries: int = 0
    retry_backoff: float = 2.0

    @property
    def chat_url(self) -> str:
        """The chat endpoint: the configured base plus llm-center's path."""
        return f"{self.base_url.rstrip('/')}/v1/chat"

    @property
    def enabled(self) -> bool:
        """Whether every coordinate a service-account call needs is present."""
        return bool(
            self.base_url.strip()
            and self.client_id.strip()
            and (self.client_secret or "").strip()
            and self.token_url.strip()
        )

    def __post_init__(self) -> None:
        if self.timeout <= 0:
            raise ConfigurationError("CMS_COPILOT_TIMEOUT must be positive")
        if self.timeout > 3600:
            raise ConfigurationError("CMS_COPILOT_TIMEOUT must stay within one hour")
        if not 1 <= self.max_output_tokens <= 1_000_000:
            raise ConfigurationError(
                f"CMS_COPILOT_MAX_OUTPUT_TOKENS must be 1..1000000, got {self.max_output_tokens}"
            )
        if not 0 <= self.retries <= 10:
            raise ConfigurationError(f"CMS_COPILOT_RETRIES must be 0..10, got {self.retries}")
        if not 0 <= self.retry_backoff <= 60:
            raise ConfigurationError(
                f"CMS_COPILOT_RETRY_BACKOFF must be 0..60 seconds, got {self.retry_backoff}"
            )
        for label, value in (
            ("the copilot base URL", self.base_url),
            ("the copilot token URL", self.token_url),
        ):
            if not value.strip():
                continue
            parsed = urlsplit(value)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ConfigurationError(f"{label} must be an absolute http(s) URL, got {value!r}")
        if self.base_url.strip() and not self.enabled:
            raise ConfigurationError(
                "CMS_COPILOT_BASE_URL needs CMS_COPILOT_CLIENT_ID, "
                "CMS_COPILOT_CLIENT_SECRET and a token endpoint "
                "(CMS_COPILOT_TOKEN_URL, or the agentplane CMS_IDENTITY_OAUTH_ISSUER)"
            )

    @classmethod
    def from_values(
        cls,
        source: Mapping[str, str] | Environment,
        *,
        issuer: str | None = None,
    ) -> CopilotSettings:
        """Read the copilot block; the identity issuer supplies the token endpoint."""
        env = Environment.of(source)
        return cls(
            base_url=env.text("COPILOT_BASE_URL").strip(),
            model=env.text("COPILOT_MODEL").strip(),
            client_id=env.text("COPILOT_CLIENT_ID").strip(),
            client_secret=env.optional("COPILOT_CLIENT_SECRET"),
            token_url=env.optional("COPILOT_TOKEN_URL") or cls.token_endpoint(issuer),
            timeout=env.number("COPILOT_TIMEOUT", 60.0),
            max_output_tokens=env.integer("COPILOT_MAX_OUTPUT_TOKENS", 1024),
            retries=env.integer("COPILOT_RETRIES", 0),
            retry_backoff=env.number("COPILOT_RETRY_BACKOFF", 2.0),
        )

    @classmethod
    def token_endpoint(cls, issuer: str | None) -> str:
        """Keycloak's token endpoint below *issuer*, or ``""`` without one."""
        if not issuer or not issuer.strip():
            return ""
        return f"{issuer.rstrip('/')}/protocol/openid-connect/token"


@dataclass(frozen=True)
class MediaSettings:
    """The media providers a deployment enables, and their coordinates.

    ``local`` is the intrinsic provider and is always registered by the
    composition root; the tuple names the additional providers. ``s3`` and
    ``cdn`` are optional and only validated when named.
    """

    PROVIDERS: ClassVar[frozenset[str]] = frozenset({"local", "s3", "cdn"})

    providers: tuple[str, ...] = ("local",)
    local_root: str = "media"
    local_url_base: str = "/media"
    s3_bucket: str | None = None
    s3_prefix: str = ""
    s3_region: str | None = None
    s3_endpoint_url: str | None = None
    cdn_base_url: str | None = None

    def __post_init__(self) -> None:
        unknown = sorted(set(self.providers) - self.PROVIDERS)
        if unknown:
            raise ConfigurationError(f"unknown media providers: {unknown}")
        if len(set(self.providers)) != len(self.providers):
            raise ConfigurationError("media providers must be unique")
        if not self.local_root.strip():
            raise ConfigurationError("CMS_MEDIA_LOCAL_ROOT must not be empty")
        if "s3" in self.providers and not (self.s3_bucket or "").strip():
            raise ConfigurationError("CMS_MEDIA_S3_BUCKET is required for the s3 provider")
        if "cdn" in self.providers and not (self.cdn_base_url or "").strip():
            raise ConfigurationError("CMS_MEDIA_CDN_BASE_URL is required for the cdn provider")

    @property
    def all_providers(self) -> tuple[str, ...]:
        """Every registered provider: local first, then the declared extras."""
        names = ["local", *(name for name in self.providers if name != "local")]
        return tuple(dict.fromkeys(names))

    @classmethod
    def from_values(cls, source: Mapping[str, str] | Environment) -> MediaSettings:
        env = Environment.of(source)
        return cls(
            providers=env.csv("MEDIA_PROVIDERS", ("local",)),
            local_root=env.text("MEDIA_LOCAL_ROOT", "media"),
            local_url_base=env.text("MEDIA_LOCAL_URL_BASE", "/media"),
            s3_bucket=env.optional("MEDIA_S3_BUCKET"),
            s3_prefix=env.text("MEDIA_S3_PREFIX"),
            s3_region=env.optional("MEDIA_S3_REGION"),
            s3_endpoint_url=env.optional("MEDIA_S3_ENDPOINT"),
            cdn_base_url=env.optional("MEDIA_CDN_BASE_URL"),
        )


@dataclass(frozen=True)
class Settings:
    """The whole deployment configuration of one CMS process."""

    identity: IdentitySettings
    database: DatabaseSettings
    surfaces: SurfaceSettings = field(default_factory=SurfaceSettings)
    media: MediaSettings = field(default_factory=MediaSettings)
    embeddings: EmbeddingSettings = field(default_factory=EmbeddingSettings)
    copilot: CopilotSettings = field(default_factory=CopilotSettings)
    public_url: str = "http://localhost:8000"
    bind_host: str = "127.0.0.1"
    bind_port: int = 8000
    log_level: str = "WARNING"
    site_title: str = "RhoSocial CMS"
    site_description: str = ""
    site_language: str = "en"
    pool_min_size: int = 1
    pool_max_size: int = 10
    pool_timeout: float = 30.0
    web_login_url: str = "/auth/login"
    web_access_cookie: str = "RHOSOCIAL_ACCESS"
    web_csrf_cookie: str = "csrf_token"
    locale_cookie: str = LOCALE_COOKIE
    article_meta: tuple[ArticleMetaField, ...] = DEFAULT_ARTICLE_META
    a11y_gate: AccessibilityGate = AccessibilityGate.WARN
    copilot_context_window: int = 32_000
    editing_idle_minutes: int = 30
    editing_expire_days: int = 7

    def __post_init__(self) -> None:
        if not self.public_url or not self.public_url.strip():
            raise ConfigurationError("CMS_PUBLIC_URL must not be empty")
        parsed = urlsplit(self.public_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ConfigurationError(
                f"CMS_PUBLIC_URL must be an absolute http(s) URL, got {self.public_url!r}"
            )
        if parsed.query or parsed.fragment:
            raise ConfigurationError("CMS_PUBLIC_URL carries no query or fragment")
        if not 1 <= self.bind_port <= 65535:
            raise ConfigurationError(f"CMS_BIND_PORT must be 1..65535, got {self.bind_port}")
        if self.pool_min_size < 0 or self.pool_max_size < 1:
            raise ConfigurationError("the connection pool sizes must be non-negative")
        if self.pool_min_size > self.pool_max_size:
            raise ConfigurationError("CMS_POOL_MIN_SIZE cannot exceed CMS_POOL_MAX_SIZE")
        if self.pool_timeout <= 0:
            raise ConfigurationError("CMS_POOL_TIMEOUT must be positive")
        if not self.site_title.strip():
            raise ConfigurationError("CMS_SITE_TITLE must not be empty")
        if not self.web_login_url.strip():
            raise ConfigurationError("CMS_WEB_LOGIN_URL must not be empty")
        if not self.web_access_cookie.strip():
            raise ConfigurationError("CMS_WEB_ACCESS_COOKIE must not be empty")
        if not self.web_csrf_cookie.strip():
            raise ConfigurationError("CMS_WEB_CSRF_COOKIE must not be empty")
        if not self.locale_cookie.strip():
            raise ConfigurationError("CMS_LOCALE_COOKIE must not be empty")
        if self.editing_idle_minutes <= 0:
            raise ConfigurationError("CMS_EDITING_IDLE_MINUTES must be positive")
        if self.editing_expire_days <= 0:
            raise ConfigurationError("CMS_EDITING_EXPIRE_DAYS must be positive")
        if self.identity.system is IdentitySystem.LOCAL and self.surfaces.web:
            login = urlsplit(self.web_login_url)
            if login.netloc and (login.scheme, login.netloc) != (parsed.scheme, parsed.netloc):
                raise ConfigurationError(
                    "CMS_WEB_LOGIN_URL must stay on this deployment's own origin "
                    "when CMS_IDENTITY_SYSTEM=local: the standalone sign-in page "
                    "is mounted by this process, not redirected to another host"
                )
            if not login.path.startswith("/"):
                raise ConfigurationError(
                    "CMS_WEB_LOGIN_URL must name an absolute path when "
                    "CMS_IDENTITY_SYSTEM=local mounts the sign-in page"
                )
        if self.copilot_context_window <= 0:
            raise ConfigurationError(
                f"CMS_COPILOT_CONTEXT_WINDOW must be positive, got {self.copilot_context_window}"
            )
        object.__setattr__(self, "article_meta", ArticleMetaField.parse_list(self.article_meta))
        if not isinstance(self.a11y_gate, AccessibilityGate):
            try:
                object.__setattr__(self, "a11y_gate", AccessibilityGate.parse(str(self.a11y_gate)))
            except ValueError as exc:
                raise ConfigurationError(str(exc)) from exc

    @property
    def base_path(self) -> str:
        """The path prefix the deployment is served under, or ``""``.

        ``https://example.com/cms`` serves every route below ``/cms``; the
        public site projections and the REST routes share this one prefix so a
        link never drops it.
        """
        return urlsplit(self.public_url).path.rstrip("/")

    @property
    def login_path(self) -> str:
        """Where this deployment's sign-in page lives, as a path.

        ``CMS_WEB_LOGIN_URL`` is the one value; the local identity system mounts
        the library's form at exactly that path, so an anonymous redirect and
        the mounted route cannot disagree.
        """
        return urlsplit(self.web_login_url).path

    @property
    def logout_path(self) -> str:
        """The sign-out path, the sign-in path's sibling."""
        head, _, _ = self.login_path.rpartition("/")
        return f"{head}/logout" if head else "/logout"

    @property
    def mcp_resource_url(self) -> str:
        """The RFC 8707 resource identifier of this deployment's MCP endpoint.

        It is derived, not configured: the transport is always served at
        ``/mcp`` on this deployment's public origin. The MCP SDK compares an
        access token's ``resource`` with this value, so the local token verifier
        stamps exactly it.
        """
        return f"{self.public_url.rstrip('/')}/mcp"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Read and validate one deployment's configuration.

        ``APP_BRAND`` is read here, once, and the resulting :class:`Environment`
        is handed to every block reader, so a deployment's brand is composed
        into every name from a single value.
        """
        source = os.environ if environ is None else environ
        env = Environment(source, brand=Environment.brand_of(source))
        identity = IdentitySettings.from_values(env)
        oauth = identity.oauth
        return cls(
            identity=identity,
            database=DatabaseSettings(
                host=env.text("DB_HOST", "127.0.0.1"),
                port=env.integer("DB_PORT", 5432),
                name=env.text("DB_NAME", "cms_db"),
                user=env.text("DB_USER", "postgres"),
                password=env.text("DB_PASSWORD"),
                schema=env.text("DB_SCHEMA", SCHEMA),
            ),
            surfaces=SurfaceSettings.from_values(env),
            media=MediaSettings.from_values(env),
            embeddings=EmbeddingSettings.from_values(env),
            copilot=CopilotSettings.from_values(
                env,
                issuer=oauth.issuer if oauth is not None else None,
            ),
            public_url=env.text("PUBLIC_URL", "http://localhost:8000").rstrip("/"),
            bind_host=env.text("BIND_HOST", "127.0.0.1"),
            bind_port=env.integer("BIND_PORT", 8000),
            log_level=env.text("LOG_LEVEL", "WARNING"),
            site_title=env.text("SITE_TITLE", "RhoSocial CMS"),
            site_description=env.text("SITE_DESCRIPTION"),
            site_language=env.text("SITE_LANGUAGE", "en"),
            pool_min_size=env.integer("POOL_MIN_SIZE", 1),
            pool_max_size=env.integer("POOL_MAX_SIZE", 10),
            pool_timeout=env.number("POOL_TIMEOUT", 30.0),
            web_login_url=env.text("WEB_LOGIN_URL", "/auth/login"),
            web_access_cookie=env.text("WEB_ACCESS_COOKIE", "RHOSOCIAL_ACCESS"),
            web_csrf_cookie=env.text("WEB_CSRF_COOKIE", "csrf_token"),
            locale_cookie=env.text("LOCALE_COOKIE", LOCALE_COOKIE),
            article_meta=ArticleMetaField.parse_list(
                env.csv(
                    "ARTICLE_META",
                    tuple(field.value for field in DEFAULT_ARTICLE_META),
                )
            ),
            a11y_gate=env.text("A11Y_GATE", "warn"),  # type: ignore[arg-type]
            copilot_context_window=env.integer("COPILOT_CONTEXT_WINDOW", 32_000),
            editing_idle_minutes=env.integer("EDITING_IDLE_MINUTES", 30),
            editing_expire_days=env.integer("EDITING_EXPIRE_DAYS", 7),
        )
