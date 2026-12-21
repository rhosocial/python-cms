# tests/test_site_robots.py
"""Crawler policy: default allow-all, deny rules, categories and sitemaps."""

import pytest

from rhosocial.cms.site import (
    CrawlAction,
    CrawlerCatalog,
    CrawlerCategory,
    CrawlerMatch,
    CrawlerPolicy,
    CrawlerRule,
)

SITEMAP = "https://example.com/kb/sitemap.xml"


def test_default_policy_is_allow_all() -> None:
    assert CrawlerPolicy().robots_txt() == "User-agent: *\nAllow: /\n"
    assert CrawlerPolicy().action_for(agent="AnyBot", path="/anything") is CrawlAction.ALLOW


def test_sitemap_directive_is_appended() -> None:
    document = CrawlerPolicy().robots_txt(sitemap_url=SITEMAP)
    assert document.endswith(f"\nSitemap: {SITEMAP}\n")


def test_deny_rule_for_one_agent() -> None:
    policy = CrawlerPolicy(
        rules=(
            CrawlerRule(
                match=CrawlerMatch(agent="GPTBot", path_prefix="/private/"),
                action=CrawlAction.DENY,
            ),
        )
    )
    document = policy.robots_txt()
    assert "User-agent: *\nAllow: /\n" in document
    assert "User-agent: GPTBot\nDisallow: /private/\n" in document
    assert policy.action_for(agent="GPTBot", path="/private/notes") is CrawlAction.DENY
    assert policy.action_for(agent="GPTBot", path="/public/notes") is CrawlAction.ALLOW
    assert policy.action_for(agent="Googlebot", path="/private/notes") is CrawlAction.ALLOW


def test_category_rule_expands_to_agent_groups() -> None:
    policy = CrawlerPolicy(
        rules=(
            CrawlerRule(
                match=CrawlerMatch(category=CrawlerCategory.LLM),
                action=CrawlAction.DENY,
            ),
        )
    )
    document = policy.robots_txt()
    for agent in ("GPTBot", "ClaudeBot", "Google-Extended", "CCBot"):
        assert f"User-agent: {agent}\nDisallow: /\n" in document


def test_custom_catalog_can_extend_a_category() -> None:
    catalog = CrawlerCatalog(
        agents=((CrawlerCategory.LLM, ("NewLLMBot",)),),
    )
    policy = CrawlerPolicy(
        rules=(
            CrawlerRule(
                match=CrawlerMatch(category=CrawlerCategory.LLM),
                action=CrawlAction.DENY,
            ),
        )
    )
    assert "User-agent: NewLLMBot\nDisallow: /\n" in policy.robots_txt(catalog=catalog)


def test_the_most_specific_rule_wins() -> None:
    policy = CrawlerPolicy(
        rules=(
            CrawlerRule(
                match=CrawlerMatch(agent="GPTBot", path_prefix="/"),
                action=CrawlAction.DENY,
            ),
            CrawlerRule(
                match=CrawlerMatch(agent="GPTBot", path_prefix="/public/"),
                action=CrawlAction.ALLOW,
            ),
        )
    )
    assert policy.action_for(agent="GPTBot", path="/public/article") is CrawlAction.ALLOW
    assert policy.action_for(agent="GPTBot", path="/drafts") is CrawlAction.DENY


def test_rate_limit_renders_as_crawl_delay() -> None:
    policy = CrawlerPolicy(
        rules=(
            CrawlerRule(
                match=CrawlerMatch(agent="SomeBot"),
                action=CrawlAction.RATE_LIMIT,
                rate_limit_seconds=5,
            ),
        )
    )
    assert "User-agent: SomeBot\nCrawl-delay: 5\n" in policy.robots_txt()


def test_default_deny_renders_a_disallow_root() -> None:
    policy = CrawlerPolicy(default=CrawlAction.DENY)
    assert policy.robots_txt() == "User-agent: *\nDisallow: /\n"


def test_rules_reject_multiline_paths() -> None:
    with pytest.raises(ValueError, match="single line"):
        CrawlerMatch(path_prefix="/ok\nDisallow: /")
