# src/rhosocial/cms/domain/visibility.py
"""Visibility as a policy value, never a boolean.

Audience decides *who may see* content; it is not an authorisation decision
(project rule 8). The RBAC scope on a credential decides what a caller may do,
and a protocol adapter asks the audience question separately. Keeping the two
apart is why this module models a policy rather than a permission check.

The policy is deliberately extensible: ``expires_at`` already supports
time-limited sharing, and a new audience is an enum member plus a rule, not a
schema change.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, ClassVar, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class Audience(StrEnum):
    """Who a piece of content is meant for.

    ``organization`` is a deployment-internal audience; ``public`` is the open
    internet. They are different audiences, not two levels of one flag.
    """

    PRIVATE = "private"
    USERS = "users"
    GROUPS = "groups"
    ORGANIZATION = "organization"
    PUBLIC = "public"


class Viewer(BaseModel):
    """The reader an audience is evaluated for, derived from the credential.

    ``groups`` is part of the identity the token carries, never a request
    parameter: a caller cannot widen its own audience by naming a group it is
    not in. Claims are read by :meth:`from_claims`, the only place a token's
    shape is interpreted.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    subject: str = Field(min_length=1, max_length=255)
    groups: frozenset[str] = frozenset()

    @classmethod
    def from_claims(
        cls,
        subject: str,
        claims: Mapping[str, Any] | None = None,
    ) -> Viewer:
        """Build a reader from a verified subject and that credential's claims."""
        raw = (claims or {}).get("groups", ())
        if isinstance(raw, str):
            raw = (raw,)
        groups = frozenset(str(item).strip() for item in raw if str(item).strip())
        return cls(subject=subject, groups=groups)


class Visibility(BaseModel):
    """The visibility policy of an article, a collection or a media asset.

    Invariants:

    - ``users`` and ``groups`` name at least one subject;
    - ``private``, ``organization`` and ``public`` name none;
    - subjects are non-empty, bounded, unique strings (opaque ids);
    - ``expires_at``, when present, is timezone-aware; after it the policy
      behaves as ``private`` regardless of the stored audience.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_SUBJECTS: ClassVar[int] = 100
    MAX_SUBJECT_LENGTH: ClassVar[int] = 255

    audience: Audience = Audience.PRIVATE
    subjects: tuple[str, ...] = ()
    expires_at: AwareDatetime | None = None

    @field_validator("subjects")
    @classmethod
    def validate_subjects(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > cls.MAX_SUBJECTS:
            raise ValueError(f"at most {cls.MAX_SUBJECTS} subjects are allowed")
        for subject in value:
            if not subject.strip():
                raise ValueError("subjects must be non-empty")
            if len(subject) > cls.MAX_SUBJECT_LENGTH:
                raise ValueError(f"subjects must be at most {cls.MAX_SUBJECT_LENGTH} characters")
        if len(set(value)) != len(value):
            raise ValueError("subjects must be unique")
        return value

    @model_validator(mode="after")
    def enforce_audience_subjects(self) -> Self:
        needs_subjects = self.audience in (Audience.USERS, Audience.GROUPS)
        if needs_subjects and not self.subjects:
            raise ValueError(f"audience {self.audience.value!r} requires subjects")
        if not needs_subjects and self.subjects:
            raise ValueError(f"audience {self.audience.value!r} takes no subjects")
        return self

    def is_public_at(self, at: AwareDatetime | None = None) -> bool:
        """Whether the policy grants the open-internet audience at ``at``.

        An expired policy is not public even if its stored audience is
        ``public``. This answers the audience question only; it is not an
        authorisation check.
        """
        if self.audience is not Audience.PUBLIC:
            return False
        if self.expires_at is None:
            return True
        instant = at if at is not None else datetime.now(UTC)
        return instant < self.expires_at

    def effective_audience(self, at: AwareDatetime | None = None) -> Audience:
        """The audience a reader should see, accounting for expiry."""
        if self.audience is Audience.PUBLIC and not self.is_public_at(at):
            return Audience.PRIVATE
        return self.audience

    def grants(
        self,
        viewer: Viewer,
        *,
        owner: str,
        at: AwareDatetime | None = None,
    ) -> bool:
        """Whether this audience admits ``viewer`` for content owned by ``owner``.

        This is the audience question only, not an authorization decision
        (project rule 8): the RBAC scope of the credential is checked
        separately. An expired policy falls back to owner-only for every
        audience, not just ``public`` -- a time-limited share must not keep
        outliving its deadline through another audience.
        """
        instant = at if at is not None else datetime.now(UTC)
        if viewer.subject == owner:
            # The creator always keeps access to its own document, whatever
            # the audience or the expiry says.
            return True
        if self.expires_at is not None and instant >= self.expires_at:
            return False
        if self.audience is Audience.PUBLIC:
            return True
        if self.audience is Audience.ORGANIZATION:
            # A verified principal already belongs to this deployment's one
            # organization; cross-organization sharing does not exist.
            return True
        if self.audience is Audience.USERS:
            return viewer.subject in self.subjects
        if self.audience is Audience.GROUPS:
            return bool(viewer.groups.intersection(self.subjects))
        return False
