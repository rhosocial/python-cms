# src/rhosocial/cms/schema/document_search.py
"""DDL of ``cms.document_search`` and the PostgreSQL text-search machinery.

The table is a derived projection: one row per immutable version. It used to
be filled by a trigger on ``document_versions``; once blocks are normalized the
trigger cannot assemble a tree, so the projection is written application-side
from the assembled block tree (the version repository does it in the version's
own transaction). The trigger is dropped when the schema is applied. The raw
SQL below builds the search functions the projection statement calls -- the
expression layer cannot express ``regconfig``, ``tsvector`` or the extraction.

The Python mirror of the extraction lives in
:mod:`rhosocial.cms.domain.search`; the two must agree on what each block
contributes. A change to either is an ``extractor_version`` bump, never an
in-place edit of an existing projection row.
"""

from __future__ import annotations

from typing import Any

from rhosocial.activerecord.backend.expression import (
    Column,
    CreateIndexStatement,
    CreateTableStatement,
    RawSQL,
)
from rhosocial.activerecord.backend.expression.objects import Index
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import (
    CustomType,
    IntegerType,
    TextType,
    TimestampTzType,
    UUIDType,
    VarCharType,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from ..tables import (
    DOCUMENT_SEARCH,
    DOCUMENT_VERSIONS,
    DOCUMENTS,
    GIN_DOCUMENT_SEARCH_CJK,
    GIN_DOCUMENT_SEARCH_TSV,
    GIN_DOCUMENTS_TITLE_TRGM,
    GIN_TAGS_NAME_TRGM,
    IX_DOCUMENT_SEARCH_DOCUMENT,
)
from ._ddl import TableDdl


class SearchDdl:
    """The raw SQL of the search projection, as idempotent statements.

    PostgreSQL text search has no node in the expression layer: ``regconfig``
    and ``tsvector`` are extension-ish types, ``websearch_to_tsquery`` is a
    function, and a trigger is not DDL the library models. Each constant is a
    complete statement, ``CREATE OR REPLACE`` or guarded, so running the schema
    twice is safe.
    """

    #: The design's locale -> text-search configuration mapping.
    SEARCH_LANG = r"""
CREATE OR REPLACE FUNCTION "search_lang"(locale text) RETURNS regconfig
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
__SET_PATH__AS $$
    SELECT (CASE lower(split_part($1, '-', 1))
                WHEN 'en' THEN 'english'
                WHEN 'fr' THEN 'french'
                WHEN 'es' THEN 'spanish'
                WHEN 'ru' THEN 'russian'
                WHEN 'ar' THEN 'arabic'
                ELSE 'simple'
            END)::regconfig
$$
"""

    #: Character bigrams of Han/Kana/Hangul runs, under the ``simple`` config.
    SEARCH_CJK = r"""
CREATE OR REPLACE FUNCTION "search_cjk"(text) RETURNS tsvector
LANGUAGE sql IMMUTABLE PARALLEL SAFE
__SET_PATH__AS $$
    WITH runs AS (
        SELECT m[1] AS run
          FROM regexp_matches($1, '[一-鿿぀-ヿ가-힣]+', 'g') AS m
    ), grams AS (
        SELECT substr(run, i, 2) AS gram
          FROM runs, generate_series(1, greatest(length(run) - 1, 1)) AS g(i)
         WHERE length(run) >= 2
    )
    SELECT coalesce(to_tsvector('simple', string_agg(gram, ' ')), ''::tsvector) FROM grams
$$
"""

    #: The same bigrams as an ANDed query, so a two-character word can match.
    SEARCH_CJK_QUERY = r"""
CREATE OR REPLACE FUNCTION "search_cjk_query"(text) RETURNS tsquery
LANGUAGE sql IMMUTABLE PARALLEL SAFE
__SET_PATH__AS $$
    SELECT coalesce(plainto_tsquery('simple', (
        SELECT string_agg(substr(run, i, 2), ' ')
          FROM (SELECT m[1] AS run
                  FROM regexp_matches($1, '[一-鿿぀-ヿ가-힣]+', 'g') AS m) AS r,
               generate_series(1, greatest(length(run) - 1, 1)) AS g(i)
         WHERE length(run) >= 2
    )), ''::tsquery)
$$
"""

    #: The block-tree extraction, mirroring domain.search.SearchTextProjector.
    SEARCH_TEXT = r"""
CREATE OR REPLACE FUNCTION "search_text"(blocks jsonb) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE
__SET_PATH__AS $$
WITH RECURSIVE block_tree AS (
    SELECT ARRAY[e.ord]::int[] AS path, e.value AS blk
      FROM jsonb_array_elements(coalesce(blocks, '[]'::jsonb)) WITH ORDINALITY AS e(value, ord)
    UNION ALL
    SELECT b.path || ARRAY[e.ord]::int[], e.value
      FROM block_tree b
      CROSS JOIN LATERAL jsonb_array_elements(b.blk -> 'blocks') WITH ORDINALITY AS e(value, ord)
     WHERE jsonb_typeof(b.blk -> 'blocks') = 'array'
), nodes AS (
    SELECT b.path, a.part, ARRAY[e.ord]::int[] AS node_path, e.value AS node
      FROM block_tree b
      CROSS JOIN LATERAL (VALUES (0, b.blk -> 'content'),
                                (1, b.blk -> 'title'),
                                (2, b.blk -> 'body')) AS a(part, nodes)
      CROSS JOIN LATERAL jsonb_array_elements(a.nodes) WITH ORDINALITY AS e(value, ord)
     WHERE jsonb_typeof(a.nodes) = 'array'
    UNION ALL
    SELECT n.path, n.part, n.node_path || ARRAY[e.ord]::int[], e.value
      FROM nodes n
      CROSS JOIN LATERAL jsonb_array_elements(n.node -> 'children') WITH ORDINALITY AS e(value, ord)
     WHERE jsonb_typeof(n.node -> 'children') = 'array'
), node_text AS (
    SELECT path, part, node_path,
           CASE node ->> 'kind'
               WHEN 'text' THEN node ->> 'text'
               WHEN 'code' THEN node ->> 'text'
               WHEN 'math' THEN node ->> 'source'
           END AS text
      FROM nodes
), ast_agg AS (
    SELECT path, part, string_agg(text, ' ' ORDER BY node_path) AS ast_text
      FROM node_text
     WHERE text IS NOT NULL AND text <> ''
     GROUP BY path, part
), scalar_fields AS (
    SELECT b.path,
           CASE b.blk ->> 'type'
               WHEN 'list' THEN
                   coalesce(jsonb_path_query_array(b.blk, '$.items[*]'), '[]'::jsonb)
               WHEN 'table' THEN
                   coalesce(jsonb_path_query_array(b.blk, '$.header[*]'), '[]'::jsonb)
                || coalesce(jsonb_path_query_array(b.blk, '$.rows[*][*]'), '[]'::jsonb)
               WHEN 'image' THEN
                   coalesce(jsonb_path_query_array(b.blk, '$.alt'), '[]'::jsonb)
                || coalesce(jsonb_path_query_array(b.blk, '$.caption'), '[]'::jsonb)
               WHEN 'embed' THEN
                   coalesce(jsonb_path_query_array(b.blk, '$.title'), '[]'::jsonb)
               WHEN 'audio' THEN
                   coalesce(jsonb_path_query_array(b.blk, '$.title'), '[]'::jsonb)
                || coalesce(jsonb_path_query_array(b.blk, '$.transcript'), '[]'::jsonb)
               WHEN 'video' THEN
                   coalesce(jsonb_path_query_array(b.blk, '$.title'), '[]'::jsonb)
               WHEN 'file' THEN
                   coalesce(jsonb_path_query_array(b.blk, '$.display_name'), '[]'::jsonb)
                || coalesce(jsonb_path_query_array(b.blk, '$.description'), '[]'::jsonb)
               WHEN 'document' THEN
                   coalesce(jsonb_path_query_array(b.blk, '$.display_name'), '[]'::jsonb)
                || coalesce(jsonb_path_query_array(b.blk, '$.description'), '[]'::jsonb)
               WHEN 'chemistry' THEN
                   coalesce(jsonb_path_query_array(b.blk, '$.alt'), '[]'::jsonb)
                || coalesce(jsonb_path_query_array(b.blk, '$.caption'), '[]'::jsonb)
                || coalesce(jsonb_path_query_array(b.blk, '$.compound_name'), '[]'::jsonb)
                || coalesce(jsonb_path_query_array(b.blk, '$.source'), '[]'::jsonb)
                || coalesce(jsonb_path_query_array(b.blk, '$.conditions'), '[]'::jsonb)
               WHEN 'card' THEN
                   coalesce(jsonb_path_query_array(b.blk, '$.eyebrow'), '[]'::jsonb)
                || coalesce(jsonb_path_query_array(b.blk, '$.link_label'), '[]'::jsonb)
               ELSE '[]'::jsonb
           END
        || CASE WHEN jsonb_typeof(b.blk -> 'text') = 'string'
                THEN jsonb_build_array(b.blk -> 'text')
                ELSE '[]'::jsonb
           END AS values
      FROM block_tree b
), scalar_agg AS (
    SELECT path, string_agg(t.value, ' ' ORDER BY t.ord) AS scalar_text
      FROM scalar_fields
      CROSS JOIN LATERAL jsonb_array_elements_text(values) WITH ORDINALITY AS t(value, ord)
     GROUP BY path
), block_text AS (
    SELECT b.path,
           nullif(btrim(concat_ws(E'\n',
               (SELECT s.scalar_text FROM scalar_agg s WHERE s.path = b.path),
               (SELECT a.ast_text FROM ast_agg a WHERE a.path = b.path AND a.part = 0),
               (SELECT a.ast_text FROM ast_agg a WHERE a.path = b.path AND a.part = 1),
               (SELECT a.ast_text FROM ast_agg a WHERE a.path = b.path AND a.part = 2)
           )), '') AS block_text
      FROM block_tree b
)
SELECT coalesce(string_agg(block_text, E'\n\n' ORDER BY path), '') FROM block_text
$$
"""

    #: Removes the pre-normalization trigger from a database that still has it.
    TRIGGER_DROP = r"""
DROP TRIGGER IF EXISTS "document_versions_project_search" ON "document_versions"
"""

    #: Optional trigram indexes: only when the operator installed pg_trgm.
    TRIGRAM_INDEXES = r"""
DO $do$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm') THEN
        CREATE INDEX IF NOT EXISTS "gin_documents_title_trgm"
            ON "documents" USING gin (lower("title") gin_trgm_ops);
        CREATE INDEX IF NOT EXISTS "gin_tags_name_trgm"
            ON "tags" USING gin (lower("name") gin_trgm_ops);
    END IF;
END
$do$
"""

    #: The one-statement backfill of existing versions; run once after the DDL,
    #: never as part of schema creation. Duplicates are no-ops.
    BACKFILL = r"""
INSERT INTO "document_search"
    ("version_id", "document_id", "locale", "lang", "title", "body",
     "tsv", "tsv_cjk", "block_count", "extractor_version")
SELECT v."id", v."document_id", d."locale", "search_lang"(d."locale"),
       v."title", t.body,
       setweight(to_tsvector("search_lang"(d."locale"), v."title"), 'A')
    || setweight(to_tsvector("search_lang"(d."locale"), coalesce(v."summary", '')), 'B')
    || setweight(to_tsvector("search_lang"(d."locale"), t.body), 'C'),
       nullif("search_cjk"(t.body), ''::tsvector),
       coalesce(jsonb_array_length(v."blocks"), 0), 1
  FROM "document_versions" v
  JOIN "documents" d ON d."id" = v."document_id"
  CROSS JOIN LATERAL (SELECT "search_text"(v."blocks") AS body) t
ON CONFLICT ("version_id") DO NOTHING
"""

    #: Where a function definition receives its own ``search_path``.
    SET_PATH = "__SET_PATH__"

    @classmethod
    def search_path_clause(cls, schema: str | None) -> str:
        """The function-level ``search_path`` of a generated function.

        The backend no longer sets a session ``search_path``: object references
        in generated SQL are qualified with the effective schema. A function
        body is raw SQL, so it names the deployment schema itself -- a schema
        the caller may not have on its path. ``public`` stays second for the
        extension operators (``gin_trgm_ops`` and friends) an operator installs
        there. With no configured schema the clause is absent and PostgreSQL's
        own resolution applies, exactly like unqualified generated SQL.
        """
        if schema is None:
            return ""
        quoted = '"' + schema.replace('"', '""') + '"'
        return f"SET search_path = {quoted}, public\n"

    @classmethod
    def statement_text(cls, template: str, schema: str | None = None) -> str:
        """One raw statement, with its function-level ``search_path`` applied."""
        return template.replace(cls.SET_PATH, cls.search_path_clause(schema)).strip()

    @classmethod
    def statements(
        cls,
        schema: str | None = None,
    ) -> tuple[tuple[str, tuple[Any, ...]], ...]:
        """Every raw statement in creation order: functions, trigger, indexes."""
        return tuple((cls.statement_text(sql, schema), ()) for sql in cls.ordered())

    @classmethod
    def ordered(cls) -> tuple[str, ...]:
        """The statements in the order their dependencies require.

        The trigger drop is kept so applying the schema to a database from
        before the normalized blocks removes the old projection trigger.
        """
        return (
            cls.SEARCH_LANG,
            cls.SEARCH_CJK,
            cls.SEARCH_CJK_QUERY,
            cls.SEARCH_TEXT,
            cls.TRIGGER_DROP,
            cls.TRIGRAM_INDEXES,
        )


class DocumentSearchTable(TableDdl):
    """The ``cms.document_search`` projection table and its indexes."""

    NAME = DOCUMENT_SEARCH

    #: Bumped whenever the extraction changes; rows below it are re-derived.
    EXTRACTOR_VERSION = 1

    @classmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        return cls.table_statement(
            dialect,
            [
                cls.column(
                    dialect,
                    "version_id",
                    UUIDType(dialect),
                    primary_key=True,
                    references=(DOCUMENT_VERSIONS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(
                    dialect,
                    "document_id",
                    UUIDType(dialect),
                    not_null=True,
                    references=(DOCUMENTS, "id"),
                    on_delete=ReferentialAction.CASCADE,
                ),
                cls.column(dialect, "locale", VarCharType(dialect, 35), not_null=True),
                cls.column(dialect, "lang", CustomType(dialect, raw="regconfig"), not_null=True),
                cls.column(dialect, "title", TextType(dialect), not_null=True),
                cls.column(dialect, "body", TextType(dialect), not_null=True),
                cls.column(dialect, "tsv", CustomType(dialect, raw="tsvector"), not_null=True),
                cls.column(dialect, "tsv_cjk", CustomType(dialect, raw="tsvector")),
                cls.column(
                    dialect,
                    "block_count",
                    IntegerType(dialect),
                    not_null=True,
                    default=0,
                    check=cls.at_least(dialect, "block_count", 0),
                ),
                cls.column(
                    dialect,
                    "extractor_version",
                    IntegerType(dialect),
                    not_null=True,
                    check=cls.at_least(dialect, "extractor_version", 1),
                ),
                cls.column(
                    dialect,
                    "created_at",
                    TimestampTzType(dialect),
                    not_null=True,
                    default=RawSQL(dialect, "now()"),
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
            cls.ix_document_search_document(dialect),
            cls.gin_document_search_tsv(dialect),
            cls.gin_document_search_cjk(dialect),
        )

    @classmethod
    def ix_document_search_document(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``ix_document_search_document`` index."""
        return cls.index(dialect, IX_DOCUMENT_SEARCH_DOCUMENT, cls.NAME, ["document_id"])

    @classmethod
    def gin_document_search_tsv(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``gin_document_search_tsv`` index."""
        return CreateIndexStatement(
            dialect,
            index=Index(dialect, GIN_DOCUMENT_SEARCH_TSV),
            table=cls.table(dialect, cls.NAME),
            columns=["tsv"],
            if_not_exists=True,
            index_type="GIN",
        )

    @classmethod
    def gin_document_search_cjk(cls, dialect: PostgresDialect) -> CreateIndexStatement:
        """The ``gin_document_search_cjk`` index."""
        return CreateIndexStatement(
            dialect,
            index=Index(dialect, GIN_DOCUMENT_SEARCH_CJK),
            table=cls.table(dialect, cls.NAME),
            columns=["tsv_cjk"],
            if_not_exists=True,
            index_type="GIN",
            where=Column(dialect, "tsv_cjk").is_not_null(),
        )

    @classmethod
    def trigram_index_names(cls) -> tuple[str, ...]:
        """The index names :attr:`SearchDdl.TRIGRAM_INDEXES` may create."""
        return (GIN_DOCUMENTS_TITLE_TRGM, GIN_TAGS_NAME_TRGM)
