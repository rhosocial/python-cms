# src/rhosocial/cms/container.py
"""The composition root: one place that selects every implementation.

Nothing below this module branches on the identity system's name, on which
database backend is deployed, or on which media providers are enabled. The
container reads the typed settings once, builds the concrete objects and hands
them to the controllers as ports.

Two objects are kept apart on purpose:

* :class:`Container` is a pure value: it assembles repositories, services and
  adapters without opening a connection.
* :class:`AsyncContainer` owns the things that must be opened and closed -- the
  storage pool and the local identity backend -- so a request handler never
  manages their lifetime.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rhosocial.activerecord.backend.impl.postgres.backend.async_backend import (
    AsyncPostgresBackend,
)
from rhosocial.activerecord.backend.impl.postgres.config import PostgresConnectionConfig

from .adapters.identity.access import BearerAccessResolver, LocalCredentialSource
from .adapters.identity.agentplane import AgentplaneIdentityResolver
from .adapters.identity.base import IdentityResolver
from .adapters.identity.local import LocalIdentityModels, LocalIdentityResolver
from .adapters.web.base import BrowserAuthenticator
from .adapters.web.identity import AgentplaneBrowserIdentity, LocalBrowserIdentity
from .media import (
    AsyncLocalMediaStorage,
    AsyncS3MediaStorage,
    CdnDelivery,
    LocalDelivery,
    LocalMediaSettings,
    LocalMediaStorage,
    MediaProvider,
    MediaRegistry,
    MediaUploadPolicy,
    S3MediaSettings,
    S3MediaStorage,
)
from .repositories import (
    ActiveRecordCollectionRepository,
    ActiveRecordDocumentRepository,
    ActiveRecordDraftRepository,
    ActiveRecordPublicationRepository,
    ActiveRecordSuggestionRepository,
    CollectionRepository,
    DocumentRepository,
    DraftRepository,
    PublicationRepository,
    SuggestionRepository,
)
from .services import (
    Clock,
    CollectionService,
    DocumentService,
    DraftService,
    PublicationService,
    SuggestionService,
)
from .settings import IdentitySystem, Settings
from .site import SiteConfig
from .storage import PostgresStorage, Storage
from .tables import ALL_TABLES

__all__ = [
    "AsyncContainer",
    "Container",
    "LocalIdentityBootstrap",
    "Repositories",
    "SchemaState",
    "Services",
]


@dataclass(frozen=True)
class Repositories:
    """Every persistence port the actions may use."""

    collections: CollectionRepository
    documents: DocumentRepository
    drafts: DraftRepository
    publications: PublicationRepository
    suggestions: SuggestionRepository


@dataclass(frozen=True)
class Services:
    """Every application service built over the repositories."""

    collections: CollectionService
    documents: DocumentService
    drafts: DraftService
    publications: PublicationService
    suggestions: SuggestionService


@dataclass(frozen=True)
class SchemaState:
    """The tables this deployment expects, for the readiness body."""

    schema: str
    tables: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        """Plain data for the probe payload."""
        return {"schema": self.schema, "tables": list(self.tables)}


class LocalIdentityBootstrap:
    """Bind the bundled user app's models to the identity database.

    Only the models named by :class:`LocalIdentityModels` are configured: the
    CMS connection never gains access to the identity tables, and the identity
    connection never gains access to the CMS tables.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def connection_config(self) -> PostgresConnectionConfig:
        database = self._settings.identity.database
        if database is None:  # pragma: no cover - guarded by IdentitySettings
            raise ValueError("the local identity system needs identity database coordinates")
        return PostgresConnectionConfig(
            host=database.host,
            port=database.port,
            database=database.name,
            username=database.user,
            password=database.password,
            search_path=database.schema,
        )

    async def configure(self) -> None:
        """Configure exactly the models the local resolver reads."""
        config = self.connection_config()
        for model in LocalIdentityModels.all():
            await model.configure(config, AsyncPostgresBackend)


@dataclass(frozen=True)
class Container:
    """The assembled object graph of one CMS process."""

    settings: Settings
    storage: Storage
    identity: IdentityResolver
    access: BearerAccessResolver
    credential_source: Any
    media: MediaRegistry
    site: SiteConfig
    repositories: Repositories
    services: Services
    manages_identity_backend: bool = False
    browser: BrowserAuthenticator | None = None

    def real_storage(self) -> Storage:
        """The storage the readiness probe pings."""
        return self.storage

    def schema_state(self) -> SchemaState:
        """The tables this deployment expects."""
        return SchemaState(schema=self.settings.database.schema, tables=ALL_TABLES)

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        storage: Storage | None = None,
        identity: IdentityResolver | None = None,
        credential_source: Any = None,
        media: MediaRegistry | None = None,
        site: SiteConfig | None = None,
        repositories: Repositories | None = None,
        clock: Clock | None = None,
        browser: BrowserAuthenticator | None = None,
    ) -> Container:
        """Select one implementation of every port from the typed settings.

        The keyword overrides exist for tests and for embedding the CMS in
        another host: the defaults are the production selection, and every
        branch on the identity system's name lives here.
        """
        resolved_storage = storage or PostgresStorage(settings)
        resolved_identity = identity or cls.identity_from(settings)
        resolved_source = credential_source or cls.credential_source_from(
            settings, resolved_identity
        )
        resolved_repositories = repositories or cls.repositories_from(resolved_storage)

        return cls(
            settings=settings,
            storage=resolved_storage,
            identity=resolved_identity,
            access=BearerAccessResolver(resolved_identity),
            credential_source=resolved_source,
            media=media or cls.media_from(settings),
            site=site or cls.site_from(settings),
            repositories=resolved_repositories,
            services=cls.services_from(
                resolved_repositories,
                clock if clock is not None else Clock(),
            ),
            manages_identity_backend=(
                identity is None and settings.identity.system is IdentitySystem.LOCAL
            ),
            browser=(
                browser if browser is not None else cls.browser_from(settings, resolved_identity)
            ),
        )

    @classmethod
    def identity_from(cls, settings: Settings) -> IdentityResolver:
        """The one identity adapter the deployment selected."""
        if settings.identity.system is IdentitySystem.LOCAL:
            return LocalIdentityResolver()
        oauth = settings.identity.oauth
        if oauth is None:  # pragma: no cover - guarded by IdentitySettings
            raise ValueError("the agentplane identity system needs OAuth settings")
        return AgentplaneIdentityResolver.from_oauth(oauth)

    @classmethod
    def credential_source_from(cls, settings: Settings, identity: IdentityResolver) -> Any:
        """The MCP transport's view of the same identity decision."""
        if settings.identity.system is IdentitySystem.LOCAL or not isinstance(
            identity, AgentplaneIdentityResolver
        ):
            return LocalCredentialSource(identity)
        return identity.verifier

    @classmethod
    def browser_from(
        cls,
        settings: Settings,
        identity: IdentityResolver,
    ) -> BrowserAuthenticator | None:
        """The browser identity of the selected system, when Web is on.

        The branch on the identity system's name exists only here. A custom
        resolver (tests, embedding) has no browser mechanism of its own, so it
        answers anonymous until the host injects one.
        """
        if not settings.surfaces.web:
            return None
        if settings.identity.system is IdentitySystem.LOCAL:
            if not isinstance(identity, LocalIdentityResolver):
                return None
            return LocalBrowserIdentity(
                identity,
                session_cookie=settings.identity.session_cookie,
                csrf_cookie=settings.web_csrf_cookie,
            )
        if not isinstance(identity, AgentplaneIdentityResolver):
            return None
        return AgentplaneBrowserIdentity(
            identity,
            access_cookie=settings.web_access_cookie,
            csrf_cookie=settings.web_csrf_cookie,
        )

    @classmethod
    def repositories_from(cls, storage: Storage) -> Repositories:
        """The production repositories, all sharing the container's pool."""
        return Repositories(
            collections=ActiveRecordCollectionRepository(storage),
            documents=ActiveRecordDocumentRepository(storage),
            drafts=ActiveRecordDraftRepository(storage),
            publications=ActiveRecordPublicationRepository(storage),
            suggestions=ActiveRecordSuggestionRepository(storage),
        )

    @classmethod
    def services_from(cls, repositories: Repositories, clock: Clock) -> Services:
        """Build every service over the repository set."""
        return Services(
            collections=CollectionService(repositories.collections, clock),
            documents=DocumentService(
                repositories.documents,
                repositories.collections,
                clock,
            ),
            drafts=DraftService(repositories.documents, repositories.drafts, clock),
            publications=PublicationService(
                repositories.documents,
                repositories.publications,
                clock,
            ),
            suggestions=SuggestionService(
                repositories.suggestions,
                repositories.documents,
                clock,
            ),
        )

    @classmethod
    def media_from(cls, settings: Settings) -> MediaRegistry:
        """Register local always, and s3/cdn only when enabled.

        ``cdn`` is a delivery layer over the same keys: its storage is the
        local provider's, and its delivery produces CDN URLs (signed when a
        signer is configured). Replication only targets ``s3``; a CDN copy of
        the same bytes would be the same object under a second name.
        """
        media = settings.media
        local_storage = AsyncLocalMediaStorage(
            LocalMediaStorage(
                LocalMediaSettings(
                    root=Path(media.local_root),
                    base_url=media.local_url_base,
                )
            )
        )
        providers = [
            MediaProvider("local", local_storage, LocalDelivery(media.local_url_base)),
        ]
        if "s3" in media.all_providers:
            providers.append(
                MediaProvider(
                    "s3",
                    AsyncS3MediaStorage(
                        S3MediaStorage(
                            S3MediaSettings(
                                bucket=media.s3_bucket or "",
                                prefix=media.s3_prefix,
                                region=media.s3_region,
                                endpoint_url=media.s3_endpoint_url,
                            )
                        )
                    ),
                )
            )
        if "cdn" in media.all_providers:
            providers.append(
                MediaProvider(
                    "cdn",
                    local_storage,
                    CdnDelivery(media.cdn_base_url or ""),
                )
            )
        replicas = ("s3",) if "s3" in media.all_providers else ()
        return MediaRegistry(providers, MediaUploadPolicy("local", replicas))

    @classmethod
    def site_from(cls, settings: Settings) -> SiteConfig:
        """The public-site address book for this deployment."""
        return SiteConfig(
            base_url=settings.public_url,
            title=settings.site_title,
            description=settings.site_description,
            language=settings.site_language,
        )


class AsyncContainer:
    """Owns the opened lifetime of a :class:`Container`'s backends.

    Async only: the PostgreSQL driver and the MCP/FastAPI shells are async, so
    there is no synchronous twin to provide in this slice.
    """

    def __init__(self, container: Container) -> None:
        self._container = container
        self._started = False

    @classmethod
    def from_settings(cls, settings: Settings, **overrides: Any) -> AsyncContainer:
        """Build the object graph without opening a connection."""
        return cls(Container.from_settings(settings, **overrides))

    @property
    def container(self) -> Container:
        """The assembled value this object manages."""
        return self._container

    @property
    def started(self) -> bool:
        """Whether :meth:`start` has opened the backends."""
        return self._started

    async def start(self) -> Container:
        """Open the storage pool and, for ``local``, the identity backend."""
        if not self._started:
            await self._container.storage.open()
            if self._container.manages_identity_backend:
                await LocalIdentityBootstrap(self._container.settings).configure()
            self._started = True
        return self._container

    async def stop(self) -> None:
        """Release every backend this container opened."""
        if self._started:
            await self._container.storage.close()
            self._started = False
