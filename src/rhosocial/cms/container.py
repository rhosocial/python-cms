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
  storage pool and, in standalone identity mode, the identity models' own
  connections -- so a request handler never manages their lifetime.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from rhosocial.activerecord.backend.impl.postgres.backend.async_backend import (
    AsyncPostgresBackend,
)
from rhosocial.activerecord.backend.impl.postgres.config import PostgresConnectionConfig
from rhosocial.agentplane.assist import TurnStore

from .adapters.identity.access import BearerAccessResolver, LocalCredentialSource
from .adapters.identity.agentplane import AgentplaneIdentityResolver
from .adapters.identity.base import IdentityResolver
from .adapters.identity.local import LocalIdentityModels, LocalIdentityResolver, LocalSignIn
from .adapters.llm.completion import LlmCenterCompletion, LlmCenterCompletionSettings
from .adapters.llm.search_answer import LlmSearchAnswerer
from .adapters.llm.search_intent import LlmSearchIntentPlanner
from .adapters.web.base import BrowserAuthenticator
from .adapters.web.identity import AgentplaneBrowserIdentity, LocalBrowserIdentity
from .copilot import (
    AsyncCompletionClient,
    AsyncCopilotService,
    CopilotTurnService,
)
from .domain.accessibility import AccessibilityGate
from .domain.copilot_commands import CopilotCommandRegistry
from .domain.search import SearchAnswerer, SearchPlanner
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
    AccessibilityAckRepository,
    ActiveRecordAccessibilityAckRepository,
    ActiveRecordBlockStore,
    ActiveRecordCollectionMemberRepository,
    ActiveRecordCollectionRepository,
    ActiveRecordCopilotSessionRepository,
    ActiveRecordDocumentRepository,
    ActiveRecordDraftChangeRepository,
    ActiveRecordDraftRepository,
    ActiveRecordEmbeddingRepository,
    ActiveRecordPublicationRepository,
    ActiveRecordSearchRepository,
    ActiveRecordSessionEventRepository,
    ActiveRecordSessionRepository,
    ActiveRecordSiteRouteRepository,
    ActiveRecordSuggestionRepository,
    ActiveRecordTagRepository,
    ActiveRecordTurnStore,
    CollectionLabelDirectory,
    CollectionMemberRepository,
    CollectionRepository,
    CopilotSessionRepository,
    DocumentRepository,
    DraftChangeRepository,
    DraftRepository,
    EditingSessionRepository,
    EmbeddingRepository,
    InMemoryAccessibilityAckRepository,
    InMemoryCopilotSessionRepository,
    InMemoryDraftChangeRepository,
    InMemoryEmbeddingRepository,
    InMemorySearchRepository,
    InMemorySessionEventRepository,
    InMemorySessionRepository,
    InMemorySiteRouteRepository,
    InMemoryTagRepository,
    PublicationRepository,
    SearchRepository,
    SessionEventRepository,
    SiteRouteRepository,
    SuggestionRepository,
    TagLabelDirectory,
    TagRepository,
    VersionProjection,
)
from .services import (
    AsyncEmbeddingProvider,
    Clock,
    CollectionCompositionService,
    CollectionService,
    CopilotSessionService,
    DocumentService,
    DraftService,
    EditingSessionService,
    EmbeddingService,
    PublicationService,
    SearchService,
    SiteRouteService,
    SuggestionService,
    TagService,
)
from .settings import ConfigurationError, IdentitySystem, Settings
from .site import SiteConfig
from .storage import PostgresStorage, Storage
from .tables import ALL_TABLES, IDENTITY_TABLES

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
    collection_members: CollectionMemberRepository
    documents: DocumentRepository
    drafts: DraftRepository
    publications: PublicationRepository
    suggestions: SuggestionRepository
    tags: TagRepository | None = None
    accessibility_acks: AccessibilityAckRepository | None = None
    copilot_sessions: CopilotSessionRepository | None = None
    copilot_turns: TurnStore | None = None
    embeddings: EmbeddingRepository | None = None
    search: SearchRepository | None = None
    site_routes: SiteRouteRepository | None = None
    sessions: EditingSessionRepository | None = None
    draft_changes: DraftChangeRepository | None = None
    session_events: SessionEventRepository | None = None


@dataclass(frozen=True)
class Services:
    """Every application service built over the repositories."""

    collections: CollectionService
    collection_composition: CollectionCompositionService
    documents: DocumentService
    drafts: DraftService
    editing_sessions: EditingSessionService
    publications: PublicationService
    suggestions: SuggestionService
    tags: TagService
    copilot_sessions: CopilotSessionService
    embeddings: EmbeddingService
    search: SearchService
    site_routes: SiteRouteService


@dataclass(frozen=True)
class SchemaState:
    """The tables this deployment expects, for the readiness body."""

    schema: str
    tables: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        """Plain data for the probe payload."""
        return {"schema": self.schema, "tables": list(self.tables)}


class LocalIdentityBootstrap:
    """Bind the library's identity models to the CMS database.

    In standalone mode the identity tables are CMS tables: ``users``,
    ``user_infos``, ``password_auths`` and ``local_tokens`` live in the
    deployment's schema (``CMS_DB_SCHEMA``), created by the same provisioning
    plan as the content tables. Only the models named by
    :class:`LocalIdentityModels` are bound, and their own connection carries
    the schema as ``default_schema`` exactly as the CMS content connection
    does.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def connection_config(self) -> PostgresConnectionConfig:
        database = self._settings.database
        return PostgresConnectionConfig(
            host=database.host,
            port=database.port,
            database=database.name,
            username=database.user,
            password=database.password,
            default_schema=database.schema,
        )

    async def configure(self) -> tuple[Any, ...]:
        """Configure exactly the models the local resolver reads.

        Returns the backends it created, so the container can close them
        instead of leaking one connection per model. A failure halfway leaves
        no half-open set behind.
        """
        config = self.connection_config()
        backends: list[Any] = []
        try:
            for model in LocalIdentityModels.all():
                await model.configure(config, AsyncPostgresBackend)
                backends.append(model.backend())
        except Exception:
            for backend in backends:
                try:
                    await backend.disconnect()
                except Exception:  # noqa: BLE001 - already failing
                    pass
            raise
        return tuple(backends)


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
    sign_in: LocalSignIn | None = None
    copilot: AsyncCopilotService | None = None
    turns: CopilotTurnService | None = None
    copilot_commands: CopilotCommandRegistry = field(
        default_factory=CopilotCommandRegistry.standard
    )

    def real_storage(self) -> Storage:
        """The storage the readiness probe pings."""
        return self.storage

    def schema_state(self) -> SchemaState:
        """The tables this deployment expects.

        The standalone identity tables are CMS tables, so a ``local``
        deployment reports them with the content tables; an ``agentplane``
        deployment never creates them and must not claim to have them.
        """
        tables = ALL_TABLES
        if self.settings.identity.system is IdentitySystem.LOCAL:
            tables = (*tables, *IDENTITY_TABLES)
        return SchemaState(schema=self.settings.database.schema, tables=tables)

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
        sign_in: LocalSignIn | None = None,
        completion: AsyncCompletionClient | None = None,
        embedding_provider: AsyncEmbeddingProvider | None = None,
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
        resolved_repositories = repositories or cls.repositories_from(
            resolved_storage,
            projection=ActiveRecordSearchRepository(resolved_storage),
        )
        resolved_clock = clock if clock is not None else Clock()
        resolved_completion = (
            completion if completion is not None else cls.completion_from(settings)
        )
        resolved_copilot = cls.copilot_from(resolved_completion)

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
                resolved_clock,
                settings.a11y_gate,
                (
                    embedding_provider
                    if embedding_provider is not None
                    else cls.embedding_provider_from(settings)
                ),
                planner=cls.search_planner_from(resolved_completion, resolved_repositories),
                answerer=cls.search_answerer_from(resolved_completion),
                idle_after=timedelta(minutes=settings.editing_idle_minutes),
                expire_after=timedelta(days=settings.editing_expire_days),
            ),
            manages_identity_backend=(
                identity is None and settings.identity.system is IdentitySystem.LOCAL
            ),
            browser=(
                browser if browser is not None else cls.browser_from(settings, resolved_identity)
            ),
            sign_in=(
                sign_in if sign_in is not None else cls.sign_in_from(settings, resolved_identity)
            ),
            copilot=resolved_copilot,
            turns=cls.turns_from(resolved_repositories, resolved_clock, resolved_copilot),
        )

    @classmethod
    def identity_from(cls, settings: Settings) -> IdentityResolver:
        """The one identity adapter the deployment selected."""
        if settings.identity.system is IdentitySystem.LOCAL:
            return LocalIdentityResolver(
                session_cookie=settings.identity.session_cookie,
                session_secret=settings.identity.require_session_secret(),
                # The deployment's own MCP endpoint, so a local token the transport
                # verifies carries the resource the SDK expects to see.
                resource=settings.mcp_resource_url,
            )
        oauth = settings.identity.oauth
        if oauth is None:  # pragma: no cover - guarded by IdentitySettings
            raise ValueError("the agentplane identity system needs OAuth settings")
        return AgentplaneIdentityResolver.from_oauth(oauth)

    @classmethod
    def credential_source_from(cls, settings: Settings, identity: IdentityResolver) -> Any:
        """The MCP transport's view of the same identity decision.

        The standalone system hands the transport the library's own token
        verifier (``verify`` / ``verify_token`` / ``metadata`` are exactly the
        ``CredentialSource`` protocol); agentplane hands it the one JWKS-backed
        verifier the Access resolver already uses. A custom resolver keeps the
        adapter that routes every credential through the CMS seam.
        """
        del settings  # The concrete resolver decides, so an injected one is honoured.
        if isinstance(identity, LocalIdentityResolver):
            return identity.token_verifier
        if isinstance(identity, AgentplaneIdentityResolver):
            return identity.verifier
        return LocalCredentialSource(identity)

    @classmethod
    def browser_from(
        cls,
        settings: Settings,
        identity: IdentityResolver,
    ) -> BrowserAuthenticator | None:
        """The browser identity of the selected system, when Web is on.

        The standalone system reads only its signed session cookie; agentplane
        reads only the access-token cookie. A custom resolver (tests,
        embedding) has no browser mechanism of its own, so it answers
        anonymous until the host injects one.
        """
        if not settings.surfaces.web:
            return None
        if isinstance(identity, LocalIdentityResolver):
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
    def sign_in_from(
        cls,
        settings: Settings,
        identity: IdentityResolver,
    ) -> LocalSignIn | None:
        """The standalone sign-in this deployment mounts, or ``None``.

        Only a ``local`` deployment with the Web surface on serves a form of
        its own: the account source and the session secret live in this
        process, and an anonymous browser has nowhere else to go. The Web
        adapter supplies the Jinja source and the base template when it mounts
        the value; the deployment values are read here, once.
        """
        if not settings.surfaces.web:
            return None
        if not isinstance(identity, LocalIdentityResolver):
            return None
        return LocalSignIn.from_settings(settings, identity.accounts)

    @classmethod
    def search_planner_from(
        cls,
        completion: AsyncCompletionClient | None,
        repositories: Repositories,
    ) -> SearchPlanner | None:
        """The completion-backed search planner, or ``None`` without a client.

        The two label sources are the repositories' bounded vocabulary
        lookups: the model names labels, the compiler resolves them, and no
        lookup can return a row the repository did not just read. No client
        means no planner, and ``mode=natural`` keeps its explicit
        "unavailable" answer.
        """
        if completion is None:
            return None
        return LlmSearchIntentPlanner(
            completion,
            tags=TagLabelDirectory(repositories.tags or InMemoryTagRepository()),
            collections=CollectionLabelDirectory(repositories.collections),
        )

    @classmethod
    def search_answerer_from(
        cls,
        completion: AsyncCompletionClient | None,
    ) -> SearchAnswerer | None:
        """The completion-backed answer synthesizer, or ``None`` without a client.

        No client means no answerer, and an ``answer=true`` request keeps its
        explicit ``unavailable`` refusal instead of pretending to have
        synthesized something.
        """
        if completion is None:
            return None
        return LlmSearchAnswerer(completion)

    @classmethod
    def completion_from(
        cls,
        settings: Settings,
        client: Any = None,
    ) -> AsyncCompletionClient | None:
        """The llm-center completion client, or ``None`` when none is configured.

        One client serves the copilot and the completion-backed search: there
        is one chat endpoint and one service account, so a second client would
        mean a second credential for the same conversation. The coordinates are
        deployment settings; the HTTP client is injected because the CMS
        declares no HTTP dependency of its own. When none is given, ``httpx``
        is imported lazily and the process entry point owns closing the client
        it gets.
        """
        configured = settings.copilot
        if not configured.enabled:
            return None
        if client is None:
            try:
                import httpx
            except ImportError as exc:  # pragma: no cover - deployment choice
                raise ConfigurationError(
                    "CMS_COPILOT_BASE_URL needs an HTTP client: install httpx or inject one"
                ) from exc
            client = httpx.AsyncClient(timeout=configured.timeout)
        return LlmCenterCompletion(
            LlmCenterCompletionSettings(
                chat_url=configured.chat_url,
                token_url=configured.token_url,
                client_id=configured.client_id,
                client_secret=configured.client_secret or "",
                model=configured.model,
                timeout=configured.timeout,
                max_output_tokens=configured.max_output_tokens,
                retries=configured.retries,
                retry_backoff=configured.retry_backoff,
            ),
            client,
        )

    @classmethod
    def copilot_from(
        cls,
        completion: AsyncCompletionClient | None,
    ) -> AsyncCopilotService | None:
        """The copilot service, or ``None`` when no completion client is wired.

        The completion client is :meth:`completion_from` over the deployment's
        copilot settings, or one a host / test injects. Without one the editor
        answers with an explicit capability message instead of failing. The
        service fetches nothing itself: the editor hands it the document
        context it already loaded.
        """
        if completion is None:
            return None
        return AsyncCopilotService(completion)

    @classmethod
    def turns_from(
        cls,
        repositories: Repositories,
        clock: Clock,
        copilot: AsyncCopilotService | None,
    ) -> CopilotTurnService | None:
        """The resumable-turn service, or ``None`` when storage carries no turns.

        The store is the persistence port; the service adds the detached
        executor and the live fan-out. Without a turn store (an embedding that
        supplies its own repositories) the editor keeps the one-shot assist
        path.
        """
        store = repositories.copilot_turns
        if store is None:
            return None
        return CopilotTurnService(store, copilot, clock)

    @classmethod
    def embedding_provider_from(
        cls,
        settings: Settings,
        client: Any = None,
    ) -> AsyncEmbeddingProvider | None:
        """The embeddings provider, or ``None`` when the deployment configures none.

        The endpoint coordinates are deployment settings; the HTTP client is
        injected because the CMS declares no HTTP dependency of its own. When
        none is given, ``httpx`` is imported lazily and the caller (the process
        entry point) owns closing the client it gets.
        """
        configured = settings.embeddings
        if not configured.enabled:
            return None
        if client is None:
            try:
                import httpx
            except ImportError as exc:  # pragma: no cover - deployment choice
                raise ConfigurationError(
                    "CMS_SEARCH_EMBEDDING_URL needs an HTTP client: install httpx " "or inject one"
                ) from exc
            client = httpx.AsyncClient(timeout=configured.timeout)
        from .adapters.llm.embeddings import HttpEmbeddingProvider, HttpEmbeddingSettings

        return HttpEmbeddingProvider(
            HttpEmbeddingSettings(
                url=configured.url,
                model=configured.model,
                dims=configured.dims,
                version=configured.version,
                token=configured.token,
                timeout=configured.timeout,
            ),
            client,
        )

    @classmethod
    def repositories_from(
        cls,
        storage: Storage,
        *,
        projection: VersionProjection | None = None,
    ) -> Repositories:
        """The production repositories, all sharing the container's pool.

        The block store is one object shared by the document and draft
        repositories: both write the same two tables, and a draft's working
        mapping and a version's snapshot must agree on the encoding.
        ``projection`` is the application-side search projection, wired by
        :meth:`from_settings` where a search backend exists.
        """
        blocks = ActiveRecordBlockStore(storage)
        return Repositories(
            collections=ActiveRecordCollectionRepository(storage),
            collection_members=ActiveRecordCollectionMemberRepository(storage),
            documents=ActiveRecordDocumentRepository(
                storage,
                blocks=blocks,
                projection=projection,
            ),
            drafts=ActiveRecordDraftRepository(storage, blocks=blocks),
            sessions=ActiveRecordSessionRepository(storage),
            draft_changes=ActiveRecordDraftChangeRepository(storage),
            session_events=ActiveRecordSessionEventRepository(storage),
            publications=ActiveRecordPublicationRepository(storage),
            suggestions=ActiveRecordSuggestionRepository(storage),
            tags=ActiveRecordTagRepository(storage),
            accessibility_acks=ActiveRecordAccessibilityAckRepository(storage),
            copilot_sessions=ActiveRecordCopilotSessionRepository(storage),
            copilot_turns=ActiveRecordTurnStore(storage),
            embeddings=ActiveRecordEmbeddingRepository(storage),
            search=ActiveRecordSearchRepository(storage),
            site_routes=ActiveRecordSiteRouteRepository(storage),
        )

    @classmethod
    def services_from(
        cls,
        repositories: Repositories,
        clock: Clock,
        gate: AccessibilityGate = AccessibilityGate.WARN,
        embedding_provider: AsyncEmbeddingProvider | None = None,
        planner: SearchPlanner | None = None,
        answerer: SearchAnswerer | None = None,
        idle_after: timedelta | None = None,
        expire_after: timedelta | None = None,
    ) -> Services:
        """Build every service over the repository set."""
        tags = TagService(
            repositories.tags or InMemoryTagRepository(),
            repositories.documents,
            clock,
        )
        embeddings = repositories.embeddings or InMemoryEmbeddingRepository()
        sessions = repositories.sessions or InMemorySessionRepository()
        changes = repositories.draft_changes or InMemoryDraftChangeRepository()
        events = repositories.session_events or InMemorySessionEventRepository()
        editing_sessions = EditingSessionService(
            repositories.documents,
            repositories.drafts,
            sessions,
            events,
            clock,
            idle_after=idle_after,
            expire_after=expire_after,
        )
        return Services(
            collections=CollectionService(repositories.collections, clock),
            collection_composition=CollectionCompositionService(
                repositories.collections,
                repositories.collection_members,
                repositories.documents,
                clock,
            ),
            documents=DocumentService(
                repositories.documents,
                repositories.collections,
                clock,
                tags,
            ),
            drafts=DraftService(
                repositories.documents,
                repositories.drafts,
                changes,
                editing_sessions,
                clock,
            ),
            editing_sessions=editing_sessions,
            publications=PublicationService(
                repositories.documents,
                repositories.publications,
                clock,
                acks=repositories.accessibility_acks or InMemoryAccessibilityAckRepository(),
                gate=gate,
            ),
            suggestions=SuggestionService(
                repositories.suggestions,
                repositories.documents,
                clock,
            ),
            tags=tags,
            copilot_sessions=CopilotSessionService(
                repositories.copilot_sessions or InMemoryCopilotSessionRepository(),
                clock,
            ),
            site_routes=SiteRouteService(
                repositories.site_routes or InMemorySiteRouteRepository(),
                repositories.documents,
                clock,
            ),
            search=SearchService(
                repositories.search or InMemorySearchRepository(),
                clock,
                embedding_provider,
                embeddings,
                planner,
                answerer,
            ),
            embeddings=EmbeddingService(
                embeddings,
                clock,
                embedding_provider,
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
        self._identity_backends: tuple[Any, ...] = ()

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
        """Open the storage pool and, for ``local``, the identity backends."""
        if not self._started:
            await self._container.storage.open()
            if self._container.manages_identity_backend:
                self._identity_backends = await LocalIdentityBootstrap(
                    self._container.settings
                ).configure()
            self._started = True
        return self._container

    async def stop(self) -> None:
        """Release every backend this container opened."""
        if self._started:
            for backend in self._identity_backends:
                try:
                    await backend.disconnect()
                except Exception:  # noqa: BLE001 - teardown is best effort
                    pass
            self._identity_backends = ()
            await self._container.storage.close()
            self._started = False
