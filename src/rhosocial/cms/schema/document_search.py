# src/rhosocial/cms/schema/document_search.py
"""DDL of ``cms.document_search`` and the PostgreSQL text-search machinery.

The table is a derived projection: one row per immutable version. It used to
be filled by a trigger on ``document_versions``; once blocks are normalized the
trigger cannot assemble a tree, so the projection is written application-side
from the assembled block tree (the version repository does it in the version's
own transaction). The trigger is dropped when the schema is applied.

The search functions the projection statement calls are typed ``CREATE
FUNCTION`` nodes: volatility, null-input behaviour, parallel safety and their
own ``search_path`` are node fields, because ``regconfig``, ``tsvector`` and the
extraction live in the body -- and a function body is text by definition. The
fuzzy-match indexes are typed too: the extension statement followed by
two GIN index statements, replacing one guarded anonymous block.

The Python mirror of the extraction lives in
:mod:`rhosocial.cms.domain.search`; the two must agree on what each block
contributes. A change to either is an ``extractor_version`` bump, never an
in-place edit of an existing projection row.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import (
    Column,
    CreateIndexStatement,
    CreateTableStatement,
)
from rhosocial.activerecord.backend.expression.functions import FunctionCall
from rhosocial.activerecord.backend.expression.objects import Index, Table, Trigger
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
from rhosocial.activerecord.backend.impl.postgres.expression.statements.ddl import (
    PostgresCreateExtensionStatement,
    PostgresCreateFunctionDdlStatement,
    PostgresCreateIndexExpression,
    PostgresDropTriggerStatement,
    PostgresFunctionNullInput,
    PostgresFunctionParallel,
    PostgresFunctionVolatility,
)

from ..domain.search import SEARCH_EXTRACTOR_VERSION
from ..tables import (
    DOCUMENT_SEARCH,
    DOCUMENT_VERSIONS,
    DOCUMENTS,
    GIN_DOCUMENT_SEARCH_TSV,
    GIN_DOCUMENTS_TITLE_TRGM,
    GIN_TAGS_NAME_TRGM,
    IX_DOCUMENT_SEARCH_DOCUMENT,
    PGROONGA_DOCUMENT_SEARCH,
    TAGS,
)
from ._ddl import TableDdl


class SearchDdl:
    """The search machinery as typed PostgreSQL statements.

    Every builder returns one node, so each named query in
    :mod:`rhosocial.cms.schema.queries.document_search` resolves to a typed
    statement the backend renders. Two things stay text on purpose: a function
    body (``AS $$ ... $$`` is text by definition) and the one-shot backfill, a
    DML statement the deployment runs once after provisioning, never part of the
    create plan.
    """

    #: The trigger a database from before normalised blocks may still carry.
    PROJECTION_TRIGGER = "document_versions_project_search"

    #: The fuzzy-matching extension; its indexes are declared right after it.
    TRIGRAM_EXTENSION = "pg_trgm"

    #: The tokenising search extension (PostgreSQL 19 deployment prerequisite).
    PGROONGA_EXTENSION = "pgroonga"

    #: The tokenizer the pgroonga index names; the option value is SQL text and
    #: carries its own quotes, because ``with_options`` renders values verbatim.
    PGROONGA_TOKENIZER = "'TokenBigram'"

    #: The operator class a trigram index puts on its expression.
    TRIGRAM_OPCLASS = "gin_trgm_ops"

    #: The design's locale -> text-search configuration mapping.
    SEARCH_LANG_BODY = r"""
SELECT (CASE lower(split_part($1, '-', 1))
            WHEN 'en' THEN 'english'
            WHEN 'fr' THEN 'french'
            WHEN 'es' THEN 'spanish'
            WHEN 'ru' THEN 'russian'
            WHEN 'ar' THEN 'arabic'
            ELSE 'simple'
        END)::regconfig
"""

    #: Character bigrams of Han/Kana/Hangul runs, under the ``simple`` config.
    SEARCH_CJK_BODY = r"""
WITH runs AS (
    SELECT m[1] AS run
      FROM regexp_matches($1, '[一-鿿぀-ヿ가-힣]+', 'g') AS m
), grams AS (
    SELECT substr(run, i, 2) AS gram
      FROM runs, generate_series(1, greatest(length(run) - 1, 1)) AS g(i)
     WHERE length(run) >= 2
)
SELECT coalesce(to_tsvector('simple', string_agg(gram, ' ')), ''::tsvector) FROM grams
"""

    #: The same bigrams as an ANDed query, so a two-character word can match.
    SEARCH_CJK_QUERY_BODY = r"""
SELECT coalesce(plainto_tsquery('simple', (
    SELECT string_agg(substr(run, i, 2), ' ')
      FROM (SELECT m[1] AS run
              FROM regexp_matches($1, '[一-鿿぀-ヿ가-힣]+', 'g') AS m) AS r,
           generate_series(1, greatest(length(run) - 1, 1)) AS g(i)
     WHERE length(run) >= 2
)), ''::tsquery)
"""

    #: The block-tree extraction, mirroring domain.search.SearchTextProjector.
    SEARCH_TEXT_BODY = r"""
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
"""

    #: The one-statement backfill of existing versions; run once after the DDL,
    #: never as part of schema creation. A version that already has a projection
    #: is skipped by the statement's own predicate, so a re-run is a no-op.
    BACKFILL = r"""
INSERT INTO "document_search"
    ("version_id", "document_id", "locale", "lang", "title", "summary", "body",
     "index_text", "tags", "headings", "diagram", "formula", "chemistry", "code",
     "code_languages", "tsv", "block_count", "extractor_version")
SELECT v."id", v."document_id", d."locale", "search_lang"(d."locale"),
       v."title", coalesce(v."summary", ''), t.body,
       '', '', '', '', '', '', '', '',
       setweight(to_tsvector("search_lang"(d."locale"), v."title"), 'A')
    || setweight(to_tsvector("search_lang"(d."locale"), coalesce(v."summary", '')), 'B')
    || setweight(to_tsvector("search_lang"(d."locale"), t.body), 'C')
    || setweight("search_cjk"(v."title"), 'A')
    || setweight("search_cjk"(coalesce(v."summary", '')), 'B')
    || setweight("search_cjk"(t.body), 'C'),
       coalesce(jsonb_array_length(v."blocks"), 0), 4
  FROM "document_versions" v
  JOIN "documents" d ON d."id" = v."document_id"
  CROSS JOIN LATERAL (SELECT "search_text"(v."blocks") AS body) t
 WHERE NOT EXISTS (
     SELECT 1 FROM "document_search" p WHERE p."version_id" = v."id"
 )
"""

    @classmethod
    def function(
        cls,
        dialect: PostgresDialect,
        name: str,
        args: list[str],
        return_type: str,
        body: str,
        *,
        null_input: PostgresFunctionNullInput | None = None,
        schema: str | None = None,
    ) -> PostgresCreateFunctionDdlStatement:
        """One ``CREATE OR REPLACE`` SQL function with its stated characteristics.

        All four functions are ``IMMUTABLE`` and ``PARALLEL SAFE``: each is a
        pure function of its argument, which is what lets the projection
        statement be planned in parallel and indexed on the result.
        """
        return PostgresCreateFunctionDdlStatement(
            dialect,
            name,
            return_type,
            body.strip(),
            args=args,
            language="sql",
            or_replace=True,
            volatility=PostgresFunctionVolatility.IMMUTABLE,
            null_input=null_input,
            parallel=PostgresFunctionParallel.SAFE,
            search_path=cls.search_path(schema),
        )

    @classmethod
    def search_path(cls, schema: str | None) -> tuple[str, ...] | None:
        """The function-level ``search_path`` of a generated function.

        The backend no longer sets a session ``search_path``: object references
        in generated SQL are qualified with the effective schema. A function
        body is text, so it names the deployment schema itself -- a schema the
        caller may not have on its path. ``public`` stays second for the
        extension operators (``gin_trgm_ops`` and friends) an operator installs
        there. With no configured schema the clause is absent and PostgreSQL's
        own resolution applies, exactly like unqualified generated SQL.
        """
        return None if schema is None else (schema, "public")

    @classmethod
    def search_lang(
        cls,
        dialect: PostgresDialect,
        schema: str | None = None,
    ) -> PostgresCreateFunctionDdlStatement:
        """The ``search_lang(locale)`` text-search configuration function."""
        return cls.function(
            dialect,
            "search_lang",
            ["locale text"],
            "regconfig",
            cls.SEARCH_LANG_BODY,
            null_input=PostgresFunctionNullInput.STRICT,
            schema=schema,
        )

    @classmethod
    def search_cjk(
        cls,
        dialect: PostgresDialect,
        schema: str | None = None,
    ) -> PostgresCreateFunctionDdlStatement:
        """The ``search_cjk(text)`` character-bigram function."""
        return cls.function(
            dialect,
            "search_cjk",
            ["text"],
            "tsvector",
            cls.SEARCH_CJK_BODY,
            schema=schema,
        )

    @classmethod
    def search_cjk_query(
        cls,
        dialect: PostgresDialect,
        schema: str | None = None,
    ) -> PostgresCreateFunctionDdlStatement:
        """The ``search_cjk_query(text)`` bigram query function."""
        return cls.function(
            dialect,
            "search_cjk_query",
            ["text"],
            "tsquery",
            cls.SEARCH_CJK_QUERY_BODY,
            schema=schema,
        )

    @classmethod
    def search_text(
        cls,
        dialect: PostgresDialect,
        schema: str | None = None,
    ) -> PostgresCreateFunctionDdlStatement:
        """The ``search_text(blocks)`` block-tree extraction function."""
        return cls.function(
            dialect,
            "search_text",
            ["blocks jsonb"],
            "text",
            cls.SEARCH_TEXT_BODY,
            schema=schema,
        )

    @classmethod
    def trigger_drop(cls, dialect: PostgresDialect) -> PostgresDropTriggerStatement:
        """Removes the pre-normalization projection trigger, if it exists."""
        return PostgresDropTriggerStatement(
            dialect,
            trigger=Trigger(dialect, cls.PROJECTION_TRIGGER),
            table=Table(dialect, DOCUMENT_VERSIONS),
            if_exists=True,
        )

    @classmethod
    def trigram_extension(
        cls,
        dialect: PostgresDialect,
    ) -> PostgresCreateExtensionStatement:
        """``CREATE EXTENSION IF NOT EXISTS pg_trgm``.

        The extension is trusted (PostgreSQL 13+): ``CREATE ON DATABASE``
        suffices, so the deploying role needs no superuser. Installing it here,
        ahead of the two indexes, replaces the guarded block that used to skip
        the indexes when the extension was absent.
        """
        return PostgresCreateExtensionStatement(dialect, cls.TRIGRAM_EXTENSION)

    @classmethod
    def pgroonga_extension(
        cls,
        dialect: PostgresDialect,
    ) -> PostgresCreateExtensionStatement:
        """``CREATE EXTENSION IF NOT EXISTS pgroonga``.

        Unlike ``pg_trgm`` this extension is not trusted, so the deploying role
        must be able to create extensions (the deployment connects as a
        superuser). The statement sits in the plan immediately before the index
        that needs it, rather than as a hidden prerequisite.
        """
        return PostgresCreateExtensionStatement(dialect, cls.PGROONGA_EXTENSION, schema="public")

    @classmethod
    def trigram_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[PostgresCreateIndexExpression, PostgresCreateIndexExpression]:
        """The fuzzy-match indexes, in declaration order."""
        return cls.gin_documents_title_trgm(dialect), cls.gin_tags_name_trgm(dialect)

    @classmethod
    def gin_documents_title_trgm(
        cls,
        dialect: PostgresDialect,
    ) -> PostgresCreateIndexExpression:
        """The ``lower(documents.title)`` trigram index."""
        return cls.trigram_index(dialect, GIN_DOCUMENTS_TITLE_TRGM, DOCUMENTS, "title")

    @classmethod
    def gin_tags_name_trgm(
        cls,
        dialect: PostgresDialect,
    ) -> PostgresCreateIndexExpression:
        """The ``lower(tags.name)`` trigram index."""
        return cls.trigram_index(dialect, GIN_TAGS_NAME_TRGM, TAGS, "name")

    @classmethod
    def trigram_index(
        cls,
        dialect: PostgresDialect,
        name: str,
        table: str,
        column: str,
    ) -> PostgresCreateIndexExpression:
        """One ``CREATE INDEX IF NOT EXISTS`` over ``lower(<column>)``.

        The key is the function call itself, so the operator class is bound to
        it by node identity: PostgreSQL's functional-index grammar needs the
        expression parenthesized before its operator class.
        """
        lowered = FunctionCall(dialect, "lower", Column(dialect, column))
        return PostgresCreateIndexExpression(
            dialect,
            index=Index(dialect, name),
            table=Table(dialect, table),
            columns=[lowered],
            if_not_exists=True,
            index_type="GIN",
            expression_opclasses=[(lowered, cls.TRIGRAM_OPCLASS)],
        )


class DocumentSearchTable(TableDdl):
    """The ``cms.document_search`` projection table and its indexes."""

    NAME = DOCUMENT_SEARCH

    #: Bumped whenever the extraction changes; rows below it are re-derived.
    EXTRACTOR_VERSION = SEARCH_EXTRACTOR_VERSION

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
                cls.column(dialect, "summary", TextType(dialect), not_null=True),
                cls.column(dialect, "body", TextType(dialect), not_null=True),
                cls.column(dialect, "index_text", TextType(dialect), not_null=True),
                cls.column(dialect, "tags", TextType(dialect), not_null=True),
                cls.column(dialect, "headings", TextType(dialect), not_null=True),
                cls.column(dialect, "diagram", TextType(dialect), not_null=True),
                cls.column(dialect, "formula", TextType(dialect), not_null=True),
                cls.column(dialect, "chemistry", TextType(dialect), not_null=True),
                cls.column(dialect, "code", TextType(dialect), not_null=True),
                cls.column(dialect, "code_languages", TextType(dialect), not_null=True),
                cls.column(dialect, "tsv", CustomType(dialect, raw="tsvector"), not_null=True),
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
                    default=FunctionCall(dialect, "now"),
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
            cls.pgroonga_document_search(dialect),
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
    def pgroonga_document_search(
        cls,
        dialect: PostgresDialect,
    ) -> PostgresCreateIndexExpression:
        """The ``pgroonga_document_search`` tokenising index.

        One index over the fields the reader ranks. ``index_text`` carries the
        field weights as repeated runs and is what the general query matches,
        so one condition over it is one scored index scan; the typed columns
        after it carry the technical text for scoped conditions. ``TokenBigram``
        is the tokenizer that gives Han/Kana/Hangul a word boundary, which no
        built-in PostgreSQL configuration has.
        """
        return PostgresCreateIndexExpression(
            dialect,
            index=Index(dialect, PGROONGA_DOCUMENT_SEARCH),
            table=cls.table(dialect, cls.NAME),
            columns=[
                "index_text",
                "title",
                "tags",
                "headings",
                "diagram",
                "summary",
                "body",
                "formula",
                "chemistry",
                "code",
            ],
            if_not_exists=True,
            index_type=SearchDdl.PGROONGA_EXTENSION,
            with_options={"tokenizer": SearchDdl.PGROONGA_TOKENIZER},
        )

    @classmethod
    def trigram_index_names(cls) -> tuple[str, ...]:
        """The index names :class:`SearchDdl` declares when pg_trgm is present."""
        return (GIN_DOCUMENTS_TITLE_TRGM, GIN_TAGS_NAME_TRGM)
