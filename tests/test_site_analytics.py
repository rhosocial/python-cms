# tests/test_site_analytics.py
"""Analytics descriptors: multiple providers, page gating, consent and CSP."""

import pytest

from rhosocial.cms.site import (
    AnalyticsPlan,
    BaiduAnalytics,
    ConsentState,
    GoogleAnalytics,
    PageKind,
)

GOOGLE = GoogleAnalytics("G-TEST123")
BAIDU = BaiduAnalytics("0123456789abcdef0123456789abcdef")


class Plans:
    """Analytics plans shared by the tests."""

    @staticmethod
    def both() -> AnalyticsPlan:
        return AnalyticsPlan((GOOGLE, BAIDU))


def test_multiple_providers_are_enabled_together() -> None:
    plan = Plans.both()
    snippets = plan.snippets(PageKind.PUBLIC_READING)
    assert [snippet.provider for snippet in snippets] == [
        "google_analytics",
        "baidu_analytics",
    ]
    html = plan.scripts_html(PageKind.PUBLIC_READING)
    assert "https://www.googletagmanager.com/gtag/js?id=G-TEST123" in html
    assert "https://hm.baidu.com/hm.js?0123456789abcdef0123456789abcdef" in html


@pytest.mark.parametrize(
    "page",
    [PageKind.EDITOR, PageKind.ADMIN, PageKind.PRIVATE_SHARE],
)
def test_no_script_outside_public_reading(page: PageKind) -> None:
    plan = Plans.both()
    assert plan.snippets(page) == ()
    assert plan.scripts_html(page) == ""
    assert plan.csp_domains(page) == ()


def test_consent_gates_by_category() -> None:
    plan = AnalyticsPlan(
        (
            GoogleAnalytics("G-TEST123", consent_category="analytics"),
            BaiduAnalytics(
                "0123456789abcdef0123456789abcdef",
                consent_category="marketing",
            ),
        )
    )
    analytics_only = ConsentState(frozenset({"analytics"}))
    assert [
        snippet.provider for snippet in plan.snippets(PageKind.PUBLIC_READING, analytics_only)
    ] == ["google_analytics"]
    everything = ConsentState(frozenset({"analytics", "marketing"}))
    assert len(plan.snippets(PageKind.PUBLIC_READING, everything)) == 2


def test_no_consent_means_no_provider() -> None:
    plan = Plans.both()
    assert plan.snippets(PageKind.PUBLIC_READING, ConsentState()) == ()


def test_csp_domains_are_declared_and_deduplicated() -> None:
    domains = Plans.both().csp_domains(PageKind.PUBLIC_READING)
    assert "https://www.googletagmanager.com" in domains
    assert "https://hm.baidu.com" in domains
    assert len(domains) == len(set(domains))


def test_cookie_usage_is_declared() -> None:
    snippets = Plans.both().snippets(PageKind.PUBLIC_READING)
    assert all(snippet.uses_cookies for snippet in snippets)
    assert all(snippet.consent_category == "analytics" for snippet in snippets)


def test_nonce_is_attached_to_every_script() -> None:
    html = Plans.both().scripts_html(PageKind.PUBLIC_READING, nonce="abc+/=")
    assert html.count('nonce="abc+/="') == 3


def test_invalid_ids_are_rejected() -> None:
    with pytest.raises(ValueError):
        GoogleAnalytics("UA-123")
    with pytest.raises(ValueError):
        BaiduAnalytics("not valid!")
