# src/rhosocial/cms/adapters/web/session.py
"""The browser's editing-session secrets, kept in one HttpOnly cookie.

A holder secret is returned once when a session begins or is taken over. The
editor must present it on every write, but the page itself never needs to read
it: the cookie is HttpOnly and carries a small map of ``session id -> secret``
for this browser. Two tabs with different sessions pick their own entry by id;
a takeover in another browser rotates the secret there and leaves this browser
holding the old one, which is exactly what the superseded check is for.

The cookie is a concurrency guard for one session, never an authorisation
credential: the document's scope still decides who may write.
"""

from __future__ import annotations

import json
from uuid import UUID


class EditorSessionsCookie:
    """Serialize and read the per-browser holder-secret map."""

    NAME = "cms_editor_sessions"

    #: Bounded so the cookie stays small; the browser keeps its recent sessions.
    MAX_ENTRIES = 5

    @classmethod
    def parse(cls, raw: str | None) -> dict[str, str]:
        """The stored map; a malformed cookie is simply empty."""
        if not raw:
            return {}
        try:
            decoded = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        if not isinstance(decoded, dict):
            return {}
        entries = {
            str(key): str(value)
            for key, value in decoded.items()
            if isinstance(key, str) and isinstance(value, str)
        }
        return dict(list(entries.items())[-cls.MAX_ENTRIES :])

    @classmethod
    def render(cls, entries: dict[str, str]) -> str:
        """The cookie value: compact JSON, bounded to the most recent entries."""
        return json.dumps(
            dict(list(entries.items())[-cls.MAX_ENTRIES :]),
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @classmethod
    def secret(cls, raw: str | None, session_id: UUID) -> str | None:
        """The holder secret this browser stored for one session."""
        return cls.parse(raw).get(str(session_id))

    @classmethod
    def with_secret(cls, raw: str | None, session_id: UUID, secret: str) -> dict[str, str]:
        """The map with this session's secret added or replaced."""
        entries = cls.parse(raw)
        entries[str(session_id)] = secret
        return dict(list(entries.items())[-cls.MAX_ENTRIES :])

    @classmethod
    def without(cls, raw: str | None, session_id: UUID) -> dict[str, str]:
        """The map without this session."""
        entries = cls.parse(raw)
        entries.pop(str(session_id), None)
        return entries
