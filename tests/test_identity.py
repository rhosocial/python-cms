# tests/test_identity.py
"""The identity seam and its adapters, against fakes only.

No database and no user application process is involved. The standalone
adapter is fed a real signed cookie and a fake account-state source, and a fake
token verifier where a database row would otherwise be read; the agentplane
adapter is fed a verifier shaped like the security kernel's.
"""

from __future__ import annotations

import time

import pytest
from rhosocial.user.identity.session import (
    DISABLED_STATUS,
    AccountState,
    AsyncUserAccountSource,
    LocalSessionCodec,
)
from rhosocial.user.models.identity.token import AsyncLocalTokenVerifier, LocalTokenPrincipal

from rhosocial.cms.adapters.identity.agentplane import AgentplaneIdentityResolver
from rhosocial.cms.adapters.identity.base import Credentials, Principal
from rhosocial.cms.adapters.identity.local import (
    LocalIdentityModels,
    LocalIdentityResolver,
)
from rhosocial.cms.adapters.web.identity import LocalBrowserIdentity

SESSION_SECRET = "the-standalone-session-secret"
CSRF_COOKIE = "csrf_token"


class FakeAccounts:
    """An account-state source over a fixed table, remembering its lookups."""

    def __init__(self, rows: dict[str, AccountState] | None = None) -> None:
        self._rows = rows if rows is not None else {"42": AccountState(user_id=42, session_epoch=0)}
        self.calls: list[str] = []

    async def load(self, subject: str) -> AccountState | None:
        self.calls.append(subject)
        return self._rows.get(subject)


class FakeTokens:
    """A token verifier shaped like the library's ``AsyncLocalTokenVerifier``."""

    def __init__(self, answers: dict[str, LocalTokenPrincipal]) -> None:
        self._answers = answers
        self.calls: list[str] = []

    async def verify(self, token: str) -> LocalTokenPrincipal | None:
        self.calls.append(token)
        return self._answers.get(token)


class Cookies:
    """Built signed session cookies for one account."""

    @staticmethod
    def of(
        subject: str = "42",
        *,
        secret: str = SESSION_SECRET,
        session_epoch: int = 0,
        ttl_seconds: int = 3600,
    ) -> str:
        return LocalSessionCodec.encode(
            subject=subject,
            session_epoch=session_epoch,
            secret=secret,
            ttl_seconds=ttl_seconds,
            now=time.time(),
        )


class LocalWiring:
    """A standalone resolver over a fake account table and token table."""

    def __init__(
        self,
        accounts: FakeAccounts | None = None,
        tokens: FakeTokens | None = None,
        *,
        session_cookie: str = "RHOSOCIAL_SESSION",
        secret: str = SESSION_SECRET,
    ) -> None:
        self.accounts = accounts or FakeAccounts()
        self.tokens = tokens or FakeTokens({})
        self.resolver = LocalIdentityResolver(
            session_cookie=session_cookie,
            session_secret=secret,
            accounts=self.accounts,
            tokens=self.tokens,
        )


class Verified:
    """A principal shaped like agentplane's ``Principal``."""

    def __init__(
        self,
        subject: str,
        scopes: set[str],
        *,
        claims: dict[str, object] | None = None,
    ) -> None:
        self.subject = subject
        self.scopes = scopes
        self.claims = claims or {}


class FakeVerifier:
    """A verifier shaped like agentplane's ``JwtTokenVerifier``."""

    def __init__(self, answer: Verified | None = None, error: Exception | None = None) -> None:
        self._answer = answer
        self._error = error
        self.calls: list[str] = []

    async def verify(self, token: str) -> Verified | None:
        self.calls.append(token)
        if self._error is not None:
            raise self._error
        return self._answer


# -- the seam -----------------------------------------------------------------


def test_principal_normalises_scopes_and_requires_a_subject() -> None:
    principal = Principal(subject="1", scopes=["cms.documents:read"])

    assert principal.scopes == frozenset({"cms.documents:read"})
    assert principal.has_scope("cms.documents:read")
    with pytest.raises(ValueError):
        Principal(subject="  ")


def test_credentials_read_the_bearer_scheme_case_insensitively() -> None:
    assert Credentials.bearer({"Authorization": "bearer abc"}) == "abc"
    assert Credentials.bearer({"Authorization": "Basic abc"}) is None
    assert Credentials.bearer({"Authorization": "Bearer "}) is None
    assert Credentials.session({"RHOSOCIAL_SESSION": " s1 "}, "RHOSOCIAL_SESSION") == "s1"


# -- local --------------------------------------------------------------------


def test_the_identity_models_are_the_library_tables() -> None:
    names = [model.table_name() for model in LocalIdentityModels.all()]

    assert names == ["users", "user_infos", "password_auths", "local_tokens"]
    assert LocalIdentityModels.tables() == (
        "users",
        "user_infos",
        "password_auths",
        "local_tokens",
    )


def test_the_resolver_refuses_to_exist_without_a_session_secret() -> None:
    with pytest.raises(ValueError, match="session secret"):
        LocalIdentityResolver(session_cookie="RHOSOCIAL_SESSION", session_secret="")


async def test_session_cookie_resolves_to_a_string_subject() -> None:
    wiring = LocalWiring()

    principal = await wiring.resolver.resolve_request({"RHOSOCIAL_SESSION": Cookies.of()}, {})

    assert principal is not None
    assert principal.subject == "42"
    assert principal.kind == "user"
    assert principal.scopes == frozenset()
    assert wiring.accounts.calls == ["42"]
    assert wiring.tokens.calls == []


async def test_a_cookie_signed_with_another_secret_is_refused() -> None:
    wiring = LocalWiring()

    principal = await wiring.resolver.resolve_request(
        {"RHOSOCIAL_SESSION": Cookies.of(secret="some-other-secret")}, {}
    )

    assert principal is None
    assert wiring.accounts.calls == []


async def test_a_session_epoch_that_moved_is_refused() -> None:
    """A password change or a deactivation bumps the row and retires the cookie."""
    wiring = LocalWiring(accounts=FakeAccounts({"42": AccountState(user_id=42, session_epoch=3)}))

    principal = await wiring.resolver.resolve_request(
        {"RHOSOCIAL_SESSION": Cookies.of(session_epoch=0)}, {}
    )

    assert principal is None


async def test_a_disabled_account_is_refused() -> None:
    wiring = LocalWiring(
        accounts=FakeAccounts(
            {"42": AccountState(user_id=42, status=DISABLED_STATUS, session_epoch=0)}
        )
    )

    assert await wiring.resolver.resolve_request({"RHOSOCIAL_SESSION": Cookies.of()}, {}) is None
    assert wiring.accounts.calls == ["42"]


async def test_a_deleted_account_is_refused() -> None:
    wiring = LocalWiring(accounts=FakeAccounts({}))

    assert await wiring.resolver.resolve_request({"RHOSOCIAL_SESSION": Cookies.of()}, {}) is None


async def test_bearer_token_carries_its_scopes() -> None:
    wiring = LocalWiring(
        tokens=FakeTokens(
            {
                "rs_t_abc": LocalTokenPrincipal(
                    subject="7",
                    scopes=frozenset({"cms.documents:read", "cms.documents:write"}),
                    expires_at=None,
                    token_id="3",
                )
            }
        )
    )

    principal = await wiring.resolver.resolve_request({}, {"Authorization": "Bearer rs_t_abc"})

    assert principal is not None
    assert principal.subject == "7"
    assert principal.kind == "user"
    assert principal.scopes == frozenset({"cms.documents:read", "cms.documents:write"})
    assert wiring.tokens.calls == ["rs_t_abc"]


async def test_rejected_session_is_not_reanswered_as_a_bearer_token() -> None:
    wiring = LocalWiring(
        accounts=FakeAccounts({}),
        tokens=FakeTokens(
            {
                "rs_t_abc": LocalTokenPrincipal(
                    subject="7", scopes=frozenset(), expires_at=None, token_id="3"
                )
            }
        ),
    )

    principal = await wiring.resolver.resolve_request(
        {"RHOSOCIAL_SESSION": Cookies.of()}, {"Authorization": "Bearer rs_t_abc"}
    )

    assert principal is None
    assert wiring.tokens.calls == []


async def test_no_credential_resolves_to_none() -> None:
    wiring = LocalWiring()

    assert await wiring.resolver.resolve_request({}, {}) is None
    assert await wiring.resolver.resolve_bearer("   ") is None


async def test_the_configured_session_cookie_name_is_the_one_read() -> None:
    """``CMS_IDENTITY_SESSION_COOKIE`` decides; no built-in name is also read."""
    wiring = LocalWiring(session_cookie="tenant_session")

    assert await wiring.resolver.resolve_request({"RHOSOCIAL_SESSION": Cookies.of()}, {}) is None
    principal = await wiring.resolver.resolve_request({"tenant_session": Cookies.of()}, {})

    assert principal is not None
    assert principal.subject == "42"


async def test_unknown_access_token_resolves_to_none() -> None:
    wiring = LocalWiring(tokens=FakeTokens({}))

    assert await wiring.resolver.resolve_bearer("rs_t_unknown") is None


# -- the standalone browser identity -------------------------------------------


async def test_the_browser_identity_is_the_signed_session_and_a_double_submit() -> None:
    identity = LocalWiring().resolver
    browser = LocalBrowserIdentity(
        identity,
        session_cookie="RHOSOCIAL_SESSION",
        csrf_cookie=CSRF_COOKIE,
    )

    found = await browser.authenticate(
        {"RHOSOCIAL_SESSION": Cookies.of(), CSRF_COOKIE: "token-1"}, {}
    )

    assert found is not None
    assert found.principal.subject == "42"
    assert found.csrf_token == "token-1"
    # The standalone cookie carries no server-side CSRF digest; the double
    # submit is the whole binding and every echoed token is acceptable to the
    # identity value.
    assert found.csrf_digest is None
    assert found.accepts_csrf("token-1")


async def test_the_standalone_browser_never_reads_the_access_cookie() -> None:
    identity = LocalWiring().resolver
    browser = LocalBrowserIdentity(
        identity,
        session_cookie="RHOSOCIAL_SESSION",
        csrf_cookie=CSRF_COOKIE,
    )

    assert await browser.authenticate({"RHOSOCIAL_ACCESS": "keycloak-token"}, {}) is None


# -- the default verifiers -----------------------------------------------------


def test_the_default_verifiers_are_the_library_s_profile_aware_ones() -> None:
    """No lookup seam of our own: the library resolves the profile username."""
    resolver = LocalIdentityResolver(
        session_cookie="RHOSOCIAL_SESSION",
        session_secret=SESSION_SECRET,
        resource="https://cms.example.test/mcp",
    )

    assert isinstance(resolver.accounts, AsyncUserAccountSource)
    assert isinstance(resolver.token_verifier, AsyncLocalTokenVerifier)
    assert resolver.token_verifier.resource == "https://cms.example.test/mcp"


# -- agentplane ---------------------------------------------------------------


async def test_agentplane_bearer_projects_the_verified_principal() -> None:
    verifier = FakeVerifier(Verified("kc-123", {"cms.documents:read"}))
    resolver = AgentplaneIdentityResolver(verifier)

    principal = await resolver.resolve_request({}, {"Authorization": "Bearer jwt-value"})

    assert principal == Principal(subject="kc-123", scopes=frozenset({"cms.documents:read"}))
    assert verifier.calls == ["jwt-value"]


async def test_agentplane_claims_project_groups_and_display_name() -> None:
    """Optional token claims fill the CMS principal's projection fields."""
    verifier = FakeVerifier(
        Verified(
            "kc-123",
            {"cms.documents:read"},
            claims={
                "groups": ["editors", "reviewers"],
                "preferred_username": "alice",
                "email": "alice@example.test",
            },
        )
    )
    resolver = AgentplaneIdentityResolver(verifier)

    principal = await resolver.resolve_bearer("jwt-value")

    assert principal == Principal(
        subject="kc-123",
        scopes=frozenset({"cms.documents:read"}),
        display_name="alice",
        groups=frozenset({"editors", "reviewers"}),
    )


async def test_agentplane_single_group_claim_is_wrapped() -> None:
    verifier = FakeVerifier(Verified("kc-123", set(), claims={"groups": "editors"}))

    principal = await AgentplaneIdentityResolver(verifier).resolve_bearer("jwt-value")

    assert principal is not None
    assert principal.groups == frozenset({"editors"})


@pytest.mark.parametrize(
    ("claims", "expected"),
    [
        ({"name": "Alice", "preferred_username": "alice", "email": "a@e.test"}, "Alice"),
        ({"preferred_username": "alice", "email": "a@e.test"}, "alice"),
        ({"email": "a@e.test"}, "a@e.test"),
        ({}, None),
    ],
)
async def test_agentplane_display_name_prefers_the_most_specific_claim(
    claims: dict[str, object], expected: str | None
) -> None:
    verifier = FakeVerifier(Verified("kc-123", set(), claims=claims))

    principal = await AgentplaneIdentityResolver(verifier).resolve_bearer("jwt-value")

    assert principal is not None
    assert principal.display_name == expected


async def test_agentplane_user_principal_keeps_its_subject() -> None:
    """An ordinary user token is projected from the verified principal."""
    verifier = FakeVerifier(Verified("kc-123", {"cms.documents:read"}))
    resolver = AgentplaneIdentityResolver(verifier)

    principal = await resolver.resolve_bearer("jwt-value")

    assert principal == Principal(subject="kc-123", scopes=frozenset({"cms.documents:read"}))
    assert principal is not None
    assert principal.kind == "user"


async def test_agentplane_rejected_token_resolves_to_none() -> None:
    resolver = AgentplaneIdentityResolver(FakeVerifier(error=RuntimeError("expired")))

    assert await resolver.resolve_bearer("jwt-value") is None


async def test_agentplane_without_a_bearer_does_not_consult_the_verifier() -> None:
    verifier = FakeVerifier(Verified("kc-123", set()))
    resolver = AgentplaneIdentityResolver(verifier)

    assert await resolver.resolve_request({"RHOSOCIAL_SESSION": "s1"}, {}) is None
    assert verifier.calls == []
