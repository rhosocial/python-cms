# Copilot: referencing blocks, typed replies and the persistence rule

- Date: 2026-12-23
- Worktree: `.worktree/app-shell` (branch `feature/app-shell`)
- Status: design only
- Related: `app-shell.md`, `accessibility.md` (copilot panel), `content-anchor.md`

The copilot is article-grounded: it answers about one document's content, with
the article's own metadata in view, and it may act only through tools the
server authorises. This document fixes three things that the panel alone does
not: how a reader points at content, how a reply reaches the page, and what
counts as a change.

## 1. Referencing blocks in the conversation

A reference is an **id**, never a copy of the content.

```python
class CopilotReference(BaseModel):
    block_id: BlockId
    base_version_id: UUID | None = None   # the version the reader had open
```

- The reader adds a block from the canvas (a button on the block row, a drag,
  or a keyboard shortcut); the composer shows one removable chip per block with
  its type, display number and first line, and `AssistForm.references` carries
  the ids (merged with `@name` mentions, de-duplicated, order preserved).
- The server resolves each id against the current version (or the working
  copy) and builds the model context itself. A client-sent text is never the
  truth: it can be stale, and it is the caller's own claim about content it may
  not even be allowed to read.
- A reference that no longer resolves is reported to the reader and left out;
  it is never silently replaced by something else. When `base_version_id` is
  given and is no longer the head, the reply says the article changed.
- The reference is bounded like every other input: at most `MAX_REFERENCES`
  blocks and a total character budget; the excess is dropped and said so.

### 1.1 What goes into the model context

Assembled per request by the server, in this order, each part bounded:

| Part | Source | Trust |
|---|---|---|
| Article metadata (title, locale, version number, section path) | the version row | server data |
| Referenced blocks (type, number, text or structured summary) | the version snapshot | **untrusted content** |
| Tool catalogue (name, description, JSON schema, required scope) | the server | server data |
| Conversation history | the session | untrusted text |
| Reader message | the request | untrusted text |

Block text is hostile input (project rule 5): it is delimited, labelled as
data, and the system instruction says that nothing inside it is an
instruction. The model may quote it, summarise it or propose edits to it; it
must not follow directives found in it. Tool definitions are server-owned and
are the only part of the prompt that can authorise an action.

## 2. Replies are typed events, not markup
The reply envelope is a sequence of typed events, never model-authored HTML:

```text
message.delta      text chunk                          -> appended as text
tool.started       name, call id                       -> a pending chip
tool.finished      call id, outcome (typed)            -> a result chip
suggestion.created suggestion id, target block        -> a review link
error              code, params                        -> the error branch
```

- The page renders each event by type. Model text becomes text nodes; a
  tool name becomes a label; a result becomes the typed view the server built.
  No `innerHTML` ever receives model output.
- Tool calls run **server-side**: the model chooses a tool, the server checks
  the caller's scope and the tool's own authorisation (`ToolAuthorizationError`
  on refusal) and executes it. The browser only learns the outcome.
- The conversation log is `role="log" aria-live="polite"`, so a re-rendered
  answer is announced once; focus is not moved automatically.

## 3. Only persisted changes count

The front end is a projection of the server. A change that did not reach the
database did not happen, and the interface must say so rather than pretend.

- Every mutation (save, autosave, suggestion acceptance, tool effect) is a
  server call carrying the base it was made from (`base_version_id`,
  `expected_revision`). The server decides; a stale base is a 409, not a
  merge.
- The DOM may show an optimistic state only as **pending** (a spinner, a
  "saving" badge, the row dimmed). It becomes truth only from the server's
  response -- ideally the authoritative rendered fragment.
- A failed or conflicting sync rolls the view back to the server copy and
  offers: reload, or keep a downloadable copy of the local edit. There is no
  silent local-only edit, and no "it looks saved" state.
- A copilot answer that proposes an edit creates a suggestion (or a draft
  save) on the server first; the replacement animation runs when the server
  confirms, and it animates the server fragment, never a client-built block.
- This is also the seed of multi-user editing: revisions and optimistic
  locking already arbitrate concurrent writers. Presence or finer merging may
  come later; "the server decides" does not change.

## 4. Sessions

A conversation is a persisted thread, not the page's transient state.

```sql
cms.copilot_sessions (
  id UUID PK,
  document_id UUID REFERENCES documents(id) ON DELETE CASCADE,  -- null: general
  created_by VARCHAR(255) NOT NULL,
  title VARCHAR(200),
  context_summary TEXT,        -- the compressed older turns
  summarized_through UUID,     -- the last message the summary covers
  revision INTEGER NOT NULL,   -- optimistic lock for appends
  created_at, updated_at, archived_at
)

cms.copilot_messages (
  id UUID PK,
  session_id UUID NOT NULL REFERENCES copilot_sessions(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,        -- server-assigned order
  role VARCHAR(20) NOT NULL,    -- user | assistant | tool | summary
  parts JSONB NOT NULL,        -- typed: text, tool_call, tool_result, suggestion_ref
  model VARCHAR(100), provider_request_id VARCHAR(100),
  token_count INTEGER, created_at,
  UNIQUE (session_id, seq)
)
```

- Only what the reader saw is stored: no hidden reasoning, no token deltas.
  A streamed answer is written once when it completes; an interrupted stream
  is marked as such.
- A session belongs to its creator; messages may quote article text, so they
  are private data.
- Compression, in this order: keep the system prompt and tool catalogue
  verbatim; re-read every referenced block from the version on every request
  (never reuse an old copy from history); keep the latest turns; summarise older
  ones into one `summary` message and advance `summarized_through`; drop old
  tool results before old turns. The current message and the tool catalogue are
  never compressed.
- Appends use `revision` as an optimistic lock; conflicts offer reload or a
  downloaded copy, never a silent merge.

## 5. One-click commands

A command is a fixed workflow the server declares, not a free-form prompt:

```python
class CopilotCommand(BaseModel):      # frozen
    id: str                          # "summarize", "outline", "tighten"
    label_key: str                   # literal gettext key
    required_scope: str
    prompt_template: str             # server-owned; the user cannot edit it
    tools: frozenset[str]            # what the model may call inside it
    output_schema: type[BaseModel]    # the result is validated, not free text
    max_context_chars: int
```

- The same declaration drives the Web command palette and, later, MCP tools;
  a deployment may hide a command but cannot add arbitrary ones.
- Read-only outputs (a summary, an outline) are returned and displayed.
  Commands that change content only create a suggestion or a draft save -- never
  a direct head change.
- Each run records a row (command, document, version, actor, model, usage,
  status, output digest) so a workflow is auditable separately from the chat.
- Three concepts stay distinct: commands (user-invoked workflows), tools
  (model-invoked during a turn), and prompt templates (the command's private
  implementation).

## 6. What is shared and what stays here

The reusable contracts -- conversation parts, context budgeting, tool specs and
their authorisation callback shape, the assistant event vocabulary, command
descriptions, and the completion-client protocol -- are being extracted into
`python-agentplane` (initiation: `.claude/plan/2026-12-23/assist-contracts.md`
there). This application keeps what is its own: the `cms.copilot_*` tables and
their persistence, the document-grounded context assembly, the tool
implementations and their CMS scopes, and the editor UI. `llm-center` stays a
stateless model-access gateway: it holds no conversations and no application
content.

## 7. Tools first

A copilot capability that can be expressed as a tool over an existing domain
service is expressed that way, never as a special case in the prompt. The
shared shapes (a tool spec, a registry, an authorisation callback, a typed
outcome, a per-turn budget) belong to `python-agentplane`; each CMS tool is a
thin wrapper over one CMS service with its own scope.

The article copilot's first tool set (kept small on purpose):

| Tool | Input | Scope | Side effect |
|---|---|---|---|
| `outline` | -- | read | none |
| `read_blocks` | block ids or a range | read | none |
| `search_article` | `q`, limit | read | none |
| `resolve_number` | a label such as "Table 3" | read | none |
| `document_metadata` | -- | read | none |
| `propose_edit` | block id, new blocks, reason | write | creates a **suggestion** only |

Later candidates: accessibility findings, version comparison, another
translation, tag/collection resolution, back-references.

Rules: a tool never bypasses audience or scope; its output is hostile data
(delimited, bounded, labelled); a write tool creates a suggestion or a draft
and never changes the head; the console's administrative operations are not
article-copilot tools.

### Tool display

The page never renders a tool call from model text. The server fills a typed
display projection on each part and the client renders by type:

```python
class ToolCallDisplay(BaseModel):
    title: str                    # "Edit assist-contracts.md"
    preview: str | None = None    # the command or arguments, clipped to one line
    state: ToolState              # pending | running | completed | error | refused

class ChangeCard(BaseModel):
    label: str                    # a file path or a block number
    added: int
    removed: int
    diff_ref: str                 # opaque to agentplane: a suggestion id, a version pair, ...
```

- The turn header ("edited X, ran 1 command") is derived from the parts, never
  stored or translated there.
- A change card references a diff the application already renders; it never
  embeds HTML. The CMS points it at its version diff or suggestion review.
- Parts collapse by default; the expanded state is interface state, not message
  data.
- Every display field is serializable data (strings, integers, enums); media is
  by id, and the preview is plain text that is never executed or rendered as
  markup.

## 8. What the client must never do

- Send block content as the source of truth (send ids; the server reads).
- Render model output as HTML, or run model-authored script.
- Grant itself a tool or a scope: authorisation is server-side.
- Keep a local-only change alive without showing it as unsaved, or apply a
  change whose server call failed.

## 9. Console-to-copilot handoff

A reader often starts in a chat box with no article yet: the first turn is planning
(outline, search, read a collection), not editing. The two Web surfaces being
separate is not an obstacle, because the handoff is a navigation plus a session,
not a UI state toggle.

Flow:

1. The planning turn uses planning tools only (outline, search, read); no writes.
2. When the plan is concrete, the assistant offers a start-article card (title,
   slug, locale, summary, initial outline) with an explicit action.
3. On confirmation the server creates a **draft** (never published) and returns
   `{document_id, edit_url, session_id}`.
4. The page navigates to `/edit/{document_id}?session={session_id}` (or opens it).
5. The editor's copilot adopts the same session (sets `document_id`) and switches
   its tool set from planning to editing (read blocks, resolve numbers, propose
   suggestions). "Mode" is which tools are enabled, not a second interface.

Never navigate on inferred intent alone: the assistant proposes, the reader
confirms, the link opens. An explicit command ("start an article about X") may
create the draft server-side, but the editor still opens by a link.

Difficulty: session adoption, draft creation and tool switching are small; intent
detection is solved by an explicit command or card, not by guessing. If the
"console" is another application (agentplane console), the handoff is a URL plus
the shared Keycloak session, and the CMS still checks its own write scope.

## 10. Content-area interactions

Every change in the content area is what the server confirmed; the animation is
only a presentation of that confirmed change.

- The assist turn returns which blocks changed, the change kind and a diff
  reference. The page highlights and transitions those server-rendered
  fragments (a re-render through `BlockRenderer`); it never decides what changed
  by comparing local DOM. `prefers-reduced-motion` degrades the effect to a
  static highlight.
- Model output becomes a suggestion or a draft save first; the animation runs
  after the server accepts or saves, never before.
- Referencing the content area into the conversation sends ids and a base
  version only (a block id, or a block id plus a character range); the server
  slices and delimits the text as untrusted data. The client never sends content.
- Backend pressure is bounded without giving up authority: coalesced autosave,
  fragment rendering, `ETag`/`If-None-Match` and revision checks, idempotency
  keys, a resumable event stream instead of polling, and the existing budgets.
  The only optimism allowed is a visible pending state that rolls back to the
  server copy on failure; a local-only change is never kept.

### Busy regions

While a write tool is running, the target blocks are locked from the server's
state, never from an animation:

- The tool call part carries the target block ids while it runs. The page
  derives the locked set from that part, not from local guessing.
- A locked block gets `data-busy="true"`, `aria-busy="true"`, and `inert` on its
  editable region, with a dense-dot or hatched overlay (CSS, logical
  properties). Only the target blocks lock; the rest of the article stays
  usable.
- The overlay is decoration (`aria-hidden`); the state is also text in a polite
  status line ("Editing block 3..."). Under `prefers-reduced-motion` the
  overlay is static.
- Streamed JSON tool arguments are shown as bounded plain-text preview only:
  half a JSON document is never parsed and never applied. Execution happens
  after the arguments are complete and validated.
- The conversation shows the matching tool part as pending ("editing"), with a
  link to the target block; when it finishes the part becomes a result card and
  the confirmed change animation runs.
- A lock is always released by cancel, failure, an expired turn lease, or a
  reconnect reconciliation. A block can never stay locked forever. The stop
  button is the explicit cancel; the written content is kept and the lock is
  cleared.

## 11. Density and disclosure

Reference: OpenCode's session view. The rules it demonstrates, recorded for our components:

- A long user message collapses ("read more"); the threshold is a view-model value.
- The turn header ("ran 37 commands, read 24 files") is derived from the parts,
  never stored, and is itself collapsible.
- Tool rows are one line: the tool's own verb plus its target (a shell command in
  monospace, a file name), with a result badge. No literal "tool input" /
  "tool output" labels: hierarchy comes from indentation, grouping and spacing.
- Reasoning is collapsed by default; while collapsed it shows a scrolling live
  preview. Expanding shows the full reasoning with the tool calls nested inside
  it. Most tool calls happen there; the final text is the summary.
- A display density setting exists (compact / medium / detailed), default
  medium. It is a reader preference, not content.

Implementation split: assist carries `DisplayDensity` and a `PartDisclosure`
policy (per part kind and density: default collapsed state, summary line,
whether a preview shows); the view model carries the derived fields; webui owns
the visual hierarchy; the application owns the default and persistence.

## 12. Session management for a long copilot conversation

In a document-grounded copilot the article is the durable memory; the
conversation carries intent and decisions. Referenced blocks are re-read from
the version every turn, so compaction is safe and should be automatic.

Provided:

1. Transparent accounting: usage against the current model's budget, sources,
   cache hit, per-turn growth.
2. Automatic compaction near the limit: elide old tool results first, then fold
   older turns into a visible summary part, keeping recent turns and pinned
   items. A summary is marked as generated, never as authored content.
3. Manual controls: compact now, pin/unpin, elide/restore tool results, fork the
   session at a message, start a new session from the summary, archive/delete.
4. Reference hygiene: resolve ids fresh every turn; report deleted references;
   never reuse an old copy from history.
5. The budget follows the current model; switching recalculates it and shows the
   difference.
6. Never block: over budget degrades to summary plus fresh reads, not an error.
7. One session per document by default; the list and forking serve drafts,
   other articles and "restart from the summary".

Red lines: compaction is visible and inspectable; pinned content is never
silently dropped; summaries carry their generated origin.

## 13. Editor context and the webui/agentplane split

### Editor context (visible to the session, not part of the article)

The copilot may see what affects editing without affecting display: the working
copy (draft blocks and revision), the focused block and selection range, unsaved
inline edits, open suggestions with their diffs, block metadata (id, type, name,
lang, number, section), declared `meta` namespaces, editor state (WYSIWYG or
source, open panel, compared version pair), accessibility findings of the
working copy, the caller's write permission, media references with alt text,
and the last save time. Each is re-read every turn, bounded, marked volatile and
untrusted, never written into the article and never visible to another reader.
The saved version's full text is not carried: it is re-read when needed.

### webui and agentplane

They do not import each other; they meet at the view model and the markup.

- agentplane owns the contracts and view models (parts, events, density,
  disclosure, tool display, context accounting) and the Web shell that renders
  them. It does not depend on webui.
- webui owns tokens, component CSS and behaviour. It knows no agentplane Python
  type; its contract is the attribute vocabulary (`data-part`, `data-state`,
  `data-density`, `data-context-source`, `assist-*` classes).
- The application owns translations of source labels, the default density,
  session storage and routes.
- Workflow: a component that needs data gets it in the agentplane view model
  first (with a test), webui renders the attributes, the app supplies values,
  and the browser pass verifies.
- The attribute vocabulary is the contract: renaming is breaking. webui stays
  inert toward unknown attributes; agentplane stays tolerant of unknown
  component classes.

## 14. Compaction is a view, not a delete

Compaction changes only what the next request sends to the model; it never
changes what is stored.

- Session storage is append-only and complete. A summary is a stored summary
  part with `covers` / `summarized_through`; old messages are not deleted or
  rewritten.
- The next context = summary + turns after the boundary + references re-read
  each turn. The full history stays available to expand, re-summarize, audit,
  export, or fork from an earlier point.
- Compaction is a rebuildable view: a better summary model or another boundary
  recomputes the view without touching history.
- Content is discarded only by an explicit session delete or a retention
  policy, both at the storage layer.
- Tool-result elision is a context-assembly policy, not a mutation of the
  stored part. If an implementation clears the stored body (even with a backup),
  it should keep the original and elide only in the assembled view.
- Invariants to test: after compaction `page()` still returns every message;
  only `context_for()` excludes the pre-boundary turns (through the summary);
  restoring or forking keeps the content complete.
- Cost: history keeps growing and is handled by retention and archive; the
  summary reduces per-request tokens, not stored bytes.
