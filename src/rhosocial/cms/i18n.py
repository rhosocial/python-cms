# src/rhosocial/cms/i18n.py
"""Locale resolution and runtime catalog loading for the CMS.

The policy is the house one the bundled user app defines, reused rather than
re-implemented: :class:`rhosocial.user.app.local.i18n.LocalePolicy` already
matches ``zh*`` to ``zh-CN``, maps close languages (``pt``/``gl``/``ca`` to
Spanish, ``uk``/``be`` to Russian, ``fa``/``ur`` to Arabic), negotiates the
preference cookie before ``Accept-Language`` and falls back to English.

This module contributes the CMS's own catalogues: the six United Nations
working languages in ``locales/<code>/LC_MESSAGES/messages.po``, loaded at
runtime and compiled to an in-memory ``.mo`` image so development needs no
build step. English is the source language and needs no catalogue.
"""

from __future__ import annotations

import gettext
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from rhosocial.user.app.local.i18n import (
    AUTO,
    FIXED,
    LocalePolicy,
)
from rhosocial.user.app.local.i18n import Locales as UserLocales

__all__ = [
    "AUTO",
    "DEFAULT_LOCALE",
    "FIXED",
    "LOCALE_COOKIE",
    "LOCALES_DIR",
    "RTL_LOCALES",
    "SUPPORTED_LOCALES",
    "LocaleFormat",
    "LocalePolicy",
    "Locales",
    "WebLanguage",
    "language",
    "locale_tag",
    "normalize_locale",
    "preferred_locale",
    "resolve_locale",
    "switcher",
    "text_direction",
    "translations",
]

#: The languages this application ships. English is the source language.
SUPPORTED_LOCALES: tuple[str, ...] = ("en", "zh_CN", "ar", "fr", "ru", "es")

#: The fallback when neither the cookie nor the request names a supported language.
DEFAULT_LOCALE = "en"

#: The host-scoped preference cookie; the identity app reads the same name.
LOCALE_COOKIE = "RHOSOCIAL_LOCALE"

#: Where the package keeps its catalogues.
LOCALES_DIR = Path(__file__).resolve().parent / "locales"

#: Right-to-left languages; the base template flips the document direction.
RTL_LOCALES: frozenset[str] = frozenset({"ar"})


class Locales:
    """Build the CMS language policy from its settings."""

    @classmethod
    def policy(cls, settings: object | None = None) -> LocalePolicy:
        """Packaged catalogues first, then any extra directories."""
        extras = [
            part.strip()
            for part in str(getattr(settings, "locales_extra", "")).split(",")
            if part.strip()
        ]
        return UserLocales.discover(
            [LOCALES_DIR, *extras],
            mode=str(getattr(settings, "locale_mode", AUTO)),
            default=DEFAULT_LOCALE,
            fixed=str(getattr(settings, "locale", DEFAULT_LOCALE)),
            cookie=LOCALE_COOKIE,
        )


def normalize_locale(value: str | None) -> str | None:
    """Map a BCP 47-ish tag onto one of the shipped catalogues, or ``None``."""
    matched: str | None = Locales.policy().match(value)
    return matched.replace("-", "_") if matched else None


def text_direction(locale: str | None) -> str:
    """The ``dir`` attribute matching a catalogue name or a tag."""
    direction: str = Locales.policy().direction(locale)
    return direction


def locale_tag(locale: str) -> str:
    """The BCP 47 form of an internal catalogue name."""
    return "zh-CN" if locale == "zh_CN" else locale


def preferred_locale(header: str | None) -> str | None:
    """The best supported locale named by ``Accept-Language``."""
    policy = Locales.policy()
    for tag in policy.order(header):
        matched: str | None = policy.match(tag)
        if matched is not None:
            return matched.replace("-", "_")
    return None


def resolve_locale(cookie: str | None, accept_language: str | None) -> str:
    """Cookie wins, then the browser's preference list, then English."""
    return normalize_locale(cookie) or preferred_locale(accept_language) or DEFAULT_LOCALE


def switcher() -> tuple[tuple[str, str], ...]:
    """The language choices: tag and native name, the six UN languages first."""
    choices: tuple[tuple[str, str], ...] = Locales.policy().languages()
    return choices


@lru_cache(maxsize=len(SUPPORTED_LOCALES))
def translations(locale: str) -> gettext.NullTranslations:
    """Load one locale from its ``.po`` catalogue; English needs no catalogue.

    A missing or unreadable catalogue falls back to English (the msgid), never
    to mojibake: the files are UTF-8 and an absent one is simply ignored.
    """
    if locale == DEFAULT_LOCALE:
        return gettext.NullTranslations()
    path = LOCALES_DIR / locale / "LC_MESSAGES" / "messages.po"
    if not path.is_file():
        return gettext.NullTranslations()
    from babel.messages.mofile import write_mo
    from babel.messages.pofile import read_po

    with path.open("rb") as stream:
        catalog = read_po(stream)
    buffer = BytesIO()
    write_mo(buffer, catalog)
    buffer.seek(0)
    return gettext.GNUTranslations(buffer)


@dataclass(frozen=True)
class WebLanguage:
    """One request's language: catalogue name, tag, direction and lookup."""

    locale: str
    tag: str
    direction: str
    catalog: gettext.NullTranslations

    def gettext(self, message: str) -> str:
        """Translate one msgid."""
        return self.catalog.gettext(message)

    def ngettext(self, singular: str, plural: str, n: int) -> str:
        """Translate one plural message for ``n``."""
        return self.catalog.ngettext(singular, plural, n)


def language(cookie: str | None, accept_language: str | None) -> WebLanguage:
    """The negotiated language of one request."""
    policy = Locales.policy()
    tag = policy.resolve(cookie=cookie, accept_language=accept_language)
    locale = policy.catalog(tag)
    return WebLanguage(
        locale=locale,
        tag=policy.canonical(tag) or DEFAULT_LOCALE,
        direction=policy.direction(tag),
        catalog=translations(locale),
    )


class LocaleFormat:
    """Locale-aware date and number rendering through Babel."""

    def __init__(self, locale: str) -> None:
        self._locale = locale

    def stamp(self, value: object) -> str:
        """One instant in this locale's date and time convention."""
        from babel.dates import format_datetime

        return format_datetime(value, format="short", locale=self._locale)  # type: ignore[arg-type]

    def number(self, value: int) -> str:
        """One integer with this locale's grouping."""
        from babel.numbers import format_decimal

        return format_decimal(value, locale=self._locale)
