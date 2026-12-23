# Content anchors

- Date: 2026-12-22
- Status: implemented (`src/rhosocial/cms/domain/anchor.py`, `tests/test_anchor.py`)
- Related: `rendering-and-editor.md` §1.2, §19, §19.2, §19.3; `knowledge-platform.md`

## 1. Purpose and scope

A **content anchor** names one level of CMS content:

- a **collection** (just its id),
- a **compilation** of a collection (one immutable manifest of member versions),
- a **document**, optionally qualified by its collection and optionally pointing
  at one block, plus a version selector.

```
ContentAnchor = collection | compilation | (collection_id?, document_id, block_id?, selector)
```

This slice is a pure value object: name grammar, selector grammar, canonical URI,
structured JSON and the resolution result shape. It performs **no resolution**: no
database, no publication lookup, no protocol adapter. Mapping live rows to an
`AnchorResolution` is a service, built on these types.

Three rules drive the design:

1. **Ids are identity; names are aliases.** The anchor URI carries UUIDs and block
   ids only. A slug or block name may change without changing an anchor.
2. **Movable references are not identity.** `head` and `published` say where content
   is *now*. A persisted anchor records the reference **and** the immutable version
   id it resolved to.
3. **Existence, publication and block membership are three different questions.**
   The result is a small record, never one boolean.

## 2. Canonical URI form

```
cms://collection/<collection-id>
cms://collection/<collection-id>/compilations/<compilation-id>
cms://document/<document-id>/versions/<selector>
cms://document/<document-id>/versions/<selector>/blocks/<block-id>
cms://collection/<collection-id>/documents/<document-id>/versions/<selector>
cms://collection/<collection-id>/documents/<document-id>/versions/<selector>/blocks/<block-id>
```

Examples:

```
cms://collection/018f4a1e-0000-7000-8000-000000000401
cms://collection/018f4a1e-0000-7000-8000-000000000401/compilations/018f4a1e-0000-7000-8000-000000000701
cms://document/018f4a1e-0000-7000-8000-000000000001/versions/head
cms://document/018f4a1e-0000-7000-8000-000000000001/versions/published@main
cms://document/018f4a1e-0000-7000-8000-000000000001/versions/version:018f4a1e-0000-7000-8000-000000000101/blocks/b6d5b410d0db
cms://collection/018f4a1e-0000-7000-8000-000000000401/documents/018f4a1e-0000-7000-8000-000000000001/versions/draft
```

`cms://` is an opaque identifier scheme, not a fetchable resource: the segment after
the scheme is a type discriminator, not a host. The canonical form is lowercase for
every structural keyword and for UUIDs. The parser folds selector keyword case and
UUID hex case; anything else is rejected rather than guessed.

### 2.1 ABNF

```abnf
anchor-uri      = "cms://" anchor-body
anchor-body     = collection-ref / compilation-ref / document-ref
                  / qualified-document-ref
collection-ref  = "collection/" uuid
compilation-ref = "collection/" uuid "/compilations/" uuid
document-ref    = "document/" uuid "/versions/" selector [ "/blocks/" block-id ]
qualified-document-ref = "collection/" uuid "/documents/" uuid "/versions/" selector
                         [ "/blocks/" block-id ]
selector        = "head" / "draft" / published / version
published       = "published" [ "@" channel ]
version         = "version:" uuid
channel         = channel-word *( "-" channel-word )
channel-word    = 1*( lowercase / digit )
block-id        = block-start *block-char
block-start     = ALPHA / DIGIT
block-char      = ALPHA / DIGIT / "." / "_" / "-"
uuid            = 8HEXDIG "-" 4HEXDIG "-" 4HEXDIG "-" 4HEXDIG "-" 12HEXDIG
lowercase       = %x61-7A
digit           = %x30-39
```

The ABNF describes the canonical output. The parser additionally accepts
case-folded selector keywords and UUID hex digits (see §2.3).

### 2.2 Length bounds

| Component | Bound | Source |
|---|---|---|
| UUID segment | exactly 36 characters (canonical) | `uuid.UUID` |
| block id | 1–80 | `BlockId` (`domain/blocks.py`) |
| channel | 1–50 | `Publication.channel` (`domain/publications.py`) |
| anchor name / slug | 1–80 | `AnchorName` |
| block name | 1–80 | `BlockName`; plan §1.2 |

### 2.3 Unambiguity

- **The four URI forms are disjoint as whole strings**: a collection anchor has
  2 segments, a compilation 4, a document form starts with `document/`, and a
  collection-qualified document form has `documents/` where a compilation has
  `compilations/`. A parser must match the complete string, never a prefix.
- **`version:<uuid>` vs `published@channel`**: a channel is `[a-z0-9-]`, so it can
  contain neither `:` nor `@`. The first `:` is therefore always the `version:`
  separator, and the first `@` is always the channel delimiter. A selector with a
  colon that is not a valid version UUID is an error, not another selector.
- **`published` with and without a channel** are two distinct selectors; the
  channel is part of the selector, not a separate URI field.
- **`head`, `draft`, `latest`** are single words with no delimiters. `latest` is
  *reserved* but is not a selector today: reserving it keeps the door open for an
  alias of `head` without breaking names later.
- **No empty segment is legal**, so a trailing slash, a doubled slash or a missing
  id is rejected rather than silently ignored.

## 3. Names

Slugs (collection and document) and block names are validated by `AnchorName` /
`BlockName`:

- Unicode letters and digits, `-` and `_`; nothing else. In particular
  `/ # @ ? % & = + : ; ,`, `.` and whitespace are rejected, so a name can never be
  mistaken for URI structure.
- NFC-normalised on input; the canonical name is the NFC form of the authored
  text, and the authored case is preserved (`Arch-Overview` stays as written).
- Uniqueness compares the case-folded NFC key (`NameRules.uniqueness_key`):
  `Arch-Overview` and `arch-overview` collide, as do `Straße` and `STRASSE`.
  The database unique constraint belongs on that key, not on the raw name.
- Reserved words are forbidden, matched case-insensitively: `head`, `published`,
  `draft`, `latest`. They are forbidden as collection slug, article slug and block
  name. A reserved word plus a suffix (`head-1`) is a normal name.
- Block **ids** are a different namespace: `[A-Za-z0-9][A-Za-z0-9._-]*`, 1–80
  characters. They are machine-generated and are not subject to the reserved-word
  rule, because their position in the URI (`/blocks/<id>`) already disambiguates
  them.

Names never appear in an anchor URI: it carries ids only. The name types exist so
that the human-facing URLs that do carry slugs or block names share one grammar.

## 4. Selectors

| Selector | Resolves to | Use |
|---|---|---|
| `head` (default) | the document's current head version | synchronisation, existence checks |
| `published[:channel]` | the version most recently published on a channel (or the default channel) | reader-facing work |
| `version:<id>` | one exact immutable version | long-term references, analysed content |
| `draft` | the mutable working copy | editor contexts only, with authorization; never for domain applications |

`AnchorSelector.is_movable` is true for `head`, `published` and `draft`, false for
`version`. `AnchorSelector.is_editor_only` is true only for `draft`.

A selector is a small typed record, not a string with parsed fragments:

```json
{"kind": "published", "channel": "main", "version_id": null}
```

The invariants live in the model: `head` and `draft` carry neither channel nor
version; `published` carries a channel but no version; `version` carries a version
and no channel.

## 5. Status matrix

`AnchorResolution` answers five distinguishable cases plus the facts that are
independent of them:

| Situation | `head` | `published[@ch]` | `version:<id>` | `draft` |
|---|---|---|---|---|
| live document, published | `exists` (head, `is_head=true`) | `exists` (published version) | `exists` (that version, `is_head` as of now) | editor context only |
| live document, never published | `exists` (`publication=unpublished`) | `unpublished` | `exists` (`publication=unpublished`) | editor context only |
| document exists, no versions yet | `empty` | `empty` | `empty` | `empty` (editor only) |
| document soft-deleted | `deleted` | `deleted` | `deleted` | `deleted` |
| document never existed | `unknown` | `unknown` | `unknown` | `unknown` |

Rules:

- **`deleted` and `empty` are document-level answers**, decided before the
  selector, like git's "the repository is gone" beating any ref: soft-deleted wins
  over every selector, and a document with no versions answers `empty`. Never
  existed is `unknown`: these are different answers, not one 404.
- **`published` without a publication record is `unpublished`**, not `unknown`
  and not `deleted`: the document is fine, the pointer is not there.
- **Versions are never deleted** (project rule 2), so a `version:<id>` that is one
  of the document's versions always resolves. What can be missing is the *block*:
  a block is a member of a specific version, so `block_present=false` is reported
  with `exists`, never as "document unknown".
- **`empty` is its own answer**: the document row exists but has no versions
  (`head_version_id is None`, revision 0). It is not `unknown` (the document is
  real) and not `exists` (there is no version to resolve). It carries
  `resolved_version_id=null`, `is_head=null`, `publication=unpublished` and
  `block_present=false` (there is no version that could hold a block).
- **`publication` is about the resolved version, not existence** (confirmed
  reading): it says whether that version is currently an active publication
  pointer (`published`) or not (`unpublished`). The resolution service owns that
  check; this value object only records its answer. Unpublishing moves the
  pointer; it never removes a version.
- **`is_head` is a fact at resolution time**, not part of the anchor. A pinned
  version can become head later, or stop being head, without the anchor changing.
- An `exists` answer always carries `resolved_version_id`, `is_head` and
  `publication`; `block_present` is set exactly when the anchor names a block.
  `unpublished` carries only `publication=unpublished`; `empty` carries
  `publication=unpublished` and `block_present=false`; `deleted` and `unknown`
  carry only their status.

## 6. Persisted anchors: reference plus pin

| Layer | Example | Meaning |
|---|---|---|
| `ContentAnchor` | `.../versions/head` | the reference the caller asked for |
| `PinnedAnchor` | `{anchor: ..., resolved_version_id: <uuid>}` | what it resolved to when stored |

`PinnedAnchor.pin(anchor, version_id)` records both. Re-resolving later returns a
new pin; the stored one never changes by itself. A `version:<id>` anchor is already
immutable, so pinning it to a different version is rejected. Only document anchors
are pinnable: a collection or compilation anchor is already an immutable id.

Structured JSON (MCP-style field) is the model dump with UUIDs as strings:

```json
{
  "collection_id": "018f4a1e-0000-7000-8000-000000000401",
  "compilation_id": null,
  "document_id": "018f4a1e-0000-7000-8000-000000000001",
  "block_id": "b6d5b410d0db",
  "selector": {"kind": "published", "channel": "main", "version_id": null}
}
```

Collection and compilation anchors have `document_id: null` and an inert `head`
selector: there is no version to select at those levels, and the field is fixed
rather than absent so one shape serves all levels. Nulls are explicit so a
consumer can tell "not requested" from "defaulted".

## 7. Git analogy

| git | CMS |
|---|---|
| repository | collection (the anchor can point at it directly) |
| commit hash | version id (the only durable reference) |
| commit sequence | `version_no` (display only, never a reference) |
| `HEAD` / branch | `head` (one movable reference per document) |
| annotated tag | publication record (channel tag with actor, time, note) |
| tag force-move | re-publishing a channel: append a record, never rewrite history |
| working tree / index | working copy (`draft`, mutable, not a version) |
| path in a tree | block id (may not exist in a given version) |
| submodule / lockfile | collection compilation manifest (pinned member versions) |
| reflog | publication audit (append-only) |

The consequence is the same discipline as git: only immutable ids are long-term
identity; `head` and `published` are refs and must be stored together with what
they resolved to.

## 8. Why percent-encoding is never needed

RFC 3986 allows in a path segment (`pchar`): unreserved (`ALPHA / DIGIT / "-" /
"." / "_" / "~"`), sub-delims, `:` and `@`.

Every terminal of the anchor grammar is one of:

- UUID: `[0-9a-f-]` (unreserved),
- block id: `[A-Za-z0-9._-]` (unreserved),
- selector keyword: `[a-z]` (unreserved),
- channel: `[a-z0-9-]` (unreserved),
- the structural `:` (before a version UUID) and `@` (before a channel), both
  explicitly allowed in a path segment,
- `/`, which is the only delimiter.

No component can contain `%`, so the parser never decodes and `%` in input is a
literal error, not an escape. No component can contain non-ASCII either: names
(which may be Unicode) are not part of an anchor URI, so no IRI-to-URI conversion
arises. A URL that carries names instead of ids is a different, human-facing
format and must do its own escaping.

## 9. Out of scope and open questions

- **Resolution itself** is out of scope: mapping documents, versions, publication
  pointers and block lists to `AnchorResolution` is a service. §19.3 adds the
  reconciliation primitives (bounded batch resolution, change cursor, tombstones);
  they consume these value objects rather than being part of them.
- **Draft resolution** needs editor authorization and is deliberately outside the
  domain status vocabulary.
- **Nothing selects inside a compilation**: a compilation id is already immutable,
  so a compilation anchor has no version selector (its `selector` is inert
  `head`), just like a collection anchor.
- **`empty` and `version:<id>`**: a version id cannot belong to a document with no
  versions, so the empty answer applies to every selector. The resolution service
  must still verify that a named version belongs to the named document before
  answering `exists`.
- **Name uniqueness is a persistence concern**: `NameRules.uniqueness_key` is the
  key to constrain on; this slice has no database to enforce it.
