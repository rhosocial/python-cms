# src/rhosocial/cms/tables.py
"""Table, index and schema names: the single source of truth for all of them.

Two consumers must agree on every name and neither can be trusted to stay in
step with the other: the ActiveRecord models (which render the names into every
statement) and the hand-written DDL under :mod:`rhosocial.cms.schema`. Deriving
both from one constant removes the class of bug rather than the instance.

Every table keeps its plain name: isolation from another application comes from
the deployment's PostgreSQL schema (``CMS_DB_SCHEMA``) applied as the
connection's ``search_path``, never from a table-name prefix and never from a
schema baked into a model. Index names, unlike constraint names, are
schema-global, so they are prefixed with the table they belong to.
"""

from __future__ import annotations

#: Default schema for ``CMS_DB_SCHEMA``. It is a settings default only: models
#: and DDL take the schema from the deployment, never from this constant.
SCHEMA = "cms"

# ── Tables ───────────────────────────────────────────────────────────────────
# Declared in dependency order: a referenced table comes before the table that
# points at it, and DROP_ORDER reverses that.

COLLECTIONS = "collections"
DOCUMENTS = "documents"
DOCUMENT_VERSIONS = "document_versions"
BLOCKS = "blocks"
VERSION_BLOCKS = "version_blocks"
DOCUMENT_SEARCH = "document_search"
SEARCH_EMBEDDING = "search_embedding"
SEARCH_EMBEDDING_JOB = "search_embedding_job"
COLLECTION_MEMBERS = "collection_members"
SUGGESTIONS = "suggestions"
TAGS = "tags"
DOCUMENT_TAGS = "document_tags"
EDITING_SESSIONS = "editing_sessions"
DRAFTS = "drafts"
DRAFT_CHANGES = "draft_changes"
SESSION_EVENTS = "session_events"
COPILOT_SESSIONS = "copilot_sessions"
COPILOT_MESSAGES = "copilot_messages"
COPILOT_TURNS = "copilot_turns"
COPILOT_TURN_EVENTS = "copilot_turn_events"
PUBLICATIONS = "publications"
ACCESSIBILITY_ACKS = "accessibility_acks"
SITE_ROUTES = "site_routes"

#: The standalone (``local``) identity tables: the identity library's own
#: declarations, created by the CMS provisioning plan into the CMS schema.
#: They are not part of ``ALL_TABLES``: ``agentplane`` deployments never create
#: them, and the content readiness list stays the same in both modes.
IDENTITY_TABLES: tuple[str, ...] = (
    "users",
    "user_infos",
    "password_auths",
    "local_tokens",
)

ALL_TABLES: tuple[str, ...] = (
    COLLECTIONS,
    DOCUMENTS,
    DOCUMENT_VERSIONS,
    BLOCKS,
    VERSION_BLOCKS,
    DOCUMENT_SEARCH,
    SEARCH_EMBEDDING,
    SEARCH_EMBEDDING_JOB,
    COLLECTION_MEMBERS,
    SUGGESTIONS,
    TAGS,
    DOCUMENT_TAGS,
    EDITING_SESSIONS,
    DRAFTS,
    DRAFT_CHANGES,
    SESSION_EVENTS,
    COPILOT_SESSIONS,
    COPILOT_MESSAGES,
    COPILOT_TURNS,
    COPILOT_TURN_EVENTS,
    ACCESSIBILITY_ACKS,
    PUBLICATIONS,
    SITE_ROUTES,
)

#: Children before parents, so no DROP has to rely on CASCADE.
DROP_ORDER: tuple[str, ...] = tuple(reversed(ALL_TABLES))

# ── Indexes ─────────────────────────────────────────────────────────────────
# Schema-global inside `cms`: the table name is the prefix that keeps them apart.

UX_COLLECTIONS_ROOT_SLUG = "ux_collections_root_slug"
UX_COLLECTIONS_PARENT_SLUG = "ux_collections_parent_slug"

UX_DOCUMENTS_SLUG_LOCALE = "ux_documents_slug_locale"
IX_DOCUMENTS_TRANSLATION_GROUP = "ix_documents_translation_group"
IX_DOCUMENTS_STATUS = "ix_documents_status"
IX_DOCUMENTS_COLLECTION = "ix_documents_collection"

UX_DOCUMENT_VERSIONS_DOCUMENT_NO = "ux_document_versions_document_no"

IX_BLOCKS_CONTENT_HASH = "ix_blocks_content_hash"

UX_VERSION_BLOCKS_ROOT_POSITION = "ux_version_blocks_root_position"
UX_VERSION_BLOCKS_CHILD_POSITION = "ux_version_blocks_child_position"
IX_VERSION_BLOCKS_BLOCK = "ix_version_blocks_block"

IX_DOCUMENT_SEARCH_DOCUMENT = "ix_document_search_document"
GIN_DOCUMENT_SEARCH_TSV = "gin_document_search_tsv"
PGROONGA_DOCUMENT_SEARCH = "pgroonga_document_search"
GIN_DOCUMENTS_TITLE_TRGM = "gin_documents_title_trgm"
GIN_TAGS_NAME_TRGM = "gin_tags_name_trgm"

UX_COLLECTION_MEMBERS_POSITION = "ux_collection_members_position"
IX_COLLECTION_MEMBERS_DOCUMENT = "ix_collection_members_document"
IX_COLLECTION_MEMBERS_PINNED_VERSION = "ix_collection_members_pinned_version"

IX_SUGGESTIONS_DOCUMENT_STATUS = "ix_suggestions_document_status"
IX_SUGGESTIONS_BASE_VERSION = "ix_suggestions_base_version"

UX_TAGS_NORMALIZED_NAME = "ux_tags_normalized_name"
UX_TAGS_SLUG = "ux_tags_slug"

IX_DOCUMENT_TAGS_TAG = "ix_document_tags_tag"
UX_DOCUMENT_TAGS_PRIMARY = "ux_document_tags_primary"

IX_DRAFTS_UPDATED_AT = "ix_drafts_updated_at"

UX_EDITING_SESSIONS_OPEN_DOCUMENT = "ux_editing_sessions_open_document"
IX_EDITING_SESSIONS_DOCUMENT_STATUS = "ix_editing_sessions_document_status"
IX_SESSION_EVENTS_SESSION_AT = "ix_session_events_session_at"

IX_COPILOT_SESSIONS_OWNER_UPDATED = "ix_copilot_sessions_owner_updated"
IX_COPILOT_SESSIONS_DOCUMENT = "ix_copilot_sessions_document"
UX_COPILOT_MESSAGES_SESSION_SEQ = "ux_copilot_messages_session_seq"
IX_COPILOT_MESSAGES_SESSION_CREATED = "ix_copilot_messages_session_created"

IX_COPILOT_TURNS_SESSION = "ix_copilot_turns_session"
IX_COPILOT_TURNS_LEASE = "ix_copilot_turns_lease"

UX_SEARCH_EMBEDDING_TARGET = "ux_search_embedding_target"
IX_SEARCH_EMBEDDING_DOCUMENT = "ix_search_embedding_document"
UX_SEARCH_EMBEDDING_JOB_TARGET = "ux_search_embedding_job_target"
IX_SEARCH_EMBEDDING_JOB_PENDING = "ix_search_embedding_job_pending"

UX_PUBLICATIONS_DOCUMENT_CHANNEL_ACTIVE = "ux_publications_document_channel_active"
IX_PUBLICATIONS_VERSION = "ix_publications_version"
IX_PUBLICATIONS_DOCUMENT_PUBLISHED = "ix_publications_document_published"

IX_ACCESSIBILITY_ACKS_DOCUMENT = "ix_accessibility_acks_document"

UX_SITE_ROUTES_PURPOSE_LOCALE = "ux_site_routes_purpose_locale"
IX_SITE_ROUTES_LOCALE_ROUTE = "ix_site_routes_locale_route"

#: The identity library declares these indexes on its own tables; the CMS plan
#: names them so the provisioning list stays one list. PostgreSQL does not
#: inline indexes, so each declaration is a separate plan entry.
IX_LOCAL_TOKENS_USER = "idx_local_tokens_user"
IX_USER_INFOS_STATUS = "idx_user_infos_status"
