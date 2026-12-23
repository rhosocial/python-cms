# src/rhosocial/cms/models/copilot_turn.py
"""Row models of the resumable copilot turns.

``CopilotTurnModel`` is the lease-bearing state row one assistant run owns;
``CopilotTurnEventModel`` is one stored event of its stream, keyed by the
natural ``(turn_id, seq)`` pair. The event payload is assist JSON kept as data:
the store never re-parses the event union, so a new event kind stays readable
by an old deployment.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from rhosocial.activerecord.base.field_proxy import FieldProxy
from rhosocial.activerecord.field import CompositePKMixin

from ..tables import COPILOT_TURN_EVENTS, COPILOT_TURNS
from .base import CmsRowModel, JsonbFieldsMixin


class CopilotTurnModel(CmsRowModel):
    """One row of ``copilot_turns``: the turn's state, owner and lease."""

    __primary_key__: ClassVar[str] = "turn_id"

    c: ClassVar[FieldProxy] = FieldProxy()

    turn_id: UUID
    session_id: UUID
    owner: str
    state: str
    started_at: datetime
    updated_at: datetime
    lease_expires_at: datetime
    last_seq: int = 0

    @classmethod
    def table_name(cls) -> str:
        return COPILOT_TURNS


class CopilotTurnEventModel(CompositePKMixin, JsonbFieldsMixin, CmsRowModel):  # type: ignore[misc]
    """One row of ``copilot_turn_events``; ``(turn_id, seq)`` is the identity."""

    __primary_key__: ClassVar[tuple[str, str]] = ("turn_id", "seq")
    __jsonb_fields__: ClassVar[tuple[str, ...]] = ("event",)

    c: ClassVar[FieldProxy] = FieldProxy()

    turn_id: UUID
    session_id: UUID
    seq: int
    event: dict[str, Any]
    created_at: datetime

    @classmethod
    def table_name(cls) -> str:
        return COPILOT_TURN_EVENTS
