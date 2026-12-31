# src/rhosocial/cms/models/impl/postgres/copilot_turns.py
"""DDL of the resumable copilot turns and their stored event streams.

A turn is one assistant run that outlives the request that started it:
``copilot_turns`` is its lease-bearing state row (owner, lifecycle state, lease
expiry and the last stored sequence number), and ``copilot_turn_events`` is the
append-only stream a reconnecting client replays from ``Last-Event-ID``.

``(turn_id, seq)`` is the event primary key: the sequence is contiguous from 1,
so two writers racing for one position cannot both win -- the second insert
violates the key instead of interleaving. ``session_id`` is repeated on the
event row because a stream read never joins back to the turn row just to learn
which conversation it belongs to.

Both foreign keys cascade: a deleted conversation takes its turns with it, and
a deleted turn takes its whole stream. The lease index is partial on the only
state a reaper looks for.

The statements are unqualified and idempotent, like every other table's: a
deployment applies them to the live database as the next numbered file of its
schema sequence, and :class:`rhosocial.cms.models.impl.postgres.schema.CmsSchema` is what a fresh
database is built from.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    IntegerType,
    JsonBType,
    TimestampTzType,
    UUIDType,
    VarCharType,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ....tables import (
    COPILOT_SESSIONS,
    COPILOT_TURN_EVENTS,
    COPILOT_TURNS,
    IX_COPILOT_TURNS_LEASE,
    IX_COPILOT_TURNS_SESSION,
)
from .ddl import TableDdl

#: The lifecycle state that accepts events; the reaper's partial index predicate.
RUNNING_STATE = "running"


class CopilotTurnsTable(TableDdl):
    """The ``cms.copilot_turns`` state row of one assistant run."""

    NAME = COPILOT_TURNS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(dialect, "turn_id", UUIDType(dialect), primary_key=True),
                cls.column(
                    dialect,
                    "session_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(COPILOT_SESSIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(dialect, "owner", VarCharType(dialect, 255), not_null=True),
                cls.column(dialect, "state", VarCharType(dialect, 20), not_null=True),
                cls.column(dialect, "started_at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "updated_at", TimestampTzType(dialect), not_null=True),
                cls.column(dialect, "lease_expires_at", TimestampTzType(dialect), not_null=True),
                cls.column(
                    dialect,
                    "last_seq",
                    IntegerType(dialect),
                    not_null=True,
                    default=0,
                    check=cls.at_least(dialect, "last_seq", 0),
                ),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return (
            cls.ix_copilot_turns_session(dialect),
            cls.ix_copilot_turns_lease(dialect),
        )

    @classmethod
    def ix_copilot_turns_session(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_copilot_turns_session`` index."""
        return cls.index(dialect, IX_COPILOT_TURNS_SESSION, cls.NAME, ["session_id"])

    @classmethod
    def ix_copilot_turns_lease(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_copilot_turns_lease`` index."""
        return cls.index(
            dialect,
            IX_COPILOT_TURNS_LEASE,
            cls.NAME,
            ["lease_expires_at"],
            where=cls.equals(dialect, "state", RUNNING_STATE),
        )


class CopilotTurnEventsTable(TableDdl):
    """The ``cms.copilot_turn_events`` append-only stream of one turn."""

    NAME = COPILOT_TURN_EVENTS

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(
                    dialect,
                    "turn_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(COPILOT_TURNS, "turn_id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(dialect, "session_id", UUIDType(dialect), not_null=True),
                cls.column(
                    dialect,
                    "seq",
                    IntegerType(dialect),
                    not_null=True,
                    check=cls.at_least(dialect, "seq", 1),
                ),
                cls.column(dialect, "event", JsonBType(dialect), not_null=True),
                cls.column(dialect, "created_at", TimestampTzType(dialect), not_null=True),
            ],
            table_constraints=[
                cls.primary_key(dialect, "turn_id", "seq"),
            ],
        )

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return ()
