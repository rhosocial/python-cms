# Tags

- Date: 2026-12-22
- Status: design (not implemented)
- Branch: `feature/app-shell`
- Related: `knowledge-platform.md` (§3.3 tags, §3.6, §3.7, §4, §9, §10),
  `content-anchor.md`
  §3 (name folding), `i18n.md` §2–§3

## 1. Current state

### 1.1 The document field (the only tag write path)

`Document.tags` is a field of the **document**, not of its immutable versions:

- `src/rhosocial/cms/domain/documents.py:115` — `tags: tuple[str, ...] = ()`;
  `:106` — `MAX_TAG_LENGTH = 50`; `:145-148` — uniqueness by exact string,
  non-empty, `len <= 50`. There is no trimming, no NFC normalisation and no
  case folding: `"Rust"` and `"rust"` are two distinct, legal tags.
- `src/rhosocial/cms/models/document.py:33,45` — `tags` is one of the JSONB
  fields (`__jsonb_fields__`), typed `list[str]`.
- `src/rhosocial/cms/models/impl/postgres/documents.py:64` — `"tags" JSONB NOT NULL DEFAULT '[]'`.
- `tests/test_schema.py:63` and `tests/test_content_schema.py:121-122` pin that
  column and the `tags` → `document_tags` creation order.

`DocumentVersion` (`domain/versions.py`) and `Draft` (`domain/drafts.py`) carry
the content snapshot (title, summary, blocks) but **no tag field at all**:
there is no version-level tag.
The head-change writer copies the document's tags on every head advance
(`repositories/documents.py:536`, `row.tags = updated.tags`) — but only because
every head change replaces the whole `Document`; `save()` never changes tags
(`domain/editing.py:117-142`).

Write paths that touch tags today:

| Path | Writes tags? | Where |
|---|---|---|
| `document.create` | yes, at creation only | `inputs.py:157`, `services/content.py:217` |
| `document.save` / autosave / restore / suggestion accept | no | `editing.py:117-142`, `:144-172`, `:174-223` |
| `document.share` | no (visibility only) | `services/content.py:339-361` |
| `document.metadata` | not implemented | `DocumentMetadataInput` exists (`inputs.py:217-223`) but no `ActionSpec` uses it |

Read paths that touch tags today:

- `repositories/documents.py:96` and `:122` — the row mapper copies the JSONB
  list into/out of `Document.tags`.
- `views.py:49,73` — `DocumentView.tags: tuple[str, ...]`.
- `adapters/web/templates/editor.html:581-586` — the editor "Meta" rail renders
  the tags **read-only** as `<span class="chip">`; the panel itself is declared
  read-only at `:576` (`web.meta.readonly_hint` = "Title and content are edited
  in the canvas.").
- `controllers/web.py:1223-1255` — `FeedEntry` is built from the document/version
  but **does not carry tags**, so live RSS/Atom feeds emit no `<category>`.
  `site/feed.py:173,218,253` does emit categories for `PublishedArticle`, but
  that module is only exercised by `tests/site_support.py`; `controllers/web.py`
  uses `adapters/feed/feed.py`, whose `FeedEntry` (`feed.py:141`) has no tags.

Web surfaces that do **not** show tags: `documents.html` (list) and
`document.html` (reading page) have no tag markup; `structured_data()`
(`adapters/web/pages.py:1302-1314`) emits no `keywords`.

### 1.2 The vocabulary model — declared but unused

- `Tag` (`domain/collections.py:743-757`): `id`, `name` (`MAX_NAME_LENGTH = 100`),
  `created_by`, `created_at`. No normalisation, no validator, no `updated_*`.
- `TagAssignment` (`domain/collections.py:760-769`): `id`, `document_id`,
  `tag_id`, `assigned_by`, `assigned_at`.
- `TagModel` / `DocumentTagModel` (`models/tag.py`, `models/document_tag.py`) are
  registered in `MODELS` (`models/__init__.py`) but **no repository, service or
  action reads them**.
- `DocumentRowMapper.to_tag/from_tag/to_tag_assignment/from_tag_assignment`
  (`repositories/documents.py:295-339`) are exercised only by the mapper round-trip
  test (`tests/test_content_rows.py:77-87`); the repository port
  (`repositories/documents.py:406-444`) has no tag method.
- `schema/tags.py` / `schema/document_tags.py` mirror the models: `cms.tags`
  (`id`, `name VARCHAR(100)`, `created_by`, `created_at`, unique `ux_tags_name`
  on the **exact** name) and `cms.document_tags` (surrogate `id` PK, FKs to
  `documents`/`tags` both `ON DELETE CASCADE`, unique `(document_id, tag_id)`,
  index on `tag_id`). The DDL is tested (`tests/test_content_schema.py:65-78`)
  but no runtime code queries these tables.
- `tests/sqlite_support.py:41-160` — the SQLite test schema has **no `tags` or
  `document_tags` table**, proof that no test path reads them.

### 1.3 Other declared tag shapes

- `PublicArticle` / `PublishedArticle` carry `tags` (`site/contracts.py:134`,
  validation at `:154-155`); `site/feed.py` renders them.
- `tests/support.py:353-380` builders, `tests/site_support.py:63,83,99`
  (`"cms"`, `"guide"`, `"指南"`, `"cms & more"`, `"internal"`) and
  `tests/fixtures/golden_document.json:10-13` (`"golden"`, `"fixture"`) are the
  only seed data with tags. `tests/multilingual_gallery.py:79` uses `Language.tag`
  for the BCP 47 **locale**, not a document tag — different vocabulary.

`rg -n "tags|Tag" src tests` also matches unrelated vocabularies that must not
be confused with the taxonomy: `LanguageTag` / `LanguageTagRules`
(`domain/blocks.py:481-514`) and `Locale` (`domain/documents.py:38-73`) are
BCP 47 language tags; the HTML tag allowlist lives in `adapters/web/render.py`;
`X-Robots-Tag` is a response header (`adapters/web/pages.py:2182`); the KaTeX
and Mermaid vendor bundles are third-party code.

### 1.4 Constraints the design must respect

- Rule 2: `document_versions` is insert-only; content changes are new versions
  (`AGENTS.md` hard rules 2-3).
- Non-content metadata changes already work without a version
  (`Document.with_visibility`, `domain/documents.py:199-217`;
  `repositories/documents.py:568-584`), which is the precedent for operational
  classification.
- Rule 8: audience is not permission; every listing must still filter by
  `Document.is_visible_to(viewer)` (`domain/documents.py:167-174`).
- Rule 13: all inputs/outputs are typed models; validation lives in the model.
- Tables are unqualified; the schema is the deployment's `search_path`
  (`tables.py:9-13`, `models/base.py:5-7`). `CmsSchema` has **no migration path**
  (`models/impl/postgres/schema.py:31-32`), so data migration is an operational script.
- `NameRules.uniqueness_key` already defines the house folding discipline
  (NFC, then `casefold`; `domain/naming.py:69-77`, `content-anchor.md:127-129`).
  Tags must not invent a second one.

## 2. Decisions

### D1 — A normalised vocabulary, one table, no namespace/locale in v1

Introduce `TagRules` (new `domain/tags.py`, next to `Tag`; reuse
`NameRules.uniqueness_key` for the fold):

- **Canonical display `name`**: NFC, trim, collapse runs of whitespace to one
  space, strip at most one leading `#`, reject control characters (`\x00-\x1f`,
  `\x7f`), 1–50 characters after normalisation. Authored case is preserved.
- **`normalized_name`**: `NameRules.uniqueness_key(name)` (NFC + `casefold`).
  The unique constraint is on this column, never on `name`.
- **One bound**: `Tag.MAX_NAME_LENGTH = 50` to match
  `Document.MAX_TAG_LENGTH = 50` (`domain/documents.py:106`). The current
  vocabulary bound of 100 (`domain/collections.py:752`) is inconsistent with the
  document field and would make a vocabulary entry unassignable.
- **Uniqueness**: global across the deployment, not per collection — the current
  docstring is right (`schema/tags.py:4-5`); collections are curated
  compositions, tags are a cross-cutting facet.
- **Rename**: changes `name` (and `normalized_name`) in place; `id` never
  changes, so memberships and block references are untouched. A rename onto an
  existing `normalized_name` is `tag_name_conflict`, never a silent merge.
- **Merge**: explicit, never implicit. Re-point every `document_tags` row from
  source to target with `ON CONFLICT DO NOTHING`, then keep the source row as a
  **tombstone** (`merged_into_id = target.id`) instead of deleting it, so block
  snapshots that stored the source id keep resolving (see D3); the target's
  display name wins. Resolution follows one hop and counts ignore tombstones.
  Merge is `tag_state`-guarded against source == target and against merging a
  tombstone.
- **Delete / cleanup**: a tag is hard-deleted only when nothing can reference it
  any more — no `document_tags` row and no `block_tags` row. `tag.cleanup`
  therefore always consults both tables; block tagging (D3) ships together with
  the block projection so cleanup can never be blind to a version snapshot.
  A used tag never disappears behind its members' backs; `tag_state` asks for an
  explicit merge instead.
- **Usage count**: computed with `COUNT(*)` over `document_tags`; no
  denormalised counter. The vocabulary is small, counts are per listing page,
  and a cached counter would be a second truth to keep consistent across
  rename/merge/cascade. If profiling ever demands it, a materialised view is the
  extension, not a column with triggers.
- **Audit**: add `updated_by`, `updated_at` (nullable for legacy rows) so a
  rename/merge leaves a trace; `created_by/created_at` stay.

**No `locale` and no `namespace` in v1.** Reasons:

- Locale: a tag is a word, not a translated label. A French article and its
  English sibling should share `taxonomy`, otherwise cross-locale tag pages and
  translation-group navigation fragment. If localized labels are wanted later,
  they belong in a `tag_translations(tag_id, locale, label)` table — one tag id,
  one concept, many labels. Filtering by language is a query over the joined
  document's `locale`, which already exists.
- Namespace: a facet kind (`topic`, `person`, `license`) is either a typed
  metadata field or a separate relation; folding it into a string prefix
  (`ns:tag`) makes prefix parsing part of the grammar and breaks tags that
  legitimately contain `:`. The reserved extension is a future
  `namespace VARCHAR(50) NOT NULL DEFAULT ''` plus a unique
  `(namespace, normalized_name)` — existing rows remain valid because every row
  gets `''`.

### D2 — The assignment belongs to the document, not to a version

`document_tags` is keyed by `(document_id, tag_id)` and references
`documents(id)`, never `document_versions(id)`. Reasons, in order:

1. **Rule 2 forbids rewriting versions.** Tagging a version would make the tag
   set immutable the moment it is saved. Fixing a typo'd tag, merging two tags,
   or classifying a 2019 article today would each require a new version — a
   content change that changes no content. Classification is operational, like
   visibility (`domain/documents.py:199-217`) and metadata
   (`with_metadata`, `:219-241`).
2. **Retroactive classification is the point.** Adding `security` to an old
   article must not republish it; the tag page and search facet must see it
   immediately.
3. **Reads are document-level.** The feed, the documents list and the tag page
   all answer "which article is this?" by `document_id`; a per-version tag set
   would make every list join through the head, and make a published article's
   tags disagree with its head's tags.
4. **Rename/merge must not fan out into content.** With ids in
   `document_tags`, a rename is one row update. With names in version snapshots,
   every historical version would keep the old name (or need rewriting, which
   rule 2 forbids).

Consequence: `documents.tags` is not the source of truth. Reads **hydrate**
`Document.tags` from the mapping (see §6), so the domain value and the V/feed
shape stay `tuple[str, ...]` of current display names. A tag write updates
`documents.updated_at` / `updated_by` only; `revision` and `head_version_id`
do not move, and an optional `expected_revision` check follows the
`document.share` pattern (`services/content.py:352-359`) even though it does not
guard a head advance.

### D3 — Block-level tags live in the block `meta`, versioned; a projection table is derived

**Decision: attach tags to blocks through the existing namespaced extension
point**, `meta["x-cms-tags"] = {"tag_ids": ["<uuid>", ...]}` (the namespace
grammar is exactly `^x-[a-z][a-z0-9-]*$`, `domain/blocks.py:174`; the value is a
JSON object, `:188`). A `BlockTagRules` validator (max 8 ids per block, UUID
shape, unique) owns the payload; the editor/controller resolves typed names to
ids before the block list is saved, so the snapshot stores identities, not
mutable names.

Why the meta key wins over a `(document_id, block_id)` overlay:

- **It cannot dangle.** The block and its tag ids are written in one JSONB row;
  there is no second row to go stale when a block is deleted or a version is
  discarded. A `(document_id, block_id)` table has no possible FK target (blocks
  are not rows), so a deleted block would silently leave orphan classification.
  A tag id can only become unresolvable through an explicit hard delete, and
  D1 allows that only when nothing references it; a merge keeps a tombstone.
- **It is exactly the snapshot.** A block tag is an annotation of the content
  the author saved; reading version 7 must show version 7's block tags, not
  today's. An overlay keyed by the logical block would make every old version
  show the present's classification, which contradicts "a version is a complete
  snapshot" (`content-anchor.md:242-252`).
- **The extension point is already versioned and preserved verbatim** across
  every save (`domain/blocks.py:191-210`); no new write path, no new
  transaction, no reconciliation job.
- **Cost:** block facets cannot be answered from JSONB efficiently. That is a
  search concern, and the project already anticipates a "normalised projection
  table for retrieval" (`AGENTS.md`, domain decisions). When facets are needed,
  add **`block_tags(version_id, block_id, tag_id)`**, a *derived* append-only
  index written in the same transaction as the version insert and rebuildable
  from `document_versions.blocks`. Keying by `version_id` (which implies the
  document through its FK) avoids a redundant `document_id` column; keying by
  `(document_id, block_id)` alone is rejected because it turns a derived index
  into a mutable second truth. Block tagging and this projection ship together
  (phase 2): tag cleanup (D1) must be able to consult it.

What block tags buy: per-block search facets ("figures tagged `architecture`"),
targeted rendering (a block's own chips, or a "related" strip), and
cross-reference by tag at section granularity. They do **not** replace document
tags: document tags drive navigation, feeds and sitemaps; block tags annotate a
specific snapshot.

Rendering rule: block tags are shown only when a render request asks for them
(new `RenderOptions.show_block_tags`, default false). A tag id missing from the
vocabulary (deleted after the version was saved) is omitted at resolution time;
it is never an error, because old versions must stay readable.

### D4 — Interaction with collections, metadata schemas and audience

- **Collections**: the vocabulary is cross-collection; `tags` has no
  `collection_id` and no cascade from `collections`. A tag page lists articles
  from any number of collections and may combine `?tag=` with `?collection=`.
  Collection membership keeps owning order/role; tags never influence
  compilation.
- **Metadata schemas**: tags stay outside `CollectionSchema.validate_metadata`
  (`domain/collections.py`). A schema validates the `metadata` JSONB;
  tag names are a separate vocabulary with their own write action and their own
  uniqueness. If a collection must require a tag, that is a collection-level
  rule (a new declared field), not a JSON-Schema property that would bypass
  the vocabulary.
- **Audience**: tags are classification, not permission. Every tag listing and
  tag page applies the same `Viewer` filter as `document.list`; a tag page can
  never widen visibility. Usage counts are computed **over the documents the
  requesting surface admits**, not globally: otherwise a private article's
  `internal` tag would leak its existence through a public count. Public
  surfaces additionally require an active publication pointer and
  `public` visibility. Counts are therefore per-audience and never globally
  cached.

## 3. Schema sketch (SQL, unqualified, `search_path`-relative)

`tags` replaces `schema/tags.py`:

```sql
CREATE TABLE IF NOT EXISTS "tags" (
    "id"              UUID PRIMARY KEY,
    "name"            VARCHAR(50)  NOT NULL,
    "normalized_name" VARCHAR(100) NOT NULL,
    "merged_into_id"  UUID REFERENCES "tags"("id") ON DELETE RESTRICT,
    "created_by"      VARCHAR(255) NOT NULL,
    "created_at"      TIMESTAMPTZ  NOT NULL,
    "updated_by"      VARCHAR(255),
    "updated_at"      TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS "ux_tags_normalized_name"
    ON "tags" ("normalized_name");
```

- `normalized_name` is longer than `name` because `casefold` may expand
  (`ß` → `ss`); the bound is on the folded key, the display bound is 50.
- `merged_into_id` is the one-hop tombstone: a merged source keeps its key
  reserved and its row addressable, so a block snapshot that stored the id still
  resolves to the survivor. A tombstone carries no `document_tags` row.
- The unique btree also serves prefix autocomplete. A prefix lookup is a range
  predicate (`normalized_name >= :folded_prefix AND normalized_name < :upper`)
  so it uses the btree under any collation. A `pg_trgm` GIN index
  (`USING gin (normalized_name gin_trgm_ops)`) is an **optional** phase-2
  addition for contains/fuzzy search (`pg_trgm` is trusted, so the `cms` schema
  plan's own `CREATE EXTENSION IF NOT EXISTS pg_trgm` covers the privilege;
  the extension is not a CMS setting). Full-text (`to_tsvector`) is rejected:
  tags are one to three words, stemming and ranking add nothing and cost a
  parallel index.

`document_tags` replaces `schema/document_tags.py` — natural composite key,
no surrogate id:

```sql
CREATE TABLE IF NOT EXISTS "document_tags" (
    "document_id" UUID NOT NULL REFERENCES "documents"("id") ON DELETE CASCADE,
    "tag_id"      UUID NOT NULL REFERENCES "tags"("id")      ON DELETE CASCADE,
    "assigned_by" VARCHAR(255) NOT NULL,
    "assigned_at" TIMESTAMPTZ  NOT NULL,
    PRIMARY KEY ("document_id", "tag_id")
);

CREATE INDEX IF NOT EXISTS "ix_document_tags_tag"
    ON "document_tags" ("tag_id", "document_id");
```

- `PRIMARY KEY (document_id, tag_id)` *is* the "tags by article" index and the
  uniqueness rule; the old `ux_document_tags_document_tag` becomes redundant
  and disappears.
- `(tag_id, document_id)` serves "articles by tag", the count query and the
  `tag_id` cascade; `(document_id)` is the leading column of the PK, so the
  `document_id` cascade is covered too.
- A membership has no identity beyond the pair; the audit fields are
  attributes, not a reason for a surrogate key. `ON CONFLICT (document_id,
  tag_id) DO NOTHING` makes assignment idempotent.
- `ON DELETE CASCADE` on both sides: a membership without its article or tag is
  meaningless. Document soft-delete does not touch it (`deleted_at` is a
  column), a hard delete does.

Optional phase-2 projection (only if block facets are needed):

```sql
CREATE TABLE IF NOT EXISTS "block_tags" (
    "version_id" UUID NOT NULL REFERENCES "document_versions"("id") ON DELETE CASCADE,
    "block_id"   VARCHAR(80) NOT NULL,
    "tag_id"     UUID NOT NULL REFERENCES "tags"("id") ON DELETE RESTRICT,
    PRIMARY KEY ("version_id", "block_id", "tag_id")
);

CREATE INDEX IF NOT EXISTS "ix_block_tags_tag"
    ON "block_tags" ("tag_id", "version_id");
```

`RESTRICT` (not `CASCADE`) on the tag side is deliberate: a version snapshot
must never lose its annotation because a vocabulary row disappeared. Cleanup
checks this table, and the constraint is the second line of defence.

Module edits:

- `tables.py`: add `IX_TAGS_NORMALIZED_NAME = "ux_tags_normalized_name"`,
  keep `IX_DOCUMENT_TAGS_TAG` (now two columns), drop
  `UX_DOCUMENT_TAGS_DOCUMENT_TAG`; `ALL_TABLES` order stays
  `… SUGGESTIONS, TAGS, DOCUMENT_TAGS, DRAFTS, PUBLICATIONS`,
  `block_tags` (if added) after `DOCUMENT_TAGS` and after
  `DOCUMENT_VERSIONS` (already earlier).
- `schema/tags.py`, `schema/document_tags.py`: rename columns/indexes; keep
  `CmsSchema.TABLES` (`models/impl/postgres/schema.py:84-103`) and `ALL_TABLES` in step.
- `models/document_tag.py`: `CompositePKMixin` with
  `__primary_key__ = ("document_id", "tag_id")`, drop `id` (precedent:
  `models/collection_member.py:23-26`).
- `models/tag.py`: add `normalized_name`, `merged_into_id`, `updated_by`,
  `updated_at`.
- `docs` are generated by the named queries in `models/impl/postgres/queries/`; `TableDdl.index`
  (`models/impl/postgres/ddl.py`) has no `index_type` pass-through, so the trigram index stays
  raw inside its conditional `DO` block (`CreateIndexStatement` does accept
  `index_type`, and the PostgreSQL formatter emits `USING <type>`).

## 4. API sketch

### 4.1 Domain and persistence

- `TagRules` (`domain/tags.py`): `normalize`, `normalize_key`, `validate`.
  `Tag` gets `normalized_name`; a model validator requires
  `normalized_name == TagRules.normalize_key(name)`.
- `Document`: keep `tags: tuple[str, ...]`, add `MAX_TAGS = 32`; the
  consistency validator (`domain/documents.py:145-148`) uses `TagRules` to
  validate each name and the bound.
- `TagRepository` (new `repositories/tags.py`, async only, like every other
  port): `get`, `get_by_key`, `list` (prefix + bound), `counts_for`
  (document ids), `add`, `rename`, `merge`, `cleanup`,
  `resolve(tag_id)` (follows one `merged_into_id` hop, returns the survivor),
  `assign(document_id, tag_ids, actor, at)`, `remove(document_id, tag_ids)`,
  `for_document(document_id)`, `replace(document_id, tag_ids, actor, at)`
  (one transaction: delete removed, insert added; never touches `revision`).
  `cleanup` checks `document_tags` and `block_tags` and is a no-op for any
  tombstone.
- `TagService` (new `services/tags.py`): resolves input names to ids
  (creating missing vocabulary entries when `allow_new`), enforces
  `MAX_TAGS`, computes counts with the viewer, and returns V models.
- `DocumentRowMapper.to_document` gains a `tags: tuple[str, ...]` argument
  (hydrated by the repository from `document_tags`); `from_document` no longer
  writes `tags` (see §6).

New errors in `errors.py` and `app/errors.py`:

| Error | `code` | Maps to |
|---|---|---|
| `TagNotFoundError` | `tag_not_found` | 404 |
| `TagNameConflictError` | `tag_name_conflict` | 409 |
| `TagStateError` (merge into self, delete a used tag) | `tag_state` | 409 |
| `TagLimitError` (document/block bound) | `tag_limit` | 422 |
| `TagNameInvalidError` (model-level, if it must be a domain error) | `tag_name_invalid` | 422 |

They must be added to `CmsErrorMapping.NOT_FOUND` / `CONFLICT` / `INVALID`
(`app/errors.py:70-91`); otherwise every `DomainError` falls through to 422.

### 4.2 Input models (`inputs.py`)

```python
class TagListInput(CmsInput):
    prefix: str | None = Field(default=None, max_length=50)
    limit: int = Field(default=20, ge=1, le=100)
    include_empty: bool = False

class DocumentTagsInput(CmsInput):
    document_id: UUID
    tags: tuple[str, ...] = Field(default=(), max_length=Document.MAX_TAGS)
    expected_revision: int | None = Field(default=None, ge=0)

class TagRenameInput(CmsInput):
    tag_id: UUID
    name: str = Field(min_length=1, max_length=Tag.MAX_NAME_LENGTH)

class TagMergeInput(CmsInput):
    source_tag_id: UUID
    target_tag_id: UUID

class TagBatchInput(CmsInput):
    tag_id: UUID
    document_ids: tuple[UUID, ...] = Field(default=(), max_length=100)
    operation: Literal["add", "remove"]

class EmptyTagCleanupInput(CmsInput):
    dry_run: bool = False
```

`DocumentTagsInput.tags` are **names** (`allow_new=True` by default), because
that is what a human, an MCP client and an LLM produce; the service folds them
and returns canonical `TagView`s. `DocumentCreateInput.tags` keeps working but
goes through the same service after the document row exists (its action is
`document.create`; the repository create becomes create-then-assign in one
transaction).

### 4.3 Actions, REST and MCP (one `ActionSpec` each)

| action id | REST | MCP tool | scope | effect | notes |
|---|---|---|---|---|---|
| `document.tags` | `PUT /api/v1/documents/{document_id}/tags` | `cms_documents_tags` | `cms.documents:write` | write | replace the set; idempotent; no version |
| `document.tags_batch` | `POST /api/v1/documents/tags` | `cms_documents_tags_batch` | `cms.documents:write` | write | bounded 100 docs; add/remove; idempotent per item |
| `tag.list` | `GET /api/v1/tags` | `cms_tags_list` | `cms.documents:read` | read | bounded; `prefix` for autocomplete |
| `tag.rename` | `POST /api/v1/tags/{tag_id}/rename` | `cms_tags_rename` | `cms.documents:write` | write | idempotent only when the name is already the target |
| `tag.merge` | `POST /api/v1/tags/{tag_id}/merge` | `cms_tags_merge` | `cms.documents:write` | write | source into target; not idempotent twice |
| `tag.cleanup` | `POST /api/v1/tags/cleanup` | `cms_tags_cleanup` | `cms.documents:write` | write | deletes zero-membership tags; `dry_run` returns the count |

Scope reuse follows the plan's `tags.list` under the article-read scope
(`knowledge-platform.md` §10; the code's scope name is
`cms.documents:read`, `controllers/documents.py:42-45`). `PUT` matches the
"replace the whole policy" idiom already used for `document.share`
(`controllers/documents.py:304-319`).

### 4.4 V envelope

```python
class TagView(BaseModel):
    id: UUID
    name: str
    count: int | None = None      # listings only; None on a document projection

class TagListView(BaseModel):
    items: tuple[TagView, ...]
    truncated: bool

class DocumentTagsView(BaseModel):
    document: DocumentView
    tags: tuple[TagView, ...]
```

`DocumentView.tags` becomes `tuple[TagView, ...]` (`views.py:49`). This is a
deliberate break: today the tuple is empty in every real payload
(`tests/test_document_get.py:152`), and a tag page needs ids. The feed and the
reading page read `tag.name`; no adapter needs a second field. `Document.tags`
stays `tuple[str, ...]` in the domain, hydrated from the mapping.

`FeedEntry` (`adapters/feed/feed.py:141`) gains
`tags: tuple[str, ...] = ()`, and `rss_item` / `atom_entry`
(`feed.py:447,493`) emit `<category>` / `<category term>` exactly as
`site/feed.py:173,218` already does. `JsonFeed` is not wired, so it is out of
scope.

## 5. UI sketch

Routes added to `adapters/web/pages.py::_register` (`:1020-1179`), all through
the controller in `controllers/web.py` (flow written once):

| Route | Purpose |
|---|---|
| `GET /tags` | tag index / cloud: name, count, link; empty-cleanup button for write callers |
| `GET /tags/{tag_id}` | tag page: visible documents, `?locale=`, `?collection=`, bounded + `truncated` |
| `GET /tags/autocomplete?q=` | JSON `{items: [{id, name}]}`, bounded 10; used by the editor widget |
| `POST /edit/{document_id}/tags` | replace the document's tags from the editor |
| `GET /documents?tag=<tag_id>` | documents list filtered by tag (AND with `collection_id`) |
| `POST /tags/{tag_id}/batch` | add/remove the tag across selected documents |

Typed forms (new in `adapters/web/forms.py`, `extra="forbid"`):

- `TagsForm`: `tags: tuple[str, ...]` parsed from one textarea/one input
  (`FormValues.lines`, `forms.py:99-106` — commas and newlines both split);
  bounded by `Document.MAX_TAGS`.
- `TagBatchForm`: `document_ids: tuple[UUID, ...]`, `operation`, ≤ 100.
- `TagMergeForm` / `TagRenameForm`: same shapes as the inputs.

Editor (`editor.html:575-587`):

- Replace the read-only chips with a form: the current tags as removable chips
  plus a text input (`name="tags"`), a server-rendered `<datalist>` of the first
  N vocabulary entries, and a submit button. No-JS works through the textarea;
  `tags.js` (new static file, not `editor.js`) enhances it with debounced
  `fetch` to `/tags/autocomplete`, chip removal and an aria-live status line.
  Update `web.meta.readonly_hint` or add a sentence under the tag field.
- Feedback: unknown/limit errors are a `web.tags.error.*` message rendered in
  the rail; success returns the editor with a notice (existing `notice()`
  pattern, `pages.py:1330`).

Reading page (`document.html`, after the collection strip at `:84-91`):

- A tag strip reusing `.cms-chip` (`static/article.css:27-47`, logical
  properties already) and a new `.cms-tag-strip` built on the same flex rules.
  Each chip links to `/tags/{id}`. Anonymous readers see only public tags
  because the page assembly uses the same audience filter.
- `structured_data()` gains `"keywords": [tag.name, ...]` (schema.org Article
  supports it; the field is already a plain projection).

Tag index and tag page use the shell's list classes or a small `tags.css`:
flex-wrap grid, no physical `left`/`right`, `margin-inline`, and `[dir="rtl"]`
requires no override because only logical properties are used. The autocomplete
dropdown is positioned with `inset-inline-start: 0; inset-block-start: 100%`.

i18n keys (add to `locales/web/messages.pot` and every shipped catalogue —
`en, zh_CN, ar, fr, ru, es, de, ja, pt, ko`, per `i18n.md:11-27`; add domain
keys to `locales/domain/`):

```
web.tags.title, web.tags.index_title, web.tags.count (+ .plural)
web.tags.empty, web.tags.filter, web.tags.filter_clear
web.tags.autocomplete.label, web.tags.autocomplete.empty
web.tags.editor.add, web.tags.editor.remove, web.tags.editor.placeholder
web.tags.rename, web.tags.merge, web.tags.merge_into, web.tags.cleanup
web.tags.cleanup_confirm, web.tags.batch.add, web.tags.batch.remove
web.tags.error.conflict, web.tags.error.limit, web.tags.error.not_found
web.documents.filtered_by_tag
domain.tag.not_found, domain.tag.name_conflict, domain.tag.state, domain.tag.limit
```

`web.meta.tags_empty` and `web.meta.tags` stay; the new editor text keys are
additive. Arabic must keep `<html dir="rtl">` (already produced by `base.html`
through i18n) and the tag page must not introduce physical-direction CSS.

## 6. Migration of the existing `Document.tags` data

The DDL is create-only (`models/impl/postgres/schema.py:31-32`), so this is one deployment
script, not an `ALTER` in `CmsSchema`.

Phase 0 — additive schema:

1. Create `tags` and `document_tags` with the shapes in §3 (the named queries in
   `models/impl/postgres/queries/`; the existing `documents.tags` column stays).
2. `tests/sqlite_support.py` gains the same two tables (it has none today,
   `:41-160`); otherwise every new read fails under the shell tests.

Phase 1 — backfill (Python, not pure SQL, because the fold must be
`TagRules.normalize_key`, not PostgreSQL `lower`):

```
for each distinct raw value in SELECT DISTINCT jsonb_array_elements_text(documents.tags):
    name = TagRules.normalize(raw)        # NFC, trim, collapse, leading '#'
    key  = TagRules.normalize_key(name)
    upsert tags(id=uuid4(), name=name, normalized_name=key,
                created_by=<document.created_by of earliest use>,
                created_at=<min(document.updated_at)>)   # ON CONFLICT (normalized_name) DO NOTHING
for each document with tags:
    insert document_tags(document_id, tag_id, assigned_by=document.created_by,
                         assigned_at=document.created_at)
    ON CONFLICT (document_id, tag_id) DO NOTHING
verify: for every live document, the ordered distinct names in
        document_tags equal the raw JSONB names modulo TagRules folding
```

Collisions to expect: `"Rust"`/`"rust"` fold into one tag (only the earliest
display spelling survives); whitespace-padded and empty-after-trim values are
dropped. The verification query reports both classes before the script
commits; the golden fixture (`"golden"`, `"fixture"`) and
`tests/site_support.py` values (`"cms"`, `"guide"`, `"指南"`, `"cms & more"`,
`"internal"`) are the acceptance seed set.

Phase 2 — switch reads: `ActiveRecordDocumentRepository` loads tags through
`TagRepository`/`document_tags`; `DocumentRowMapper.to_document` takes the
hydrated names; `list_documents` reads the pairs in one query (join or a
`find_all` on `document_tags` then batch-load documents). `DocumentView`,
the web Meta panel, the reading page and `FeedEntry` all see the mapping
without further change.

Phase 3 — stop dual truth:

- `repository.create`: insert the document row without tags, then the
  memberships in the same transaction.
- `_apply_head_change` (`repositories/documents.py:536`) stops copying tags.
- `DocumentRowMapper.from_document` (`:111-135`) stops writing `tags`.
- `DocumentModel.__jsonb_fields__` drops `"tags"` (`models/document.py:33`)
  only after the column is dropped; until then a write of the document row
  would try to persist a stale list.
- The `documents.tags` column is then dropped by a deployment script
  (`ALTER TABLE documents DROP COLUMN tags`), not by `CmsSchema`. Until that
  point reads ignore it, so the two cannot disagree in the API.

If a rollback is needed between phase 2 and 3, the JSONB column is still the
pre-change snapshot and the script can rebuild `document_tags` from it; after
phase 3 the memberships are the only truth.

## 7. Tests and acceptance

Domain (`tests/test_tags.py` new; `tests/test_documents.py` extended):

1. `TagRules`: NFC, trim, whitespace collapse, leading `#`, control character
   rejection, 50-char bound, casefold collisions (`Rust`/`rust`,
   `Straße`/`STRASSE`), empty/whitespace-only rejection.
2. `Document` accepts canonical names only, rejects duplicates after folding,
   rejects > 32 tags; a name > 50 chars is refused.
3. `Tag.normalized_name` must equal `TagRules.normalize_key(name)`.

Persistence (`tests/test_tag_rows.py` / SQLite shell):

4. Assign, remove, re-assign (idempotent), replace: the `documents.revision`
   and `head_version_id` do **not** change; `updated_at`/`updated_by` do.
5. `for_document` returns current display names in deterministic order
   (`normalized_name ASC, id`).
6. Rename keeps ids and memberships, changes the display everywhere; renaming
   onto an existing key is `tag_name_conflict`.
7. Merge re-points memberships with no duplicate pairs, keeps the source as a
   tombstone (`merged_into_id`), and the source id still resolves to the
   target's name; counts ignore tombstones; merging into self or a tombstone is
   `tag_state`.
8. Cleanup deletes only tags with no memberships **and** no block references;
   a used tag is untouched; `dry_run` changes nothing.
9. Deleting a document cascades its memberships; deleting a tag cascades its
   memberships (Postgres integration, CI only).
10. Block tags: saving a block with `x-cms-tags` stores ids; the version row is
    the only place; an unknown id is omitted at render; a restore reproduces
    the tags of the restored snapshot; a version without block tags is
    unaffected.

Service/action (`tests/test_document_tags.py`):

11. `document.tags` rejects a stale `expected_revision` as 409 and a bad
    document id as 404; more than 32 names is 422 (`tag_limit`).
12. `tag.list` with `viewer` never counts or lists a private document; public
    projection additionally requires an active pointer.
13. `document.tags_batch` is bounded (101 ids → validation error) and
    idempotent per item.

Web / i18n (static unless a flow changed, per the house rule):

14. `documents.html` filtered by tag renders the tag name, the clear-filter
    link and only visible documents; `/tags` and `/tags/{id}` render titles,
    counts and chips; empty states.
15. Editor Meta panel renders editable chips, the datalist/textarea hooks
    (`name="tags"`, `data-tags-autocomplete`), and the no-JS path posts the
    same form; `tags.js` has the debounce/fetch marker.
16. Arabic tag page: `lang="ar" dir="rtl"`, translated keys, no physical
    left/right CSS in the new stylesheet; six UN languages plus `de/ja/pt/ko`
    carry every new key (`tests/test_i18n.py` guards).
17. RSS/Atom feed of a tagged article contains `<category>` / Atom
    `<category term=...>` (and JSON is out of scope).

Schema (`tests/test_content_schema.py` updated):

18. `ux_tags_normalized_name` unique on `normalized_name`; `document_tags`
    composite PK and `(tag_id, document_id)` index; `tags` before
    `document_tags`; `ux_document_tags_document_tag` gone; if phase 2 exists,
    `block_tags` after `document_versions`/`document_tags`.
19. `CmsSchema.create_statements` renders unqualified names; no schema appears
    in models (`models/base.py` guarantee).

Migration acceptance:

20. Re-running the backfill is idempotent; the parity report is empty for the
    seed fixtures; `DocumentView.tags` for the golden document equals
    `["golden", "fixture"]`.

Performance acceptance (CI, PostgreSQL):

21. `EXPLAIN` for `WHERE tag_id = ?` on `document_tags` uses
    `ix_document_tags_tag`; for `WHERE document_id = ?` uses the PK;
    autocomplete uses `ux_tags_normalized_name` (prefix range), optionally the
    trigram GIN when enabled. Bounds: tag page ≤ 50 documents, tag list ≤ 100,
    autocomplete ≤ 10; count query over 100k memberships < 10 ms on CI hardware.

Local runs stay within the 180-second budget: one new domain test module, one
SQLite shell module, the schema module, and the static web assertions.

## 8. Risks and open points

1. **V break**: `DocumentView.tags` changes from names to `TagView`. Nothing
   real consumes it today (`tests/test_document_get.py:152` only asserts `[]`),
   but an unreleased MCP client could. Mitigation: call the break out in the
   release note; the empty case stays `[]`.
2. **Dual truth between `documents.tags` and `document_tags`** during phases
   0–2. Mitigation: only the TagService writes, the parity report runs in CI,
   and the column is dropped in phase 3.
3. **Historical block tags and vocabulary mutation.** Block snapshots keep tag
   ids; a merge tombstones the source so old versions resolve to the survivor,
   and a hard delete is allowed only when no block reference exists (cleanup
   depends on the block projection). A *rename* therefore changes the label in
   old versions too. Reviewers expecting frozen labels may disagree; freezing
   labels would reintroduce the rename-vs-snapshot conflict that ids solve.
4. **Cross-locale ambiguity without a locale column** (`Rust` the language vs
   `rust` the corrosion). Namespace/locale are deliberately deferred (D1); the
   merge action is the escape hatch before a namespace exists.
5. **Per-viewer counts** make tag clouds uncacheable globally. Accept it; a
   shared count would leak private material. Public tag lists are still
   cacheable per-audience.
6. **`pg_trgm` privileges / collation**: the trigram index needs the extension,
   which the `cms` schema plan installs itself (trusted); prefix range scans
   depend on index ordering only, not on `LIKE` support. Keep the unique btree
   as the mandatory index.
7. **Merge audit semantics**: re-pointing loses the source's `assigned_at`.
   Either keep the surviving rows' original timestamps (documented as
   "classification date") or add a `tag_merges` audit row; pick one before
   implementing. Recommendation: preserve `assigned_at`, record the merge in
   the tag row's `updated_by/updated_at`.
8. **Tag names are hostile input** (`site/xml.py:4`). Every surface escapes:
   Jinja autoescape for chips, `XmlText.text/attribute` for feed categories,
   JSON for autocomplete. A name may be any script (the `"指南"` seed); no
   ASCII-only rule applies because names never appear in a URL — the tag page
   carries the UUID.
9. **Bound choice**: 32 tags per document and 8 per block are starting values;
   raise them only with a measured reason. The action inputs and models must
   share the constant (`Document.MAX_TAGS`, `BlockTagRules.MAX_TAGS`).
10. **Tombstones are permanent** (versions are never deleted). Each merge adds
   one small row; this is bounded by editorial merges, but a deployment that
   merges heavily should watch `tags` growth. Never "garbage-collect" a
   tombstone while any version row can still carry its id.
