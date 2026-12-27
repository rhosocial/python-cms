# tests/test_settings.py
"""The identity selector is exclusive and every value is validated once."""

import pytest

from rhosocial.cms.domain import AccessibilityGate
from rhosocial.cms.settings import (
    ConfigurationError,
    DatabaseSettings,
    EmbeddingSettings,
    IdentitySettings,
    IdentitySystem,
    OAuthSettings,
    Settings,
)


class Environments:
    """Complete environments; a test overrides only the key it is about."""

    LOCAL = {
        "CMS_IDENTITY_SYSTEM": "local",
        "CMS_IDENTITY_SESSION_SECRET": "the-standalone-session-secret",
    }
    AGENTPLANE = {
        "CMS_IDENTITY_SYSTEM": "agentplane",
        "CMS_IDENTITY_OAUTH_ISSUER": "https://keycloak.example.com/realms/rhosocial",
        "CMS_IDENTITY_RESOURCE": "https://cms.example.com",
    }

    @staticmethod
    def local(**overrides: str) -> dict[str, str]:
        return {**Environments.LOCAL, **overrides}

    @staticmethod
    def agentplane(**overrides: str) -> dict[str, str]:
        return {**Environments.AGENTPLANE, **overrides}


def test_local_is_the_default_selector() -> None:
    values = Environments.local()
    del values["CMS_IDENTITY_SYSTEM"]

    settings = Settings.from_env(values)

    assert settings.identity.system is IdentitySystem.LOCAL
    assert settings.identity.oauth is None
    assert settings.identity.require_session_secret() == "the-standalone-session-secret"


def test_local_requires_a_session_secret() -> None:
    with pytest.raises(ConfigurationError, match="CMS_IDENTITY_SESSION_SECRET"):
        Settings.from_env({"CMS_IDENTITY_SYSTEM": "local"})


def test_local_rejects_oauth_coordinates() -> None:
    values = Environments.local(CMS_IDENTITY_OAUTH_ISSUER="https://keycloak.example.com")

    with pytest.raises(ConfigurationError, match="exactly one identity system"):
        Settings.from_env(values)


def test_agentplane_requires_an_issuer() -> None:
    with pytest.raises(ConfigurationError, match="ISSUER"):
        Settings.from_env({"CMS_IDENTITY_SYSTEM": "agentplane"})


def test_unknown_selector_is_refused() -> None:
    with pytest.raises(ConfigurationError, match="not a registered identity system"):
        Settings.from_env({"CMS_IDENTITY_SYSTEM": "keycloak"})


def test_agentplane_settings_expose_oauth() -> None:
    settings = Settings.from_env(Environments.agentplane())

    assert settings.identity.system is IdentitySystem.AGENTPLANE
    assert settings.identity.oauth is not None
    assert settings.identity.oauth.issuer.startswith("https://")
    assert settings.identity.oauth.resource == "https://cms.example.com"


def test_agentplane_resource_falls_back_to_the_public_url() -> None:
    values = Environments.agentplane(CMS_PUBLIC_URL="https://cms.rho.im")
    del values["CMS_IDENTITY_RESOURCE"]

    settings = Settings.from_env(values)

    assert settings.identity.oauth is not None
    assert settings.identity.oauth.resource == "https://cms.rho.im"


def test_cms_database_is_read_from_its_own_prefix() -> None:
    values = Environments.local(
        CMS_DB_HOST="db.internal",
        CMS_DB_PORT="6543",
        CMS_DB_SCHEMA="cms_test",
    )

    settings = Settings.from_env(values)

    assert settings.database == DatabaseSettings(
        host="db.internal",
        port=6543,
        name="cms_db",
        user="postgres",
        password="",
        schema="cms_test",
    )


def test_the_cms_schema_defaults_to_cms() -> None:
    """One database, one schema: the standalone identity tables live there too."""
    settings = Settings.from_env(Environments.local())

    assert settings.database.schema == "cms"
    assert settings.identity.oauth is None


def test_construction_rejects_local_without_a_session_secret() -> None:
    with pytest.raises(ConfigurationError, match="CMS_IDENTITY_SESSION_SECRET"):
        IdentitySettings(system=IdentitySystem.LOCAL)


def test_construction_rejects_both_identity_systems() -> None:
    with pytest.raises(ConfigurationError, match="exactly one identity system"):
        IdentitySettings(
            system=IdentitySystem.LOCAL,
            session_secret="the-standalone-session-secret",
            oauth=OAuthSettings(
                issuer="https://keycloak.example.com",
                resource="https://cms.example.com",
            ),
        )


def test_database_port_range_is_validated() -> None:
    with pytest.raises(ConfigurationError, match="1..65535"):
        DatabaseSettings(host="h", port=70000, name="n", user="u")


def test_the_accessibility_gate_defaults_to_warn() -> None:
    settings = Settings.from_env(Environments.local())

    assert settings.a11y_gate is AccessibilityGate.WARN


def test_the_identity_session_cookie_is_a_deployment_value() -> None:
    """The default stays ``RHOSOCIAL_SESSION``; the override renames the cookie."""
    default = Settings.from_env(Environments.local())
    override = Settings.from_env(Environments.local(CMS_IDENTITY_SESSION_COOKIE="tenant_session"))

    assert default.identity.session_cookie == "RHOSOCIAL_SESSION"
    assert override.identity.session_cookie == "tenant_session"


class TestSessionCookieShape:
    """The standalone cookie's shape is typed once, in the settings module."""

    def test_the_shape_defaults_are_the_standalone_system_s(self) -> None:
        identity = Settings.from_env(Environments.local()).identity

        assert identity.session_ttl_seconds == 12 * 3600
        assert identity.session_secure is True
        assert identity.session_samesite == "lax"
        assert identity.session_domain == ""

    def test_the_shape_reads_its_values(self) -> None:
        identity = Settings.from_env(
            Environments.local(
                CMS_IDENTITY_SESSION_TTL="3600",
                CMS_IDENTITY_SESSION_SECURE="false",
                CMS_IDENTITY_SESSION_SAMESITE="strict",
                CMS_IDENTITY_SESSION_DOMAIN="cms.example",
            )
        ).identity

        assert identity.session_ttl_seconds == 3600
        assert identity.session_secure is False
        assert identity.session_samesite == "strict"
        assert identity.session_domain == "cms.example"

    def test_a_ttl_of_zero_is_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="CMS_IDENTITY_SESSION_TTL"):
            Settings.from_env(Environments.local(CMS_IDENTITY_SESSION_TTL="0"))

    def test_an_unknown_samesite_is_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="CMS_IDENTITY_SESSION_SAMESITE"):
            Settings.from_env(Environments.local(CMS_IDENTITY_SESSION_SAMESITE="sometimes"))

    def test_samesite_none_needs_secure(self) -> None:
        with pytest.raises(ConfigurationError, match="SAMESITE=none"):
            Settings.from_env(
                Environments.local(
                    CMS_IDENTITY_SESSION_SAMESITE="none",
                    CMS_IDENTITY_SESSION_SECURE="false",
                )
            )


class TestLoginPaths:
    """The sign-in path is the settings value; sign-out is its sibling."""

    def test_the_default_paths(self) -> None:
        settings = Settings.from_env(Environments.local())

        assert settings.login_path == "/auth/login"
        assert settings.logout_path == "/auth/logout"

    def test_a_deployment_prefix_is_kept_in_the_paths(self) -> None:
        settings = Settings.from_env(
            Environments.local(
                CMS_PUBLIC_URL="https://cms.example.com/cms",
                CMS_WEB_LOGIN_URL="/cms/auth/login",
            )
        )

        assert settings.login_path == "/cms/auth/login"
        assert settings.logout_path == "/cms/auth/logout"

    def test_an_absolute_login_url_on_the_public_origin_keeps_its_path(self) -> None:
        settings = Settings.from_env(
            Environments.local(CMS_WEB_LOGIN_URL="https://cms.example.com/auth/login")
        )

        assert settings.login_path == "/auth/login"

    def test_local_refuses_a_login_url_on_another_origin_when_web_is_on(self) -> None:
        with pytest.raises(ConfigurationError, match="own origin"):
            Settings.from_env(
                Environments.local(
                    CMS_ENABLE_WEB="1",
                    CMS_WEB_LOGIN_URL="https://identity.example.com/auth/login",
                )
            )

    def test_a_relative_login_path_is_refused_when_local_mounts_it(self) -> None:
        with pytest.raises(ConfigurationError, match="absolute path"):
            Settings.from_env(
                Environments.local(CMS_ENABLE_WEB="1", CMS_WEB_LOGIN_URL="auth/login")
            )

    def test_agentplane_may_point_its_login_url_at_another_origin(self) -> None:
        settings = Settings.from_env(
            Environments.agentplane(
                CMS_ENABLE_WEB="1",
                CMS_WEB_LOGIN_URL="https://identity.example.com/auth/login",
            )
        )

        assert settings.login_path == "/auth/login"


def test_editing_thresholds_are_validated_and_read() -> None:
    settings = Settings.from_env(Environments.local())
    assert settings.editing_idle_minutes == 30
    assert settings.editing_expire_days == 7
    configured = Settings.from_env(
        Environments.local(CMS_EDITING_IDLE_MINUTES="5", CMS_EDITING_EXPIRE_DAYS="3")
    )
    assert configured.editing_idle_minutes == 5
    assert configured.editing_expire_days == 3
    with pytest.raises(ConfigurationError):
        Settings.from_env(Environments.local(CMS_EDITING_IDLE_MINUTES="0"))
    with pytest.raises(ConfigurationError):
        Settings.from_env(Environments.local(CMS_EDITING_EXPIRE_DAYS="0"))


def test_the_accessibility_gate_reads_its_vocabulary() -> None:
    settings = Settings.from_env(Environments.local(CMS_A11Y_GATE=" block "))

    assert settings.a11y_gate is AccessibilityGate.BLOCK


def test_a_gate_value_outside_the_vocabulary_is_refused() -> None:
    with pytest.raises(ConfigurationError, match="accessibility gate"):
        Settings.from_env(Environments.local(CMS_A11Y_GATE="strict"))


class TestBrandedEnvironmentNames:
    """Rule 5: ``APP_BRAND`` composes every name; the old name is an alias."""

    def test_a_branded_deployment_reads_its_own_names(self) -> None:
        values = Environments.local(
            APP_BRAND="ACME",
            ACME_CMS_WEB_ACCESS_COOKIE="acme_access",
            ACME_CMS_IDENTITY_SESSION_COOKIE="acme_session",
            ACME_CMS_IDENTITY_SESSION_SECRET="acme-secret",
        )

        settings = Settings.from_env(values)

        assert settings.web_access_cookie == "acme_access"
        assert settings.identity.session_cookie == "acme_session"
        assert settings.identity.require_session_secret() == "acme-secret"

    def test_the_branded_name_wins_over_the_one_release_alias(self) -> None:
        values = Environments.local(
            APP_BRAND="ACME",
            ACME_CMS_WEB_ACCESS_COOKIE="acme_access",
            CMS_WEB_ACCESS_COOKIE="legacy_access",
        )

        assert Settings.from_env(values).web_access_cookie == "acme_access"

    def test_the_pre_brand_alias_still_reads_alone(self) -> None:
        values = Environments.local(APP_BRAND="ACME", CMS_WEB_ACCESS_COOKIE="legacy_access")

        assert Settings.from_env(values).web_access_cookie == "legacy_access"

    def test_an_unset_brand_reads_the_default_branded_name(self) -> None:
        values = Environments.local(RHOSOCIAL_CMS_WEB_ACCESS_COOKIE="rhosocial_access")

        assert Settings.from_env(values).web_access_cookie == "rhosocial_access"

    def test_defaults_are_unchanged_for_the_default_brand(self) -> None:
        values = Environments.local()
        unset = Settings.from_env(values)
        explicit = Settings.from_env({**values, "APP_BRAND": "RHOSOCIAL"})

        for settings in (unset, explicit):
            assert settings.web_access_cookie == "RHOSOCIAL_ACCESS"
            assert settings.identity.session_cookie == "RHOSOCIAL_SESSION"
            assert settings.locale_cookie == "RHOSOCIAL_LOCALE"
            assert settings.public_url == "http://localhost:8000"
            assert settings.bind_host == "127.0.0.1"
            assert settings.bind_port == 8000
            assert settings.database.name == "cms_db"
            assert settings.database.schema == "cms"


class TestEmbeddingSettings:
    """The embeddings endpoint is optional and typed once, at startup."""

    def test_it_is_disabled_by_default(self) -> None:
        settings = Settings.from_env(Environments.local())

        assert settings.embeddings.enabled is False
        assert settings.embeddings.token is None

    def test_it_reads_its_coordinates(self) -> None:
        settings = Settings.from_env(
            Environments.local(
                CMS_SEARCH_EMBEDDING_URL="https://llm.example/v1/embeddings",
                CMS_SEARCH_EMBEDDING_MODEL="bge-m3",
                CMS_SEARCH_EMBEDDING_DIMS="1024",
                CMS_SEARCH_EMBEDDING_VERSION="1.0.0",
                CMS_SEARCH_EMBEDDING_TOKEN="secret",
            )
        )

        assert settings.embeddings.enabled is True
        assert settings.embeddings.model == "bge-m3"
        assert settings.embeddings.token == "secret"

    def test_a_url_without_model_or_version_is_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="EMBEDDING"):
            Settings.from_env(
                Environments.local(CMS_SEARCH_EMBEDDING_URL="https://llm.example/v1/embeddings")
            )

    def test_the_dimension_range_is_validated(self) -> None:
        with pytest.raises(ConfigurationError, match="1..16000"):
            EmbeddingSettings(dims=0)
