# tests/test_identity.py
"""The identity seam and its adapters, against fakes only.

No database and no user app process is involved: the local adapter is fed the
authenticated records a provider's helpers return, and the agentplane adapter
is fed a verifier shaped like the security kernel's. The retired local provider
is refused at selection, which the tests trigger through its own seam so they
do not depend on what happens to be installed.
"""

from types import SimpleNamespace
from typing import Any

import pytest

from rhosocial.cms.adapters.identity.agentplane import AgentplaneIdentityResolver
from rhosocial.cms.adapters.identity.base import Credentials, Principal
from rhosocial.cms.adapters.identity.local import (
    LocalIdentityModels,
    LocalIdentityProvider,
    LocalIdentityResolver,
    LocalIdentityUnavailableError,
)


class Fakes:
    """Records shaped like a provider's authenticated dataclasses."""

    @staticmethod
    def session(user_id: int) -> SimpleNamespace:
        return SimpleNamespace(user=SimpleNamespace(id=user_id))

    @staticmethod
    def token(user_id: int, scopes: str) -> SimpleNamespace:
        return SimpleNamespace(
            user=SimpleNamespace(id=user_id),
            token=SimpleNamespace(scopes=scopes),
        )


class RecordingAuthenticator:
    """An authenticator that answers from a table and remembers its calls."""

    def __init__(self, answers: dict[str, SimpleNamespace]) -> None:
        self._answers = answers
        self.calls: list[str] = []

    async def __call__(self, raw: str) -> SimpleNamespace | None:
        self.calls.append(raw)
        return self._answers.get(raw)


class LocalWiring:
    """A local resolver wired to two recording authenticators."""

    def __init__(
        self,
        sessions: RecordingAuthenticator | None = None,
        tokens: RecordingAuthenticator | None = None,
        *,
        session_cookie: str = "RHOSOCIAL_SESSION",
    ) -> None:
        self.sessions = sessions or RecordingAuthenticator({})
        self.tokens = tokens or RecordingAuthenticator({})
        self.resolver = LocalIdentityResolver(
            session_cookie=session_cookie,
            authenticate_session=self.sessions,
            authenticate_token=self.tokens,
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


def test_the_refusal_names_the_retired_layout_and_the_live_application() -> None:
    """The failure says where the provider went and how to get a working system."""
    message = str(LocalIdentityUnavailableError())

    assert LocalIdentityProvider.PACKAGE in message
    assert "rhosocial.user_app" in message
    assert "CMS_IDENTITY_SYSTEM=agentplane" in message


def test_the_identity_models_are_a_named_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The four models cannot be bound without the provider that owns them."""

    def unavailable(cls: type[LocalIdentityProvider]) -> Any:
        raise LocalIdentityUnavailableError()

    monkeypatch.setattr(LocalIdentityProvider, "auth", classmethod(unavailable))

    with pytest.raises(LocalIdentityUnavailableError):
        LocalIdentityModels.all()


def test_selecting_local_without_authenticators_is_a_named_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A resolver is never built around lookups that do not exist."""

    def unavailable(cls: type[LocalIdentityProvider]) -> Any:
        raise LocalIdentityUnavailableError()

    monkeypatch.setattr(LocalIdentityProvider, "authenticators", classmethod(unavailable))

    with pytest.raises(LocalIdentityUnavailableError):
        LocalIdentityResolver(session_cookie="RHOSOCIAL_SESSION")


async def test_session_cookie_resolves_to_a_string_subject() -> None:
    wiring = LocalWiring(sessions=RecordingAuthenticator({"session-1": Fakes.session(42)}))

    principal = await wiring.resolver.resolve_request({"RHOSOCIAL_SESSION": "session-1"}, {})

    assert principal is not None
    assert principal.subject == "42"
    assert principal.kind == "user"
    assert principal.scopes == frozenset()
    assert wiring.sessions.calls == ["session-1"]
    assert wiring.tokens.calls == []


async def test_bearer_token_carries_its_scopes() -> None:
    wiring = LocalWiring(
        tokens=RecordingAuthenticator(
            {"rs_t_abc": Fakes.token(7, "cms.documents:read cms.documents:write")}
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
        sessions=RecordingAuthenticator({}),
        tokens=RecordingAuthenticator({"rs_t_abc": Fakes.token(7, "")}),
    )

    principal = await wiring.resolver.resolve_request(
        {"RHOSOCIAL_SESSION": "revoked"}, {"Authorization": "Bearer rs_t_abc"}
    )

    assert principal is None
    assert wiring.tokens.calls == []


async def test_no_credential_resolves_to_none() -> None:
    wiring = LocalWiring()

    assert await wiring.resolver.resolve_request({}, {}) is None
    assert await wiring.resolver.resolve_bearer("   ") is None


async def test_the_configured_session_cookie_name_is_the_one_read() -> None:
    """``CMS_IDENTITY_SESSION_COOKIE`` decides; no built-in name is also read."""
    wiring = LocalWiring(
        sessions=RecordingAuthenticator({"session-1": Fakes.session(42)}),
        session_cookie="tenant_session",
    )

    assert await wiring.resolver.resolve_request({"RHOSOCIAL_SESSION": "session-1"}, {}) is None
    principal = await wiring.resolver.resolve_request({"tenant_session": "session-1"}, {})

    assert principal is not None
    assert principal.subject == "42"


async def test_unknown_access_token_resolves_to_none() -> None:
    wiring = LocalWiring(tokens=RecordingAuthenticator({}))

    assert await wiring.resolver.resolve_bearer("rs_t_unknown") is None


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
