# src/rhosocial/cms/site/analytics.py
"""Third-party analytics descriptors for public reading pages.

A provider is a typed descriptor: it declares its consent category, the CSP
domains its script needs and whether it sets cookies, then renders a frontend
snippet. Nothing here performs a network call, and nothing is ever injected
into an editor, admin or private-share page (design section 3.5).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote

from .contracts import PageKind
from .xml import XmlText


@dataclass(frozen=True, slots=True)
class ConsentState:
    """Consent categories the visitor has granted.

    An empty state grants nothing; a caller that has not resolved consent at
    all passes ``None`` to :meth:`AnalyticsPlan.snippets` instead.
    """

    granted: frozenset[str] = frozenset()

    def grants(self, category: str) -> bool:
        """Whether ``category`` was granted."""
        return category in self.granted


class AnalyticsProvider(Protocol):
    """The port every analytics descriptor implements.

    Providers only map the site's unified event vocabulary onto their own
    loader; the extra metadata is what the page needs to place them safely.
    """

    @property
    def name(self) -> str:
        """Stable provider name, e.g. ``google_analytics``."""
        ...

    @property
    def consent_category(self) -> str:
        """Consent category that must be granted before loading."""
        ...

    @property
    def csp_domains(self) -> tuple[str, ...]:
        """Origins the page's CSP must allow for this provider."""
        ...

    @property
    def uses_cookies(self) -> bool:
        """Whether the provider's script sets cookies."""
        ...

    def render(self, nonce: str | None = None) -> str:
        """Render the frontend script snippet."""
        ...


@dataclass(frozen=True, slots=True)
class GoogleAnalytics:
    """Google Analytics 4 (gtag) descriptor."""

    measurement_id: str
    consent_category: str = "analytics"

    def __post_init__(self) -> None:
        if re.fullmatch(r"G-[A-Z0-9]+", self.measurement_id) is None:
            raise ValueError("measurement_id must look like 'G-XXXXXXX'")
        if not self.consent_category.strip():
            raise ValueError("consent_category must not be empty")

    @property
    def name(self) -> str:
        return "google_analytics"

    @property
    def csp_domains(self) -> tuple[str, ...]:
        return (
            "https://www.googletagmanager.com",
            "https://www.google-analytics.com",
            "https://region1.google-analytics.com",
        )

    @property
    def uses_cookies(self) -> bool:
        return True

    def render(self, nonce: str | None = None) -> str:
        """Render the gtag loader and configuration snippet."""
        nonce_attribute = "" if nonce is None else f" nonce={XmlText.attribute(nonce)}"
        source = "https://www.googletagmanager.com/gtag/js?id=" + quote(self.measurement_id)
        measurement_id = json.dumps(self.measurement_id)
        return "\n".join(
            (
                f"<script async src={XmlText.attribute(source)}{nonce_attribute}></script>",
                f"<script{nonce_attribute}>",
                "  window.dataLayer = window.dataLayer || [];",
                "  function gtag(){dataLayer.push(arguments);}",
                "  gtag('js', new Date());",
                f"  gtag('config', {measurement_id});",
                "</script>",
            )
        )


@dataclass(frozen=True, slots=True)
class BaiduAnalytics:
    """Baidu Tongji (百度统计) descriptor."""

    site_id: str
    consent_category: str = "analytics"

    def __post_init__(self) -> None:
        if re.fullmatch(r"[A-Za-z0-9]{8,64}", self.site_id) is None:
            raise ValueError("site_id must be 8-64 alphanumeric characters")
        if not self.consent_category.strip():
            raise ValueError("consent_category must not be empty")

    @property
    def name(self) -> str:
        return "baidu_analytics"

    @property
    def csp_domains(self) -> tuple[str, ...]:
        return ("https://hm.baidu.com",)

    @property
    def uses_cookies(self) -> bool:
        return True

    def render(self, nonce: str | None = None) -> str:
        """Render the Baidu hm.js loader snippet."""
        nonce_attribute = "" if nonce is None else f" nonce={XmlText.attribute(nonce)}"
        source = json.dumps(f"https://hm.baidu.com/hm.js?{self.site_id}")
        return "\n".join(
            (
                f"<script{nonce_attribute}>",
                "var _hmt = _hmt || [];",
                "(function() {",
                '  var hm = document.createElement("script");',
                f"  hm.src = {source};",
                '  var s = document.getElementsByTagName("script")[0];',
                "  s.parentNode.insertBefore(hm, s);",
                "})();",
                "</script>",
            )
        )


@dataclass(frozen=True, slots=True)
class AnalyticsSnippet:
    """One rendered provider snippet together with its page requirements."""

    provider: str
    consent_category: str
    csp_domains: tuple[str, ...]
    uses_cookies: bool
    html: str


@dataclass(frozen=True, slots=True)
class AnalyticsPlan:
    """The enabled analytics providers of a deployment.

    Several providers may be enabled at once; their scripts are independent
    and are never deduplicated against each other. Rendering is gated by page
    kind first: only ``PageKind.PUBLIC_READING`` receives anything.
    """

    providers: tuple[AnalyticsProvider, ...] = ()

    def enabled(
        self,
        page: PageKind,
        consent: ConsentState | None = None,
    ) -> tuple[AnalyticsProvider, ...]:
        """Providers allowed on ``page``, optionally filtered by consent."""
        if not page.is_public:
            return ()
        if consent is None:
            return self.providers
        return tuple(
            provider for provider in self.providers if consent.grants(provider.consent_category)
        )

    def snippets(
        self,
        page: PageKind,
        consent: ConsentState | None = None,
        nonce: str | None = None,
    ) -> tuple[AnalyticsSnippet, ...]:
        """Render every enabled provider into a typed snippet."""
        return tuple(
            AnalyticsSnippet(
                provider=provider.name,
                consent_category=provider.consent_category,
                csp_domains=provider.csp_domains,
                uses_cookies=provider.uses_cookies,
                html=provider.render(nonce),
            )
            for provider in self.enabled(page, consent)
        )

    def scripts_html(
        self,
        page: PageKind,
        consent: ConsentState | None = None,
        nonce: str | None = None,
    ) -> str:
        """All enabled snippets joined into one HTML fragment."""
        return "\n".join(snippet.html for snippet in self.snippets(page, consent, nonce))

    def csp_domains(
        self,
        page: PageKind,
        consent: ConsentState | None = None,
    ) -> tuple[str, ...]:
        """The union of CSP domains needed on ``page``, in first-seen order."""
        domains: list[str] = []
        for provider in self.enabled(page, consent):
            for domain in provider.csp_domains:
                if domain not in domains:
                    domains.append(domain)
        return tuple(domains)
