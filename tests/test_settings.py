# tests/test_settings.py
"""The identity selector is exclusive and every value is validated once."""

import pytest

from rhosocial.cms.settings import (
    ConfigurationError,
    DatabaseSettings,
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
