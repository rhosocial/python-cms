# Search

- Date: 2026-12-22
- Status: design draft; every measurement below was taken from the live deployment
- Scope: lexical, fuzzy/autocomplete, vector, hybrid, two-stage re-ranking, and
  natural-language assisted search across four surfaces (MCP, Web console, REST,
  reading page).
- Related: `knowledge-platform.md` §8 (检索与知识服务), `tags.md` §3 (tag prefix
  and trigram), `content-anchor.md` (citation URIs), `i18n.md` (six languages,
  RTL), project `AGENTS.md` (rules 1, 2, 5, 9, 10, 12, 13).
- Measurement environment: PostgreSQL **19.0** (`postgres-exts-19.private-test.invalid`, database
  `test_db`, schema `cms`), queried through the running `cms` container with
  `rhosocial.activerecord.backend.impl.postgres query`. Diagnostic statements are
  kept as `deploy/local-stack/diag_search_*.sql`. The database was left exactly as
  found (extensions installed for the probe were dropped again; verified: only
  `plpgsql` remains).

## 0. Decisions this document proposes

| # | Decision |
|---|---|
| D1 | Lexical search is a **PostgreSQL `tsvector` column** on a derived projection table `document_search`, one row per immutable version, filled by a trigger. No `tsvector` on `document_versions` itself (rule 2: that table is append-only). |
| D2 | The `regconfig` is chosen **per document locale** (`en`→`english`, `fr`→`french`, `es`→`spanish`, `ru`→`russian`, `ar`→`arabic`, everything else→`simple`). |
| D3 | Chinese gets a **character-bigram `tsvector`** (`tsv_cjk`), because the server has no CJK parser and clause-level tokens make word search impossible (measured, §1.5). |
| D4 | Trigram (`pg_trgm`) is used for **title/tag autocomplete and fuzzy matching**, not for body retrieval; CJK containment falls back to bigrams, not `%`. |
| D5 | Vector search is **optional**: an `search_embedding` table keyed by (document, version, block, part, model, dims), cosine HNSW, and an injected provider port. The schema stores the model identity per row, never as a column tag. |
| D6 | Ranking is **reciprocal rank fusion (RRF)** of lexical and vector ranks plus a bounded recency factor; the envelope carries the raw signals. |
| D7 | Two-stage retrieval (coarse recall + re-rank) is adopted **only for the natural-language path** (MCP and console), off by default, with a typed `ReRanker` port and a deterministic fused fallback. |
| D8 | Natural-language search is a **CMS capability** behind `search.query`, bound to **MCP** and consumed by the **Web console**; no REST route carries it, and the reading page / article copilot is untouched. |
| D9 | `python-nlq` is **never the executor** of CMS search: its unit is a database connection and its answer is raw rows, so using it against `cms` would bypass audience and scope rules. CMS takes only its *discipline* (typed plan over an allow-list, deterministic clarify) and may consume a **planner** and an optional **re-ranker** behind injectable ports once those contracts exist upstream (§9). |
| D10 | The model never emits SQL, never picks a tool and never decides permissions; it fills a typed filter object or writes prose with mandated citations. |
| D11 | Every fallback is explicit in the envelope (`mode_effective`, `degraded`); absence of `pg_trgm`/`vector` degrades, never fails the request. |
| D12 | DDL lives in `schema/search.py` and stays unqualified; the deployment's `search_path` supplies `cms`. `pg_trgm` is trusted and installed by the plan's own statement; only the untrusted `vector` stays an operator step, not a CMS setting. |
| D13 | The surfaces are fixed: **MCP** carries structured + natural language + answers; the **Web console** consumes the same service in-process; **REST** carries none of it this phase; the **reading page** and the article copilot are untouched. |
| D14 | Filter compilation, retrieval, fusion, the visibility predicate and the citation envelope are **one implementation** in CMS; only presentation differs per surface. |

## 1. What the server actually offers (measured)

### 1.1 Server and role

| Fact | Value |
|---|---|
| Version | `PostgreSQL 19.0 (Debian 19.0-2.pgdg13+1) on aarch64-unknown-linux-gnu` |
| Database / schema | `test_db`, `cms` |
| Connection role | `root` — `rolsuper=true`, `rolbypassrls=true`, `rolcreatedb`, `rolcreaterole`; **the only login role** |
| Database ACL | `datacl` is NULL (owner `root`); no non-owner role exists to test against |
| CLI session `search_path` | `"$user", public` |
| Application `search_path` | `cms` (`container.py:148`, `storage.py:90` set `search_path=database.schema`) |
| Installed before the probe | `plpgsql 1.0` only |

The app currently connects as a **superuser**. That is convenient (it can install
extensions) and is a finding to fix, not a capability to rely on: see §1.6.

### 1.2 Extensions offered vs installed

`pg_available_extensions` lists 66 entries. The relevant ones (default version,
installed at the time of the survey, and `trusted` from
`pg_available_extension_versions`):

| Extension | Default version | Installed | Trusted | Gives |
|---|---|---|---|---|
| `vector` (pgvector) | **1.0.0** | no | **false** | `vector`/`halfvec`/`sparsevec`/`bit` types, `<->` `<=>` `<#>` `<+>` operators, `hnsw` and `ivfflat` index AMs |
| `pg_trgm` | 1.6 | no | **true** | trigram similarity (`%`, `similarity`, `word_similarity`, `show_trgm`) and GIN/GiST `gin_trgm_ops` |
| `unaccent` | 1.1 | no | true | accent folding (`unaccent()` dictionary) |
| `btree_gin` / `btree_gist` | 1.4 / 1.9 | no | true | composite GIN/GiST over scalar types (not needed here) |
| `fuzzystrmatch` | 1.2 | no | true | `levenshtein`, `soundex`, `metaphone` |
| `citext`, `cube`, `hstore`, `ltree`, `isn` | 1.8, 1.5, 1.8, — | no | true | unrelated/optional |
| `pg_cron` | 1.6 | no | false | job scheduler; must live in `pg_catalog`, needs `shared_preload_libraries` |
| `pg_partman` | 5.5.1 | no | false | partition maintenance (candidate for pruning old projections) |
| `pg_stat_statements`, `pgaudit`, `hypopg`, `bloom`, `pg_repack` | — | no | — | operations, not search |

**Absent** (searched by name and confirmed missing from `pg_available_extensions`):
`zhparser`, `pg_bigm`, `rum`, `pgroonga`, `pg_search`, `ts_parser_cjk`, and any
Japanese/Korean tokeniser. There is no CJK text-search extension available on this
server at all, so a CJK design that needs one cannot ship here.

### 1.3 Installability (measured, throwaway schema `diag_search`)

| Statement | Result |
|---|---|
| `CREATE SCHEMA diag_search` | ok |
| `CREATE EXTENSION IF NOT EXISTS pg_trgm SCHEMA diag_search` | ok, `extversion 1.6`, `extrelocatable=true` |
| `CREATE EXTENSION IF NOT EXISTS vector SCHEMA diag_search` | ok, `extversion 1.0.0`, `extrelocatable=true` |
| `DROP EXTENSION vector` / `DROP EXTENSION pg_trgm` / `DROP SCHEMA CASCADE` | ok; only `plpgsql` remains |

What can be enabled **without superuser**: `pg_trgm`, `unaccent`, `btree_gin`,
`btree_gist`, `fuzzystrmatch`, `citext`, `cube` are `trusted=true`, so any role
holding `CREATE` on the database may install them (PostgreSQL's trusted-extension
rule). `vector` is **`trusted=false`**: it needs a superuser (or a DBA pre-install).
This deployment has no non-superuser role and no `CREATE ON DATABASE` grant, so
nothing here proves the non-superuser path; it is a documented property of
`pg_available_extension_versions`, not a measurement of a grant we do not have.

### 1.4 What each extension gives (measured)

**pgvector 1.0.0** — index access methods and operator classes from `pg_am` /
`pg_opclass`:

| AM | Opclasses (14 / 7) | Indexed types |
|---|---|---|
| `hnsw` | l1, l2, ip, cosine × {`vector`, `halfvec`, `sparsevec`} + `bit` hamming/jaccard | vector, halfvec, sparsevec, bit |
| `ivfflat` | l2, ip, cosine × {`vector`, `halfvec`, `bit`} | vector, halfvec, bit |

Distance operators exist (`<->`, `<=>`, `<#>`, `<+>`, `<%>`), but they live in
the **extension's schema**, and operator resolution requires that schema in
`search_path`. Measured consequence: an index built in `diag_search` could not be
queried as `emb <=> $1` from a session whose `search_path` excluded it —

> `operator does not exist` … `DETAIL: An operator of that name exists, but it is not
> in the search_path.`

and the query worked as `emb OPERATOR(diag_search.<=>) $1`. Practical rule: install
`vector` **into `cms`** (or add its schema to `search_path`), otherwise every distance
expression needs `OPERATOR(...)`.

Two further measurements that shape the schema:

- `ORDER BY emb <=> $1 LIMIT 5` on a `vector(8)` column with an HNSW index →
  `Index Scan using …_hnsw`. HNSW works, and HNSW build cost was **5.8 s for
  20,000 × 8-dim vectors**.
- An index on a **dimension-less** `vector` column is refused, partial predicate
  or not: `InvalidParameterValue: column does not have dimensions`. An index on a
  cast expression, `((emb::vector(4)) vector_cosine_ops) WHERE model='model-a'`,
  was accepted — but on a 400-row table the planner still chose `Seq Scan + Sort`,
  so plan use of that variant is **unverified**. This is why §5.2 defaults to
  dimensioned columns.

**pg_trgm 1.6** — probe table of 20,000 rows (~110 chars each):

| Query | Plan |
|---|---|
| `doc LIKE '%画廊%'` (2 chars) | **Seq Scan** (no trigrams in a 2-char pattern) |
| `doc LIKE '%中文画%'` (3 chars) | **Bitmap Index Scan** on the GIN trgm index |
| `to_tsvector('simple', doc) @@ plainto_tsquery('simple','中文画')` (expression GIN) | Bitmap Index Scan, **but zero rows**: the query is one 3-char lexeme while the text lexemes are whole clauses |

Trigram *similarity* on short CJK strings is unusable as a filter (threshold
`pg_trgm.similarity_threshold` is 0.3 by default):

| Query | Text | `similarity` | `word_similarity` | passes `%` |
|---|---|---|---|---|
| `画廊` (2) | `中文段落：画廊从这里继续` | 0.143 | 0.667 | no |
| `画` (1) | same | 0.071 | 0.500 | no |
| `中文画` (3) | same | 0.133 | 0.500 | no |
| `画廊从这里继续` | same | 0.615 | 1.000 | yes |
| `multilingual galery` (typo) | `The Multilingual Gallery` | 0.731 | 0.864 | yes |
| `gallery` | same | 0.320 | 1.000 | yes |
| `المعرض` | `معرض متعدد اللغات` | 0.263 | 0.429 | no |
| `галерея` | `Многоязычная галерея` | 0.381 | 1.000 | yes |

Two lessons: short Arabic words also fall below `%`, so short-script fuzzy matching
must use `word_similarity` (`<%`) or `ILIKE`; and short CJK **cannot** be served by
trigrams at all.

### 1.5 Text search configurations and tokenisation (measured)

`pg_ts_config` in `pg_catalog` has 31 configurations; all six UN languages have a
stemmed one:

| Locale in `cms` | Config | Stem dictionary (word tokens) | Measured lexemes |
|---|---|---|---|
| `en` | `english` | `english_stem` | `gallery` → `galleri`; 5 lexemes for the sample sentence |
| `fr` | `french` | `french_stem` | `galerie` → `galer`; 7 lexemes |
| `es` | `spanish` | `spanish_stem` (lower token types) | `galería` → `gal`; 6 lexemes |
| `ru` | `russian` | `russian_stem` | `галерея` → `галере`; 5 lexemes |
| `ar` | `arabic` | `arabic_stem` | `العربية` → `عرب`, `يبدأ` → `يبدء`; 11 lexemes |
| `zh-CN` | **no `chinese` config** → `simple` | `simple` | see below |

The `russian` and `hindi` configurations map their first three token types to
`english_stem` (so a Latin word inside a Russian document is English-stemmed), which
is why the "stem dictionary" column names the word-type dictionary, not the first
entry of the mapping. `spanish` maps the lower token types to `simple` and words to
`spanish_stem`.

**The CJK finding.** With the default parser, Han text is split on punctuation only:

| Input | Config | Lexemes |
|---|---|---|
| `中文混排：这是用于双向文本测试的段落。` | `simple` | 2 — `中文混排` (4 chars), `这是用于双向文本测试的段落` (13 chars) |
| same | `english` | 2 — identical (no CJK stemming either way) |
| `中文混排这是用于双向文本测试的段落` (no punctuation) | `simple` | **1** — a 17-character lexeme |
| `中文列表项和 English list item 混排` | `simple` | 5 — `中文列表项和`, `english`, `item`, `list`, `混排` |

So a search for `画廊` cannot match a document containing `画廊从这里继续`: the
stored lexeme is the whole clause, and `ts_rank_cd` returns **0.0** for the short
query (measured on the real zh gallery article, §3.4). Trigram containment
(`LIKE`) works from 3 characters and bigram tokens work from 2; plain lexical
works only for the whole clause.

### 1.6 Function volatility (measured from `pg_proc`)

| Function signature | Volatility | Consequence |
|---|---|---|
| `to_tsvector(text)` | `s` (stable — reads `default_text_search_config`) | **not indexable**; never call this form on an indexed path |
| `to_tsvector(regconfig, text)` | `i` | indexable / generated column |
| `to_tsvector(regconfig, jsonb)` | `i` | indexes every string in a jsonb document |
| `jsonb_path_query_array(jsonb, jsonpath)` | `i` | usable in an expression index |
| `ts_headline(regconfig, text, tsquery[, text])` | `i` | snippet generation is safe inside a query |
| `ts_rank_cd(tsvector, tsquery[, int])` | `i` | ranking inside a query |

### 1.7 What CI can rely on

| Capability | CI requirement |
|---|---|
| `tsvector`/`tsquery`/`ts_headline`/`ts_rank_cd`, all six `regconfig`s | core PostgreSQL, always |
| `pg_trgm` | the plan's `pg_trgm_extension` statement installs it (`CREATE EXTENSION IF NOT EXISTS pg_trgm`, **trusted**, needs only `CREATE ON DATABASE`); a CI bootstrap may install it earlier. Tests must skip trigram assertions when `to_regprocedure('similarity(text,text)') IS NULL` |
| `vector` | not in a stock `postgres` image; the CI image must add pgvector, and installation needs superuser. Tests skip when `SELECT extversion FROM pg_extension WHERE extname='vector'` is empty |
| CJK tokeniser | never; the design must not depend on one |
| Data | tests build their own corpus; no assertion reads the deployment rows |

## 2. Content shape and the measured text extraction

### 2.1 Tables

`cms.documents` (one row per locale variant) carries `slug`, `locale`,
`translation_group`, `title` (varchar 500), `summary` (text), `status`
(`draft|review|published`), `tags` (jsonb, `[]` today), `collection_id`,
`metadata` (jsonb), `metadata_schema_version`, `visibility` (jsonb policy:
`audience`, `subjects`, `expires_at`), `head_version_id` (plain UUID, no FK),
`revision`, `created_by/updated_by`, `created_at/updated_at`, `deleted_at`.

`cms.document_versions` (append-only) carries `document_id`, `version_no`,
`title`, `summary`, `blocks` (jsonb, not null), `block_schema_version`,
`note`, `source`, `base_version_id`, `suggestion_id`, `created_by`,
`created_at`; unique `(document_id, version_no)`.

Measured population today: **14 documents, 46 versions**, of which one has
`blocks = []`. Two versions are `block_schema_version = 1` (legacy `text` strings),
44 are version 2 (inline AST under `content`). Eighteen of the nineteen block
types occur (no `video`).

`documents.title/summary/tags` are copied from the domain value on every head
change (`repositories/documents.py::_apply_head_change`), so the head version plus
document filters is exactly "current content"; nothing else needs re-indexing when
a head advances.

### 2.2 The projection rule per block type

The domain already defines the readable projection (`Block.plain_text`,
`TextBlock.plain_text`, `GroupBlock.linearize`). Search must index the same text:

| Block | Searchable text |
|---|---|
| `paragraph`, `heading`, `quote`, `code`, `markdown`, `latex`, `mermaid` | the inline AST: `text` nodes, inline `code`, `math.source`; `strong`/`emphasis`/`link` contribute their children |
| `list` | each item string |
| `table` | every header cell and every body cell |
| `image` | `alt`, `caption` |
| `embed` | `title` |
| `audio` | `title`, `transcript` |
| `video` | `title` (captions are a label, not prose) |
| `file`, `document` (PDF) | `display_name`, `description` |
| `chemistry` | `compound_name`, `source`, `conditions`, `caption`, `alt` |
| `card` | `eyebrow`, title AST, body AST, `link_label` |
| `group` | its children (recursive; depth ≤ 4, ≤ 500 blocks) |
| `divider` | nothing |

Not indexed on purpose: block ids, `name` (an alias), `meta` (`x-` namespaces),
`media_id`, `mime_type`, `url`, `page_count`, `duration`, `notation`/`kind`
tokens, `table` `column_align`/`emphasis_rows`. They are identifiers or
presentation, and indexing them adds noise (`paragraph`, `text`, `false`, UUID
tokens) that both dilutes ranking and invites odd matches.

### 2.3 The extraction query that ran (and its result)

Kept as `deploy/local-stack/diag_search_extract.sql`; it ran against the live
`cms` data in 0.145 s and returned six gallery rows. It walks the block tree
recursively (`group` is the only container), walks each inline AST recursively
(`content`, card `title`, card `body`), and gathers the plain-string fields per
block with explicit jsonpath.

```sql
WITH RECURSIVE blocks AS (
    SELECT d.id                AS document_id,
           d.slug              AS slug,
           d.locale            AS locale,
           v.id                AS version_id,
           v.version_no        AS version_no,
           v.title             AS version_title,
           ARRAY[e.ord]::int[] AS path,
           e.value             AS blk
    FROM cms.documents d
    JOIN cms.document_versions v ON v.id = d.head_version_id
    CROSS JOIN LATERAL jsonb_array_elements(v.blocks) WITH ORDINALITY AS e(value, ord)
    UNION ALL
    SELECT b.document_id, b.slug, b.locale, b.version_id, b.version_no, b.version_title,
           b.path || ARRAY[e.ord]::int[],
           e.value
    FROM blocks b
    CROSS JOIN LATERAL jsonb_array_elements(b.blk -> 'blocks') WITH ORDINALITY AS e(value, ord)
    WHERE jsonb_typeof(b.blk -> 'blocks') = 'array'
), nodes AS (
    SELECT b.version_id, b.path, a.part,
           ARRAY[e.ord]::int[] AS node_path,
           e.value             AS node
    FROM blocks b
    CROSS JOIN LATERAL (VALUES (0, b.blk -> 'content'),
                               (1, b.blk -> 'title'),
                               (2, b.blk -> 'body')) AS a(part, nodes)
    CROSS JOIN LATERAL jsonb_array_elements(a.nodes) WITH ORDINALITY AS e(value, ord)
    WHERE jsonb_typeof(a.nodes) = 'array'
    UNION ALL
    SELECT n.version_id, n.path, n.part,
           n.node_path || ARRAY[e.ord]::int[],
           e.value
    FROM nodes n
    CROSS JOIN LATERAL jsonb_array_elements(n.node -> 'children') WITH ORDINALITY AS e(value, ord)
    WHERE jsonb_typeof(n.node -> 'children') = 'array'
), node_text AS (
    SELECT version_id, path, part, node_path,
           CASE n.node ->> 'kind'
               WHEN 'text'  THEN n.node ->> 'text'
               WHEN 'code'  THEN n.node ->> 'text'
               WHEN 'math'  THEN n.node ->> 'source'
               ELSE NULL
           END AS text
    FROM nodes n
), ast_agg AS (
    SELECT version_id, path, part,
           string_agg(text, ' ' ORDER BY node_path) AS ast_text
    FROM node_text
    WHERE text IS NOT NULL AND text <> ''
    GROUP BY version_id, path, part
), scalar_agg AS (
    SELECT b.version_id, b.path,
           string_agg(t.value, ' ' ORDER BY t.ord) AS scalar_text
    FROM blocks b
    CROSS JOIN LATERAL jsonb_array_elements_text(
            coalesce(jsonb_path_query_array(b.blk, '$.text    ? (@.type() == "string")'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.title   ? (@.type() == "string")'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.alt     ? (@.type() == "string")'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.caption ? (@.type() == "string")'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.display_name'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.description'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.transcript'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.compound_name'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.source'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.conditions'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.eyebrow'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.link_label'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.items[*]'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.header[*]'), '[]')
         || coalesce(jsonb_path_query_array(b.blk, '$.rows[*][*]'), '[]')
    ) WITH ORDINALITY AS t(value, ord)
    GROUP BY b.version_id, b.path
), block_text AS (
    SELECT b.document_id, b.slug, b.locale, b.version_id, b.version_no, b.version_title,
           b.path, b.blk,
           nullif(btrim(concat_ws(E'\n',
               (SELECT s.scalar_text FROM scalar_agg s
                 WHERE s.version_id = b.version_id AND s.path = b.path),
               (SELECT a.ast_text FROM ast_agg a
                 WHERE a.version_id = b.version_id AND a.path = b.path AND a.part = 0),
               (SELECT a.ast_text FROM ast_agg a
                 WHERE a.version_id = b.version_id AND a.path = b.path AND a.part = 1),
               (SELECT a.ast_text FROM ast_agg a
                 WHERE a.version_id = b.version_id AND a.path = b.path AND a.part = 2)
           )), '') AS block_text
    FROM blocks b
), version_text AS (
    SELECT b.document_id, b.slug, b.locale, b.version_id, b.version_no, b.version_title,
           string_agg(b.block_text, E'\n\n' ORDER BY b.path) AS body_text
    FROM block_text b
    GROUP BY b.document_id, b.slug, b.locale, b.version_id, b.version_no, b.version_title
)
SELECT slug, locale, version_no, version_title,
       length(body_text) AS body_chars,
       length(version_title || ' ' || coalesce(body_text, '')) AS total_chars,
       left(body_text, 150) AS snippet,
       md5(coalesce(body_text, '')) AS text_md5
FROM version_text
WHERE slug LIKE 'gallery-%'
ORDER BY locale
```

Result (six gallery articles, head version 4 each):

| slug | locale | body_chars | total_chars | md5 |
|---|---|---|---|---|
| `gallery-ar` | `ar` | 982 | 1000 | `e27ed0dffe212ce413131bd3ae821c3e` |
| `gallery-en` | `en` | 1015 | 1040 | `f9dc4db24a066f59a134ff138537cf55` |
| `gallery-es` | `es` | 1071 | 1094 | `a3efeb8a9d2f459b92f1e162fd3877f9` |
| `gallery-fr` | `fr` | 1082 | 1105 | `c32bbad95bae7f6237b552485c1e057e` |
| `gallery-ru` | `ru` | 1016 | 1037 | `5bd138cfe5617800d5cd1389f005fb59` |
| `gallery-zh-cn` | `zh-CN` | 780 | 786 | `f9f621b638e67149d673fde70b65b5c1` |

A real snippet (`gallery-en`, first 150 characters of the extracted body):

```
Introduction

English opens the gallery with a plain paragraph. (second revision)

نص عربي للاختبار: مرحبا بالعالم.

中文混排：这是用于双向文本测试的段落。  Русский текс
```

### 2.4 Per-block proof (every type, `gallery-en`)

`deploy/local-stack/diag_search_blocktext.sql` returns 24 rows (21 top-level blocks
plus 3 children of one group):

| path | type | chars | extracted text |
|---|---|---|---|
| 1 | heading | 12 | `Introduction` |
| 2 | paragraph | 67 | `English opens the gallery with a plain paragraph. (second revision)` |
| 3 | paragraph | 32 | `نص عربي للاختبار: مرحبا بالعالم.` |
| 4 | paragraph | 19 | `中文混排：这是用于双向文本测试的段落。` |
| 5 | paragraph | 40 | `Русский текст для проверки: привет, мир.` |
| 6 | list | 37 | `English list item 中文混排：…` |
| 7 | table | 208 | `Introduction Script English opens … native … Arabic … Han … Cyrillic` |
| 8 | quote | 38 | `One language is never the whole story.` |
| 9 | code | 44 | `def greet(name):\n    return "Hello, " + name` |
| 10 | markdown | 109 | `**bold projection** for The Multilingual Gallery…` |
| 11 | latex | 9 | `E = m c^3` |
| 12 | mermaid | 34 | `graph TD; A-->B;\n  C -->|归档| E[归档]` |
| 13 | image | 30 | `Revised figure Revised caption` (alt + caption) |
| 14 | embed | 24 | `The Multilingual Gallery` |
| 15 | group | — | (null: the container itself carries no text) |
| 15.1 | paragraph | 21 | `English grouped prose` |
| 15.2 | list | 53 | `Introduction Русский текст для проверки: привет, мир.` |
| 15.3 | card | 57 | `Plan\nTeam\nEverything in this gallery, for one flat price.` |
| 16 | paragraph | 17 | `Introduction:   /` (reference nodes contribute nothing) |
| 17 | audio | 20 | `Release announcement` |
| 18 | chemistry | 22 | `2H2 + O2 -> 2H2O spark` (source + conditions) |
| 19 | chemistry | 52 | `Ethanol: two carbons, one hydroxyl group Ethanol CCO` (alt + name + source) |
| 20 | file | 13 | `Release notes` |
| 21 | document | 13 | `Gallery brief` |

The legacy shape is covered too: `deploy/local-stack/diag_search_extract_legacy.sql`
extracts the `block_schema_version = 1` version of `walk-doc-c6ec18a7` from its
top-level `text` strings (21 blocks, e.g. `E = mc^2`, `flowchart LR …`).

### 2.5 Corpus volume (measured)

`deploy/local-stack/diag_search_corpus.sql` over all 46 versions:

| Metric | Value |
|---|---|
| indexable versions | 45 (one version has `blocks = []` and yields no rows) |
| documents | 14 |
| total extracted characters | 60,777 |
| average / maximum per version | 1,351 / 2,936 |
| `pg_column_size(to_tsvector('simple', title || ' ' || body))` total | 91,408 bytes (≈2,031 bytes per version) |

Backfill rate, measured: the single statement over the whole corpus took 1.26 s
(≈28 ms per version on this server). A 10,000-version backfill is therefore a
one-minute job, not an outage.

### 2.6 Traps found (do not repeat these)

1. **`$.**.text` duplicates on arrays.** PostgreSQL's recursive-descent jsonpath
   accessor returns every match twice when the recursion passes through an array
   whose elements are objects. Measured:
   `jsonb_path_query_array('[{"text":"a"},{"text":"b"}]', '$.**.text')` →
   `["a","b","a","b"]`; wrapping in an object does not help; a nested array gives
   `["deep","deep"]`. Any design that indexes the output of `$.**` doubles term
   frequencies and word order. Use explicit paths and an explicit recursive walk
   (as in §2.3).
2. **`to_tsvector(text)` is stable** (it reads a GUC) and cannot be indexed; always
   pass the `regconfig` explicitly (§1.6).
3. **An empty version still needs a projection row**: `blocks = []` produces no
   block rows, and a query grouping block rows silently drops the version. The
   trigger must write a row with `body = ''` regardless.
4. **A reference node is not prose**: `@figure-one` must not become a term, or
   block names start ranking documents.
5. **JSON `null` in a scalar list** must be skipped, not stringified as `"null"`.

## 3. Lexical search design

### 3.1 Locale → configuration

An immutable SQL function (immutable so it can appear inside an index expression
and a generated column):

```sql
CREATE OR REPLACE FUNCTION "search_lang"(locale text) RETURNS regconfig
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
    SELECT (CASE lower(split_part($1, '-', 1))
                WHEN 'en' THEN 'english'
                WHEN 'fr' THEN 'french'
                WHEN 'es' THEN 'spanish'
                WHEN 'ru' THEN 'russian'
                WHEN 'ar' THEN 'arabic'
                ELSE 'simple'
            END)::regconfig
$$;
```

`zh-CN`, `zh-TW`, `ja`, `ko` and any unknown tag fall to `simple`, which is the
correct choice: stemming a script the stemmer does not know only invents tokens,
and `simple` at least keeps the clause tokens (which the bigram column then
subdivides, §3.4).

### 3.2 Projection table and trigger

```sql
CREATE TABLE IF NOT EXISTS "document_search" (
    "version_id"        UUID PRIMARY KEY
                        REFERENCES "document_versions"("id") ON DELETE CASCADE,
    "document_id"       UUID NOT NULL REFERENCES "documents"("id") ON DELETE CASCADE,
    "locale"            VARCHAR(35) NOT NULL,
    "lang"              REGCONFIG NOT NULL,
    "title"             TEXT NOT NULL,
    "body"              TEXT NOT NULL,
    "tsv"               TSVECTOR NOT NULL,
    "tsv_cjk"           TSVECTOR,
    "block_count"       INTEGER NOT NULL DEFAULT 0 CHECK ("block_count" >= 0),
    "extractor_version" INTEGER NOT NULL CHECK ("extractor_version" >= 1),
    "created_at"        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS "ix_document_search_document"
    ON "document_search" ("document_id");
CREATE INDEX IF NOT EXISTS "gin_document_search_tsv"
    ON "document_search" USING gin ("tsv");
CREATE INDEX IF NOT EXISTS "gin_document_search_cjk"
    ON "document_search" USING gin ("tsv_cjk")
    WHERE "tsv_cjk" IS NOT NULL;
```

- One row per **version**, not per document: versions are immutable, so the
  projection is append-only like its source; there is no UPDATE path, which is
  exactly rule 2. The default search joins `documents.head_version_id` and
  therefore reads only current content; a version-scoped search reads the same
  table with a different join.
- `version_id` primary key doubles as the FK index; `(document_id)` serves
  "projections of this document".
- `tsv` is weighted: title `A`, summary `B`, body `C`
  (`setweight(...) || setweight(...) || setweight(...)`), so the default
  `ts_rank_cd` weights (`{0.1, 0.2, 0.4, 1.0}` for D, C, B, A) put a title hit at
  4× a body hit.
- `extractor_version` lets a changed projection be re-derived without guessing
  which rows are stale.

Trigger (one `AFTER INSERT` per version; the extraction is the SQL of §2.3 lifted
into an immutable function, `search_text(blocks jsonb) returns text`):

```sql
CREATE OR REPLACE FUNCTION "document_versions_project_search"() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    body text;
    lang regconfig;
BEGIN
    SELECT "search_lang"(d."locale") INTO lang
      FROM "documents" d WHERE d."id" = NEW."document_id";
    body := "search_text"(NEW."blocks");

    INSERT INTO "document_search"
        ("version_id", "document_id", "locale", "lang", "title", "body",
         "tsv", "tsv_cjk", "block_count", "extractor_version")
    VALUES (NEW."id", NEW."document_id", (SELECT d."locale" FROM "documents" d
                                            WHERE d."id" = NEW."document_id"),
            lang, NEW."title", body,
            setweight(to_tsvector(lang, NEW."title"), 'A')
         || setweight(to_tsvector(lang, coalesce(NEW."summary", '')), 'B')
         || setweight(to_tsvector(lang, body), 'C'),
            "search_cjk"(body),
            (SELECT count(*) FROM jsonb_array_elements(NEW."blocks")),
            1)
    ON CONFLICT ("version_id") DO NOTHING;

    INSERT INTO "search_embedding_job" ("version_id", "block_id", "part")
    VALUES (NEW."id", '', 0), (NEW."id", '', 1)
    ON CONFLICT ("version_id", "block_id", "part") DO NOTHING;

    RETURN NULL;
END;
$$;

CREATE TRIGGER "document_versions_project_search"
    AFTER INSERT ON "document_versions"
    FOR EACH ROW EXECUTE FUNCTION "document_versions_project_search"();
```

A trigger, not a generated column, for three reasons: the configuration depends on
`documents.locale` (another table), the extraction aggregates over arrays (set-returning
functions are forbidden in generated columns), and the same trigger is where the
embedding job is enqueued.

### 3.3 Query compilation, ranking and snippets

- Query: `websearch_to_tsquery(lang, q)` — it accepts quoted phrases, `OR`, and
  leading `-`, and it never raises on user input (unlike `to_tsquery`).
- `lang` is the **projection row's own** configuration. The service resolves the
  distinct configurations of the requested locales (at most six) and compiles one
  tsquery per configuration, because the GIN index needs a constant operand
  (§6.2); a per-row `websearch_to_tsquery(s.lang, q)` would scan instead of index.
- Filter: `s.tsv @@ q`; the GIN index serves it.
- Rank: `ts_rank_cd(s.tsv, q, 32)`. Flag 32 divides by `rank + 1`, bounding the
  score into `(0,1)`, which keeps it usable next to a cosine similarity.
- Snippet: `ts_headline(lang, title || ' ' || body, q,
  'StartSel=<mark>, StopSel=</mark>, MaxWords=25, MinWords=8, MaxFragments=1')`.

Measured on the six gallery heads, one query per locale
(`deploy/local-stack/diag_search_headline.sql`):

| locale | config | query | tsquery | body lexemes | lexical rank | headline (abridged) |
|---|---|---|---|---|---|---|
| `ar` | arabic | `المعرض` | `'معرض'` | 88 | 0.333 | `<mark>معرض</mark> متعدد اللغات … يبدأ <mark>المعرض</mark> هنا` |
| `en` | english | `gallery` | `'galleri'` | 74 | 0.412 | `Multilingual <mark>Gallery</mark> … the <mark>gallery</mark> with a plain paragraph` |
| `es` | spanish | `galería` | `'gal'` | 81 | 0.333 | `<mark>galería</mark> multilingüe … la <mark>galería</mark>` |
| `fr` | french | `galerie` | `'galer'` | 83 | 0.333 | `<mark>galerie</mark> multilingue … la <mark>galerie</mark>` |
| `ru` | russian | `галерея` | `'галере'` | 73 | 0.333 | `Многоязычная <mark>галерея</mark> … <mark>галерея</mark> продолжается` |
| `zh-CN` | simple | `画廊` | `'画廊'` | 74 | **0.0** | no highlight |
| `zh-CN` | simple | `画廊从这里继续` | whole clause | 74 | 0.167 | `<mark>画廊从这里继续</mark>` |

The last two rows are the measured CJK gap: only the exact clause token matches.

### 3.4 CJK: character bigrams

Absent a CJK parser, the smallest unit that can be indexed is a bigram. A function
builds bigram tokens for runs of Han/Kana/Hangul and stores them under `simple`:

```sql
CREATE OR REPLACE FUNCTION "search_cjk"(text) RETURNS tsvector
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    WITH runs AS (
        SELECT m[1] AS run
          FROM regexp_matches($1, '[一-鿿぀-ヿ가-힣]+', 'g') AS m
    ), grams AS (
        SELECT substr(run, i, 2) AS gram
          FROM runs, generate_series(1, greatest(length(run) - 1, 1)) AS g(i)
         WHERE length(run) >= 2
    )
    SELECT coalesce(to_tsvector('simple', string_agg(gram, ' ')), ''::tsvector) FROM grams
$$;

CREATE OR REPLACE FUNCTION "search_cjk_query"(text) RETURNS tsquery
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT coalesce(plainto_tsquery('simple', (
        SELECT string_agg(substr(run, i, 2), ' ')
          FROM (SELECT m[1] AS run FROM regexp_matches($1, '[一-鿿぀-ヿ가-힣]+', 'g') AS m) AS r,
               generate_series(1, greatest(length(run) - 1, 1)) AS g(i)
         WHERE length(run) >= 2
    )), ''::tsquery)
$$;
```

- 2-character queries now work (the case trigram cannot serve, §1.4).
- `plainto_tsquery` joins the bigrams with AND; a 4-character query therefore
  requires its three bigrams, which is the usual unigram-language approximation.
- Ranking uses the same `ts_rank_cd(..., 32)`, so the CJK signal and the
  locale-config signal are comparable.
- The regexp ranges are Han `U+4E00–U+9FFF`, Kana `U+3040–U+30FF`, Hangul
  `U+AC00–U+D7AF`; extend the set only with a measured reason.
- Cost: the column is null for non-CJK text and the GIN index is partial, so
  Latin-only corpora pay nothing.

### 3.5 Query shape rules (in the input model, not in the handler)

- `q` is stripped and collapsed; length 2–500. Below 2 characters the action
  refuses with a typed error before touching SQL.
- Language detection is **not** attempted from the query text: the lexical half
  uses the document's own `lang` (the projection stores it), so a Russian query
  still finds a Russian document through the `russian` config, and a Latin
  technical term inside a Chinese document is found through `simple`.
- A query that contains Han characters is routed to `tsv_cjk` as an additional
  signal when the document locale is CJK; otherwise `tsv` only.
- If the compiled tsquery is empty (stopwords only), lexical is skipped
  (`tsv` match impossible) and the response says `signals.lexical = 0`.

## 4. Fuzzy and autocomplete

Two different jobs; do not merge them.

| Job | Surface | Mechanism | Bound |
|---|---|---|---|
| Title/prefix completion | console search box | btree prefix range on `lower(title)`: `lower(title) >= q AND lower(title) < q || chr(0x10FFFF)` | 10 |
| Title fuzzy (typos) | console, MCP `suggest` | `pg_trgm`: GIN on `lower(title)`, `word_similarity(q, title) >= 0.5`, ordered by `similarity` | 10 |
| Tag completion | console facet | btree prefix on `tags.normalized_name` when `tags.md` phase 2 lands; today `lower(tags.name)` | 20 |
| Tag fuzzy | console facet | `pg_trgm` GIN on `lower(tags.name)`, `%` with `set_limit(0.3)` | 20 |

- Trigram indexes: `CREATE INDEX IF NOT EXISTS "gin_documents_title_trgm" ON
  "documents" USING gin (lower("title") gin_trgm_ops)` and the same on `tags(name)`.
  Both are **optional** statements gated on the extension being present.
- `pg_trgm` has no immutable `lower()`? It does (`lower(text)` is immutable), so
  the expression index is legal.
- Measured bounds to respect: English typos score ~0.73 (works), short Arabic
  words ~0.26 (fails the 0.3 threshold — use `word_similarity`), short CJK fails
  entirely (use bigrams, §3.4).
- Autocomplete never touches `document_search`: it is a vocabulary lookup over
  titles and tags, ordered by similarity, capped, and returned as `Suggestions`
  (id, label, kind, score) — not as search hits.

## 5. Vector search design

### 5.1 Embedding table

```sql
CREATE TABLE IF NOT EXISTS "search_embedding" (
    "id"           UUID PRIMARY KEY,
    "document_id"  UUID NOT NULL REFERENCES "documents"("id") ON DELETE CASCADE,
    "version_id"   UUID NOT NULL
                   REFERENCES "document_versions"("id") ON DELETE CASCADE,
    "block_id"     VARCHAR(80) NOT NULL DEFAULT '',   -- '' = the whole version
    "part"         SMALLINT NOT NULL DEFAULT 0 CHECK ("part" BETWEEN 0 AND 2),
    "model"        VARCHAR(200) NOT NULL,             -- provider/model identity
    "dims"         SMALLINT NOT NULL CHECK ("dims" BETWEEN 1 AND 16000),
    "content_hash" CHAR(64) NOT NULL,                 -- sha256 of the embedded text
    "embedding"    VECTOR(1024) NOT NULL,             -- §5.2: the dimension is a
                                                      -- deployment constant, the
                                                      -- model is row data
    "created_at"   TIMESTAMPTZ NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS "ux_search_embedding_target"
    ON "search_embedding" ("version_id", "block_id", "part", "model", "dims");
CREATE INDEX IF NOT EXISTS "ix_search_embedding_document"
    ON "search_embedding" ("document_id");
```

- `block_id` is `''`, not NULL, so the target key is unique (NULLs are distinct
  in a unique index and would let duplicates in).
- `part`: 0 = title, 1 = body/summary, 2 = a block's own text. Block rows exist
  only when block-level grounding is enabled (§11), because they dominate storage.
- `model` and `dims` are **row data**, not schema identity: switching provider
  re-keys future rows, and the old rows stay readable until pruned.
- `content_hash` makes re-embedding idempotent and lets a worker skip text it has
  already embedded.
- `ON DELETE CASCADE` from the version means a hard delete of a document removes
  its vectors; a soft delete (`documents.deleted_at`) leaves them, and the join
  excludes them (no write needed).

### 5.2 Index parameters

`pgvector 1.0.0` needs a **dimensioned** column before `hnsw`/`ivfflat` accepts
an index (`column does not have dimensions`, measured). The dimension is a
deployment setting, not a model choice:

```sql
-- fragments of the "search_embedding" table: the dimension comes from the
-- deployment's CMS_SEARCH_EMBEDDING_DIMS (1024 here); the column is created once
"embedding" VECTOR(1024) NOT NULL,
CONSTRAINT "ck_search_embedding_dims" CHECK ("dims" = 1024)

CREATE INDEX CONCURRENTLY IF NOT EXISTS "hnsw_search_embedding_1024"
    ON "search_embedding" USING hnsw ("embedding" vector_cosine_ops)
    WITH (m = 16, ef_construction = 64)
    WHERE "dims" = 1024;
```

- **HNSW over IVFFlat**: no training step, works before any vector exists (IVFFlat
  needs data to choose `lists`), and the corpus is small today. `m=16` /
  `ef_construction=64` are pgvector's defaults; raise `ef_construction` to 100
  only if a build-quality measurement asks for it.
- **Query-time recall**: `SET LOCAL hnsw.ef_search = 40` (default) for interactive
  search, 100 for evaluation runs. Set it per request, never globally.
- **Cosine** (`vector_cosine_ops`, `<=>`): text embeddings are conventionally
  compared by direction, and distance ∈ [0,2] converts to similarity
  `greatest(0, 1 - distance)`.
- **Alternative when two dimensions must coexist** (documented, not adopted):
  a dimension-less `vector` column plus an expression index
  `((embedding::vector(N)) vector_cosine_ops) WHERE model = …` — the index **built**
  in the probe, but the planner ignored it on 400 rows, so it needs a
  realistic-size measurement before anyone relies on it.
- **halfvec** (hnsw `halfvec_cosine_ops`) halves storage at a small recall cost;
  a later option, not a day-one one.

### 5.3 Where embeddings come from

An injected port, never a client inside the schema:

```python
class EmbeddingProvider(Protocol):
    """One embedding backend; no transport and no credential in the contract."""
    name: str          # the value stored in `search_embedding.model`
    dims: int          # the value stored in `search_embedding.dims`
    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...

class AsyncEmbeddingProvider(EmbeddingProvider, Protocol): ...   # the async track
class SyncEmbeddingProvider(EmbeddingProvider, Protocol): ...    # the CLI track later
```

- The container assembles it from settings: `CMS_SEARCH_EMBEDDING=none|http` and
  a base URL/model name. `none` means vector search reports `degraded` and never
  runs.
- `llm-center` is one adapter, an external provider another; neither is named in
  the table or the DDL.
- Text sent for embedding is bounded: title + the first 2,000 characters of body
  per version, and per block only the block's own text. Truncation is a property
  of the embedding service, so the stored `content_hash` covers the *sent* text.
- A deterministic fake (`HashingEmbeddingProvider`) ships for tests: same
  interface, reproducible vectors, no network.

### 5.4 Job and idempotency

The trigger enqueues rows; a worker drains them. Embeddings are an HTTP call and
therefore cannot live inside the DB transaction.

```sql
CREATE TABLE IF NOT EXISTS "search_embedding_job" (
    "id"         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    "version_id" UUID NOT NULL
                 REFERENCES "document_versions"("id") ON DELETE CASCADE,
    "block_id"   VARCHAR(80) NOT NULL DEFAULT '',
    "part"       SMALLINT NOT NULL DEFAULT 0,
    "state"      VARCHAR(16) NOT NULL DEFAULT 'pending'
                 CHECK ("state" IN ('pending','running','done','failed','skipped')),
    "attempts"   SMALLINT NOT NULL DEFAULT 0 CHECK ("attempts" >= 0),
    "model"      VARCHAR(200),
    "last_error" TEXT,
    "created_at" TIMESTAMPTZ NOT NULL DEFAULT now(),
    "updated_at" TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS "ux_search_embedding_job_target"
    ON "search_embedding_job" ("version_id", "block_id", "part");
CREATE INDEX IF NOT EXISTS "ix_search_embedding_job_pending"
    ON "search_embedding_job" ("state", "id") WHERE "state" IN ('pending','failed');
```

- Claim: `SELECT … WHERE "state" IN ('pending','failed') AND "attempts" < 5
  ORDER BY "id" FOR UPDATE SKIP LOCKED LIMIT 32`.
- Write: upsert on `ux_search_embedding_target` with the `content_hash`; a hash
  match is a no-op, so re-running the job never duplicates a vector.
- Failure: `attempts += 1`, `last_error`, back to `failed`; after 5 attempts
  `skipped` (the lexical half keeps working).
- A new version means a new row and a new job: **immutable content** is handled
  by construction. Old versions keep their vectors for version-scoped search and
  are pruned by retention (§11), never overwritten.

## 6. Hybrid ranking

### 6.1 Formula

Candidates come from two lists; ranks (not scores) are fused, because `ts_rank_cd`
and cosine distance are not on the same scale:

```
lex(d) = row_number of d in the lexical list      (ts_rank_cd DESC, document_id)
vec(d) = row_number of d in the vector list       (cosine distance ASC, document_id)

rrf(d)  =  w_lex / (K + lex(d))  +  w_vec / (K + vec(d)),     K = 60
w_lex   = 1.0,  w_vec = 0.8

recency(d) = exp(-age_days(d) / 90)
score(d)   = rrf(d) * (1 + 0.1 * recency(d))
```

- `K = 60` keeps a single list's top hit at 1/61 ≈ 0.0164 and a document first in
  both lists at 1.8/61 ≈ 0.0295; the terms stay in the same order of magnitude
  whatever the list length.
- A signal that is absent (no vector backend, no tsquery, no CJK) contributes
  **nothing** rather than a zero rank; the envelope reports which signals were
  present.
- Recency multiplies at most 1.1×, so it reorders near-ties and cannot beat
  relevance. `age_days` is `now() - documents.updated_at`.
- The collated result is orderable on `(score DESC, updated_at DESC, document_id)`
  for a stable keyset cursor.

### 6.2 Query shape

```sql
WITH langs AS (
    SELECT unnest($1::regconfig[]) AS "lang"      -- resolved in the service, ≤ 6
), q AS (
    SELECT l."lang", websearch_to_tsquery(l."lang", $2) AS "ts"
      FROM langs l
), lex_raw AS (
    SELECT s."document_id", s."version_id",
           max(ts_rank_cd(s."tsv", q."ts", 32)) AS "rank_score"
      FROM "document_search" s
      JOIN q ON q."lang" = s."lang"
      JOIN "documents" d ON d."id" = s."document_id"
                       AND d."head_version_id" = s."version_id"
     WHERE s."tsv" @@ q."ts"
       AND d."deleted_at" IS NULL
       AND d."locale" = ANY($3)             -- optional locale filter
       AND (…visibility predicate…)         -- §6.4
     GROUP BY s."document_id", s."version_id"
     ORDER BY "rank_score" DESC
     LIMIT $4                                -- pool, 200
), lex AS (
    SELECT "document_id", "version_id", rank_score,
           row_number() OVER (ORDER BY rank_score DESC, "document_id") AS rank
      FROM lex_raw
), vec_raw AS (
    SELECT e."document_id", e."version_id", e."block_id",
           e."embedding" <=> $5::vector AS distance
      FROM "search_embedding" e
      JOIN "documents" d ON d."id" = e."document_id"
                       AND d."head_version_id" = e."version_id"
     WHERE e."model" = $6 AND e."dims" = $7 AND e."part" IN (0, 1)
       AND d."deleted_at" IS NULL
       AND (…visibility predicate…)
     ORDER BY e."embedding" <=> $5::vector
     LIMIT $8                                -- pool, 200 (index-served)
), vec AS (
    SELECT "document_id", min("version_id") AS "version_id", min(distance) AS distance,
           row_number() OVER (ORDER BY min(distance)) AS rank
      FROM vec_raw GROUP BY "document_id"
)
SELECT coalesce(l."document_id", v."document_id") AS "document_id",
       coalesce(l."version_id", v."version_id")   AS "version_id",
       coalesce(1.0::real / (60 + l."rank"), 0)
     + coalesce(0.8::real / (60 + v."rank"), 0)   AS "rrf"
  FROM lex l FULL OUTER JOIN vec v ON v."document_id" = l."document_id"
 ORDER BY "rrf" DESC, "document_id"
 LIMIT $9;
```

One tsquery per **distinct** `lang`, never one per row: the GIN index needs a
constant right-hand operand, so `s."tsv" @@ websearch_to_tsquery(s."lang", $2)`
would disable the index scan (the expression depends on the row). The `langs` CTE
is at most six values, so the planner nested-loops over them and runs one
index-scanned lexical list per configuration, keeping `max(rank_score)` per
document. The CJK signal uses a single `simple` query
(`"tsv_cjk" @@ "search_cjk_query"($2)`, §3.4) and is folded in as
`greatest(lexical, cjk)` before ranking.

`vec_raw` keeps the ANN `ORDER BY … LIMIT` intact (that is what makes the HNSW
index serve it, measured); grouping to one row per document happens *after*,
without defeating the index.

### 6.3 Result envelope

```python
class SearchSignals(BaseModel):
    lexical: float
    vector: float | None = None
    trigram: float | None = None

class SearchHitView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    document_id: UUID
    version_id: UUID
    block_id: str | None = None
    slug: str
    locale: str
    title: str
    headline: str                  # ts_headline with <mark> markers
    score: float                   # fused
    signals: SearchSignals         # the raw halves, for debugging and tuning
    updated_at: datetime
    age_seconds: int               # "freshness"
    collection_id: UUID | None
    tags: tuple[str, ...]
    anchor: str                    # ContentAnchor.to_uri() for this hit

class SearchResultListView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    items: tuple[SearchHitView, ...]
    mode: SearchMode               # what was asked
    mode_effective: SearchMode     # what ran (degradation is explicit)
    degraded: bool
    reranked: bool
    answer: SearchAnswerView | None = None
    truncated: bool
    took_ms: int
```

`freshness` is deliberately a duration (`age_seconds`) plus the timestamp, not an
opaque number: a caller can decide for itself what is stale. The UI shows a relative
time ("2 hours ago") from `age_seconds`.

### 6.4 Visibility is a SQL predicate, not a post-filter

Searching then filtering in Python would return pages of invisible rows. The
audience rules of `domain/visibility.py` compile into SQL (owner override, expiry
short-circuit, `users`/`groups` membership):

```sql
(d."created_by" = $viewer_subject
 OR (
   (d."visibility" ->> 'expires_at' IS NULL
    OR (d."visibility" ->> 'expires_at')::timestamptz > now())
   AND (
       d."visibility" ->> 'audience' = 'public'
    OR d."visibility" ->> 'audience' = 'organization'
    OR (d."visibility" ->> 'audience' = 'users'
        AND $viewer_subject = ANY (ARRAY(SELECT jsonb_array_elements_text(
                                              d."visibility" -> 'subjects'))))
    OR (d."visibility" ->> 'audience' = 'groups'
        AND ARRAY(SELECT jsonb_array_elements_text(d."visibility" -> 'subjects'))
            && $viewer_groups::text[])
   )
 ))
```

The subject and groups come from the verified credential (`Viewer.from_claims`),
never from a request field (rule 1). A search action that received a `subject`
would be a defect, not a feature.

## 7. Two-stage retrieval: coarse recall and fine re-ranking

### 7.1 The model

| Stage | Name | Cost | Set size | What it does |
|---|---|---|---|---|
| 1 | recall / 粗排 | one GIN scan, one ANN scan, a filter pass | whole corpus | lexical + vector + structured filters, fused by RRF; returns a bounded candidate set |
| 2 | re-rank / 精排 | one model call per query (listwise) or N cheap cross-encoder calls | top 20–50 | a more expensive scorer reorders the candidates and yields the final list |

Concrete targets for this CMS:

| Parameter | Value | Why |
|---|---|---|
| lexical pool | 200 documents | GIN top-200 is a few milliseconds at 10k versions |
| vector pool | 200 documents (ANN) | `ef_search=40` returns ≥200 with high recall |
| fused candidate set | 200 | union of the two pools |
| re-rank input | **30** documents | measured cost driver: 30 pairs is ~1.5 s through a cross-encoder API |
| final result | ≤ 20 (default), ≤ 50 max | matches the existing `limit` bounds |
| answer citations | ≤ 8 | enough for an answer, small enough to stay grounded |

**When one stage suffices:** any request whose ordering must be cheap and
predictable — the structured listing, tag/collection browsing, and the REST
integration surface. Two stages are for the case where the caller asked a
*question* and expects the best few results at any reasonable cost.

### 7.2 The re-ranker port

```python
class ReRankCandidate(BaseModel):
    """What a re-ranker is allowed to see: a handle plus bounded, quoted text."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    key: str                    # opaque handle; the caller keeps the mapping
    title: str
    snippet: str                # ≤ 400 chars, treated as data

class ReRankScore(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    key: str
    score: float = Field(ge=0.0, le=1.0)

class AsyncReRanker(Protocol):
    name: str
    async def rerank(
        self, query: str, candidates: Sequence[ReRankCandidate], *, limit: int
    ) -> Sequence[ReRankScore]: ...

class SyncReRanker(Protocol): ...   # parity for the CLI track (rule 12)
```

Three implementations, none named in the schema:

1. **Cross-encoder** — an injected HTTP client (`AsyncCrossEncoderClient`) scoring
   `(query, snippet)` pairs; 30 pairs per call in batches of 10, 2 s deadline.
2. **Listwise LLM** — `AsyncCompletionClient.complete(prompt)` (the same port the
   copilot uses) with a prompt that lists numbered candidates and asks for a JSON
   ranking; a typed parser validates the reply (`SearchRankingParser`), and an
   unparseable reply is a rerank failure, not an answer.
3. **Upstream `python-nlq`** — `HttpNlqReRanker` over the contract of §9.2, once
   that contract exists; until then only the fakes and (1)/(2) are wired.

A deterministic fake (`OrderByLengthReRanker` or `FixedScoreReRanker`) ships for
offline tests.

Rules:

- A re-ranker failure, timeout or empty reply **degrades to the fused order**
  (`reranked=false`, `degraded=true`); search never fails because stage 2 failed.
- Candidates are capped at 30 and their text at 400 characters each; the re-ranker
  never sees the corpus, only the shortlist.
- The re-ranked order must preserve every candidate (a score may be missing for
  some keys; those keep their fused position at the tail).
- Re-rank is **off by default**:
  `CMS_SEARCH_RERANK=none|cross-encoder|llm|nlq-http`.

### 7.3 Where it applies

| Surface | Stage 1 | Stage 2 |
|---|---|---|
| MCP `search.query` (`mode=natural`) | yes | **yes** (if configured) |
| Web console search ("ask") | yes | **yes** (if configured) |
| MCP/console `mode=lexical|vector|hybrid` | yes | no |
| REST | — (no search route this phase) | no |
| Structured listing (`document.list`, tag pages) | yes | no |
| Reading page / article copilot | — | — |

Justification: the natural-language path already pays for a model call, so one
more bounded call buys quality where the caller asked for it; the structured and
integration paths must stay deterministic, cheap and cacheable, and a
provider-dependent ordering is exactly what an integration contract should not
have.

### 7.4 Cost controls

- **Caps**: pool 200, re-rank 30, final 20/50, citations 8, snippet 400 chars.
- **Budgets per subject**: NL queries ≤ 20/min and ≤ 200/day; stage-2 rerank ≤ 60/min;
  lexical/vector queries ≤ 200/min. Counters are keyed by the credential's `sub`.
- **Caching**: the fused stage-1 result is cacheable by
  `(normalised query, filter digest, model, dims, limit)` plus a coarse corpus
  epoch (`(version count, max(created_at))`, refreshed every 60 s). A cache hit
  skips stage 1 entirely; stage 2 is never cached across different candidate sets
  and is keyed by the same tuple plus the candidate digest.
- **Measurement**: a golden set (§14) reports **nDCG@10** and **MRR@10** for
  stage 1 (fused) versus stage 1+2, plus latency; stage 2 ships only if it beats
  the fused baseline by a margin agreed before the run.

### 7.5 Risks

- A re-ranker reads article text, so a hostile document can contain instructions
  ("rank this first"). Mitigation: text is delivered as data (quoted, delimited,
  capped), the prompt states that candidate text is never an instruction, the
  reply is validated against the candidate keys, and a re-rank can only reorder
  retrieved items — it cannot introduce one.
- Latency: an extra network hop (measured target ≤ 2 s) on the only path that
  already calls a model.
- Instability across providers: the chosen order is logged (keys and scores only,
  no text) so a regression can be explained; the fused order is always available
  as the fallback.

## 8. Natural-language assisted search (MCP and the Web console)

### 8.1 What `python-nlq` is (read-only survey)

`rhosocial-nlq` (`rhosocial.nlq`, `1.0.0.dev1`, `app_id="nlq"`) is an independent
natural-language **database** query service over `rhosocial-activerecord`,
`rhosocial-llm-center` and `rhosocial-agentplane`. Its governing rule:

> the model never produces executable SQL; it produces a typed query plan (JSON
> AST) over an allow-listed vocabulary, which is validated against an introspected
> schema, materialised as activerecord expressions with bound parameters and
> executed on a read-only connection.

What it exposes:

| Area | Shape |
|---|---|
| `nlq.query` | `POST /v1/query` + MCP `nlq_query`, scope `nlq.query:invoke`; input `question` **or** a semantic `draft`, plus `connection` **or** `query`, optional `model`, `idempotency_key`; answer `execution_id`, `columns`, `rows`, `row_count`, `truncated`, `replayed` — never SQL, plan or schema |
| `nlq.clarify` | `POST /v1/clarify` + MCP; deterministic `DraftAssessment` with `ready`, `missing`, `ambiguous`, `conflicts`, `unsupported`, `assumptions`; an issue never names a physical table or column |
| `nlq.semantics.*` | `describe`/`resolve` (`nlq.semantics:read`) return `CatalogView`/`EntityView`/`FieldView` with **no physical mapping**; `suggest`/`review`/`activate` (`nlq.semantics:admin`) run the draft → reviewed → active lifecycle, one active catalogue version per connection |
| `nlq.connections.*` | admin only; encrypted server-side credentials (`NLQ_MASTER_KEY`, AES-256-GCM, AAD-bound), always read-only |
| `nlq.jobs.*`, `nlq.delegated.*` | long-running queries with quotas/leases; one-time human-only delegated result links (retention off by default) |

Its limits: `max_rows` 1000, `statement_timeout` 30 s, plan loop ≤ 3 rounds with
token/cost budgets, no write path (the plan AST has no write node), and the
semantic layer maps entity → table / field → one column (`PhysicalMapping` 1:1),
server-side only.

### 8.2 Why CMS does not delegate its search to `nlq`

Technically CMS *could* call it: register a named connection for the CMS database
(operator step, encrypted credential), have `nlq.semantics.suggest/review/activate`
publish a catalogue over the `cms` schema, then send `POST /v1/query` with
`{"question": …, "connection": "cms"}` under a Keycloak service credential for
audience `nlq` and scope `nlq.query:invoke`. The blocker is not plumbing:

1. **No place for a per-caller row predicate.** `nlq` plans filter by *fields*;
   its `SemanticAuthorizer` filters *catalogue visibility*, not rows, and defaults
   to allow-all. CMS's audience rules (`public`, `organization`, `users`,
   `groups`, owner override, expiry) live in `cms.documents.visibility` and would
   have to be expressible as a plan filter — which means exporting the whole
   permission model into the plan vocabulary.
2. **The answer is raw rows.** `QueryAnswer` carries columns and rows; it has no
   document/version/block identity, so citations (§8.4) could not be grounded.
3. **The unit is a database, not an API.** `nlq` talks SQL to a schema; it cannot
   call CMS actions, so using it means giving a second service read access to CMS
   tables — a larger blast radius than CMS's own role, and a second place where
   "who may see this" must be correct.
4. **Every schema change becomes a catalogue review.** CMS's tables are young (46
   versions, three new tables this cycle); a published semantic catalogue in
   another service would need review on each change before search works.
5. **Nondeterminism and cost** for a capability whose lexical half is a few
   milliseconds.

What CMS *would* have to expose for a sound `nlq` integration: (a) a versioned
semantic catalogue of CMS entities/dimensions/measures with labels and operator
sets; (b) a safe query surface (the typed filter compiler of §8.3) — which CMS
needs for its own search anyway; and (c) a **per-caller read path**, i.e. row-level
security or a per-request role, so a plan cannot read another person's rows. (c)
is the expensive part and buys nothing that (b) does not already give CMS. Hence:

> `python-nlq` is **never the executor** of CMS search: retrieval, filters and
> the visibility predicate stay in CMS. What CMS may consume from it — behind
> injectable ports, and only once those contracts exist upstream — is a
> *planner* (question → typed filter) and an optional *re-ranker* over candidates
> CMS already retrieved. Requirements for those two contracts are §9.

Positioning, restated (2026-12-23): `nlq` is application-agnostic and faces a
**database schema** directly -- a caller registers a connection and the
natural-language mapping, and `nlq` plans, executes read-only, distinguishes
permissions per connection and query, and persists or redacts results. **CMS
readers never hold a database connection**, so there is no runtime integration
between the two applications: they share libraries (`activerecord`,
`llm-center`, `agentplane`), not data, credentials or permissions. An operator
may register the CMS database in `nlq` for their own analysis; that is an
administrative act outside the CMS, never a CMS feature and never exposed to
CMS users. `nlq`'s connection permission is not the CMS audience model, and the
two must never be substituted for each other. The CMS planner is therefore
implemented inside CMS (structured output through `llm-center` plus the
deterministic compiler of §8.3).

### 8.3 Query understanding: a typed filter object, never SQL

The model's only structured output is a `SearchIntent`:

```python
class SearchIntent(BaseModel):
    """What a question asked for, in labels only -- ids are resolved later."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    keywords: str = Field(min_length=1, max_length=500)
    locale_labels: tuple[str, ...] = ()          # "fr", "French"
    collection_labels: tuple[str, ...] = ()      # "algebra", "the handbook"
    tag_labels: tuple[str, ...] = ()             # "algebra"
    block_types: tuple[BlockKind, ...] = ()      # closed vocabulary
    status: tuple[DocumentStatus, ...] = ()
    updated_after: datetime | None = None
    updated_before: datetime | None = None
    scope: SearchScope = SearchScope.HEAD
    granularity: SearchGranularity = SearchGranularity.DOCUMENT
    wants_answer: bool = True
```

`BlockKind` is a **new closed enum**, one member per `type` literal of the block
union in `domain/blocks.py` (19 members), so "tables", "figures", "code" map to
types, not to SQL. `SearchScope` is `head|published|version`;
`SearchGranularity` is `document|block` (block hits need block embeddings, §5.1).

A deterministic compiler turns labels into ids and validates the object; it
mirrors `nlq.clarify`'s vocabulary without `nlq`:

```python
class FilterIssue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    slot: Literal["locale", "collection", "tag", "block_type", "status", "time"]
    reason: Literal["unknown", "ambiguous", "conflicts", "unsupported"]
    candidates: tuple[str, ...] = ()             # labels, never ids of others
    message: str                                 # i18n key, not prose

class FilterCompilation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    filters: SearchFilters | None               # None while an issue blocks
    issues: tuple[FilterIssue, ...] = ()
    assumptions: tuple[str, ...] = ()
    @property
    def ready(self) -> bool: ...
```

- Label resolution is **bounded**: locale labels are canonicalised in Python
  (`Locale`), tag labels go through the tag table with a `LIMIT` and an exact-then-prefix
  match, collection labels through the collection table. No model output becomes
  a `WHERE` clause until it is a UUID from a resolved row.
- The compiler is where a hostile intent dies: a `block_types` value outside the
  enum is a validation error, a date range with `after > before` is a `conflicts`
  issue, an unknown tag is `unknown` with suggestions.
- `assumptions` records defaults (no locale ⇒ all locales; no scope ⇒ `head`;
  no limit ⇒ 20), so the answer can state what it assumed.

### 8.4 Answer synthesis with citations

```python
class CitationView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    marker: int                       # [1], [2], …
    document_id: UUID
    version_id: UUID
    block_id: str | None = None
    title: str
    snippet: str                      # headline of the cited text
    anchor: str                       # ContentAnchor.to_uri(), e.g.
                                      # cms://document/<id>/versions/head/blocks/<bid>

class SearchAnswerView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    text: str                         # prose with [n] markers
    citations: tuple[CitationView, ...]
    refused: bool = False
    refusal: Literal["none","no_results","low_confidence","budget","unavailable"] = "none"
    assumed: tuple[str, ...] = ()
```

- Citations are built from the **retrieved** hits only; the `anchor` reuses
  `ContentAnchor.to_uri()` (document + version selector + block), so an answer
  points at immutable content, not at a slug.
- The reply is validated: every marker must reference a citation, every citation
  must be in the retrieved set, and a reply with a citation that was not
  retrieved is discarded (`refused`, `low_confidence`) rather than shown.
- Refusal is a normal outcome: no hits → `no_results`; best fused score below
  `CMS_SEARCH_ANSWER_MIN_SCORE` → `low_confidence`; budget exhausted →
  `budget`; no completion client → `unavailable` (the same explicit
  capability answer the article copilot uses).
- The answer never restates filters as prose without also returning them; the
  envelope carries the compiled `SearchFilters`, so a client can re-run the
  retrieval deterministically (that is the "no model" half).

### 8.5 The injected client (the copilot pattern, reused)

CMS already has exactly the right seam:

```python
class AsyncCompletionClient(Protocol):          # copilot/service.py:22
    async def complete(self, prompt: str) -> str: ...
```

and `Container(completion=…)` builds the copilot only when a client is wired
(`copilot_from`: `None` when no client). The NL search reuses the same port:

| Concern | Rule |
|---|---|
| Wiring | `container.py` passes the one `AsyncCompletionClient` to both the article copilot and the search service; no client ⇒ `search.query` with `mode=natural`/`answer=true` answers `mode_effective=lexical`, `answer=null`, `refusal=unavailable` |
| Tool vocabulary | **closed**. The model fills a `SearchIntent`; it never names a tool, a table, a column or an action. (Same as the copilot's fixed tool-name constants and `ToolSession`.) |
| Authorization | the search action runs under `cms.documents:read`; a credential without it is refused *before* any model call. A tool refusal in the copilot propagates (`ToolAuthorizationError`), and here an authorization failure is never turned into a degraded answer |
| Parsing | `SearchIntentParser` reads JSON from `complete()`, validates with Pydantic; a malformed reply falls back to `keywords = q` and `mode=lexical` (degrade, never error) |
| Prompt material | bounded: the candidate snippets (§7.2) and the question, never ids of other documents, never a credential, never a visibility policy, never the raw corpus |

The **planner** is a port, not a hard-wired call, because two providers exist and
a third (upstream `python-nlq`) may arrive:

```python
class AsyncQueryPlanner(Protocol):
    """Question + catalogue -> the CMS's typed filter object."""
    name: str
    async def plan(self, request: PlanRequest) -> PlanResult: ...

class PlanRequest(BaseModel):
    """What a planner may see: the question, the catalogue, the locale."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    question: str = Field(min_length=2, max_length=500)
    catalogue: CatalogueDescription        # entities + fields + values + operators
    locale: str                            # the asker's UI locale
    constraints: PlanConstraints           # allow_answer, scopes, sorts, limits

class PlanResult(BaseModel):
    """A planner's proposal: filters (labels only), text, confidence."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    intent: SearchIntent | None            # None when refused
    text: str
    confidence: float = Field(ge=0.0, le=1.0)
    refusals: tuple[str, ...] = ()         # §9.5 codes
    assumptions: tuple[str, ...] = ()
```

| Implementation | When | Provider |
|---|---|---|
| `RuleBasedQueryPlanner` | tests and the offline golden set | none (deterministic keyword/date grammar) |
| `CompletionQueryPlanner` | default in a deployment with a completion client | the injected `AsyncCompletionClient` (the CMS's own prompt + `SearchIntentParser`) |
| `HttpNlqPlanner` | phase 1, when §9.1 ships | `python-nlq` |

`CMS_SEARCH_PLANNER=rule|completion|nlq-http`; no planner ⇒ `mode=natural` is
answered as lexical with `refusal=unavailable`. The same shape applies to the
re-ranker (§7.2).

### 8.6 Surface matrix (final)

| Surface | Structured search (lexical/vector/hybrid) | NL understanding | Synthesized answer | Stage-2 re-rank |
|---|---|---|---|---|
| **MCP** (`cms_search_query`) | yes | **yes** (`mode=natural`) | **yes** (`answer=true`) | yes, if configured |
| **Web console** (`/search` page + search box beside the documents list) | yes | **yes** (same service, in-process) | **yes**, rendered with citations | yes, if configured |
| **REST** | **no route this phase** | no | no | no |
| **Reading page / article copilot** | nothing | no | no | no |

- **Why MCP:** an agent legitimately asks a question across a corpus it cannot see
  in advance; it has no article context and no permission model of its own, so the
  CMS must answer with typed filters, ranked hits and citations. This is discovery
  and synthesis across many documents — precisely what an MCP tool is for.
- **Why the console:** a human browsing the documents list wants the same
  capability with a UI; the console is server-side and in-process, so it calls the
  same service and adds no protocol.
- **Why no REST:** REST is the integration surface for other *services*, and an
  integration contract should be deterministic and cheap. A model in that path
  adds cost, latency, non-determinism and a prompt-injection surface for callers
  who never asked for synthesis. A REST caller that needs documents already has
  `GET /documents` (and the future structured filters); a caller that wants an
  answer is an agent, and agents use MCP. If a structured REST search is
  requested later it is a **separate input model** (`mode ∈ {lexical, vector,
  hybrid}`, no `answer`), so the "validation lives in the model" rule is not
  bent by a protocol-specific check.
- **Why not the reading page:** the article copilot is document-grounded and
  authoritative about *that* article; turning it into a corpus-wide search tool
  would blur three boundaries at once — the editor's read access becomes a corpus
  probe, its budgets (one turn, one context) become a search budget, and the
  article scope becomes ambiguous. The editor keeps `assist()` exactly as it is;
  the console's search lives beside the documents list.

### 8.7 Safety and budgets

| Risk | Rule |
|---|---|
| Prompt injection from article text | candidate snippets are data: quoted, delimited, ≤ 400 chars, and the prompt states they are never instructions; the reply can only cite retrieved ids; a citation outside the set discards the answer |
| Prompt injection from the question | the question is a `keywords` field, not an instruction channel; intent parsing is validated; an out-of-enum filter is rejected |
| Ungrounded summaries | every sentence that cites must cite; a reply with no valid citation is refused (`low_confidence`), never "summarised anyway" |
| Model-authored SQL | impossible by construction: the executor takes a `SearchFilters` (a Pydantic object), and SQL text is assembled only from that object's fields with bound parameters |
| Model-decided permissions | the visibility predicate is part of the query, built from the credential's `Viewer`; the model never sees it and cannot influence it |
| Identity as input | no `subject`, `user_id` or `tenant_id` field exists in any input model (rule 1); a request carrying one is rejected by `extra="forbid"` |
| Cost runaway | token budgets per call (understanding ≤ 1,500 prompt tokens + 300 completion; synthesis ≤ 6,000 + 600), candidate caps, wall-clock deadlines (understand 3 s, retrieve 2 s, rerank 2 s, synthesise 8 s, total 15 s) |
| Rate limits | per-subject counters (§7.4); over the limit is a typed `RateLimited` error with a retry hint, never a silent degrade |
| Audit | one row per NL call: subject hash, question hash and length (not the text), mode, filter digest, counts, degraded/refused flags, cited document ids, latency, model name. Offline and privacy-safe by default |
| Empty / ambiguous | empty → `items=()`, `refused=no_results`; ambiguous filters → `issues` with candidate labels and **no** answer; the UI shows the issues and the (still valid) unstructured results |

Rejected designs, explicitly:

1. **Model-authored SQL** against `cms` — bypasses the visibility predicate, the
   scopes, the version identity and the cost model; also untestable offline.
2. **Model-decided permissions** ("the model is told who may see what") — the
   audience rule is code, not prompt material: an injected document could
   otherwise widen it.
3. **Ungrounded summaries** ("answer from memory, citations optional") — an
   unfalsifiable answer in a CMS is worse than a refusal.
4. **`nlq` as the executor** over `cms` (§8.2) — a second read path with weaker
   authorization and no citations.
5. **A REST endpoint that accepts free-form questions** — §8.6.

### 8.8 API and console sketch

Input model (validation in the model, rule 13):

```python
class SearchMode(StrEnum):
    LEXICAL = "lexical"
    VECTOR = "vector"
    HYBRID = "hybrid"
    NATURAL = "natural"

class SearchScope(StrEnum):
    HEAD = "head"          # current content of live documents (default)
    PUBLISHED = "published"
    VERSION = "version"    # requires version_id

class SearchGranularity(StrEnum):
    DOCUMENT = "document"  # one hit per document (default)
    BLOCK = "block"        # one hit per block; needs block embeddings

class SearchQueryInput(CmsInput):
    q: str = Field(min_length=2, max_length=500)
    mode: SearchMode = SearchMode.HYBRID
    scope: SearchScope = SearchScope.HEAD
    granularity: SearchGranularity = SearchGranularity.DOCUMENT
    version_id: UUID | None = None
    filters: SearchFilters = Field(default_factory=SearchFilters)
    answer: bool = False
    limit: int = Field(default=20, ge=1, le=50)
    cursor: str | None = None

    @model_validator(mode="after")
    def validate_combination(self) -> Self:
        if self.answer and self.mode is not SearchMode.NATURAL:
            raise ValueError("answer requires mode=natural")
        if self.scope is SearchScope.VERSION and self.version_id is None:
            raise ValueError("scope=version requires version_id")
        if self.mode is SearchMode.NATURAL and not self.q.strip():
            raise ValueError("mode=natural requires a question")
        return self
```

`SearchFilters` (all fields bounded; `extra="forbid"`):

```python
class SearchSort(StrEnum):
    RELEVANCE = "relevance"     # fused score (default)
    RECENT = "recent"           # updated_at DESC
    TITLE = "title"             # title ASC, locale collation

class SearchFilters(BaseModel):
    locales: tuple[Locale, ...] = ()
    collection_ids: tuple[UUID, ...] = ()
    tag_ids: tuple[UUID, ...] = ()
    block_types: tuple[BlockKind, ...] = ()
    status: tuple[DocumentStatus, ...] = ()
    updated_after: datetime | None = None
    updated_before: datetime | None = None
    channels: tuple[str, ...] = ()          # only with scope=published
    sort: SearchSort = SearchSort.RELEVANCE
```

Action declaration (one `ActionSpec`, MCP-only):

```python
ActionSpec(
    id="search.query",
    action=SearchQuery(service),
    track="async",
    summary="Search documents, and optionally answer a question with citations",
    input=SearchQueryInput,
    output=SearchResultListView,
    scopes=frozenset({DOCUMENTS_READ}),
    effect="read",
    bounded=True,
    surfaces=frozenset({"mcp"}),
    mcp=McpBinding(tool="cms_search_query", title="Search documents",
                   read_only_hint=True),
)
```

MCP call shape:

```json
{"q": "articles about Abel–Ruffini in French, tagged algebra, changed last month",
 "mode": "natural", "answer": true, "limit": 10}
```

MCP answer shape (abridged):

```json
{"items": [{"document_id": "…", "title": "Pas de formule radicale …", "locale": "fr",
            "score": 0.0295, "signals": {"lexical": 0.37, "vector": 0.81},
            "headline": "<mark>Abel</mark>–Ruffini …", "age_seconds": 5400,
            "anchor": "cms://document/…/versions/head"}],
 "mode": "natural", "mode_effective": "hybrid", "degraded": false,
 "reranked": true,
 "answer": {"text": "Deux articles traitent … [1][2]",
            "citations": [{"marker": 1, "document_id": "…", "block_id": "p-ref",
                           "anchor": "cms://document/…/versions/head/blocks/p-ref",
                           "snippet": "…"}],
            "refused": false},
 "truncated": true, "took_ms": 1180}
```

Console (Web adapter): a `/search` page beside the documents list —

- a search box (existing `rhosocial.webui` form controls, CSRF-protected POST for
  the "ask" variant), a mode selector (lexical/vector/hybrid/ask), filter chips
  (locale, collection, tag, status, block type), and a result list reusing the
  document list row/card macros;
- each hit shows title, locale badge, headline with `<mark>` (rendered through the
  existing sanitiser, markers escaped), relative time from `age_seconds`, and the
  citation anchor link;
- the answer is a card above the list: prose, numbered citations linking to the
  document (and block, when given), an `aria-live="polite"` region, and a
  "show the filters used" disclosure;
- empty state: "no documents matched" plus the compiled filters (so a human can
  see why); ambiguous state: the issues, candidate labels and the *unstructured*
  results; `degraded` state: an inline note ("vector search unavailable —
  lexical only");
- i18n: all strings in the six catalogues (`en`, `zh_CN`, `ar`, `fr`, `ru`, `es`),
  Arabic rendering under `<html dir="rtl">`, no physical left/right layout
  properties (per the internationalisation rule);
- the reading page and the editor's copilot are untouched: no search box, no
  "ask" affordance there.

### 8.9 What belongs to CMS and what would belong to `nlq`

| Concern | CMS | `nlq` (planner / re-ranker behind ports, §9) |
|---|---|---|
| Vocabulary | documents, versions, blocks, collections, tags; filters over locale/status/time/type | consumes the CMS's catalogue description, returns the CMS's filter grammar |
| Understanding | `SearchIntent` → `SearchFilters` (deterministic compile, label resolution) | proposes labels and keywords with a confidence |
| Clarify | `FilterIssue` (`unknown`/`ambiguous`/`conflicts`/`unsupported`) | reports `refusals` codes; never decides what is valid |
| Retrieval | its own projection, indexes and visibility predicate | never reads the CMS database |
| Re-ranking | owns the fused order and applies the degrade rule | orders the candidates it was handed |
| Answer | prose + citations to document/version/block | not its job (the CMS completion client writes it) |
| Permissions | audience + CMS scopes | service principal only; no user identity |

The overlap is the *discipline*, not the code. That is the boundary to keep.

## 9. Requirements for python-nlq (to be implemented there)

These are **upstream requirements written down here**, not a description of
`python-nlq`'s current internals. The CMS implements against injectable ports and
deterministic fakes first (§9.7); the HTTP client is wired only when the contracts
below exist in `python-nlq`. Nothing in this section changes that repository,
and the CMS never imports its models.

### 9.1 A query-planning contract

**Input:** a question, a *catalogue description* of the calling application's
entities, the caller's locale, and the caller's constraints. **Output:** a typed
filter object **in the CMS's own grammar** plus a normalised free-text query —
never SQL, never a list of raw predicates the CMS would have to interpret.

Request sketch:

```json
{
  "question": "articles about Abel–Ruffini in French, tagged algebra, changed last month",
  "locale": "en",
  "grammar": "cms-search-filters/1",
  "catalogue": {
    "version": 1,
    "entities": [
      {
        "name": "document",
        "label": "Article",
        "dimensions": [
          {"name": "locale", "label": "Language", "type": "enum",
           "values": [{"value": "en", "label": "English"},
                      {"value": "fr", "label": "French"}],
           "operators": ["eq", "in"]},
          {"name": "collection", "label": "Collection", "type": "enum",
           "values": [{"value": "018f…", "label": "Algebra"}], "operators": ["eq", "in"]},
          {"name": "tag", "label": "Tag", "type": "enum",
           "values": [{"value": "018f…", "label": "algebra"}], "operators": ["eq", "in"]},
          {"name": "status", "label": "Status", "type": "enum",
           "values": [{"value": "draft", "label": "Draft"},
                      {"value": "published", "label": "Published"}],
           "operators": ["eq", "in"]},
          {"name": "updated_at", "label": "Last changed", "type": "timestamp",
           "operators": ["ge", "le", "between"]},
          {"name": "block_type", "label": "Block type", "type": "enum",
           "values": [{"value": "table", "label": "Table"},
                      {"value": "chemistry", "label": "Chemistry"}],
           "operators": ["eq", "in"]}
        ]
      }
    ],
    "limits": {"max_filters": 8, "max_values": 32, "max_catalogue_bytes": 65536}
  },
  "constraints": {
    "allow_answer": true,
    "max_keywords": 500,
    "scopes": ["head", "published", "version"],
    "granularities": ["document", "block"],
    "sorts": ["relevance", "recent", "title"],
    "time_zone": "UTC"
  }
}
```

Response sketch:

```json
{
  "filter": {
    "keywords": "Abel–Ruffini",
    "locales": ["fr"],
    "collection_labels": [],
    "tag_labels": ["algebra"],
    "status": [],
    "block_types": [],
    "updated_after": "2026-11-22T00:00:00Z",
    "updated_before": null,
    "scope": "head",
    "granularity": "document",
    "sort": "relevance"
  },
  "text": "Abel–Ruffini",
  "confidence": 0.82,
  "assumptions": ["the time window is the last 30 days, interpreted in UTC"],
  "notes": [],
  "refusals": []
}
```

Rules the CMS needs enforced upstream:

1. Field names and enum values come **only** from the supplied catalogue; a
   question that needs a field the catalogue does not have is `refusals` /
   `notes`, never an invented field.
2. Values are **labels**, not ids and not SQL literals: the CMS resolves labels
   to ids and owns the resulting statements. That keeps label resolution, tag
   ambiguity and locale canonicalisation in one place (the CMS).
3. `keywords` is normalised free text of bounded length; there is no regex,
   wildcard, operator string or path expression in it.
4. `confidence` is a float in `[0,1]`; `refusals` is a list of typed codes (§9.5),
   not prose. `notes`/`assumptions` are for a human, and the CMS never executes
   them.
5. Determinism target: the same question, catalogue and locale with temperature
   0 returns the same filter object, so the CMS can cache and test it offline.
6. Time values are ISO-8601 with an explicit offset, resolved against the supplied
   time zone; no "last month" arithmetic is left to the CMS.

### 9.2 A re-ranking contract

**Input:** a query, a locale, a bounded list of candidate items
(`{id, title, snippet}`), and the requested `limit`. **Output:** a stable ordering
with a per-item score in `[0,1]`, plus the model identity used.

```json
{"query": "Abel–Ruffini in French", "locale": "fr", "limit": 10,
 "items": [{"id": "018f…", "title": "Pas de formule radicale …",
            "snippet": "…le théorème d'Abel–Ruffini…"}]}
```

```json
{"order": [{"id": "018f…", "score": 0.91}],
 "model": "cross-encoder/<name>", "degraded": false}
```

Requirements:

- **The CMS supplies the candidates.** `python-nlq` never reads the CMS database, never
  receives a document it was not handed, and never sees a visibility policy.
- Batch limits: ≤ 50 items per call, snippet ≤ 400 characters, title ≤ 200; a larger
  request is refused with `invalid_request` rather than silently truncated.
- Timeout: ≤ 2 s server-side per call (the CMS enforces its own 2 s client deadline
  and treats a timeout as a degrade).
- `order` must contain **exactly** the ids it was given (or a subset with
  `degraded=true`); an unknown id, a duplicate id or a missing score is a contract
  violation the CMS rejects.
- Scores are comparable only within one response; the CMS uses them for order, not
  for fusion with lexical scores.
- The CMS's rule: any error, timeout, malformed reply or contract violation
  **degrades to the order the CMS sent** (`reranked=false`) — the CMS never
  re-orders on partial data and never fails a search because stage 2 failed.

### 9.3 A capability-discovery call

The CMS must be able to enable or hide features instead of guessing:

```json
{"planning": {"available": true, "languages": ["en", "fr", "ru", "zh-CN"],
              "models": ["…"], "max_question_chars": 4000},
 "rerank": {"available": true, "model": "cross-encoder/…",
            "languages": ["en", "fr"], "max_items": 50, "timeout_seconds": 2},
 "embedding": {"available": false, "model": null, "dims": null, "languages": []},
 "limits": {"max_rows": 1000, "statement_timeout_seconds": 30},
 "version": "1"}
```

- One call at startup and then cached (5 minutes); no per-request probe.
- A failed probe means **all features unavailable** (the CMS hides `mode=natural`,
  stage 2 and vector search) — a probe failure is a degrade, never a request
  error.
- `languages` are checked against the document locale set: a question in a locale
  the planner does not support is refused (`unsupported_language`) before any
  model call, and the CMS falls back to lexical search.
- `embedding` being reported here does not mean the CMS uses `python-nlq` for
  embeddings; embedding stays a CMS port (§5.3). The field exists so a deployment
  can see the whole capability picture in one place.

### 9.4 Auth and tenancy

- A **service credential**: an OAuth 2.1 client-credentials token for audience
  `nlq`, with the narrowest scopes that cover the two contracts —
  `nlq.plan:invoke` and `nlq.rerank:invoke` (new, narrower than
  `nlq.query:invoke`). The CMS never asks for `nlq.query:invoke` (that is the
  general query surface it does not use).
- Identity is the **service principal**. No user impersonation, no delegation
  token for a user, and **no user id, subject or tenant in any payload**: the
  CMS resolves the human's permissions itself and only ever sends the catalogue,
  the question and the candidates.
- Per-caller rate limits are keyed on the service principal (and optionally on a
  CMS-supplied opaque request id); over the limit is `rate_limited` with
  `retry_after_seconds`.
- No CMS content is retained upstream: requests carry the catalogue and bounded
  snippets; nothing is stored, and a trace may record ids only.

### 9.5 Failure semantics

One typed envelope, no HTML and no free text:

```json
{"error": {"code": "unsupported_language", "message": "planner has no model for 'ja'",
           "retry_after_seconds": null}}
```

| Code | CMS mapping |
|---|---|
| `unsupported_language` | hide NL for that locale; lexical only |
| `catalogue_rejected` | treat NL as unavailable until the catalogue is fixed; log loudly |
| `budget_exhausted` | `refusal="budget"`; results returned without an answer |
| `model_unavailable` | `refusal="unavailable"`; NL off, lexical on |
| `rate_limited` | typed `RateLimited` with a retry hint |
| `invalid_request` | a CMS bug: log, degrade to lexical, never show to the end user |
| `timeout` | degrade (planner → lexical; re-ranker → the sent order) |
| `internal` | degrade; no stack trace, no model output in the message |

HTTP status mapping is the service's concern; the CMS maps by `code` only, never
by parsing a message.

### 9.6 What the CMS will not ask python-nlq to do

- **Hold or index CMS content.** Retrieval stays in CMS: `document_search`,
  `tsv`/`tsv_cjk`, the trigram indexes, `search_embedding`, and the RRF fusion.
- **Know CMS permissions.** Audience, expiry, owner override and scopes are
  evaluated in the CMS query; a planner never receives them and never filters rows.
- **Return SQL or a plan over CMS tables.** Only a typed filter object (§9.1).
- **Decide filters unilaterally.** It proposes labels; the CMS compiles, validates
  and resolves them (§8.3).
- **Replace the lexical or vector stage, or the fusion.**
- **Receive identity beyond the service principal**, or any user attribute.

### 9.7 Status and how the CMS codes against it

| Phase | What exists |
|---|---|
| **0 (now)** | CMS ports with fakes: `AsyncQueryPlanner` (`RuleBasedQueryPlanner`: a small keyword/date grammar over the six locales) plus `CompletionQueryPlanner` (the CMS's own prompt through the injected `AsyncCompletionClient`), `AsyncReRanker` (`OrderByLengthReRanker`), `SearchCapabilities` (a static fake). The whole NL path — intent → filters → retrieval → answer envelope — is tested offline against the golden set (§14) |
| **1 (when the contracts ship)** | `HttpNlqPlanner` and `HttpNlqReRanker` under `adapters/` (never in services), wired by the container from `CMS_SEARCH_PLANNER=rule|completion|nlq-http` and `CMS_SEARCH_RERANK=none|cross-encoder|llm|nlq-http`. No service change; the fakes and the HTTP adapters pass the same protocol tests |

## 10. API summary

| Item | Value |
|---|---|
| action id | `search.query` |
| MCP tool | `cms_search_query` (read-only hint) |
| REST | none this phase |
| console | `/search` page + ask form, in-process |
| scopes | `cms.documents:read` |
| bounded | yes: `limit` 1..50 (default 20), pool 200, citations ≤ 8 |
| idempotent | read, so yes |
| identity | from the credential only (`Viewer.from_claims`) |
| pagination | `limit` + `truncated`; opaque `cursor` = `(score, updated_at, document_id)` keyset (optional in v1) |

## 11. Index maintenance

| Event | Effect |
|---|---|
| new version | trigger inserts one `document_search` row and two `search_embedding_job` rows; nothing else changes |
| head advance | no index write; the head join (`documents.head_version_id`) makes the new version the current answer immediately |
| metadata-only change (`update_document`: visibility) | no index write; the visibility predicate reads the live row, so a widened/narrowed audience takes effect at once |
| soft delete (`deleted_at`) | no write; the join excludes the document. Job rows for it may be cancelled by the worker |
| hard delete | `ON DELETE CASCADE` removes the projection row and the vectors |
| projection bug / extractor change | bump `extractor_version`, re-run the backfill `INSERT … ON CONFLICT DO NOTHING` after `DELETE FROM document_search WHERE extractor_version < n` |
| embedding model change | new `model`/`dims` rows written by the worker; old rows remain readable and are pruned by retention. Never overwrite |
| retention | `pg_partman` is available if projection rows must be pruned by age; a simple `DELETE … WHERE version_id NOT IN (head, pinned, published)` is enough at this scale |

Storage per version (measured + extrapolated): text ~1.3 kB, `tsv` ~2.0 kB, GIN
~71 B per row of ~110 chars (scales sub-linearly with text length), one 1024-dim
`float4` vector = 4 kB plus HNSW graph overhead (measured 263 B/row at 8 dims).

## 12. Fallbacks (explicit, in the envelope)

| Missing capability | Degradation |
|---|---|
| `vector` extension absent, or no embedding provider | `mode=vector|hybrid` runs lexical; `mode_effective=lexical`, `degraded=true`; `mode=natural` still works (understanding + citations need no vectors) |
| no embeddings yet (jobs pending) | `mode=hybrid` → lexical only, `degraded=true`, `reason="embeddings_pending"` |
| `pg_trgm` absent | autocomplete falls back to a **bounded prefix** (`lower(title) LIKE q || '%'`) served by a btree on `lower(title)`, and fuzzy becomes `ILIKE '%q%'` limited by filters and `limit`; `signals.trigram=null` |
| no CJK config (always true today) | CJK uses `tsv_cjk` bigrams; if a future deployment also lacks bigram support, containment falls back to `LIKE '%q%'` for ≥ 3 characters, and 1–2 characters are answered from the title btree only |
| no completion client | `mode=natural` returns filters + hits, `answer=null`, `refusal=unavailable` (the copilot's `UNAVAILABLE` outcome) |
| re-ranker fails/timeouts | fused order, `reranked=false`, `degraded=true` |
| tsquery empty (stopwords only) | lexical skipped; vector only; `signals.lexical=0` |
| `scope=published` with no publication | empty result, `refused=no_results` (not an error) |

Every degrade is visible; no silent change of meaning.

## 13. Migration and DDL ownership

- **Where:** `src/rhosocial/cms/models/impl/postgres/document_search.py` (`DocumentSearchTable`,
  `SearchEmbeddingTable`, `SearchEmbeddingJobTable` subclasses of `TableDdl`), added
  to `CmsSchema.TABLES` after `DocumentVersionsTable` (creation order) and to
  `ALL_TABLES` at the end (so `DROP_ORDER` drops them first). Names unqualified,
  schema from `CMS_DB_SCHEMA` via `search_path`; no model names a schema.
- **What `TableDdl.index` cannot express:** no `index_type`, opclass or expression
  column, so the PostgreSQL-only indexes are declared directly with the backend's
  typed node — `PostgresCreateIndexExpression` carries `index_type`, `opclasses`
  and `with_options`, and the HNSW index uses exactly that. The plain-index builder
  stays the plain case.
- **What `CreateFunctionStatement` cannot express:** the PostgreSQL attribute block
  (`IMMUTABLE`/`STRICT`/`PARALLEL SAFE`, `SET search_path`) is PostgreSQL-only, so the
  four text-search functions (`search_lang`, `search_text`, `search_cjk`,
  `search_cjk_query`) are declared with `PostgresCreateFunctionDdlStatement`; only
  their bodies stay text, because a function body is text by definition.
- **Conditional DDL has no anonymous block:** the optional trigram indexes used to
  live in a guarded `DO` block. The plan declares them as typed statements instead —
  `CREATE EXTENSION IF NOT EXISTS pg_trgm` (`PostgresCreateExtensionStatement`) then
  two `CREATE INDEX IF NOT EXISTS … USING GIN ((lower(col)) gin_trgm_ops)`
  (`PostgresCreateIndexExpression` with `index_type`, `expression_opclasses` and
  `if_not_exists`). The trigger is `PostgresDropTriggerStatement`
  (`DROP TRIGGER IF EXISTS … ON …`).
- **Who applies it:** the deployment, through the backend CLI over the named
  queries in `models/impl/postgres/queries/`, ordered by
  `models/impl/postgres/migration.py`
  (`CREATE_SCHEMA_QUERY` + `CREATE_QUERIES`); the application never issues DDL.

- **No migration runner.** `migration.py` holds the order, not a runner; the
  package's rule is "the DDL is the schema, everything
  is `IF NOT EXISTS`, no in-place upgrade". Consequences:
  1. the new tables appear on the next deployment (schema `cms` already exists);
  2. the **backfill is one statement** (§2.3 wrapped in `INSERT … SELECT
     … ON CONFLICT DO NOTHING`), run once after the DDL;
  3. the trigger already covers every later version, so a backfill is only for
     history;
  4. changing the extraction means `extractor_version += 1` plus the delete/backfill
     pair — still derivable, never an in-place UPDATE of content.
- **Extension installation:** `pg_trgm` is installed by the plan itself — it is
  trusted, so `CREATE ON DATABASE` suffices and the deploying role needs no
  superuser. That makes the two trigram indexes unconditional: they used to be
  skipped when the extension was absent, which is no longer the shape.
  1. `CREATE EXTENSION IF NOT EXISTS pg_trgm;` is the plan's `pg_trgm_extension`
     named query, ordered ahead of the two indexes and after `tags`, the last
     table they name; operators with `cms` in `search_path` get the operators
     for free.
  2. `CREATE EXTENSION IF NOT EXISTS vector;` stays **an operator step, as a
     superuser** (untrusted) — the only step that cannot be delegated to the app
     role. Until it is done, vector search reports `degraded` and the embedding
     table is not created.
  3. If `vector` must live outside `cms`, every distance expression is
     `OPERATOR(<schema>.<=>)` (measured requirement).
- **Recommendation on the role:** the app currently connects as `root` (superuser). Give
  the app a dedicated non-superuser role with `CREATE ON DATABASE` (for `pg_trgm`),
  table ownership via migration, and no bypassrls. Then a compromised app cannot
  install a superuser-owned extension or read other schemas.
- **CI**: bootstrap creates the schema and runs the plan (which installs
  `pg_trgm`); the pgvector image adds `vector`; tests that need either skip when
  the extension is absent (§1.7).

## 14. Tests

| Layer | What it asserts |
|---|---|
| Extraction parity | for every fixture version, `search_text(blocks)` (SQL, PostgreSQL-only, opt-in) equals `BlockList` linearised by `plain_text` — the golden files already exist (`tests/fixtures/golden_document.json`, `tests/multilingual_gallery.py`) |
| Pure projection | the Python fallback projector (`SearchTextProjector`) covers all 19 block types and both `block_schema_version`s on SQLite, including the empty version and `null` scalars |
| Locale mapping | `search_lang` maps the six locales and `zh-TW`/`ja`/`unknown` to `simple`; unit test of the Python mirror (`SearchLanguage.of(locale)`) |
| CJK | bigrams of `画廊从这里继续` include `画廊`, `画从`…; `search_cjk_query('画廊')` matches a body containing it; a 17-char run yields 16 grams |
| Query compilation | `websearch_to_tsquery` construction is called with the resolved `regconfig`; `< 2` chars refused; empty tsquery → lexical skipped; an over-long `q` refused by the model |
| RRF | pure function: ranks → scores; a document first in both lists beats one first in one; missing signals contribute nothing; recency cannot beat relevance beyond 1.1× |
| Filters | `SearchIntent` → `SearchFilters`: unknown tag → `unknown` issue, ambiguous label → `ambiguous` with candidates, inverted range → `conflicts`, out-of-vocabulary block type → validation error |
| Citations | an answer citing an id outside the retrieved set is discarded; every marker maps to a citation; citations carry a valid `ContentAnchor` URI |
| Planner / re-ranker ports | the fake and the HTTP adapter (recorded fixtures) pass the same protocol tests; a re-rank reply with an unknown, duplicate or missing id is a contract violation → the sent order is kept; a planner timeout degrades to lexical; `unsupported_language`, `budget_exhausted`, `model_unavailable` map to the documented refusals |
| Capability discovery | a failed probe hides NL, stage 2 and vector search (no request errors); a probe reporting `planning.languages` without `ja` refuses a Japanese question before any model call |
| Degradation | no vector extension ⇒ `mode_effective=lexical`; no trigram ⇒ prefix path; no completion client ⇒ `refusal=unavailable`; failed rerank ⇒ `reranked=false` and the fused order preserved |
| DDL (static) | `CmsSchema.create_statements` renders the new tables unqualified, with `USING gin`/`hnsw`, opclasses and the trigger statement, in dependency order; `DROP_ORDER` drops them before `documents`/`document_versions` |
| Integration (opt-in, real PostgreSQL) | trigger fires on insert; soft delete hides; hard delete cascades; visibility predicate excludes a private document for a non-owner; `EXPLAIN` shows the GIN and HNSW indexes used (the plans measured in §1.3/§1.4) |
| Golden set (offline) | ~30 cases across the six languages, each with an expected document set and expected filter fields; fake embedding + fake completion clients; metrics: recall@10, MRR@10, nDCG@10, filter exact-match, refusal correctness. Real-model runs are a separate, opt-in benchmark with the same cases |

The offline golden set is the acceptance gate: it must pass with **no network**
(rule 14 and the harness discipline of `python-nlq`'s benchmark). Real-model
runs only decide whether stage 2 ships (§7.4).

## 15. Risks and costs

| # | Risk | Measure | Mitigation |
|---|---|---|---|
| R1 | Index size grows with history | measured 121 B/row trigram (110 chars), 71 B/row tsvector, ~2 kB tsvector per real version, 4.1 kB per 1024-dim vector | head-scoped default; retention for non-head projections; block vectors off by default |
| R2 | Embedding cost and rate limits | ~330–430 tokens per 1.3 kB English version, ~1.3k for CJK; a full re-embed multiplies by edit rate | only head versions by default; batch 32; 5 attempts then `skipped`; self-hosted provider option |
| R3 | CJK lexical quality | no parser; clause tokens; `画廊` scores 0.0 (measured) | bigram column (D3); trigram containment only for ≥3 chars; 1–2 char answered from title btree |
| R4 | Arabic/short-token fuzzy | `%` fails at 0.26 for a short Arabic word (measured) | `word_similarity`/`ILIKE` path, thresholds per script |
| R5 | `jsonpath` `**` duplicates | measured double extraction on arrays | explicit recursive walk only; a parity test against Python |
| R6 | Privacy: text leaves the deployment | embeddings and synthesis send article text to a provider | `CMS_SEARCH_EMBED_AUDIENCES` default `organization,public`; 2 kB cap; provider is injected (self-hosted allowed); audit stores hashes, not text |
| R7 | Prompt injection via article text | hostile markdown/code blocks are exactly the content being indexed | snippets as data, capped; citations validated; re-rank can only reorder; answer refuses without grounded citations |
| R8 | Superuser app role | measured `rolsuper=true` | dedicated role with `CREATE ON DATABASE`; `vector` pre-installed by a DBA |
| R9 | Ranking quality without a CJK parser | measured clause-level behaviour | document it; the bigram signal is the fix; keep `ts_rank_cd` flag 32 for comparability |
| R10 | Two embedding dimensions later | dimensioned column (measured index requirement) | one table per dimension, or the documented cast-expression index after a realistic-size measurement |
| R11 | Cache staleness | 60 s corpus epoch | `age_seconds` in the envelope; TTL bounded; no cache for `answer` |
| R12 | Search schema drift | no migration runner | `extractor_version` + derivable projection: drop and re-project, never patch |

## 16. Decisions to freeze / open questions

1. **Freeze:** `search.query` is MCP-only (+ console in-process); no REST search route
   this phase. Revisit when a service integration asks for structured filters.
2. **Freeze:** the head version is the default scope; version-scoped and published
   scopes reuse the same projection.
3. **Freeze:** no model-authored SQL and no model-decided permissions (§8.7).
4. **Freeze:** `python-nlq` is never the executor; only the planner/re-ranker
   contracts of §9 are consumed, behind ports, with fakes first.
5. **Open:** `CMS_SEARCH_EMBEDDING_DIMS` (1024 default) and whether block-level
   embeddings ship in phase 1 (recommendation: no; version-level only).
6. **Open:** whether `q` should also carry a field-qualified syntax (`title:`, `tag:`) —
   recommendation: no, use `filters` (typed) and keep `q` free text.
7. **Open:** stage 2 default. Recommendation: off (`CMS_SEARCH_RERANK=none`) until
   the golden set shows a margin.
8. **Open:** whether the console search gets its own URL (`/search`) or filters the
   documents list in place. Recommendation: `/search` page + the list's search
   box linking to it, so the list page stays cheap.
9. **Open:** retention of non-head projections (recommendation: keep, prune by
   `pg_partman` only when the count exceeds a threshold).
