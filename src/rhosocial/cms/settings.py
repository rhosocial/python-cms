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
    "IdentityDatabaseSettings",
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

    def number(self, name: str, default: float) -> float:
        """A floating-point value, validated once at construction."""
        raw = self.optional(name)
        if raw is None:
            return default
        try:
            return float(raw)
        except ValueError as exc:
            raise ConfigurationError(f"{name}={raw!r} is not a number") from exc

    def boolean(self, name: str, default: bool) -> bool:
        """A switch accepting the usual true/false spellings, nothing else."""
        raw = self.optional(name)
        if raw is None:
            return default
        text = raw.lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off"}:
            return False
        raise ConfigurationError(f"{name}={raw!r} is not a boolean")

    def csv(self, name: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
        """A comma-separated list, with blank entries dropped."""
        raw = self.optional(name)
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
    def from_values(cls, values: Mapping[str, str]) -> SurfaceSettings:
        env = Environment(values)
        return cls(
            web=env.boolean("CMS_ENABLE_WEB", False),
            rest=env.boolean("CMS_ENABLE_REST", True),
            mcp=env.boolean("CMS_ENABLE_MCP", True),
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
    def from_values(cls, values: Mapping[str, str]) -> EmbeddingSettings:
        env = Environment(values)
        return cls(
            url=env.text("CMS_SEARCH_EMBEDDING_URL").strip(),
            model=env.text("CMS_SEARCH_EMBEDDING_MODEL").strip(),
            dims=env.integer("CMS_SEARCH_EMBEDDING_DIMS", 1024),
            version=env.text("CMS_SEARCH_EMBEDDING_VERSION").strip(),
            token=env.optional("CMS_SEARCH_EMBEDDING_TOKEN"),
            timeout=env.number("CMS_SEARCH_EMBEDDING_TIMEOUT", 30.0),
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
        for name, value in (
            ("CMS_COPILOT_BASE_URL", self.base_url),
            ("CMS_COPILOT_TOKEN_URL", self.token_url),
        ):
            if not value.strip():
                continue
            parsed = urlsplit(value)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ConfigurationError(f"{name} must be an absolute http(s) URL, got {value!r}")
        if self.base_url.strip() and not self.enabled:
            raise ConfigurationError(
                "CMS_COPILOT_BASE_URL needs CMS_COPILOT_CLIENT_ID, "
                "CMS_COPILOT_CLIENT_SECRET and a token endpoint "
                "(CMS_COPILOT_TOKEN_URL, or the agentplane CMS_IDENTITY_OAUTH_ISSUER)"
            )

    @classmethod
    def from_values(
        cls, values: Mapping[str, str], *, issuer: str | None = None
    ) -> CopilotSettings:
        """Read the copilot block; the identity issuer supplies the token endpoint."""
        env = Environment(values)
        return cls(
            base_url=env.text("CMS_COPILOT_BASE_URL").strip(),
            model=env.text("CMS_COPILOT_MODEL").strip(),
            client_id=env.text("CMS_COPILOT_CLIENT_ID").strip(),
            client_secret=env.optional("CMS_COPILOT_CLIENT_SECRET"),
            token_url=env.optional("CMS_COPILOT_TOKEN_URL") or cls.token_endpoint(issuer),
            timeout=env.number("CMS_COPILOT_TIMEOUT", 60.0),
            max_output_tokens=env.integer("CMS_COPILOT_MAX_OUTPUT_TOKENS", 1024),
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
    def from_values(cls, values: Mapping[str, str]) -> MediaSettings:
        env = Environment(values)
        return cls(
            providers=env.csv("CMS_MEDIA_PROVIDERS", ("local",)),
            local_root=env.text("CMS_MEDIA_LOCAL_ROOT", "media"),
            local_url_base=env.text("CMS_MEDIA_LOCAL_URL_BASE", "/media"),
            s3_bucket=env.optional("CMS_MEDIA_S3_BUCKET"),
            s3_prefix=env.text("CMS_MEDIA_S3_PREFIX"),
            s3_region=env.optional("CMS_MEDIA_S3_REGION"),
            s3_endpoint_url=env.optional("CMS_MEDIA_S3_ENDPOINT"),
            cdn_base_url=env.optional("CMS_MEDIA_CDN_BASE_URL"),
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

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Read and validate one deployment's configuration."""
        source = os.environ if environ is None else environ
        env = Environment(source)
        identity = IdentitySettings.from_values(source)
        oauth = identity.oauth
        return cls(
            identity=identity,
            database=DatabaseSettings(
                host=env.text("CMS_DB_HOST", "127.0.0.1"),
                port=env.integer("CMS_DB_PORT", 5432),
                name=env.text("CMS_DB_NAME", "cms_db"),
                user=env.text("CMS_DB_USER", "postgres"),
                password=env.text("CMS_DB_PASSWORD"),
                schema=env.text("CMS_DB_SCHEMA", SCHEMA),
            ),
            surfaces=SurfaceSettings.from_values(source),
            media=MediaSettings.from_values(source),
            embeddings=EmbeddingSettings.from_values(source),
            copilot=CopilotSettings.from_values(
                source,
                issuer=oauth.issuer if oauth is not None else None,
            ),
            public_url=env.text("CMS_PUBLIC_URL", "http://localhost:8000").rstrip("/"),
            bind_host=env.text("CMS_BIND_HOST", "127.0.0.1"),
            bind_port=env.integer("CMS_BIND_PORT", 8000),
            log_level=env.text("CMS_LOG_LEVEL", "WARNING"),
            site_title=env.text("CMS_SITE_TITLE", "RhoSocial CMS"),
            site_description=env.text("CMS_SITE_DESCRIPTION"),
            site_language=env.text("CMS_SITE_LANGUAGE", "en"),
            pool_min_size=env.integer("CMS_POOL_MIN_SIZE", 1),
            pool_max_size=env.integer("CMS_POOL_MAX_SIZE", 10),
            pool_timeout=env.number("CMS_POOL_TIMEOUT", 30.0),
            web_login_url=env.text("CMS_WEB_LOGIN_URL", "/auth/login"),
            web_access_cookie=env.text("CMS_WEB_ACCESS_COOKIE", "RHOSOCIAL_ACCESS"),
            web_csrf_cookie=env.text("CMS_WEB_CSRF_COOKIE", "csrf_token"),
            locale_cookie=env.text("CMS_LOCALE_COOKIE", LOCALE_COOKIE),
            article_meta=ArticleMetaField.parse_list(
                env.csv(
                    "CMS_ARTICLE_META",
                    tuple(field.value for field in DEFAULT_ARTICLE_META),
                )
            ),
            a11y_gate=env.text("CMS_A11Y_GATE", "warn"),  # type: ignore[arg-type]
            copilot_context_window=env.integer("CMS_COPILOT_CONTEXT_WINDOW", 32_000),
        )
