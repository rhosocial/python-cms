# tests/test_permissions_declaration.py
"""The permission declaration, checked against the tables it must mirror.

Two properties matter and neither needs a browser: every scope the actions
require is declared exactly once, and every declared scope gates something
(a route, a tool or a Web page). Rendering the page from the real templates
then proves the declaration reaches a person in every shipped language, and the
manifest proves the same table reaches the management plane.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape
from rhosocial.webui.assets import WebUIAssets

from rhosocial.cms import i18n
from rhosocial.cms.adapters.web.base import WebLinks
from rhosocial.cms.adapters.web.pages import TEMPLATES_DIR, WebAssets
from rhosocial.cms.adapters.web.permissions import (
    Holder,
    PermissionsCatalogue,
    Risk,
)
from rhosocial.cms.app import CmsApplications
from rhosocial.cms.settings import (
    DatabaseSettings,
    IdentitySettings,
    IdentitySystem,
    OAuthSettings,
    Settings,
)


def declared_specs() -> tuple[object, ...]:
    """The action specs the Web surface is handed, built by the production path.

    The controllers only store their services, so a stand-in container is
    enough: the specs are pure declarations, and reading them proves the
    declaration covers the same actions the surfaces mount.
    """
    controllers = CmsApplications.controllers(MagicMock())
    return tuple(spec for controller in controllers for spec in controller.actions)


def catalogue() -> PermissionsCatalogue:
    return PermissionsCatalogue.from_specs(declared_specs())


def settings(*, oauth: OAuthSettings | None = None) -> Settings:
    """One deployment: the standalone system, or the console one when *oauth* names it."""
    identity = (
        IdentitySettings(system=IdentitySystem.LOCAL, session_secret="secret")
        if oauth is None
        else IdentitySettings(system=IdentitySystem.AGENTPLANE, oauth=oauth)
    )
    return Settings(
        identity=identity,
        database=DatabaseSettings(host="localhost", port=5432, name="cms", user="cms"),
        public_url="https://cms.example",
    )


class Page:
    """The declaration page rendered from the real template, without HTTP."""

    @staticmethod
    def environment() -> Environment:
        return Environment(
            loader=FileSystemLoader([str(TEMPLATES_DIR), str(WebUIAssets.macros_directory())]),
            autoescape=select_autoescape(["html"]),
            extensions=["jinja2.ext.i18n"],
        )

    @staticmethod
    def render(locale: str, *, oauth: OAuthSettings | None = None) -> str:
        language = i18n.language(cookie=locale, accept_language=None)
        deployment = settings(oauth=oauth)
        table = catalogue()
        site = SimpleNamespace(title="RhoSocial CMS")
        return (
            Page.environment()
            .get_template("permissions.html")
            .render(
                site=site,
                links=WebLinks(""),
                assets=WebAssets(
                    webui="/static/webui",
                    cms="/web-assets/cms.css",
                    editor="/web-assets/editor.js",
                ),
                title=language.gettext("web.permissions.title"),
                identity=None,
                csrf_token="",
                language=language,
                gettext=language.gettext,
                ngettext=language.ngettext,
                language_choices=i18n.switcher(),
                request_path="/admin/permissions",
                format_datetime=i18n.LocaleFormat(language.locale).stamp,
                format_number=i18n.LocaleFormat(language.locale).number,
                rows=table.rows(language),
                application=table.application(language, deployment),
                related=table.related_systems(language, deployment),
                other_apps=None,
            )
        )


class TestTheDeclarationMirrorsTheActions:
    """The catalogue and the mounted actions are one table, checked twice."""

    def test_every_scope_the_actions_require_is_declared(self) -> None:
        table = catalogue()
        declared = [item.scope for item in table.declarations]
        assert not table.undeclared
        assert len(declared) == len(set(declared))
        assert set(declared) == table.scopes

    def test_every_declaration_has_a_translated_sentence(self) -> None:
        table = catalogue()
        for locale in ("en", "zh_CN"):
            rows = table.rows(table.language(locale))
            assert all(row.allows != row.scope for row in rows), locale

    def test_every_declaration_gates_something(self) -> None:
        table = catalogue()
        assert not table.orphans
        for row in table.rows(table.language("en")):
            assert row.enforced_on or "web" in row.surfaces, row.scope

    def test_every_required_scope_lists_its_routes_and_tools(self) -> None:
        table = catalogue()
        rest = table.enforcement_of(
            spec for spec in declared_specs() if getattr(spec, "rest", None) is not None
        )
        for scope, (targets, surfaces) in rest.items():
            assert targets, scope
            assert "rest" in surfaces, scope
        tools = table.enforcement_of(
            spec for spec in declared_specs() if getattr(spec, "mcp", None) is not None
        )
        for scope, (targets, surfaces) in tools.items():
            assert targets, scope
            assert "mcp" in surfaces, scope
            assert any(target.startswith("cms_") for target in targets), scope

    def test_the_rows_carry_the_authored_judgement(self) -> None:
        table = catalogue()
        rows = {row.scope: row for row in table.rows(table.language("en"))}
        assert rows["cms.publications:write"].risk == "High"
        assert rows["cms.suggestions:write"].holder == "Operator"
        assert {row.holder for row in rows.values()} <= {"Anonymous", "User", "Operator", "Agent"}
        # The authored enums stay a closed vocabulary.
        assert {item.holder for item in table.declarations} <= set(Holder)
        assert {item.risk for item in table.declarations} <= set(Risk)


class TestThePageReachesAPerson:
    """One render per shipped language, from the real template and catalogues."""

    @pytest.mark.parametrize("locale", i18n.SUPPORTED_LOCALES)
    def test_the_page_is_translated_in_every_language(self, locale: str) -> None:
        page = Page.render(locale)
        assert "web.permissions" not in page, locale
        assert "cms.publications:write" in page
        assert "GET /documents" in page
        assert "cms_suggestions_create" in page
        assert "https://cms.example" in page

    def test_the_page_names_what_the_application_cannot_enumerate(self) -> None:
        page = Page.render("en")
        assert "does not enumerate the other applications" in page
        assert (
            "Who may view: any signed-in user (no administrator scope is defined). "
            "Read-only, no database lookup and no secret." in page
        )
        assert "Suggested holder" in page
        assert "Enforced on" in page

    def test_the_console_issuer_is_shown_from_the_identity_block(self) -> None:
        page = Page.render(
            "en",
            oauth=OAuthSettings(
                issuer="https://id.example/realms/main",
                audience="cms",
                resource="https://cms.example/mcp",
            ),
        )
        assert "https://id.example/realms/main" in page
        assert "Identity issuer" in page

    def test_a_standalone_deployment_names_no_issuer(self) -> None:
        page = Page.render("en")
        assert "Identity issuer" not in page
        assert "Sign-in" in page
        assert "realms" not in page

    def test_the_arabic_page_declares_right_to_left(self) -> None:
        page = Page.render("ar")
        assert 'dir="rtl"' in page

    def test_the_page_never_shows_a_credential(self) -> None:
        for locale in ("en", "zh_CN"):
            page = Page.render(locale)
            assert "Bearer" not in page


class TestTheRoutesAreMounted:
    """The Web surface serves both halves of the declaration."""

    async def test_the_page_needs_a_session_and_the_manifest_does_not(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from test_web_surface import sqlite_shell

        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                anonymous = await client.get(f"{shell.base}/admin/permissions")
                signed_in = await client.get(
                    f"{shell.base}/admin/permissions",
                    cookies=shell.cookies(),
                )
                manifest = await client.get(f"{shell.base}/.well-known/agent-app.json")

        assert anonymous.status_code == 303
        assert signed_in.status_code == 200
        assert "cms.publications:write" in signed_in.text
        assert manifest.status_code == 200
        assert manifest.json()["app_id"] == "cms"
        assert manifest.headers["cache-control"] == "no-store"

    async def test_any_signed_in_user_may_view_the_declaration(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from test_web_surface import FakeBrowser, sqlite_shell

        from rhosocial.cms.adapters.identity.base import Principal
        from rhosocial.cms.adapters.web.base import BrowserIdentity

        # A signed-in subject with no scopes at all: CMS defines no admin scope.
        plain = BrowserIdentity(principal=Principal(subject="carol"))
        browser = FakeBrowser({"carol-session": plain})
        async with sqlite_shell(tmp_path, monkeypatch, browser=browser) as shell:
            async with shell.client() as client:
                anonymous = await client.get(f"{shell.base}/admin/permissions")
                scoped_out = await client.get(
                    f"{shell.base}/admin/permissions",
                    cookies={"RHOSOCIAL_SESSION": "carol-session"},
                )

        assert anonymous.status_code == 303
        assert scoped_out.status_code == 200
        assert "Who may view: any signed-in user" in scoped_out.text


class TestTheManifestIsTheSameTable:
    """The machine-readable half is built from the rows, and validates."""

    def test_the_manifest_round_trips_through_the_framework_validator(self) -> None:
        from rhosocial.agentplane.registry import AppManifest

        mapping = catalogue().manifest(settings()).to_mapping()
        assert mapping["app_id"] == "cms"
        assert mapping["default_language"] == "en"
        # The framework refuses a document it cannot read back.
        assert AppManifest.from_mapping(mapping).to_mapping() == mapping

    def test_every_declared_scope_is_a_permission_with_both_labels(self) -> None:
        document = catalogue().manifest(settings())
        names = {permission.name for permission in document.permissions}
        assert names == {item.scope for item in catalogue().declarations}
        for permission in document.permissions:
            assert permission.label["en"]
            assert permission.label["zh_CN"]

    def test_the_entry_points_name_only_enabled_surfaces(self) -> None:
        document = catalogue().manifest(settings())
        assert document.entry_points["web"] == "https://cms.example"
        assert document.entry_points["rest"] == "https://cms.example/api/v1"
        assert document.entry_points["mcp"] == "https://cms.example/mcp"
        assert document.identity["system"] == "local"
