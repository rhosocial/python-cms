# src/rhosocial/cms/site/robots.py
"""Crawler policy and robots.txt generation (design section 3.7).

``robots.txt`` is a declaration, never access control: private content stays
behind authentication no matter what a crawler is told. The policy is a rule
set rather than a boolean, so finer preferences (per agent, per path, rate
limits, future TDM signals) are configuration changes and never touch the
content model.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class CrawlAction(StrEnum):
    """What a rule asks of a crawler."""

    ALLOW = "allow"
    DENY = "deny"
    RATE_LIMIT = "rate_limit"


class CrawlerCategory(StrEnum):
    """Coarse crawler classes a rule can target."""

    SEARCH = "search"
    LLM = "llm"
    ARCHIVE = "archive"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class CrawlerCatalog:
    """Which agent names belong to each category.

    ``agents`` extends or overrides the standard table, so a deployment can
    add a new LLM crawler without a code change.
    """

    agents: tuple[tuple[CrawlerCategory, tuple[str, ...]], ...] = ()

    STANDARD: tuple[tuple[CrawlerCategory, tuple[str, ...]], ...] = (
        (CrawlerCategory.SEARCH, ("Googlebot", "Bingbot", "Baiduspider", "DuckDuckBot")),
        (CrawlerCategory.LLM, ("GPTBot", "ClaudeBot", "Google-Extended", "CCBot")),
        (CrawlerCategory.ARCHIVE, ("ia_archiver",)),
        (CrawlerCategory.OTHER, ("*",)),
    )

    def agents_for(self, category: CrawlerCategory) -> tuple[str, ...]:
        """Agent names for ``category``; explicit entries win over standard."""
        for key, values in (*self.agents, *self.STANDARD):
            if key is category:
                return values
        return ()


@dataclass(frozen=True, slots=True)
class CrawlerMatch:
    """What a rule applies to: an agent or a category, below a path prefix."""

    path_prefix: str = "/"
    agent: str | None = None
    category: CrawlerCategory | None = None

    def __post_init__(self) -> None:
        if not self.path_prefix.startswith("/"):
            raise ValueError("path_prefix must start with '/'")
        if any(character in self.path_prefix for character in "\r\n"):
            raise ValueError("path_prefix must be a single line")
        if self.agent is not None and self.category is not None:
            raise ValueError("a rule targets either an agent or a category, not both")
        if self.agent is not None and (
            not self.agent.strip() or any(character in self.agent for character in "\r\n:")
        ):
            raise ValueError("agent must be a non-empty single-line token")

    def matches(
        self,
        *,
        agent: str,
        path: str,
        category: CrawlerCategory | None = None,
    ) -> bool:
        """Whether this match applies to a request by ``agent`` for ``path``."""
        if not path.startswith(self.path_prefix):
            return False
        if self.agent is not None:
            return agent.casefold() == self.agent.casefold()
        if self.category is not None:
            return category is self.category
        return True


@dataclass(frozen=True, slots=True)
class CrawlerRule:
    """One match plus the action it asks for."""

    match: CrawlerMatch
    action: CrawlAction
    rate_limit_seconds: int = 10

    def __post_init__(self) -> None:
        if self.rate_limit_seconds < 1:
            raise ValueError("rate_limit_seconds must be at least 1")


@dataclass(frozen=True, slots=True)
class CrawlerPolicy:
    """Crawler rules with a default for everything unmatched.

    ``action_for`` resolves the most specific matching rule, so a targeted
    deny can sit next to a broad allow without depending on list order. The
    default is allow-all: a fresh deployment invites every crawler, and
    tightening is configuration.
    """

    rules: tuple[CrawlerRule, ...] = ()
    default: CrawlAction = CrawlAction.ALLOW
    default_rate_limit_seconds: int = 10

    def __post_init__(self) -> None:
        if self.default_rate_limit_seconds < 1:
            raise ValueError("default_rate_limit_seconds must be at least 1")

    @classmethod
    def allow_all(cls) -> CrawlerPolicy:
        """The default policy: every crawler may read every path."""
        return cls()

    def action_for(
        self,
        *,
        agent: str,
        path: str,
        category: CrawlerCategory | None = None,
    ) -> CrawlAction:
        """The action of the most specific matching rule, else the default.

        Specificity follows RFC 9309: the longest matching path prefix wins,
        and an ``allow`` wins a tie against a ``deny``.
        """
        best: CrawlerRule | None = None
        for rule in self.rules:
            if not rule.match.matches(agent=agent, path=path, category=category):
                continue
            if (
                best is None
                or len(rule.match.path_prefix) > len(best.match.path_prefix)
                or (
                    len(rule.match.path_prefix) == len(best.match.path_prefix)
                    and rule.action is CrawlAction.ALLOW
                )
            ):
                best = rule
        return self.default if best is None else best.action

    def robots_txt(
        self,
        *,
        sitemap_url: str | None = None,
        catalog: CrawlerCatalog | None = None,
    ) -> str:
        """Render this policy as ``robots.txt`` with an optional sitemap line."""
        resolved = CrawlerCatalog() if catalog is None else catalog
        groups: dict[str, list[str]] = {}
        for rule in self.rules:
            directive = self.directive(rule)
            for target in self.targets(rule.match, resolved):
                groups.setdefault(target, [])
                if directive not in groups[target]:
                    groups[target].append(directive)
        default_directive = self.default_directive()
        if "*" not in groups:
            groups = {"*": [default_directive], **groups}
        elif not any(directive.endswith(": /") for directive in groups["*"]):
            groups["*"].append(default_directive)
        blocks = [
            "\n".join((f"User-agent: {target}", *directives))
            for target, directives in groups.items()
        ]
        document = "\n\n".join(blocks)
        if sitemap_url is not None:
            document = f"{document}\n\nSitemap: {sitemap_url}"
        return document + "\n"

    @staticmethod
    def targets(match: CrawlerMatch, catalog: CrawlerCatalog) -> tuple[str, ...]:
        """The user-agent groups a match expands to."""
        if match.agent is not None:
            return (match.agent,)
        if match.category is not None:
            return catalog.agents_for(match.category)
        return ("*",)

    @staticmethod
    def directive(rule: CrawlerRule) -> str:
        """The robots.txt line for one rule."""
        if rule.action is CrawlAction.RATE_LIMIT:
            return f"Crawl-delay: {rule.rate_limit_seconds}"
        label = "Allow" if rule.action is CrawlAction.ALLOW else "Disallow"
        return f"{label}: {rule.match.path_prefix}"

    def default_directive(self) -> str:
        """The robots.txt line expressing the default action."""
        if self.default is CrawlAction.RATE_LIMIT:
            return f"Crawl-delay: {self.default_rate_limit_seconds}"
        label = "Allow" if self.default is CrawlAction.ALLOW else "Disallow"
        return f"{label}: /"
