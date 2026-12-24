# src/rhosocial/cms/i18n.py
"""Locale resolution and runtime catalog loading for the CMS.

The policy is the CMS's own value object: importing this module never reaches
into another application's locale code. It is still the house policy --
``zh*`` maps to ``zh-CN``, close languages resolve through an explicit table
(``pt``/``gl``/``ca`` to Spanish, ``uk``/``be`` to Russian, ``fa``/``ur`` to
Arabic), the preference cookie is negotiated before ``Accept-Language``, and
English is the fallback -- with one correction: a catalogue the deployment
really ships outranks a neighbour language. Portuguese has a catalogue of its
own, so choosing Português shows Portuguese; the ``pt`` -> Spanish entry only
fires for a deployment without that catalogue. Neighbour mappings apply only
where the requested language ships no catalogue. A language the interface
offers but has no catalogue for falls back to English -- the switcher says so
rather than hiding the entry.

A request tag resolves in this order:

1. the tag names a shipped catalogue: ``de`` and ``de-DE`` -> ``de``,
   ``pt`` and ``pt-BR`` -> ``pt``, ``ja-JP`` -> ``ja``, ``ko-KR`` -> ``ko``;
2. a catalogue shares the primary subtag: ``zh``, ``zh-TW``, ``zh-HK``,
   ``zh-Hans*`` and ``zh-Hant*`` -> ``zh_CN``;
3. the neighbour table, only for languages with no catalogue:
   ``gl``/``ca`` -> ``es``, ``uk``/``be`` -> ``ru``, ``fa``/``ur`` -> ``ar``;
4. English, when the tag is a language :data:`SELECTABLE_LOCALES` offers;
5. no match; the caller then answers in :data:`DEFAULT_LOCALE`.

This module contributes the CMS's own catalogues: one catalogue per component
and per language in ``locales/<component>/<code>/LC_MESSAGES/messages.po``,
loaded at runtime and compiled to an in-memory ``.mo`` image so development
needs no build step. English is a real catalogue: the msgids are namespaced
keys and the English text is their translation in ``en``.
"""

from __future__ import annotations

import gettext
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from io import BytesIO
from pathlib import Path

__all__ = [
    "AUTO",
    "COMPONENTS",
    "DEFAULT_LOCALE",
    "FIXED",
    "LANGUAGE_NAMES",
    "LOCALE_COOKIE",
    "LOCALES_DIR",
    "RTL_LOCALES",
    "SELECTABLE_LOCALES",
    "SUPPORTED_LOCALES",
    "LanguageChoice",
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

#: The languages with a shipped catalogue, in menu order. English is the
#: source language; the first six are the United Nations working languages and
#: the last four are catalogues added beyond them. This tuple is the
#: completeness guard's list, not the menu (:data:`SELECTABLE_LOCALES`): a
#: language absent here stays selectable and is answered in English.
SUPPORTED_LOCALES: tuple[str, ...] = (
    "en",
    "zh_CN",
    "ar",
    "fr",
    "ru",
    "es",
    "de",
    "ja",
    "pt",
    "ko",
)

#: The languages the interface menu offers, source language first. A language
#: stays selectable whether or not this deployment ships a catalogue for it;
#: without one the interface answers in English and the menu entry says so.
SELECTABLE_LOCALES: tuple[str, ...] = (
    "en",
    "zh_CN",
    "ar",
    "fr",
    "ru",
    "es",
    "de",
    "ja",
    "pt",
    "ko",
    "it",
    "nl",
    "pl",
    "tr",
    "vi",
    "id",
    "hi",
    "th",
    "uk",
    "fa",
    "bn",
    "cs",
    "el",
    "ro",
)

#: The names the menu writes: every language in its own spelling. This is
#: data, not a catalogue: a language is called the same thing in every
#: interface language. Keys are catalogue spellings; a tag with a region is
#: normalised before lookup.
LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "zh_CN": "简体中文",
    "ar": "العربية",
    "fr": "Français",
    "ru": "Русский",
    "es": "Español",
    "de": "Deutsch",
    "ja": "日本語",
    "pt": "Português",
    "ko": "한국어",
    "it": "Italiano",
    "nl": "Nederlands",
    "pl": "Polski",
    "tr": "Türkçe",
    "vi": "Tiếng Việt",
    "id": "Bahasa Indonesia",
    "hi": "हिन्दी",
    "th": "ไทย",
    "uk": "Українська",
    "fa": "فارسی",
    "bn": "বাংলা",
    "cs": "Čeština",
    "el": "Ελληνικά",
    "ro": "Română",
}

#: The components that own a catalogue directory, in documentation order.
#: A component directory exists only while that component has strings.
COMPONENTS: tuple[str, ...] = ("web", "domain", "media", "site", "copilot")

#: The fallback when neither the cookie nor the request names a supported language.
DEFAULT_LOCALE = "en"

#: Negotiation modes: ``AUTO`` follows the visitor, ``FIXED`` serves one language.
AUTO = "auto"
FIXED = "fixed"

#: The preference cookie's default name; a settings default only. The policy
#: takes the cookie name from ``Settings.locale_cookie``, so a deployment that
#: renames it (``CMS_LOCALE_COOKIE``) is honoured on every path.
LOCALE_COOKIE = "RHOSOCIAL_LOCALE"

#: Where the package keeps its catalogues.
LOCALES_DIR = Path(__file__).resolve().parent / "locales"

#: Right-to-left languages; the base template flips the document direction.
RTL_LOCALES: frozenset[str] = frozenset({"ar"})


#: The primary subtags the interface menu offers; a language with one of
#: these and no catalogue falls back to the default instead of nowhere.
_SELECTABLE_PRIMARIES: frozenset[str] = frozenset(
    name.split("_")[0].split("-")[0] for name in SELECTABLE_LOCALES
)


@dataclass(frozen=True)
class LocalePolicy:
    """The CMS language policy: which catalogue answers, and how the page runs.

    A shipped catalogue is checked before the neighbour table: Portuguese,
    German, Japanese and Korean have their own, so they resolve to themselves
    while Galician and Catalan still resolve to Spanish. The order is an exact
    catalogue, a catalogue sharing the primary subtag, the neighbour table, then
    the default (English) for any other language the interface offers. Arabic
    is the right-to-left language of the shipped set; ``zh*`` maps onto the
    only Chinese catalogue.
    """

    cookie: str
    """The preference cookie's name; a deployment value, never a default."""

    mode: str = AUTO
    default: str = DEFAULT_LOCALE
    fixed: str = DEFAULT_LOCALE
    available: frozenset[str] = frozenset({DEFAULT_LOCALE})
    rtl: frozenset[str] = RTL_LOCALES
    labels: Mapping[str, str] = field(default_factory=dict)

    #: The United Nations working languages, in menu order.
    UN_LANGUAGES = ("en", "zh-CN", "ar", "fr", "ru", "es")

    #: Languages whose speakers read one of these catalogues; the table is
    #: explicit, never guessed, and applies only where no catalogue exists.
    NEIGHBOURS = {
        "pt": "es",
        "gl": "es",
        "ca": "es",
        "uk": "ru",
        "be": "ru",
        "fa": "ar",
        "ur": "ar",
    }

    @staticmethod
    def canonical(tag: str | None) -> str | None:
        """A tag in its comparable form (``zh-tw`` -> ``zh-TW``), or ``None``."""
        text = (tag or "").strip().replace("_", "-")
        if not text:
            return None
        parts = [part for part in text.split("-") if part]
        if not parts:
            return None
        primary = parts[0].lower()
        region = next(
            (part.upper() for part in parts[1:] if len(part) in (2, 3) and part.isalpha()),
            "",
        )
        return f"{primary}-{region}" if region else primary

    def match(self, tag: str | None) -> str | None:
        """The catalogue *tag* asks for, a shipped one before a neighbour."""
        canonical: str | None = self.canonical(tag)
        if canonical is None:
            return None
        available: frozenset[str] = self.available
        if canonical in available:
            return canonical
        primary = canonical.split("-")[0]
        for candidate in sorted(available):
            if candidate.split("-")[0] == primary:
                return candidate
        wanted = "zh-CN" if primary == "zh" else self.NEIGHBOURS.get(primary, canonical)
        if wanted in available:
            return wanted
        for candidate in sorted(available):
            if candidate.split("-")[0] == wanted.split("-")[0]:
                return candidate
        default: str = self.default
        return default if primary in _SELECTABLE_PRIMARIES else None

    def catalog(self, tag: str | None) -> str:
        """The gettext catalogue for *tag* (``zh-CN`` -> ``zh_CN``)."""
        matched = self.match(tag) or self.default
        return matched.replace("-", "_")

    def direction(self, tag: str | None) -> str:
        """``rtl`` for a right-to-left language, ``ltr`` otherwise."""
        canonical = self.canonical(tag) or self.default
        return "rtl" if canonical.split("-")[0] in self.rtl else "ltr"

    @staticmethod
    def order(accept_language: str | None) -> tuple[str, ...]:
        """The header's tags, best first, by quality; ``q=0`` drops a tag."""
        entries: list[tuple[float, int, str]] = []
        for position, part in enumerate((accept_language or "").split(",")):
            pieces = part.strip().split(";")
            tag = pieces[0].strip()
            if not tag:
                continue
            quality = 1.0
            for parameter in pieces[1:]:
                name, _, value = parameter.partition("=")
                if name.strip().lower() == "q":
                    try:
                        quality = float(value.strip())
                    except ValueError:
                        quality = 1.0
            quality = min(max(quality, 0.0), 1.0)
            if quality == 0.0:
                continue
            entries.append((-quality, position, tag))
        entries.sort()
        return tuple(tag for _q, _p, tag in entries)

    def resolve(self, *, cookie: str | None = None, accept_language: str | None = None) -> str:
        """The language to answer in: cookie, then the header, then the default."""
        if self.mode == FIXED:
            return self.fixed
        chosen = self.match(cookie)
        if chosen is not None:
            return chosen
        for tag in self.order(accept_language):
            chosen = self.match(tag)
            if chosen is not None:
                return chosen
        return self.default

    def switcher(self) -> bool:
        """Whether the UI offers a language choice at all."""
        return self.mode == AUTO and len(self.available) > 1

    def name(self, tag: str) -> str:
        """A language's own name: an override, the data table, then the tag."""
        return (
            self.labels.get(tag)
            or LANGUAGE_NAMES.get(tag.replace("-", "_"))
            or LANGUAGE_NAMES.get(tag)
            or tag
        )

    def languages(self) -> tuple[tuple[str, str], ...]:
        """The switcher's entries, the six United Nations languages first."""
        ordered = [tag for tag in self.UN_LANGUAGES if tag in self.available]
        ordered += sorted(tag for tag in self.available if tag not in ordered)
        return tuple((tag, self.name(tag)) for tag in ordered)


class Locales:
    """Build the CMS language policy from its settings."""

    @classmethod
    def discover(
        cls,
        directories: Sequence[str | Path],
        *,
        mode: str = AUTO,
        default: str = DEFAULT_LOCALE,
        fixed: str = DEFAULT_LOCALE,
        cookie: str,
    ) -> LocalePolicy:
        """A policy over the catalogues: ``<dir>/<code>/LC_MESSAGES/messages.po``.

        An optional ``<dir>/<code>/locale.json`` may override the name and
        declare a right-to-left direction, so a deployment adds a language
        without code. Earlier directories win. ``cookie`` is the deployment's
        preference-cookie name and is required: the caller passes
        ``Settings.locale_cookie``.
        """
        available: dict[str, None] = {}
        labels: dict[str, str] = {}
        rtl: set[str] = set(RTL_LOCALES)
        for directory in directories:
            root = Path(directory)
            if not root.is_dir():
                continue
            for language in sorted(root.iterdir()):
                catalogue = language / "LC_MESSAGES" / "messages.po"
                if not catalogue.is_file():
                    continue
                tag = LocalePolicy.canonical(language.name) or language.name
                available[tag] = None
                meta = language / "locale.json"
                if meta.is_file():
                    data = json.loads(meta.read_text(encoding="utf-8"))
                    if data.get("name"):
                        labels[tag] = str(data["name"])
                    if str(data.get("direction", "")).lower() == "rtl":
                        rtl.add(tag.lower())
        default_tag = LocalePolicy.canonical(default) or DEFAULT_LOCALE
        fixed_tag = LocalePolicy.canonical(fixed) or default_tag
        available[default_tag] = None
        available[fixed_tag] = None
        return LocalePolicy(
            mode=FIXED if str(mode).strip().lower() == FIXED else AUTO,
            default=default_tag,
            fixed=fixed_tag,
            available=frozenset(available),
            rtl=frozenset(rtl),
            labels=labels,
            cookie=cookie,
        )

    @classmethod
    def policy(cls, settings: object | None = None) -> LocalePolicy:
        """Component catalogues first, then any extra directories.

        Language discovery scans one level below each root for
        ``<code>/LC_MESSAGES/messages.po``, so the roots are the component
        directories, not ``locales`` itself (which now holds components).
        The preference-cookie name is the deployment's own
        (``Settings.locale_cookie``); :data:`LOCALE_COOKIE` is only its
        declared default, used when no settings object is available.
        """
        extras = [
            part.strip()
            for part in str(getattr(settings, "locales_extra", "")).split(",")
            if part.strip()
        ]
        components = [LOCALES_DIR / name for name in COMPONENTS if (LOCALES_DIR / name).is_dir()]
        return cls.discover(
            [*components, *extras],
            mode=str(getattr(settings, "locale_mode", AUTO)),
            default=DEFAULT_LOCALE,
            fixed=str(getattr(settings, "locale", DEFAULT_LOCALE)),
            cookie=str(getattr(settings, "locale_cookie", LOCALE_COOKIE)),
        )

    @classmethod
    def selectable(cls, policy: LocalePolicy | None = None) -> tuple[LanguageChoice, ...]:
        """The language menu: the declared set, plus any catalogue it lacks.

        A language without its own catalogue keeps its place in the list and
        records which catalogue answers for it, so the switcher can show
        ``EN`` next to it instead of pretending the interface is translated.
        """
        policy = policy or cls.policy()
        listed = [locale_tag(name) for name in SELECTABLE_LOCALES]
        for tag in sorted(policy.available):
            if tag not in listed:
                listed.append(tag)
        choices: list[LanguageChoice] = []
        for tag in listed:
            catalogue = (policy.match(tag) or DEFAULT_LOCALE).replace("-", "_")
            choices.append(
                LanguageChoice(
                    tag=tag,
                    name=cls.own_name(policy, tag),
                    catalogue=catalogue,
                    catalogue_name=cls.own_name(policy, catalogue),
                )
            )
        return tuple(choices)

    @staticmethod
    def own_name(policy: LocalePolicy, tag: str) -> str:
        """A language's own name: the data table, then the policy's label."""
        return LANGUAGE_NAMES.get(tag.replace("-", "_")) or policy.name(tag) or tag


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
    """The six United Nations catalogues, each in its own name.

    The full menu is :attr:`WebLanguage.choices`; this tuple stays the
    catalogue-only answer for callers that only need the shipped six.
    """
    policy = Locales.policy()
    return tuple((tag, policy.name(tag)) for tag in LocalePolicy.UN_LANGUAGES)


@cache
def translations(component: str, locale: str) -> gettext.NullTranslations:
    """Load one component catalogue for one locale from its ``.po`` file.

    English is loaded like every other language: the msgids are keys and the
    English text is the translation in ``en``. A missing or unreadable
    catalogue falls back to the msgid (the key), never to mojibake: the files
    are UTF-8 and an absent one is simply ignored.
    """
    if component not in COMPONENTS:
        raise ValueError(f"unknown i18n component {component!r}")
    path = LOCALES_DIR / component / locale / "LC_MESSAGES" / "messages.po"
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
class LanguageChoice:
    """One entry of the language menu: its name and what it actually shows.

    ``catalogue`` is the catalogue that answers for this entry, which is not
    the language itself when no catalogue is shipped. ``direct`` says whether
    the two agree, and ``marker`` is the short tag the menu prints next to an
    entry that falls back (``EN`` for English, ``RU`` for Russian).
    """

    tag: str
    """The tag the switcher link sends to ``/locale``."""

    name: str
    """The language's own name, never translated."""

    catalogue: str
    """The catalogue this entry is shown in, e.g. ``zh_CN`` or ``en``."""

    catalogue_name: str
    """The own name of the catalogue this entry is shown in."""

    current: bool = False
    """Whether this is the language the page is being shown in."""

    @property
    def direct(self) -> bool:
        """Whether a catalogue in this very language exists."""
        return self.catalogue.replace("-", "_") == self.tag.replace("-", "_")

    @property
    def marker(self) -> str:
        """The short tag of the catalogue that answers; empty when its own."""
        if self.direct:
            return ""
        return self.catalogue.replace("_", "-").split("-")[0].upper()


@dataclass(frozen=True)
class WebLanguage:
    """One request's language: catalogue name, tag, direction and lookup."""

    locale: str
    tag: str
    direction: str
    catalog: gettext.NullTranslations
    choices: tuple[LanguageChoice, ...] = ()

    def gettext(self, message: str) -> str:
        """Translate one msgid."""
        return self.catalog.gettext(message)

    def ngettext(self, singular: str, plural: str, n: int) -> str:
        """Translate one plural message for ``n``."""
        return self.catalog.ngettext(singular, plural, n)

    @property
    def current(self) -> LanguageChoice:
        """The menu entry of the language this page is shown in."""
        for choice in self.choices:
            if choice.current:
                return choice
        return LanguageChoice(
            tag=self.tag,
            name=LANGUAGE_NAMES.get(self.locale, self.tag),
            catalogue=self.locale,
            catalogue_name=LANGUAGE_NAMES.get(self.locale, self.locale),
            current=True,
        )


def language(cookie: str | None, accept_language: str | None) -> WebLanguage:
    """The negotiated language of one request."""
    policy = Locales.policy()
    tag = policy.resolve(cookie=cookie, accept_language=accept_language)
    locale = policy.catalog(tag)
    canonical = policy.canonical(tag) or DEFAULT_LOCALE
    choices = tuple(
        replace(choice, current=choice.tag == canonical) for choice in Locales.selectable(policy)
    )
    return WebLanguage(
        locale=locale,
        tag=canonical,
        direction=policy.direction(tag),
        catalog=translations("web", locale),
        choices=choices,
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
