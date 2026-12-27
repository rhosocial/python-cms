# src/rhosocial/cms/domain/sessions.py
"""Editing sessions: which version is being edited, by whom, and its history.

A session is opened from an immutable version and owns the document's mutable
working copy. It is a **collaboration and consistency scope**, never an
authorisation scope: the document's edit permission still decides who may write,
and a session id says nothing about identity.

The holder is the one browser currently writing. It carries a random secret
whose hash alone is stored; a takeover rotates it, so the previous holder's
next write is refused and its UI can say who took it over. A session also keeps
the last-seen client metadata (time, device, browser, masked IP) so another
browser can recognise it before taking over.

The change log is the session's temporary history: append-only, bounded by entry
count, never promoted into a version. The current working copy remains the
authority for what a save would commit.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from enum import StrEnum
from typing import ClassVar
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from .commands import EditorCommand


class SessionStatus(StrEnum):
    """The lifecycle of an editing session."""

    OPEN = "open"
    COMMITTED = "committed"
    DISCARDED = "discarded"
    STALE = "stale"


class SessionEventKind(StrEnum):
    """One lifecycle transition recorded on the session timeline."""

    BEGIN = "begin"
    TAKEOVER = "takeover"
    COMMIT = "commit"
    DISCARD = "discard"
    STALE = "stale"


class SessionSecret:
    """Issue and verify the holder's secret without ever storing it raw."""

    @staticmethod
    def issue() -> tuple[str, str]:
        """Return ``(raw, hash)``: the raw value goes to the holder once."""
        raw = secrets.token_urlsafe(32)
        return raw, SessionSecret.hash(raw)

    @staticmethod
    def hash(raw: str) -> str:
        """The stored form of a holder secret."""
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def matches(raw: str, stored_hash: str) -> bool:
        """Whether the presented secret is the one the session stores."""
        return hmac.compare_digest(SessionSecret.hash(raw), stored_hash)


class SessionClient(BaseModel):
    """The last-seen client of a session: only for recognition, never identity."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str | None = Field(default=None, max_length=80)
    user_agent: str | None = Field(default=None, max_length=500)
    ip: str | None = Field(default=None, max_length=64)

    @staticmethod
    def mask_ip(ip: str | None) -> str | None:
        """A recognisable but non-identifying form of an address.

        IPv4 keeps its first three octets; IPv6 keeps its last three groups,
        because the host bits -- not the network prefix -- are what tells two
        clients of one network apart. A deployment may decide not to record the
        address at all.
        """
        if not ip:
            return None
        if ":" in ip:
            groups = ip.split(":")
            tail = groups[-3:] if len(groups) > 3 else groups
            return "…:" + ":".join(tail)
        parts = ip.split(".")
        if len(parts) == 4:
            return ".".join(parts[:3]) + ".*"
        return ip

    @property
    def masked_ip(self) -> str | None:
        """The address as the interface may show it."""
        return SessionClient.mask_ip(self.ip)

    @classmethod
    def describe(cls, user_agent: str | None, label: str | None = None) -> SessionClient:
        """A client record with a short human label derived from the UA."""
        return cls(label=label or cls.short_name(user_agent), user_agent=user_agent)

    @staticmethod
    def short_name(user_agent: str | None) -> str | None:
        """A rough "browser on system" label; the raw UA stays alongside it."""
        if not user_agent:
            return None
        browser = "Browser"
        for needle, name in (
            ("Edg", "Edge"),
            ("OPR", "Opera"),
            ("Chrome", "Chrome"),
            ("Safari", "Safari"),
            ("Firefox", "Firefox"),
        ):
            if needle in user_agent:
                browser = name
                break
        system = None
        for pattern, name in (
            (r"Windows NT", "Windows"),
            (r"Mac OS X", "macOS"),
            (r"Android", "Android"),
            (r"iPhone|iPad|iPod", "iOS"),
            (r"Linux", "Linux"),
        ):
            if re.search(pattern, user_agent):
                system = name
                break
        return f"{browser} on {system}" if system else browser


class SessionHolder(BaseModel):
    """The one client currently allowed to write the session."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    secret_hash: str = Field(min_length=64, max_length=128)
    client: SessionClient = Field(default_factory=SessionClient)
    seen_at: AwareDatetime


class EditingSession(BaseModel):
    """One editing attempt of a document, opened from an immutable version."""

    model_config = ConfigDict(extra="forbid")

    #: A holder silent this long is treated as gone for display purposes; the
    #: session stays open, so a later browser may still take it over.
    IDLE_AFTER: ClassVar[timedelta] = timedelta(minutes=30)

    #: An open or stale session untouched this long is abandoned on the next
    #: read: its draft is dropped and the row becomes history.
    EXPIRE_AFTER: ClassVar[timedelta] = timedelta(days=7)

    id: UUID
    document_id: UUID
    base_version_id: UUID | None = None
    status: SessionStatus = SessionStatus.OPEN
    created_by: str = Field(min_length=1, max_length=255)
    created_at: AwareDatetime
    updated_at: AwareDatetime
    committed_version_id: UUID | None = None
    holder: SessionHolder

    @property
    def is_open(self) -> bool:
        """Whether the session still accepts writes."""
        return self.status is SessionStatus.OPEN

    def idle_for(
        self,
        now: AwareDatetime,
        idle_after: timedelta | None = None,
    ) -> timedelta | None:
        """How long an open session has been silent, past the display threshold.

        Idleness is a presentation fact, not a status: the row stays ``open`` so
        a later browser can still take it over, and no read performs a write.
        """
        if not self.is_open:
            return None
        idle = now - self.holder.seen_at
        threshold = idle_after if idle_after is not None else self.IDLE_AFTER
        return idle if idle >= threshold else None

    def touch(self, holder: SessionHolder, at: AwareDatetime) -> EditingSession:
        """Record activity from the current holder."""
        return self.model_copy(update={"holder": holder, "updated_at": at})

    def takeover(self, holder: SessionHolder, at: AwareDatetime) -> EditingSession:
        """Hand the session to a new holder; the previous secret is invalidated."""
        return self.model_copy(update={"holder": holder, "updated_at": at})

    def committed(self, version_id: UUID, at: AwareDatetime) -> EditingSession:
        """The working copy became an immutable version."""
        return self.model_copy(
            update={
                "status": SessionStatus.COMMITTED,
                "committed_version_id": version_id,
                "updated_at": at,
            }
        )

    def discarded(self, at: AwareDatetime) -> EditingSession:
        """The working copy was abandoned."""
        return self.model_copy(update={"status": SessionStatus.DISCARDED, "updated_at": at})

    def stale(self, at: AwareDatetime) -> EditingSession:
        """The document head moved; this copy is no longer saveable."""
        return self.model_copy(update={"status": SessionStatus.STALE, "updated_at": at})


class SessionEvent(BaseModel):
    """One lifecycle transition of a session, with the client snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    session_id: UUID
    kind: SessionEventKind
    actor: str = Field(min_length=1, max_length=255)
    at: AwareDatetime
    client: SessionClient | None = None


class IssuedSession(BaseModel):
    """A started or taken-over session and the holder's one-time raw secret."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session: EditingSession
    secret: str


class DraftChange(BaseModel):
    """One working-copy change in a session's temporary, append-only history."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: UUID
    revision: int = Field(ge=0)
    idempotency_key: str = Field(min_length=1, max_length=64)
    actor: str = Field(min_length=1, max_length=255)
    at: AwareDatetime
    commands: tuple[EditorCommand, ...] = Field(min_length=1)
