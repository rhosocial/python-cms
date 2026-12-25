# tests/test_settings.py
"""The identity selector is exclusive and every value is validated once."""

import pytest

from rhosocial.cms.domain import AccessibilityGate
from rhosocial.cms.settings import (
    ConfigurationError,
    DatabaseSettings,
    EmbeddingSettings,
    IdentityDatabaseSettings,
    IdentitySettings,
    IdentitySystem,
    OAuthSettings,
    Settings,
)


class Environments:
    """Complete environments; a test overrides only the key it is about."""

    LOCAL = {
        "CMS_IDENTITY_SYSTEM": "local",
        "CMS_IDENTITY_DB_HOST": "127.0.0.1",
        "CMS_IDENTITY_DB_PORT": "5432",
        "CMS_IDENTITY_DB_NAME": "user_dev",
        "CMS_IDENTITY_DB_USER": "postgres",
        "CMS_IDENTITY_DB_PASSWORD": "",
        "CMS_IDENTITY_DB_SCHEMA": "public",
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
    assert settings.identity.database is not None
    assert settings.identity.database.name == "user_dev"
    assert settings.identity.oauth is None


def test_local_requires_identity_database_coordinates() -> None:
    with pytest.raises(ConfigurationError, match="identity database"):
        Settings.from_env({"CMS_IDENTITY_SYSTEM": "local"})


def test_local_rejects_oauth_coordinates() -> None:
    values = Environments.local(CMS_IDENTITY_OAUTH_ISSUER="https://keycloak.example.com")

    with pytest.raises(ConfigurationError, match="exactly one identity system"):
        Settings.from_env(values)


def test_agentplane_requires_an_issuer() -> None:
    with pytest.raises(ConfigurationError, match="ISSUER"):
        Settings.from_env({"CMS_IDENTITY_SYSTEM": "agentplane"})


def test_agentplane_rejects_identity_database_coordinates() -> None:
    values = Environments.agentplane(CMS_IDENTITY_DB_NAME="user_dev")

    with pytest.raises(ConfigurationError, match="only used by the local identity system"):
        Settings.from_env(values)


def test_unknown_selector_is_refused() -> None:
    with pytest.raises(ConfigurationError, match="not a registered identity system"):
        Settings.from_env({"CMS_IDENTITY_SYSTEM": "keycloak"})


def test_incomplete_identity_database_names_the_missing_variables() -> None:
    values = Environments.local()
    del values["CMS_IDENTITY_DB_USER"]

    with pytest.raises(ConfigurationError, match="CMS_IDENTITY_DB_USER"):
        Settings.from_env(values)


def test_identity_database_port_must_be_an_integer() -> None:
    values = Environments.local(CMS_IDENTITY_DB_PORT="postgres")

    with pytest.raises(ConfigurationError, match="CMS_IDENTITY_DB_PORT"):
        Settings.from_env(values)


def test_agentplane_settings_expose_oauth_and_no_database() -> None:
    settings = Settings.from_env(Environments.agentplane())

    assert settings.identity.system is IdentitySystem.AGENTPLANE
    assert settings.identity.database is None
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


def test_schema_defaults_are_cms_for_content_and_public_for_identity() -> None:
    """The defaults are deployment values: cms for content, public for identity."""
    values = Environments.local()
    del values["CMS_IDENTITY_DB_SCHEMA"]

    settings = Settings.from_env(values)

    assert settings.database.schema == "cms"
    assert settings.identity.database is not None
    assert settings.identity.database.schema == "public"


def test_construction_rejects_local_without_a_database() -> None:
    with pytest.raises(ConfigurationError, match="identity database"):
        IdentitySettings(system=IdentitySystem.LOCAL)


def test_construction_rejects_both_identity_systems() -> None:
    with pytest.raises(ConfigurationError, match="exactly one identity system"):
        IdentitySettings(
            system=IdentitySystem.LOCAL,
            database=IdentityDatabaseSettings(
                host="127.0.0.1", port=5432, name="user_dev", user="postgres"
            ),
            oauth=OAuthSettings(
                issuer="https://keycloak.example.com",
                resource="https://cms.example.com",
            ),
        )


def test_database_port_range_is_validated() -> None:
    with pytest.raises(ConfigurationError, match="1..65535"):
        IdentityDatabaseSettings(host="h", port=70000, name="n", user="u")


def test_the_accessibility_gate_defaults_to_warn() -> None:
    settings = Settings.from_env(Environments.local())

    assert settings.a11y_gate is AccessibilityGate.WARN


def test_the_identity_session_cookie_is_a_deployment_value() -> None:
    """The default stays ``RHOSOCIAL_SESSION``; the override renames the cookie."""
    default = Settings.from_env(Environments.local())
    override = Settings.from_env(Environments.local(CMS_IDENTITY_SESSION_COOKIE="tenant_session"))

    assert default.identity.session_cookie == "RHOSOCIAL_SESSION"
    assert override.identity.session_cookie == "tenant_session"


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
        )

        settings = Settings.from_env(values)

        assert settings.web_access_cookie == "acme_access"
        assert settings.identity.session_cookie == "acme_session"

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
