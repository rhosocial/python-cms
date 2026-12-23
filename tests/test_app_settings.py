# tests/test_app_settings.py
"""The deployment switches added for the application shell."""

from __future__ import annotations

import pytest

from rhosocial.cms.settings import (
    ConfigurationError,
    MediaSettings,
    Settings,
    SurfaceSettings,
)


class Environments:
    """A complete environment; a test overrides only the key it is about."""

    LOCAL = {
        "CMS_IDENTITY_SYSTEM": "local",
        "CMS_IDENTITY_DB_HOST": "127.0.0.1",
        "CMS_IDENTITY_DB_PORT": "5432",
        "CMS_IDENTITY_DB_NAME": "user_dev",
        "CMS_IDENTITY_DB_USER": "postgres",
    }

    @staticmethod
    def values(**overrides: str) -> dict[str, str]:
        return {**Environments.LOCAL, **overrides}


class TestSurfaceSettings:
    """A process serves at least one surface, and says which."""

    def test_rest_and_mcp_are_on_by_default(self) -> None:
        surfaces = SurfaceSettings()

        assert surfaces.rest and surfaces.mcp
        assert not surfaces.web
        assert surfaces.enabled == ("rest", "mcp")

    def test_nothing_enabled_is_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="at least one"):
            SurfaceSettings(web=False, rest=False, mcp=False)

    def test_flags_are_read_from_the_environment(self) -> None:
        settings = Settings.from_env(Environments.values(CMS_ENABLE_WEB="1", CMS_ENABLE_MCP="0"))

        assert settings.surfaces.web
        assert settings.surfaces.rest
        assert not settings.surfaces.mcp

    def test_a_non_boolean_flag_is_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="not a boolean"):
            Settings.from_env(Environments.values(CMS_ENABLE_REST="maybe"))


class TestPublicUrl:
    """The public URL is absolute and its path is the deployment prefix."""

    def test_the_default_has_no_prefix(self) -> None:
        assert Settings.from_env(Environments.values()).base_path == ""

    def test_a_path_becomes_the_prefix(self) -> None:
        settings = Settings.from_env(
            Environments.values(CMS_PUBLIC_URL="https://cms.example.com/cms/")
        )

        assert settings.public_url == "https://cms.example.com/cms"
        assert settings.base_path == "/cms"

    def test_a_relative_url_is_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="absolute http"):
            Settings.from_env(Environments.values(CMS_PUBLIC_URL="/cms"))

    def test_a_query_is_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="query or fragment"):
            Settings.from_env(Environments.values(CMS_PUBLIC_URL="https://cms.example.com/?x=1"))


class TestMediaSettings:
    """Media providers are named, unique and validated when enabled."""

    def test_local_is_the_default_and_always_registered(self) -> None:
        media = MediaSettings()

        assert media.providers == ("local",)
        assert media.all_providers == ("local",)

    def test_s3_requires_a_bucket(self) -> None:
        with pytest.raises(ConfigurationError, match="S3_BUCKET"):
            MediaSettings(providers=("local", "s3"))

    def test_cdn_requires_a_base_url(self) -> None:
        with pytest.raises(ConfigurationError, match="CDN_BASE_URL"):
            MediaSettings(providers=("local", "cdn"))

    def test_an_unknown_provider_is_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="unknown media providers"):
            MediaSettings(providers=("local", "ftp"))

    def test_local_stays_first_when_not_listed(self) -> None:
        media = MediaSettings(
            providers=("s3",),
            s3_bucket="media",
        )

        assert media.all_providers == ("local", "s3")

    def test_the_environment_reads_a_comma_separated_list(self) -> None:
        settings = Settings.from_env(
            Environments.values(
                CMS_MEDIA_PROVIDERS="local,s3",
                CMS_MEDIA_S3_BUCKET="cms-media",
            )
        )

        assert settings.media.providers == ("local", "s3")
        assert settings.media.s3_bucket == "cms-media"


class TestPoolSettings:
    """Pool sizes are validated once, at settings construction."""

    def test_defaults_are_usable(self) -> None:
        settings = Settings.from_env(Environments.values())

        assert settings.pool_min_size == 1
        assert settings.pool_max_size == 10

    def test_min_cannot_exceed_max(self) -> None:
        with pytest.raises(ConfigurationError, match="cannot exceed"):
            Settings.from_env(Environments.values(CMS_POOL_MIN_SIZE="9", CMS_POOL_MAX_SIZE="2"))
