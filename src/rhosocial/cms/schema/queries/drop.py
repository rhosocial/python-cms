# src/rhosocial/cms/schema/queries/drop.py
"""Named queries that drop the CMS tables, children before parents.

The deployment schema itself is never dropped: another application may
share the database, and the schema name is the CMS's own namespace only
by convention, not by ownership of the database.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import DropTableStatement
from rhosocial.activerecord.backend.expression.objects import Table
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect


def site_routes_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "site_routes"``."""
    return DropTableStatement(dialect, Table(dialect, "site_routes"), if_exists=True)


def publications_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "publications"``."""
    return DropTableStatement(dialect, Table(dialect, "publications"), if_exists=True)


def accessibility_acks_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "accessibility_acks"``."""
    return DropTableStatement(dialect, Table(dialect, "accessibility_acks"), if_exists=True)


def copilot_turn_events_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "copilot_turn_events"``."""
    return DropTableStatement(dialect, Table(dialect, "copilot_turn_events"), if_exists=True)


def copilot_turns_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "copilot_turns"``."""
    return DropTableStatement(dialect, Table(dialect, "copilot_turns"), if_exists=True)


def copilot_messages_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "copilot_messages"``."""
    return DropTableStatement(dialect, Table(dialect, "copilot_messages"), if_exists=True)


def copilot_sessions_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "copilot_sessions"``."""
    return DropTableStatement(dialect, Table(dialect, "copilot_sessions"), if_exists=True)


def draft_changes_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "draft_changes"``."""
    return DropTableStatement(dialect, Table(dialect, "draft_changes"), if_exists=True)


def session_events_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "session_events"``."""
    return DropTableStatement(dialect, Table(dialect, "session_events"), if_exists=True)


def drafts_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "drafts"``."""
    return DropTableStatement(dialect, Table(dialect, "drafts"), if_exists=True)


def editing_sessions_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "editing_sessions"``."""
    return DropTableStatement(dialect, Table(dialect, "editing_sessions"), if_exists=True)


def document_tags_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "document_tags"``."""
    return DropTableStatement(dialect, Table(dialect, "document_tags"), if_exists=True)


def tags_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "tags"``."""
    return DropTableStatement(dialect, Table(dialect, "tags"), if_exists=True)


def suggestions_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "suggestions"``."""
    return DropTableStatement(dialect, Table(dialect, "suggestions"), if_exists=True)


def collection_members_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "collection_members"``."""
    return DropTableStatement(dialect, Table(dialect, "collection_members"), if_exists=True)


def search_embedding_job_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "search_embedding_job"``."""
    return DropTableStatement(dialect, Table(dialect, "search_embedding_job"), if_exists=True)


def search_embedding_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "search_embedding"``."""
    return DropTableStatement(dialect, Table(dialect, "search_embedding"), if_exists=True)


def document_search_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "document_search"``."""
    return DropTableStatement(dialect, Table(dialect, "document_search"), if_exists=True)


def version_blocks_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "version_blocks"``."""
    return DropTableStatement(dialect, Table(dialect, "version_blocks"), if_exists=True)


def blocks_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "blocks"``."""
    return DropTableStatement(dialect, Table(dialect, "blocks"), if_exists=True)


def document_versions_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "document_versions"``."""
    return DropTableStatement(dialect, Table(dialect, "document_versions"), if_exists=True)


def documents_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "documents"``."""
    return DropTableStatement(dialect, Table(dialect, "documents"), if_exists=True)


def collections_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "collections"``."""
    return DropTableStatement(dialect, Table(dialect, "collections"), if_exists=True)
