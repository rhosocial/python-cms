# src/rhosocial/cms/schema/plan.py
"""The provisioning plan: which named query runs, in which order.

This is the single ordered list of the schema's statements. A deployment
applies it with the backend CLI, one named query at a time:

    python -m rhosocial.activerecord.backend.impl.postgres \
        named-expression <name> --param schema=<CMS_DB_SCHEMA> ...

``--param schema=`` is required by the queries whose SQL names an object
itself (``cms_schema`` and the search functions); the identity queries accept it
and use it when given, so the tables and their foreign keys can be qualified
without relying on the connection's ``search_path``. They are optional there
because a caller that renders the plan over a schema-qualified connection may
leave the statements unqualified. ``CREATE_QUERIES`` walks forward (a referenced
table before the table pointing at it); ``DROP_QUERIES`` walks backward. The
deployment schema itself is created by ``CREATE_SCHEMA_QUERY`` and never dropped:
another application may share the database.

The first entries are the standalone identity tables. Their declarations belong
to ``rhosocial.user`` and the queries delegate to that library; they are in this
one ordered list so a ``local`` deployment applies one plan, not two.
"""

from __future__ import annotations

CREATE_SCHEMA_QUERY: str = "rhosocial.cms.schema.queries.schema.cms_schema"

CREATE_QUERIES: tuple[str, ...] = (
    # The standalone identity tables come first: `user_infos`, `password_auths`
    # and `local_tokens` reference `users`, and nothing in the content schema
    # references them. They are the identity library's declarations, applied
    # through the same plan; an `agentplane` deployment creates none of them
    # and the deployment only runs this plan for a `local` one. PostgreSQL
    # renders indexes as their own statements, so the two declared indexes sit
    # right after the table they belong to.
    "rhosocial.cms.schema.queries.identity.users_table",
    "rhosocial.cms.schema.queries.identity.user_infos_table",
    "rhosocial.cms.schema.queries.identity.ix_user_infos_status",
    "rhosocial.cms.schema.queries.identity.password_auths_table",
    "rhosocial.cms.schema.queries.identity.local_tokens_table",
    "rhosocial.cms.schema.queries.identity.ix_local_tokens_user",
    "rhosocial.cms.schema.queries.collections.collections_table",
    "rhosocial.cms.schema.queries.collections.ux_collections_root_slug",
    "rhosocial.cms.schema.queries.collections.ux_collections_parent_slug",
    "rhosocial.cms.schema.queries.documents.documents_table",
    "rhosocial.cms.schema.queries.documents.ux_documents_slug_locale",
    "rhosocial.cms.schema.queries.documents.ix_documents_translation_group",
    "rhosocial.cms.schema.queries.documents.ix_documents_status",
    "rhosocial.cms.schema.queries.documents.ix_documents_collection",
    "rhosocial.cms.schema.queries.documents.document_versions_table",
    "rhosocial.cms.schema.queries.documents.ux_document_versions_document_no",
    "rhosocial.cms.schema.queries.blocks.blocks_table",
    "rhosocial.cms.schema.queries.blocks.ix_blocks_content_hash",
    "rhosocial.cms.schema.queries.blocks.version_blocks_table",
    "rhosocial.cms.schema.queries.blocks.ux_version_blocks_root_position",
    "rhosocial.cms.schema.queries.blocks.ux_version_blocks_child_position",
    "rhosocial.cms.schema.queries.blocks.ix_version_blocks_block",
    "rhosocial.cms.schema.queries.document_search.document_search_table",
    "rhosocial.cms.schema.queries.document_search.ix_document_search_document",
    "rhosocial.cms.schema.queries.document_search.gin_document_search_tsv",
    "rhosocial.cms.schema.queries.document_search.pgroonga_extension",
    "rhosocial.cms.schema.queries.document_search.pgroonga_document_search",
    "rhosocial.cms.schema.queries.document_search.search_lang",
    "rhosocial.cms.schema.queries.document_search.search_cjk",
    "rhosocial.cms.schema.queries.document_search.search_cjk_query",
    "rhosocial.cms.schema.queries.document_search.search_text",
    "rhosocial.cms.schema.queries.document_search.document_search_trigger_drop",
    "rhosocial.cms.schema.queries.search_embedding.search_embedding_table",
    "rhosocial.cms.schema.queries.search_embedding.ux_search_embedding_target",
    "rhosocial.cms.schema.queries.search_embedding.ix_search_embedding_document",
    "rhosocial.cms.schema.queries.search_embedding.search_embedding_hnsw_index",
    "rhosocial.cms.schema.queries.search_embedding.search_embedding_job_table",
    "rhosocial.cms.schema.queries.search_embedding.ux_search_embedding_job_target",
    "rhosocial.cms.schema.queries.search_embedding.ix_search_embedding_job_pending",
    "rhosocial.cms.schema.queries.collections.collection_members_table",
    "rhosocial.cms.schema.queries.collections.ix_collection_members_document",
    "rhosocial.cms.schema.queries.collections.ix_collection_members_pinned_version",
    "rhosocial.cms.schema.queries.suggestions.suggestions_table",
    "rhosocial.cms.schema.queries.suggestions.ix_suggestions_document_status",
    "rhosocial.cms.schema.queries.suggestions.ix_suggestions_base_version",
    "rhosocial.cms.schema.queries.tags.tags_table",
    "rhosocial.cms.schema.queries.tags.ux_tags_normalized_name",
    "rhosocial.cms.schema.queries.tags.ux_tags_slug",
    # The trigram indexes name ``documents`` and ``tags``, so the extension and
    # both indexes follow the last table they depend on. The extension comes
    # first: the indexes bind its ``gin_trgm_ops`` operator class.
    "rhosocial.cms.schema.queries.document_search.pg_trgm_extension",
    "rhosocial.cms.schema.queries.document_search.gin_documents_title_trgm",
    "rhosocial.cms.schema.queries.document_search.gin_tags_name_trgm",
    "rhosocial.cms.schema.queries.tags.document_tags_table",
    "rhosocial.cms.schema.queries.tags.ix_document_tags_tag",
    "rhosocial.cms.schema.queries.tags.ux_document_tags_primary",
    "rhosocial.cms.schema.queries.sessions.editing_sessions_table",
    "rhosocial.cms.schema.queries.sessions.ux_editing_sessions_open_document",
    "rhosocial.cms.schema.queries.sessions.ix_editing_sessions_document_status",
    "rhosocial.cms.schema.queries.drafts.drafts_table",
    "rhosocial.cms.schema.queries.drafts.ix_drafts_updated_at",
    "rhosocial.cms.schema.queries.sessions.draft_changes_table",
    "rhosocial.cms.schema.queries.sessions.session_events_table",
    "rhosocial.cms.schema.queries.sessions.ix_session_events_session_at",
    "rhosocial.cms.schema.queries.copilot.copilot_sessions_table",
    "rhosocial.cms.schema.queries.copilot.ix_copilot_sessions_owner_updated",
    "rhosocial.cms.schema.queries.copilot.ix_copilot_sessions_document",
    "rhosocial.cms.schema.queries.copilot.copilot_messages_table",
    "rhosocial.cms.schema.queries.copilot.ux_copilot_messages_session_seq",
    "rhosocial.cms.schema.queries.copilot.ix_copilot_messages_session_created",
    "rhosocial.cms.schema.queries.copilot.copilot_turns_table",
    "rhosocial.cms.schema.queries.copilot.ix_copilot_turns_session",
    "rhosocial.cms.schema.queries.copilot.ix_copilot_turns_lease",
    "rhosocial.cms.schema.queries.copilot.copilot_turn_events_table",
    "rhosocial.cms.schema.queries.publications.publications_table",
    "rhosocial.cms.schema.queries.publications.ux_publications_document_channel_active",
    "rhosocial.cms.schema.queries.publications.ix_publications_version",
    "rhosocial.cms.schema.queries.publications.ix_publications_document_published",
    "rhosocial.cms.schema.queries.accessibility.accessibility_acks_table",
    "rhosocial.cms.schema.queries.accessibility.ix_accessibility_acks_document",
    "rhosocial.cms.schema.queries.site_routes.site_routes_table",
    "rhosocial.cms.schema.queries.site_routes.ux_site_routes_purpose_locale",
    "rhosocial.cms.schema.queries.site_routes.ix_site_routes_locale_route",
)

DROP_QUERIES: tuple[str, ...] = (
    "rhosocial.cms.schema.queries.drop.site_routes_drop",
    "rhosocial.cms.schema.queries.drop.publications_drop",
    "rhosocial.cms.schema.queries.drop.accessibility_acks_drop",
    "rhosocial.cms.schema.queries.drop.copilot_turn_events_drop",
    "rhosocial.cms.schema.queries.drop.copilot_turns_drop",
    "rhosocial.cms.schema.queries.drop.copilot_messages_drop",
    "rhosocial.cms.schema.queries.drop.copilot_sessions_drop",
    "rhosocial.cms.schema.queries.drop.session_events_drop",
    "rhosocial.cms.schema.queries.drop.draft_changes_drop",
    "rhosocial.cms.schema.queries.drop.drafts_drop",
    "rhosocial.cms.schema.queries.drop.editing_sessions_drop",
    "rhosocial.cms.schema.queries.drop.document_tags_drop",
    "rhosocial.cms.schema.queries.drop.tags_drop",
    "rhosocial.cms.schema.queries.drop.suggestions_drop",
    "rhosocial.cms.schema.queries.drop.collection_members_drop",
    "rhosocial.cms.schema.queries.drop.search_embedding_job_drop",
    "rhosocial.cms.schema.queries.drop.search_embedding_drop",
    "rhosocial.cms.schema.queries.drop.document_search_drop",
    "rhosocial.cms.schema.queries.drop.version_blocks_drop",
    "rhosocial.cms.schema.queries.drop.blocks_drop",
    "rhosocial.cms.schema.queries.drop.document_versions_drop",
    "rhosocial.cms.schema.queries.drop.documents_drop",
    "rhosocial.cms.schema.queries.drop.collections_drop",
    # The identity tables were created first, so they are dropped last: a
    # rebuild of the content schema never destroys accounts or issued tokens.
    "rhosocial.cms.schema.queries.identity.local_tokens_drop",
    "rhosocial.cms.schema.queries.identity.password_auths_drop",
    "rhosocial.cms.schema.queries.identity.user_infos_drop",
    "rhosocial.cms.schema.queries.identity.users_drop",
)
