# Editing sessions

A document is edited through one mutable working copy at a time. The session is a
collaboration and consistency scope, never an authorization scope: the document's
edit permission decides who may write, and a session id says nothing about identity.

## Data

| Table | Role |
|---|---|
| `editing_sessions` | One row per attempt: status, base version, creator, holder (secret hash, client snapshot, last seen). A partial unique index allows one `open` session per document. |
| `drafts` | The mutable working copy, one row per document, carrying `session_id` and `base_version_id`. |
| `draft_changes` | Bounded append-only history of autosaves and command batches (no versions). |
| `session_events` | Lifecycle transitions: begin, takeover, stale, discard, commit. |

The holder secret is random and only its hash is stored. Takeover rotates it; the
previous holder's next write is refused.

## States

```mermaid
stateDiagram-v2
    [*] --> open: first editor opens the document
    open --> open: autosave / takeover
    open --> committed: save (draft becomes a version)
    open --> discarded: discard
    open --> stale: head moved (read-time reconciliation)
    stale --> discarded: discard (draft dropped)
    committed --> [*]
    discarded --> [*]
```

`stale` means the head moved while the copy was open: it can be neither saved nor
taken over, only inspected and discarded. `committed` and `discarded` are terminal.
An open or stale session untouched for `CMS_EDITING_EXPIRE_DAYS` (default 7) is
discarded on the next read; its draft is deleted and a `DISCARD` event is recorded
with actor `system`. There is no background job and no write is made on ordinary
views.

Idleness is presentation, not state: an `open` session whose holder has been silent
longer than `CMS_EDITING_IDLE_MINUTES` (default 30) shows a badge and hint, but the
row stays open so the holder may return and others may take it over.

## Autosave and save

- Autosave writes the draft and touches the session; it never creates a version.
- Each autosave carries the draft revision the caller saw; a mismatch is `409`.
- Save commits the draft only if its base is still the head and the expected
  document revision matches. Any mismatch is `409`, never a silent overwrite.
- A save closes the session as `committed`; a subsequent visit starts a new session
  from the new head.

## Takeover and discard

- Takeover requires the session to be `open`; the new holder gets a fresh secret and
  the old browser's writes fail with `409`.
- Discard accepts `open` **and** `stale`; it drops the draft and keeps the row as
  history. Terminal sessions cannot be discarded again.
- Web forms require CSRF and a confirmation checkbox. The checkbox is a UX guard;
  the server check is permission + CSRF + session state.

## Read-only preview

Any editor may inspect another session's autosaved copy at
`/edit/<document>/session/<session>/preview`:

- `open`: read-only rendering of the draft with "held by another browser session";
  the holder is redirected to the editor.
- `stale`: the same rendering with "this copy is read-only" and the discard form.
- The page has no editing form; only the holder secret can write.
- Preview requires the same edit permission as takeover; pure readers never see
  internal working copies.

## Presentation

The session picker lists the 10 most recent sessions; older ones collapse into a
"Earlier sessions" disclosure. Each row names the creator (own display name or
"You" for the signed-in user, "Another user" otherwise -- there is no directory in
this process), the last-seen client label, a masked address (IPv6 keeps its host
groups), and an idle badge when applicable. Copy says "another browser session",
not "another device": the address is a snapshot and may be stale.

## Surfaces

- Web: `/edit/<document>` (editor or picker), session begin/takeover/discard/preview,
  and `/edit/<document>/session-state` for the holder check.
- REST: `document.autosave`, `document.save`, and the editing-session actions.
- MCP: autosave and suggestions only; committing a head stays REST-only.
- No User Task is created: the person edits in their own browser session.

## Tests

- `tests/test_editing_sessions.py`: secrets, one open session, stale by head move,
  stale discard, open/stale expiry, draft deletion.
- `tests/test_web_editing_sessions.py`: picker vs editor, takeover (old writer 409),
  read-only preview (open and stale), stale preview + discard, idle badge, history
  collapse, RTL.
- `tests/test_editing_session_actions.py`: the REST surface.
- `tests/test_i18n.py`: every shipped catalogue carries the keys.

## Non-goals

Real-time co-editing or merge; cross-device notifications; background expiry jobs;
a directory lookup for creator names; storing raw IPs beyond the holder snapshot.
