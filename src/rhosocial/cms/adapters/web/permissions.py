# src/rhosocial/cms/adapters/web/permissions.py
"""The permission declaration: what this deployment can be asked to do.

Defining permissions obliges an application to declare them twice, from one
source. This module is that source:

* :class:`PermissionsCatalogue` authors each scope once -- who should hold it and
  how risky it is -- and derives both the meaning (the translated sentence an
  administrator reads) and the enforcement (the REST routes and MCP tools a
  scope gates) from the very :class:`ActionSpec` objects the surfaces are mounted
  from. There is no second scope list.
* :meth:`PermissionsCatalogue.rows` renders that table for a person, and
  :meth:`PermissionsCatalogue.manifest` publishes it machine-readably as the
  framework's :class:`AppManifest`.

The page (:class:`~rhosocial.cms.adapters.web.pages.CmsWebSurface`) is part of
the management surface and answers a person: it never displays a credential and
performs no lookup. It names this deployment's own coordinates from its settings
and does not announce other applications -- the deployment registry owns that.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from rhosocial.agentplane.actions import ActionSpec
from rhosocial.agentplane.registry import (
    AppManifest,
    AppVersion,
    PermissionDescriptor,
)

from ... import __version__
from ...controllers.collections import COLLECTIONS_READ, COLLECTIONS_WRITE
from ...controllers.documents import DOCUMENTS_READ, DOCUMENTS_WRITE
from ...controllers.drafts import DRAFTS_WRITE
from ...controllers.publications import PUBLICATIONS_WRITE
from ...controllers.suggestions import SUGGESTIONS_WRITE
from ...i18n import SUPPORTED_LOCALES, WebLanguage, locale_tag, text_direction, translations
from ...settings import Settings

__all__ = [
    "Holder",
    "PermissionApplication",
    "PermissionDeclaration",
    "PermissionRow",
    "PermissionsCatalogue",
    "RelatedSystem",
    "Risk",
]


class Holder(StrEnum):
    """Who should hold a permission by default.

    A suggestion, not an authorization rule: the scope table decides what a
    credential may do, and the deployment's directory decides who holds it.
    """

    ANONYMOUS = "anonymous"
    USER = "user"
    OPERATOR = "operator"
    AGENT = "agent"


class Risk(StrEnum):
    """How much a mistaken use of a permission can cost."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True)
class PermissionDeclaration:
    """One authored declaration: everything the specs cannot say by themselves.

    ``holder`` and ``risk`` are the judgement a scope needs and no binding carries.
    ``web_pages`` names the Web console paths that check this scope -- Web pages
    are not ActionSpecs, so their enforcement cannot be derived and is declared
    here instead (one authoritative word, not a second scope table).
    """

    scope: str
    holder: Holder = Holder.USER
    risk: Risk = Risk.LOW
    web_pages: tuple[str, ...] = ()


@dataclass(frozen=True)
class PermissionRow:
    """One rendered table row: the declaration plus where it is enforced."""

    scope: str
    allows: str
    holder: str
    risk: str
    enforced_on: tuple[str, ...]
    surfaces: tuple[str, ...]


@dataclass(frozen=True)
class PermissionApplication:
    """The block describing this application on the page."""

    id: str
    purpose: str
    base: str


@dataclass(frozen=True)
class RelatedSystem:
    """One system this deployment depends on, named by this deployment's settings."""

    label: str
    value: str


class PermissionsCatalogue:
    """The one declaration table, completed by the actions it covers."""

    #: The stable identity, and the first segment of every permission name.
    APP_ID = "cms"
    NAME = "RhoSocial CMS"
    SOURCE = "https://github.com/rhosocial/python-cms"
    LICENSE = "Apache-2.0"

    #: Where the machine-readable document is published below the Web surface.
    MANIFEST_PATH = "/.well-known/agent-app.json"

    #: The authored declarations. The meaning of each is the catalogue sentence
    #: of its scope, and its enforcement is derived from the ActionSpecs, so
    #: adding an action cannot leave a permission undeclared, and a declared
    #: scope that no action or Web page checks is an orphan the guard refuses.
    DECLARATIONS: tuple[PermissionDeclaration, ...] = (
        PermissionDeclaration(
            scope=COLLECTIONS_READ,
            holder=Holder.USER,
            risk=Risk.LOW,
        ),
        PermissionDeclaration(
            scope=COLLECTIONS_WRITE,
            holder=Holder.USER,
            risk=Risk.MEDIUM,
            web_pages=("/collections/{collection_id}",),
        ),
        PermissionDeclaration(
            scope=DOCUMENTS_READ,
            holder=Holder.USER,
            risk=Risk.LOW,
        ),
        PermissionDeclaration(
            scope=DOCUMENTS_WRITE,
            holder=Holder.USER,
            risk=Risk.MEDIUM,
        ),
        PermissionDeclaration(
            scope=DRAFTS_WRITE,
            holder=Holder.USER,
            risk=Risk.LOW,
        ),
        PermissionDeclaration(
            scope=PUBLICATIONS_WRITE,
            holder=Holder.USER,
            risk=Risk.HIGH,
        ),
        PermissionDeclaration(
            scope=SUGGESTIONS_WRITE,
            holder=Holder.OPERATOR,
            risk=Risk.MEDIUM,
        ),
    )

    def __init__(self, specs: Iterable[ActionSpec]) -> None:
        self._specs = tuple(specs)
        self._enforcement = self.enforcement_of(self._specs)

    @classmethod
    def from_specs(cls, specs: Iterable[ActionSpec]) -> PermissionsCatalogue:
        """The catalogue completed by the actions the surfaces mount."""
        return cls(specs)

    # --- the two tables the guard compares --------------------------------

    @property
    def declarations(self) -> tuple[PermissionDeclaration, ...]:
        """The authored declarations, in vocabulary order."""
        return self.DECLARATIONS

    @property
    def scopes(self) -> frozenset[str]:
        """Every scope the mounted actions require."""
        return frozenset(scope for spec in self._specs for scope in spec.scopes)

    @property
    def undeclared(self) -> tuple[str, ...]:
        """Scopes the actions require that no declaration covers."""
        return tuple(sorted(self.scopes - {item.scope for item in self.DECLARATIONS}))

    @property
    def orphans(self) -> tuple[str, ...]:
        """Declared scopes no action and no Web page checks."""
        used = self.scopes | {item.scope for item in self.DECLARATIONS if item.web_pages}
        return tuple(sorted({item.scope for item in self.DECLARATIONS} - used))

    @staticmethod
    def enforcement_of(
        specs: Iterable[ActionSpec],
    ) -> dict[str, tuple[tuple[str, ...], tuple[str, ...]]]:
        """Each scope's enforced-on targets and surfaces, from the specs.

        A REST binding is named ``METHOD path`` and an MCP binding by its tool
        name, which are the identifiers a reader can find in the deployment;
        duplicate names collapse, and the declaration order of the actions
        decides the row order (so the page is stable across requests).
        """
        targets: dict[str, list[str]] = {}
        surfaces: dict[str, list[str]] = {}
        for spec in specs:
            for scope in spec.scopes:
                if spec.rest is not None:
                    name = f"{spec.rest.method} {spec.rest.path}"
                    if name not in targets.setdefault(scope, []):
                        targets[scope].append(name)
                    if "rest" not in surfaces.setdefault(scope, []):
                        surfaces[scope].append("rest")
                if spec.mcp is not None:
                    if spec.mcp.tool not in targets.setdefault(scope, []):
                        targets[scope].append(spec.mcp.tool)
                    if "mcp" not in surfaces.setdefault(scope, []):
                        surfaces[scope].append("mcp")
        return {
            scope: (tuple(targets.get(scope, ())), tuple(surfaces.get(scope, ())))
            for scope in set(targets) | set(surfaces)
        }

    # --- the page ----------------------------------------------------------

    @staticmethod
    def language(locale: str) -> WebLanguage:
        """A Web language value for a named catalogue, without a request."""
        return WebLanguage(
            locale=locale,
            tag=locale_tag(locale),
            direction=text_direction(locale),
            catalog=translations("web", locale),
        )

    def rows(self, language: WebLanguage) -> tuple[PermissionRow, ...]:
        """The declaration table as a person reads it, in this request's language.

        Every catalogue key is written literally here: the i18n guard reads this
        call site to know the keys are used, and a key cannot quietly become
        unreferenced.
        """
        allows = {
            COLLECTIONS_READ: language.gettext("web.permissions.allows.collections_read"),
            COLLECTIONS_WRITE: language.gettext("web.permissions.allows.collections_write"),
            DOCUMENTS_READ: language.gettext("web.permissions.allows.documents_read"),
            DOCUMENTS_WRITE: language.gettext("web.permissions.allows.documents_write"),
            DRAFTS_WRITE: language.gettext("web.permissions.allows.drafts_write"),
            PUBLICATIONS_WRITE: language.gettext("web.permissions.allows.publications_write"),
            SUGGESTIONS_WRITE: language.gettext("web.permissions.allows.suggestions_write"),
        }
        holders = {
            Holder.ANONYMOUS: language.gettext("web.permissions.holder.anonymous"),
            Holder.USER: language.gettext("web.permissions.holder.user"),
            Holder.OPERATOR: language.gettext("web.permissions.holder.operator"),
            Holder.AGENT: language.gettext("web.permissions.holder.agent"),
        }
        risks = {
            Risk.LOW: language.gettext("web.permissions.risk.low"),
            Risk.MEDIUM: language.gettext("web.permissions.risk.medium"),
            Risk.HIGH: language.gettext("web.permissions.risk.high"),
        }
        rows: list[PermissionRow] = []
        for declared in self.DECLARATIONS:
            targets, surfaces = self._enforcement.get(declared.scope, ((), ()))
            presented = (*surfaces, "web") if declared.web_pages else surfaces
            rows.append(
                PermissionRow(
                    scope=declared.scope,
                    allows=allows.get(declared.scope, declared.scope),
                    holder=holders[declared.holder],
                    risk=risks[declared.risk],
                    enforced_on=targets,
                    surfaces=presented,
                )
            )
        return tuple(rows)

    def application(self, language: WebLanguage, settings: Settings) -> PermissionApplication:
        """The block naming this application and how it addresses itself."""
        return PermissionApplication(
            id=self.APP_ID,
            purpose=language.gettext("web.permissions.purpose"),
            base=settings.public_url,
        )

    def related_systems(
        self,
        language: WebLanguage,
        settings: Settings,
    ) -> tuple[RelatedSystem, ...]:
        """The systems this deployment depends on, from its own identity block.

        An empty coordinate is left out rather than shown blank: a deployment
        with the standalone identity system has no issuer to name, and inventing
        one would read as a dependency it does not have. The console is not a
        dependency of this application, so it is never listed.
        """
        entries: list[RelatedSystem] = []
        oauth = settings.identity.oauth
        if oauth is not None and oauth.issuer:
            entries.append(
                RelatedSystem(
                    label=language.gettext("web.permissions.related_issuer"),
                    value=oauth.issuer,
                )
            )
        entries.append(
            RelatedSystem(
                label=language.gettext("web.permissions.related_sign_in"),
                value=settings.web_login_url,
            )
        )
        return tuple(entries)

    # --- the machine-readable half -----------------------------------------

    def permission_labels(self) -> tuple[PermissionDescriptor, ...]:
        """Every permission with its English and Chinese label.

        The labels come from the same rows the page renders, in the two
        languages the manifest carries -- so a permission cannot be described
        one way to a person and another way to the management plane.
        """
        english = {row.scope: row.allows for row in self.rows(self.language("en"))}
        chinese = {row.scope: row.allows for row in self.rows(self.language("zh_CN"))}
        return tuple(
            PermissionDescriptor(
                name=declared.scope,
                label={
                    "en": english[declared.scope],
                    "zh_CN": chinese[declared.scope],
                },
            )
            for declared in self.DECLARATIONS
        )

    def entry_points(self, settings: Settings) -> dict[str, str]:
        """The ends this deployment can name; a disabled surface is left out."""
        base = settings.public_url.rstrip("/")
        resolved = {"web": base}
        if settings.surfaces.rest:
            resolved["rest"] = base + "/api/v1"
        if settings.surfaces.mcp:
            resolved["mcp"] = base + "/mcp"
        return resolved

    def manifest(self, settings: Settings) -> AppManifest:
        """The document this deployment publishes to the management plane."""
        identity: dict[str, str | list[str]] = {
            "system": settings.identity.system.value,
            "scopes": sorted(self.scopes),
        }
        oauth = settings.identity.oauth
        if oauth is not None and oauth.issuer:
            identity["issuer"] = oauth.issuer
        if oauth is not None and oauth.audience:
            identity["audience"] = oauth.audience
        health: dict[str, str] = {}
        if settings.surfaces.rest:
            base = settings.public_url.rstrip("/")
            health = {"live": base + "/livez", "ready": base + "/readyz"}
        return AppManifest(
            app_id=self.APP_ID,
            name=self.NAME,
            version=AppVersion.parse(__version__),
            languages=tuple(locale_tag(code) for code in SUPPORTED_LOCALES),
            default_language="en",
            source=self.SOURCE,
            license=self.LICENSE,
            entry_points=self.entry_points(settings),
            health=health,
            identity=identity,
            permissions=self.permission_labels(),
            capabilities={"directory_snapshot": False},
        )
