# src/rhosocial/cms/tables.py
"""Table, index and schema names: the single source of truth for all of them.

Two consumers must agree on every name and neither can be trusted to stay in
step with the other: the ActiveRecord models (which render the names into every
statement) and the hand-written DDL under :mod:`rhosocial.cms.schema`. Deriving
both from one constant removes the class of bug rather than the instance.

Every table lives in the ``cms`` PostgreSQL schema (project rule 9): the tables
keep their plain names and isolation from another application comes from the
schema qualifier, never from a table-name prefix. Index names, unlike constraint
names, are schema-global, so they are prefixed with the table they belong to.
"""

from __future__ import annotations

#: The one schema the CMS owns. Nothing here is ever created unqualified.
SCHEMA = "cms"

# ── Tables ───────────────────────────────────────────────────────────────────
# Declared in dependency order: a referenced table comes before the table that
# points at it, and DROP_ORDER reverses that.

COLLECTIONS = "collections"
DOCUMENTS = "documents"
DOCUMENT_VERSIONS = "document_versions"
SUGGESTIONS = "suggestions"
TAGS = "tags"
DOCUMENT_TAGS = "document_tags"
DRAFTS = "drafts"
PUBLICATIONS = "publications"

ALL_TABLES: tuple[str, ...] = (
    COLLECTIONS,
    DOCUMENTS,
    DOCUMENT_VERSIONS,
    SUGGESTIONS,
    TAGS,
    DOCUMENT_TAGS,
    DRAFTS,
    PUBLICATIONS,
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

IX_SUGGESTIONS_DOCUMENT_STATUS = "ix_suggestions_document_status"
IX_SUGGESTIONS_BASE_VERSION = "ix_suggestions_base_version"

UX_TAGS_NAME = "ux_tags_name"

UX_DOCUMENT_TAGS_DOCUMENT_TAG = "ux_document_tags_document_tag"
IX_DOCUMENT_TAGS_TAG = "ix_document_tags_tag"

IX_DRAFTS_UPDATED_AT = "ix_drafts_updated_at"

UX_PUBLICATIONS_DOCUMENT_CHANNEL_ACTIVE = "ux_publications_document_channel_active"
IX_PUBLICATIONS_VERSION = "ix_publications_version"
IX_PUBLICATIONS_DOCUMENT_PUBLISHED = "ix_publications_document_published"
