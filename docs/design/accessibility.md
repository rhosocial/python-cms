# Accessibility enhancement programme

- Date: 2026-12-22
- Worktree: `.worktree/app-shell` (branch `feature/app-shell`)
- Status: design plus the implemented slices listed in §0.1; everything else is
  still a plan
- Target: WCAG 2.2 level AA on the Web surface (reading, editor, diff, collections,
  copilot), plus narration/audio as one optional part of it
- Related: `app-shell.md`, `i18n.md`, `content-anchor.md`

This is a programme, not a single feature. It has three parts that do not ship at the
same speed: **content guarantees** (cheap, mostly server-side), **reader display
preferences** (cheap, CSS + one script), and **narration** (browser speech first,
server-generated audio later and only per deployment).

### 0.1 Implemented so far (2026-12-22)

- **Slice 1 markup** (from the gap register): skip link and one `<main>`, one `<h1>`
  in the editor, `scope="col"` on table headers, `<caption>` from
  `TableBlock.caption`, per-block `lang`, accessible names on media and chemistry,
  a polite copilot log, editor focus/visibility fixes. All in the tree, static
  tests in `tests/test_a11y_markup.py`.
- **Slice 1b publish gate** (`domain/accessibility.py`): `FindingCode` /
  `Finding` / `AccessibilityReport`, `FindingSeverity`, `AccessibilityGate`
  (`CMS_A11Y_GATE=off|warn|block`, default `warn`). Findings are computed over the
  *version being published*, so an older snapshot reports what it carries.
  Checks emitted: heading level skip, content `h1`, table without a header row,
  numbered table without a caption, audio/video without a transcript, PDF
  without a description. Codes whose remedy has no field yet (`math_no_speech`,
  `chem_no_speech`, `image_no_description`, `diagram_no_description`,
  `table_large_no_summary`, `video_no_captions`, `link_generic`) are deliberately
  not emitted: a warning the author cannot fix is noise.
- **Acknowledgements**: `Acknowledgement`, `cms.accessibility_acks` (append-only,
  primary key `(version_id, code, actor)`), `AccessibilityAckRepository` (PostgreSQL
  and in-memory), `PublishInput.acknowledgements`, REST/MCP accept them, the Web
  publish form reads `ack_<code>` reasons, and `block` refuses with
  `accessibility_gate` (422) until every warning code of that version is
  acknowledged. Republishing reuses recorded rows.
- **Editor panel**: a fifth rail tab ("Accessibility") lists the head version's
  findings, each linking to `#block-<id>`; under a `block` deployment it carries
  the reason-per-code publish form. MCP/REST carry the same codes.
- **Catalogue**: 17 `web.a11y.*` msgids plus two `domain.accessibility.*` errors,
  translated in all ten fully catalogued interface languages (en, zh_CN, ar, fr,
  ru, es, de, ja, pt, ko). Logical properties only, so the panel mirrors in RTL.
- Verified on the local stack against PostgreSQL: panel shows
  `table_no_caption` for the paper's table, REST publish records the ack row (1
  row, reused on republish), 151 targeted tests green.

- **Slice 1c guidance fields** (2026-12-22, after the gate): `BlockSpeech`
  (`speech`, ≤ 2 000) and `BlockDescription` on the blocks that need them --
  `code`, `latex`, `mermaid`, `table`, `chemistry` carry `speech`; `image`,
  `table`, `mermaid`, `chemistry` carry `description`; `image`, `table`,
  `mermaid`, `chemistry` carry `alternative_id: BlockId`; `CaptionTrack.media_id`
  is the captions file. Every field is optional with `exclude_if` unset, so old
  snapshots serialise byte-identically and `BlockSchema.VERSION` stays 2.
  New findings, now that the remedy exists: `math_no_speech` (numbered formula),
  `chem_no_speech` (unless a structure has `alt`), `diagram_no_description`
  (neither description nor speech), `table_large_no_summary` (> 50 cells and no
  speech), `image_no_description` (suggestion: alt > 125 chars), `video_no_captions`
  (no captions file).
  Projection: `alttext` on `<math>` plus `role="math" aria-label` on its span
  (KaTeX output copies the label), chemistry expression labels prefer `speech`,
  structures prefer `speech` over `alt`, tables carry `aria-describedby` to a
  hidden summary, long descriptions are visible paragraphs (`cms-block-description`),
  `alternative_id` resolves to a link to the numbered equivalent (marked
  unresolved otherwise), captions resolve through the media map (the language
  map stays a seam), audio/video players describe themselves with their
  transcript, and the PDF frame with its description.
  Editor: the fields are visible in the no-JavaScript form for their kinds and
  round-trip through the preserved payload (`typed_fields`, `BlockRow`,
  `carry_extra`), covered by `tests/test_web_editor_guidance.py`.
- **Authored colour removed** (G16): `\color`/`\textcolor` keep their content and
  drop the colour; `mathcolor` is no longer admitted by the allowlist. The theme
  owns colour.
- **Minimap hidden from assistive technology** (G22): the diff overview strip is
  `aria-hidden`; every target it offers is in the change list.
- The copilot chat log was already `aria-live="polite" aria-relevant="additions"`
  (G23), and SmilesDrawer already marks its SVG `aria-hidden` and follows
  `data-scheme` (G15), so those two needed no change.

- **Slice 2 reader display preferences** (2026-12-22): `preferences.js` gains four
  axes (`reading-size` sm/md/lg/xl, `reading-spacing` normal/relaxed/loose,
  `reading-letters` normal/wide, `reading-measure` normal/narrow), each stored in
  `localStorage` and a cookie, applied to `<html>` before first paint; a
  hyphenated axis key maps to the camelCase dataset property (`data-reading-size`
  is `dataset.readingSize` -- writing the hyphenated key throws). A "Reading"
  disclosure in the topbar is hidden in the markup and unhidden by the script; it
  carries one labelled select per axis and a reset that clears only the reading
  axes. The high-contrast theme joins the theme menu (and its stylesheet link),
  and `dyslexic` joins the font axis with an OS-family stack in `shell.css`.
  `content.css` applies size, leading, paragraph margin, letter/word spacing
  (reset inside code, formulas, diagrams and chemistry) and a `max-inline-size`
  measure; every rule is logical, so RTL mirrors. Verified in the browser: the
  panel appears, `xl` gives a 20 px article, wide letters reach prose but not
  math, the cookies are written, and reset restores the defaults.

Still plan: narration (§5), inline `MathNode.speech` (phase 2), the remaining
editor and collection naming fixes in §6–§7, and the conformance harness in §8.

---

## 1. What the reading page has today (and where it lives)

| Concern | Implementation | File |
|---|---|---|
| Block vocabulary | One closed Pydantic union, optional `name`/`meta`/`width`/`align` | `src/rhosocial/cms/domain/blocks.py` (BaseBlock 191–210, union 845–866) |
| Inline AST | text/strong/emphasis/code/link/reference/math/footnote | `domain/inline.py` (MathNode 342–360) |
| HTML | One whitelist renderer + `HtmlAllowlist` | `adapters/web/render.py` (allowlist 103–516, `BlockRenderer` 2077–2894) |
| Numbering / references | Two-pass plan; `block-<id>` anchors only for numbered things | `domain/numbering.py`, `render.py:2230–2234` |
| Article language / direction | `<html lang dir>` = interface, `<article lang dir>` = article | `templates/base.html:3`, `templates/document.html:32`, `i18n.py:288–291` |
| Article metadata row | Server defaults (`CMS_ARTICLE_META`) + reader cookie/localStorage | `templates/document.html:35–83`, `settings.py:118–165`, `static/article.js:33–102` |
| Collections strip | Chips in the article header | `templates/document.html:84–91`, `static/article.css:8–47` |
| Anchor flash / smooth jump | Class reuse, reduced-motion aware | `static/article.js:104–167`, `static/article.css:138–177` |
| Maths | Server MathML + KaTeX after sanitisation | `render.py:945–2200`, `static/math-init.js` |
| Chemistry | mhchem for reaction/formula, SmilesDrawer for structure | `render.py:2703–2821`, `static/smiles-init.js` |
| Media | native players, per-language caption URL map, same-origin PDF frame | `render.py:2497–2701` |
| Feedback states | `role=status` autosave, `role=alert` conflict/error | `templates/editor.html:74–76,627` |
| Diff interaction | keyboard nav, `aria-live` counters, native `<dialog>` sheet | `templates/version_diff.html:197–245`, `static/version-diff.js:780–793` |
| Interface preferences | theme / scheme / font, cookie + localStorage, pre-paint | `templates/base.html:31–113`, `static/preferences.js` |
| Design tokens, focus, forced-colors | shared webui tokens and base rules | sibling package `rhosocial-webui` `static/base.css:95–135,218–266` |

### 1.1 Gap register (highest-risk first)

Every row is verified in this tree; the "missing" column is the actual absent attribute
or semantic, not a wish.

| # | Area | Missing today | File / line | SC |
|---|---|---|---|---|
| G1 | Landmarks | No skip link; `<main>` has no id | `templates/base.html:120` | 2.4.1 |
| G2 | Landmarks | Editor nests a second `<main class="editor-canvas">` inside the base `<main>` | `templates/editor.html:73` | 1.3.1 |
| G3 | Page heading | Editor has no `<h1>`: the title is an `<input class="doc-title">` | `templates/editor.html:112` | 1.3.1, 2.4.6 |
| G4 | Tables | `<th>` never carries `scope` (allowlist admits it, renderer never emits it) | `render.py:2369–2374, 2407–2412`; `render.py:203` | 1.3.1 |
| G5 | Tables | `<caption>` exists only when a NumberingPlan numbers the table; no authored caption field | `render.py:2361–2366`; `blocks.py:307–327` | 1.3.1 |
| G6 | Mixed language | No per-block language; only the whole article has `lang` | `blocks.py:191–210`; `document.html:32` | 3.1.2 |
| G7 | Headings | Heading level 1–6 free, no hierarchy check; a content `h1` duplicates the title `<h1>` | `render.py:2258–2264`; `editor.html:238–241` | 1.3.1, 2.4.6 |
| G8 | Maths | Server MathML has no accessible name (`alttext`/`aria-label`); allowlist drops `annotation` | `render.py:2177–2200`; `render.py:112–139`; `inline.py:342–360` | 1.1.1 |
| G9 | Chemistry | Reaction/formula has no accessible name; only the structure has `role=img aria-label` | `render.py:2711–2737` vs `2791–2792` | 1.1.1 |
| G10 | Video captions | `CaptionTrack` has no file reference; the page never passes `caption_urls`, so `<track>` is never emitted in production | `blocks.py:509–516`; `pages.py:1294–1299`; `render.py:2617–2633` | 1.2.2 |
| G11 | Transcripts | Video has no transcript at all; audio transcript is optional and not linked to the player | `blocks.py:561,570–580`; `render.py:2540–2549` | 1.2.1, 1.2.3 |
| G12 | Player names | `<audio>`/`<video>` carry no accessible name (native controls announce only "audio"/"video") | `render.py:2547,2597` | 4.1.2 |
| G13 | PDF | Frame title is the file name only; description is nearby but not linked as a text alternative | `render.py:2695–2701` | 1.1.1, 1.3.1 |
| G14 | Diagrams | Mermaid replaces its labelled source fallback with an unlabelled SVG; no description field | `static/mermaid-init.js:38–55` | 1.1.1 |
| G15 | Structures | SVG is drawn with a hard-coded `"light"` palette; outer `div` and inner `svg` both `role=img` with the same label | `static/smiles-init.js:46–53`; `render.py:2791` | 1.1.1, 1.4.11 |
| G16 | Authored colour | `\color`/`\textcolor` emit arbitrary `mathcolor` hex, uncheckable against any theme | `render.py:1794–1805, 299–300` | 1.4.3 |
| G17 | One renderer rule | ~~A second block renderer lives in a Jinja macro~~ — resolved: `_macros.html` keeps only `block_label`; the diff gaps and the suggestions page receive `BlockRenderer` fragments | done | 1.3.1, 2.4.6 |
| G18 | Editor toolbar | Toolbar/inserter are hidden by `opacity:0` only, so their controls stay focusable and screen-reader visible on every block | `static/cms.css:1035–1059, 1113–1148` | 2.4.7, 4.1.2 |
| G19 | Editor names | Every block view is named "Edit block"/"View block" with no block type/id/index; every inserter is "Insert block here" | `templates/editor.html:152,189–191`; `static/editor.js:373–374,402` | 2.4.4, 4.1.2 |
| G20 | Focus | `.doc-title:focus-visible` removes the outline and leaves a 6% tint | `static/cms.css:674–680` | 2.4.7 |
| G21 | Links | Documents list repeats "Edit" with no document context; collection member action buttons repeat "Move up"/"Save"/"Remove" with no member context, in unlabelled forms | `templates/documents.html:12`; `templates/collection.html:43–94` | 2.4.4, 1.3.1 |
| G22 | Diff noise | The minimap is an `<aside>` of links duplicating the chip nav; unchanged ticks are aria-hidden but changed ones are not | `templates/version_diff.html:424–441` | 1.3.1 |
| G23 | Copilot | Chat log is `aria-live="off"`; a server re-render inserts the answer with no live region or focus move | `templates/editor.html:447–474` | 4.1.3 |
| G24 | Narration anchor | `block-<id>` exists only on numbered blocks, so a player cannot highlight a plain paragraph; default render must stay byte-identical | `render.py:2230–2234`; `tests/test_render_numbered.py:139–147` | (narration) |
| G25 | Feeds | Feed responses carry no `ETag`/`Last-Modified`/`Cache-Control`; audio added to a feed would be rebuilt on every poll | `adapters/web/pages.py:2203–2207` | (cost) |
| G26 | Contrast theme | webui ships `themes/high-contrast.css`, base.html exposes seven other themes and not it | `templates/base.html:9–18`; webui `static/themes/high-contrast.css` | 1.4.3/1.4.6 |
| G27 | Reader display | Only theme/scheme/font axes exist; no text size, spacing or measure | `static/preferences.js:12–31`; `static/content.css` | 1.4.4, 1.4.12 |
| G28 | Reparenting | Blocks can only change containers by dragging; the form exposes insert/move-up/move-down/duplicate/remove only | `static/editor.js:743`; `adapters/web/forms.py:409–413` | 2.1.1, 2.5.7 |
| G29 | Audio description | Allowlist admits `track kind=descriptions`, but the model can express only `captions` and only one track | `render.py:266–269,2629`; `blocks.py:509–516` | 1.2.5 |

---

## 2. Content-side guarantees (what the CMS must produce)

The governing rule: **requirements are publish-time warnings with an explicit
acknowledgement, never model-level requirements.** Versions are immutable
(`AGENTS.md` hard rule 2), so a field that becomes mandatory later cannot be
back-filled into old snapshots. Making it mandatory in the model would make old
versions unreadable. The gate therefore checks the version being published and
records an acknowledgement per version.

### 2.1 Per-block language (`lang` on the block wrapper)

- Add `lang: LanguageTag | None` to `BaseBlock` (reuse the existing BCP-47-like
  `LanguageTag` at `blocks.py:481–506`), optional and `exclude_if` unset, following
  the `LayoutRules.is_unset` precedent at `blocks.py:125–141, 209–210`.
  Naming: **`lang`, not `language`** — `CodeBlock.language` already means syntax
  (`blocks.py:367–375`) and must not be conflated.
- `HtmlAllowlist.GLOBAL_ATTRIBUTES` is only `{"class"}` (`render.py:193`). Add
  `lang` and `dir` as validated global attributes: `lang` against the existing
  `LANGUAGE_TOKEN` (`render.py:271,444`), `dir` against a fixed enum
  `{ltr, rtl, auto}` in `ENUM_ATTRIBUTES`.
- `BlockRenderer` emits `lang="…" dir="auto"` on the block's own wrapper only when
  the tag differs from the article language. Wrappers: `<p>`, `<hN>`, `<ul>/<ol>`,
  `<table>`, card `<div>`, group `<div>`. Never on code, LaTeX, Mermaid or
  chemistry content, which is language-neutral or already isolated LTR
  (`content.css:34–74,168–174`).
- The editor exposes it in `typed_fields` (`templates/_macros.html:151+`) and
  round-trips it through the row/extra form (`adapters/web/forms.py`), so the
  no-JS editor can set it too.
- Gate: no warning (mixed-language blocks are legitimate either way).

### 2.2 Heading hierarchy

- `render.py:2258–2264` emits the authored level unconditionally; `editor.html:238`
  offers 1–6 with 2 as default. No check exists.
- Add a domain finding `heading_level_skipped` (level jumps by more than one) and
  `heading_level_one_in_content` (content `h1` under the article `<h1>`). Both are
  warnings; the editor offers 2–6 for new headings.
- The second renderer (`_macros.html:56`) must be deleted (see §2.10) because it
  forces `<h2>` and hides every level.

### 2.3 Tables

- Emit `scope="col"` on header cells (and `scope="row"` later if row headers are
  modelled); `render.py:203` already admits the attribute.
- Add `caption: BlockText | None` to `TableBlock`. Render it as `<caption>`,
  prefixed by the display number when the plan numbers the table (today the
  caption is number-only). `TableBlock.header` already exists; an empty header
  means "no header row" and the gate warns once (`table_no_header`).
- Announce counts: the gate/résumé uses `column_count` (`blocks.py:329–332`) and
  `len(rows)`, never authored numbers.
- Large tables: the gate suggests a spoken summary / long description; it never
  reads a whole table into narration (§5).

### 2.4 Figures, alt and long descriptions

- `ImageBlock.enforce_alt_text` already makes `alt` mandatory except for
  decorative images (`blocks.py:397–414`) — keep it.
- Add `description: BlockText | None` (long description) to `ImageBlock`,
  `TableBlock`, `MermaidBlock` and `ChemistryBlock`. Bound to `TextRules.MAX_LENGTH`
  (20 000) and canonicalised by `TextRules.normalize`.
- Render the long description as a visible paragraph after the figure (or inside
  `<figcaption>` when short); do **not** resurrect `longdesc` URLs. One field,
  authored, versioned. A dangling reference is not possible because the text lives
  on the block.
- Gate suggests (does not require) a description when `alt` exceeds ~125 chars or
  the block is a diagram/table.

### 2.5 Lists, code, links, cards

- Lists already render `<ul>/<ol>` + `<li>` (`render.py:2265–2268`); items are plain
  text (`blocks.py:280–287`), so no decoration is needed. Ordered lists announce
  item numbers naturally.
- Code: announce the language and line count in narration; keep `pre/code` as is.
  Token `<span class="tok-*">` are text, not images — no ARIA needed.
- Link text: `LinkNode` requires visible children (`inline.py:306–323`), but the
  lists repeat generic verbs (G21). Fix with `aria-label="Edit <title>"` (never
  bare "Edit") in `documents.html` and the collection member forms; the context
  link text can stay short.
- Cards: `CardBlock.plain_text` already linearises eyebrow/title/body/link
  (`blocks.py:739–753`); the HTML should use `<h3>` only inside a container
  (`render.py:2834`) — currently a top-level card also emits `<h3>`, which can skip
  a level. Move that decision into the heading-level check.

### 2.6 Maths and chemistry (the alt/label gap)

- **Math has no `alt`.** `MathNode` (inline) and `LatexBlock` have no accessible
  text; MathML is present but screen-reader support is inconsistent, and KaTeX
  replaces it (`static/math-init.js:29–37`) with its own `<math>` plus an
  `annotation` the server allowlist never emits (`render.py:112–139`).
- Add `speech: BlockSpeech | None` to `LatexBlock`, and later to `MathNode`.
  Server output: `alttext` on `<math>` (add to the allowlist for `math`) and,
  when `speech` exists, `role="math" aria-label` on the wrapper span. `speech`
  is the single source of truth; do not add a second `alt` that can disagree.
  `math-init.js` must copy the label onto the KaTeX `<math>` (one small addition)
  because KaTeX rewrites the element's children.
- Chemistry: `ChemistryBlock` requires `alt` for structures (`blocks.py:665–685`)
  and renders `role=img aria-label=alt` (`render.py:2791`). Reactions/formulas
  have no label. Add the same `speech` field to `ChemistryBlock`: for a structure
  it defaults to `alt` (never duplicated), for a reaction/formula it replaces the
  unreadable mhchem source. Render it as `role="math" aria-label` on the
  `cms-math--chem` span. Add `"math"` to `HtmlAllowlist.ROLES` (`render.py:274`).
- Fix G15 while here: one image role only (drop the wrapper role after the SVG
  exists, or keep the wrapper label and mark the SVG `aria-hidden`), and draw with
  `data-scheme`, not the hard-coded `"light"`.

### 2.7 Media: transcripts, captions, PDF

- Audio: `transcript` exists but is optional and rendered as an unlinked `<p>`
  (`render.py:2540–2549`). Require nothing in the model; gate warns
  `audio_no_transcript`; when present, link it with
  `aria-describedby` on `<audio>` (add the attribute to the allowlist for
  `audio`, and node id grammar restricted to a fixed `narration-`/`transcript-`
  prefix). Give the player an `aria-label` from the title.
- Video: add optional `transcript` to `VideoBlock`. The real defect is G10: add
  optional `media_id` to `CaptionTrack` (`blocks.py:509–516`) so a `<track>` can
  resolve through the existing media map; keep `caption_urls` only as a test/
  embedding seam. Because old snapshots may carry `captions` without a file,
  `media_id` must stay optional and the gate warns when a declared caption has
  no file. One track only: multiple captions tracks are a follow-up; `kind`
  stays `captions` (audio description needs a separate track model, G29).
- PDF: `DocumentBlock.description` already exists (`blocks.py:615`). Render it as
  the frame's text alternative: visible paragraph, and `aria-describedby` on the
  iframe. `title` should include the page count and not only the file name. Gate
  warns `pdf_no_description`. Tagged PDF remediation is out of scope (§8).
- File: description optional; gate only suggests it.

### 2.8 Authored colour and contrast

- Authors can author exactly one colour: `\color`/`\textcolor` in LaTeX become
  `mathcolor` (`render.py:1794–1805`). The theme is unknown at render time, so
  contrast cannot be guaranteed; in dark mode `\color{black}` is invisible.
  Decision: **remove `color`/`textcolor` from `LatexMathML.COLOUR_COMMANDS`**
  (`render.py:1367`), drop `mathcolor` from the allowlist, and let the theme own
  colour. If author colour must stay, map it to a token name, never a hex.
- Everything else (code tokens, callouts, links) already follows webui tokens
  (`content.css:192–233`); contrast is a token-level check, not an authored one.
  Add the offline token-contrast test in §8.2.

### 2.9 Where checks run: editor and publish gate

- New domain module `domain/accessibility.py`: pure, no protocol, over a full
  `BlockList` plus the `NumberingPlan`:
  ```python
  class FindingCode(StrEnum):
      HEADING_LEVEL_SKIPPED = "heading_level_skipped"
      HEADING_LEVEL_ONE_IN_CONTENT = "heading_level_one_in_content"
      TABLE_NO_HEADER = "table_no_header"
      TABLE_NO_CAPTION = "table_no_caption"
      TABLE_LARGE_NO_SUMMARY = "table_large_no_summary"
      IMAGE_NO_DESCRIPTION = "image_no_description"
      MATH_NO_SPEECH = "math_no_speech"
      CHEM_NO_SPEECH = "chem_no_speech"
      DIAGRAM_NO_DESCRIPTION = "diagram_no_description"
      AUDIO_NO_TRANSCRIPT = "audio_no_transcript"
      VIDEO_NO_CAPTIONS = "video_no_captions"
      VIDEO_NO_TRANSCRIPT = "video_no_transcript"
      PDF_NO_DESCRIPTION = "pdf_no_description"
      LINK_GENERIC = "link_generic"

  class Finding(BaseModel):          # frozen, bounded
      code: FindingCode
      block_id: BlockId
      severity: FindingSeverity      # suggestion | warning (never "error" in v1)
      params: dict[str, str] = {}    # count/level; no translated text
  ```
  Findings carry a **code** and data, never a message string: catalogue keys must be
  literals at every call site (`i18n.md:119–120`), so the template maps code →
  literal `gettext` key in a macro, exactly like `shortcut_label`/`role_label`.
- Consumed twice: (a) the editor renders them in a new "Accessibility" block in
  the Meta/Inspector rail (`editor.html:574–589` is the natural home, or the
  inspector), each linking to the block's `#block-<id>` (the editor canvas already
  anchors every row, `editor.html:151`); (b) `PublicationService.publish`
  (`services/content.py:485`) evaluates the same function before recording the
  publication.
- Gate policy is a deployment setting: `CMS_A11Y_GATE=off|warn|block`
  (default `warn`). `warn` records the findings plus any acknowledgement and
  publishes; `block` refuses until every warning is acknowledged.
- Acknowledgement: new append-only table `cms.accessibility_acks`
  (`document_id`, `version_id`, `code`, `actor` = token `sub`, `reason`,
  `created_at`), unique on `(version_id, code, actor)`. It is not part of the
  immutable version and does not mutate it. `PublishInput` gains a typed
  `acknowledgements: tuple[AcknowledgementInput, ...]` (code + reason); the
  service verifies each code is among the current findings and records the row.
  Old versions can therefore be re-published with an explicit ack, which is the
  only way immutability and a gate can coexist.

### 2.10 One renderer, or the a11y work only reaches half the site

`templates/_macros.html:52–114` is a hand-written second block renderer. It
forces `<h2>`, drops ids, numbering, `scope`, `alt` semantics and `lang`; it is
used by the diff's collapsed context gaps (`version_diff.html:52`) and by the
suggestion review page (`suggestions.html:24`). This violates the plan's "do not
copy a second renderer" rule and guarantees drift. Decision: **delete the macro
and pass rendered fragments** (an `id -> Markup` map, as the editor already does at
`pages.py:1366–1369`) into both templates; the diff controller already has a
`BlockRenderer` (`pages.py:1904–1946`). This is a prerequisite for G4/G5/G6/G7
fixes on the diff and suggestion surfaces.

---

## 3. Per-block guidance fields (evaluate, then choose)

### 3.1 Candidate fields

| Candidate | Shape | Purpose | Belongs to |
|---|---|---|---|
| `lang` | `LanguageTag \| None` | natural language of this block's prose | block model (`BaseBlock`) |
| `speech` | bounded plain text (≤ 2 000) | how to read the block aloud ("the sum from i equals one to n of λᵢvᵢ equals zero") | block model, on `LatexBlock`, `ChemistryBlock`, `TableBlock`, `MermaidBlock`, `CodeBlock`; `MathNode` later |
| `description` (long description) | bounded plain text (≤ 20 000) | text alternative for a complex visual | block model on `ImageBlock`, `TableBlock`, `MermaidBlock`, `ChemistryBlock`; reuse existing `DocumentBlock.description` |
| `caption` (table) | bounded text | visible caption / table name | block model (`TableBlock`; images already have one) |
| `transcript` (video) | bounded text | text alternative for video | block model (`VideoBlock`) |
| `alternative_id` | `BlockId \| None` | "the text/table equivalent is that block" (e.g. a table view of a diagram) | block model on `MermaidBlock`, `ImageBlock`, `TableBlock`, `ChemistryBlock` |
| `render_hint` (palette, simplify, prefer-table) | enum | presentation for this block | **reader preference, not content** (see 3.3) |
| table header semantics | none | `header` already exists; `scope` is derived | renderer only |
| table row/column counts | none | generated from `column_count`/`len(rows)` | narration/gate only |

All text fields reuse `TextRules`, `BlockText`, `BlockSpeech` aliases, and are
`exclude_if` unset so existing snapshots and `tests/fixtures/golden_document.json`
serialise byte-identically. `BlockSchema.VERSION` stays 2 (`blocks.py:68–79`); a
bump is only for a required/renamed field, which this design avoids.

### 3.2 Trade-offs of placement

| Placement | Pros | Cons |
|---|---|---|
| Block model field | typed + validated; inside the immutable version; portable across REST/MCP/feed; searchable and inspectable; editor form; no join | schema growth; editor/`typed_fields`/inline-serialiser work; golden fixtures; every new field is another thing the diff must compare |
| `meta` namespace (`x-a11y`) | no core change; third-party extension point already round-trips (`blocks.py:165–188`) | no shape or bounds; invisible to renderers unless an adapter reads it; no editor UI; no other consumer; not searchable; the CMS cannot enforce or report on it |
| Side table | good for state that is *about* a version (acks, audio cache) | breaks portability of content guidance: a snapshot alone would no longer be complete; needs a join, a migration and a cleanup policy |
| Generated description | free for the author; can cover legacy content | model/provider dependent, cannot be corrected, costs money, and fabricated semantics are worse than an honest "diagram" announcement |

Decision: content guidance lives in **block fields**. `meta` stays for foreign
annotations only; a side table is used only for acks and generated audio. Generated
text is a **default announcement**, never a substitute for an authored field, and
may be proposed by the copilot as a *draft* that a human accepts (never auto-applied).

### 3.3 Recommendation per block family

| Block | Fields | Default when absent | Gate |
|---|---|---|---|
| paragraph / heading / quote / list / card | `lang` | article language | none |
| table | `caption`, `speech`, `description`; `header` exists | caption = "Table N"; speech = "Table N, R rows, C columns" | `table_no_header`, `table_no_caption` (numbered tables), `table_large_no_summary` (> 50 cells) |
| image | `alt` (existing), `caption` (existing), `description`, `alternative_id` | alt only | suggestion when alt is long or the figure is a chart |
| latex block | `speech` | "Formula 2" (number only) | `math_no_speech` warning for numbered display formulas |
| inline maths | `MathNode.speech` (phase 2) | nothing; surrounding prose carries meaning | none |
| chemistry | `speech` (all kinds), `description` (structure), `alt` (structure, existing) | structure → `alt`; reaction/formula → "Chemical reaction"/"Chemical formula" | `chem_no_speech` warning |
| mermaid | `description`, `speech`, `alternative_id` | "Diagram" | `diagram_no_description` warning |
| code | `speech` | "Code block, Python, 12 lines"; body never read | none |
| audio | `transcript` (existing) | title only | `audio_no_transcript` warning |
| video | `transcript`, `captions.media_id` | title only | `video_no_transcript`, `video_no_captions` warnings |
| file | `description` (existing) | name + type + size | suggestion |
| PDF | `description` (existing) | name + pages | `pdf_no_description` warning |
| embed | `title` (existing) | URL | none |

`render_hint` is **not** added: palette, contrast, simplification and "prefer a
table view" are reader-side preferences (§4) or a content-provided equivalent block
via `alternative_id`. Content cannot know the reader's display or colour needs, and
a content hint would let an author override the reader. `width`/`align` remain the
only presentation hints, and they are layout, not accessibility.

`alternative_id` validation: check only the id grammar in the block model; resolve
at render time and degrade to no link plus a warning when absent (the same rule as
`ReferenceResolution`). Do not validate membership in `BlockList`: the editor and
diff build single-block `BlockList` fragments (`pages.py:1378,1912,1946`) and a
dangling pointer there is normal, not a corrupt version.

### 3.4 Authoring and requirements

- Human authors write `speech`/`description`; the copilot may draft them into the
  current working copy as ordinary suggestions, never commit them directly.
- Nothing becomes model-required (immutability); the gate warns. The only existing
  hard requirements stay hard: image `alt` (non-decorative) and structure `alt`.
- The editor form must expose every new field for every row, because
  `typed_fields` emits all fields for all kinds (`_macros.html:146–150`); the
  parser (`forms.py`) and the inline serialiser (`editor.js`) must round-trip them
  or they are silently lost. This is the largest implementation risk of the field
  slice: the inline AST serialiser rebuilds nodes from the DOM, so `MathNode.speech`
  needs a DOM marker (`data-math-speech`) or the field will not survive an edit.

---

## 4. Reader display preferences (independent of narration)

WCAG 2.2 AA does not require a preferences panel, but text size/spacing, contrast
and a legible font are the cheapest real gains for low-vision and dyslexic readers.
They are **interface state**, exactly like theme/font today (`preferences.js`):
no content, version or projection is involved.

### 4.1 Axes

| Axis | Values | Implementation |
|---|---|---|
| Text size | `sm` / `md` / `lg` / `xl` | `html[data-reading-size]` → `.cms-document { font-size: …rem }`; headings scale by `rem`, not fixed px |
| Line spacing | `normal` / `relaxed` / `loose` | `--cms-reading-leading`: 1.5 / 1.8 / 2.1 on prose; WCAG 1.4.12 asks for support up to 1.5 line height, 2× paragraph spacing, 0.12em letter, 0.16em word |
| Letter/word spacing | `normal` / `wide` | `letter-spacing: 0.12em; word-spacing: 0.16em`; apply to prose only, never to code/KaTeX |
| Measure | `narrow` / `normal` | max inline size 60ch / 72ch on `.cms-content`/`.cms-document` |
| Contrast | reuse `data-theme="high-contrast"` and `data-scheme` | link webui `themes/high-contrast.css` in `base.html` and add it to the theme menu; nothing new in CMS CSS |
| Font | reuse `data-font`; add `dyslexic` | a local font pack (Atkinson Hyperlegible/Lexend if vendored, else `Verdana, Tahoma, sans-serif`) — no CDN, per webui rule; ship in `static/` or a webui font pack |
| Motion | system only | keep `prefers-reduced-motion` detection (`article.js:105`, `article.css:165–177`); do not add a manual toggle — a manual "reduce" that is off while the OS says reduce would be a regression |

### 4.2 Panel and storage

- One "Reading" `<details>` in the topbar (`base.html:51–112`), separate from the
  language/theme/font disclosures, so the bar does not grow a fourth row of
  controls. It is hidden until the script unhides it (same pattern as the diff
  toolbar, `version_diff.html:197`), because without JS it can do nothing.
- Reuse `preferences.js`, not a second script: extend its `axes` table
  (`static/preferences.js:12–31`) with `reading-size`, `reading-spacing`,
  `reading-measure` and `dyslexic` (font axis value), same `localStorage` then
  cookie fallback, same pre-paint application to `documentElement`.
- The article metadata control (`article.js:33–102`) stays separate: it is
  per-article and server-defaulted; reading preferences are global and client-only.
- Reset button clears only the reading axes; panel announcement of a change is
  handled by the visible value label and the select's own announcement; do not add
  a live region for preference changes (it would be noise).

### 4.3 CSS rules to add

In `static/content.css` (reading page only) and `article.css` (shell values), all
rules use logical properties and apply under `:root[data-reading-*]`; no physical
left/right, so RTL mirrors for free. Do not touch `content.css` formula/code
blocks: they already isolate direction and must keep their own spacing.

---

## 5. Narration

### 5.1 Options

| Option | Voice consistency | Cost | Privacy | Caching / feeds | Failure modes |
|---|---|---|---|---|---|
| Browser `SpeechSynthesis` | Per device, per browser; good to poor; no control | Zero backend | Content never leaves the device | No audio file; nothing to cache; no feed enclosure | No voices for a language; Chrome cuts long utterances; voices load async; pause/resume varies |
| Server TTS (llm-center or external API) | One voice per deployment/language, consistent | Per character + storage + compute | Article text goes to a provider | Content-addressed audio, cacheable, feed enclosure | Provider down; cost; latency; voice licensing; regeneration on new versions |
| Hybrid: browser by default, server audio optional per deployment | Browser for interactive readers; server voice for published/feeds | Zero until enabled | Browser local by default; provider only when opted in | Server path only | Both paths must share one projection and one player contract |

**Recommendation: hybrid, browser-first.** Default deployment = browser speech:
zero infrastructure, no content leaves the device, works on private drafts, and is
the only option that is genuinely cheap (this is the "easy" side of the programme).
Server audio is an **optional provider** enabled per deployment, pre-generated for
published versions, and used for reading pages, enclosures and podcasts. It must
never be generated on a request that an anonymous reader or a feed poll can trigger
without a budget (§5.6). The same `NarrationPlan` feeds both, so the reader
experience does not fork.

Narration is a rendering in the auditory modality, and it is a **two-stage**
projection: the deterministic `NarrationPlan` (what to speak, in which order, for
which block, with which display number) is the render; TTS is a *materialisation*
of that render by a non-deterministic, paid provider. The stages are separate
objects because they age differently: the plan is recomputed from the immutable
version whenever the renderer changes, while the audio is generated once per
`(version_id, language, voice, engine, engine_version, plan digest)` and reused
forever, since a version never changes. The audio bytes live in the media
registry (content-addressed) and a `narration_assets` row is only the cache index
and its provenance -- never content inside the version. A public read only ever
looks the artefact up; a feed enclosure points at an artefact that already
exists.

#### Who owns what

| Concern | CMS | llm-center (when it offers speech) |
|---|---|---|
| Spoken text, segment order, block ids, offsets, display numbers | yes | no |
| `speech` / `description` / `alt` / `transcript` fields and the findings | yes | no |
| Provider credentials, voice catalogue, quota, per-character usage, attempts, retries, health | calls it | yes |
| Audio bytes, stable public URL, cache identity, feed enclosure | yes (media registry) | no (returns bytes only) |
| Deduplication of identical text | its own asset cache | optional, cost only |
| Scope/authorisation of the caller | CMS checks its own scope | `llm.speech:invoke` on the service credential |

The provider contract the CMS depends on is its own: `voices(language)` and
`synthesize(text, language, voice, format) -> SpeechAudio` (bytes, content type,
duration, engine, engine version, voice). `llm-center` is one adapter;
`CMS_TTS_BASE_URL` pointing at any OpenAI-compatible endpoint is another, so the
CMS slice never waits for a provider decision.

#### When audio is generated

Publishing does **not** wait for TTS. A publish writes a `pending` row (plan
digest, language, voice) and succeeds; a `cms-narration` CLI or an external cron
calls the same service to materialise it into `ready`, and the reading page and
the feed only advertise `ready`. A provider failure records `failed`, keeps the
publication intact and produces no broken enclosure. This follows from the
absence of a task queue in the process: a "job" is a bounded step, a CLI or a
cron, never a pretend worker.

### 5.2 Where the projection lives

Domain, not adapter. It is a content projection with semantics (what to speak,
which block, which display number), exactly like `NumberingPlan`. It must be
computed the same way for Web, REST and server TTS.

```python
# src/rhosocial/cms/domain/narration.py  (new, pure)
class SpeechKind(StrEnum):
    HEADING, PROSE, QUOTE, LIST_ITEM, TABLE, FORMULA, CHEMISTRY, FIGURE,
    MEDIA, CODE, DIAGRAM, EMBED, CARD, BREAK

class SpeechPause(StrEnum): NONE, SHORT, LONG
class SegmentSource(StrEnum): NUMBERED, AUTHORED, GENERATED

class SpeechSegment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    block_id: BlockId
    kind: SpeechKind
    text: str = Field(min_length=1, max_length=2_000)
    start: int = Field(ge=0)          # character offset in NarrationPlan.text()
    end: int = Field(gt=0)            # exclusive
    pause_after: SpeechPause = SpeechPause.SHORT
    level: int | None = None          # heading level
    ordinal: str | None = None        # "Section 2", "Figure 3" (article language)
    source: SegmentSource = SegmentSource.GENERATED

class NarrationPlan(BaseModel):
    language: Locale
    segments: tuple[SpeechSegment, ...]
    total_chars: int
    truncated: bool
    # build(blocks, numbering, labels, *, language, overrides, limit) -> Self
    # text() -> str ; text == SEP.join(s.text) and text[s.start:s.end] == s.text
```

Invariants (tests): offsets are contiguous over `text()`; every segment carries a
block id present in the version; each block yields zero or more segments; a plan
never exceeds the configured character budget and says so with `truncated`.
`overrides` is how the adapter supplies a spoken text for `MarkdownBlock` (whose
stored `plain_text` is Markdown source): the web adapter computes it with its
existing Markdown projection and passes `{block_id: text}`; the domain does not
import an adapter. `labels` is the existing `NumberLabels` (`numbering.py:77–174`),
so "Figure 3" follows the article language, never the interface catalogue.

### 5.3 What gets spoken

| Block | Default | Pause |
|---|---|---|
| paragraph | `plain_text` | SHORT |
| heading | `NumberedEntry.displayed(labels)` + ": " + text; level 1 has no "Section" | LONG |
| quote | text, then "— <attribution>" | LONG |
| list | one segment per item: ordered → "Item 3: …", unordered → just the item | SHORT each |
| table | "Table N, R rows, C columns."; `speech` when authored; header cell names only for ≤ 4 columns, never all cells | LONG |
| latex block | "Formula 2." + `speech` if present (no source reading) | LONG |
| inline math | `MathNode.speech` if present, else nothing (surrounding prose carries it) | NONE |
| chemistry | structure → `speech` ?? `alt`; reaction/formula → `speech` ?? "Chemical reaction" + conditions | LONG |
| image | decorative → skip; else "Figure N: alt" + caption | SHORT |
| audio | "Audio: title"; transcript spoken after the announcement (it is the text alternative) | LONG |
| video | "Video: title"; no captions are read (a track is not text); transcript if added | LONG |
| file / PDF | "PDF: name, 12 pages" + description / "File: name, 2.1 MB" + description | SHORT |
| code | "Code block, Python, 12 lines"; body skipped by default | SHORT |
| mermaid | "Diagram" + `description`/`speech`; never the source | LONG |
| markdown | adapter `overrides` (rendered plain text); else the authored source | SHORT |
| card | eyebrow, title, body, link label | SHORT |
| embed | title, then the URL only in machine projections | SHORT |
| divider | nothing (pause only) | LONG |
| group | children depth-first | inherited |

Generated defaults only announce **structure** ("diagram", "code block, 12 lines",
"N rows, C columns"). They must never invent semantics. Citations/footnotes:
`FootnoteRefNode` speaks as "footnote 3"; the footnote block itself speaks
"Footnote 3: …" because the plan knows its `NumberKind.FOOTNOTE` entry.

### 5.4 Player UX and accessibility contract

- Placement: a `<section class="cms-narration" aria-labelledby="cms-narration-title">`
  after the summary and before `.cms-content`; the metadata row, the reader's
  metadata control and the collections strip keep their current order and are not
  moved (`document.html:35–101`). The section is `hidden` until the script runs:
  no empty or dead controls on the no-JS path.
- Controls: Play/Pause (`aria-pressed`, label "Play"/"Pause"), Stop, rate
  (`0.8 / 1 / 1.2 / 1.5`, persisted), voice `select` populated only from voices
  matching the article language (`article.lang`; exact tag first, then primary
  subtag, else "System default"; listen to `voiceschanged`), previous/next block
  buttons, and a "follow along" toggle (off by default; auto-scrolling on every
  segment would be motion and would yank the page). `prefers-reduced-motion`
  suppresses only the flash animation, not the speech.
- Highlight: reuse the anchor flash (`article.js:118–137`, `article.css:151–177`).
  A narration highlight needs a stable per-block target. Today only numbered blocks
  carry `id="block-…"` (G24). Add a renderer flag (`anchors="every"`, default
  `"numbered"` so `tests/test_render_numbered.py:139–147` and feed output stay
  byte-identical) used by the reading page; the flag emits an id or a
  `data-block-ref` on every top-level wrapper and on group children.
- Speech engine: one `SpeechSynthesisUtterance` per segment; `utterance.lang` =
  article language; `onstart`/`onend` move the current block and update the status
  line; split any segment above ~180 characters at sentence boundaries (some
  Chromium builds truncate long utterances). Pause via `speechSynthesis.pause()`,
  resume via `resume()`; a rate or voice change cancels and re-speaks from the
  current segment, because those cannot change mid-utterance.
- Stop on navigation: `pagehide` and `beforeunload` call
  `speechSynthesis.cancel()`; no resume after reload; no autoplay ever — nothing
  speaks before a click. `visibilitychange` to hidden also stops speech.
- Announcements: a `role="status"` line says "Reading Section 2: Title", "Paused at
  Figure 3", "No Arabic voice on this device — pick another language or voice",
  "Speech is not available in this browser". The status line is the only live
  region; per-block visual highlights must not be the only progress signal.
- Server audio, when present: a native `<audio controls preload="metadata">` with
  `aria-label="Audio narration"` plus the same block highlight, mapped by
  `timeupdate` proportionally to character offsets (document the approximation;
  exact timings are a provider capability, not a requirement). No autoplay; the
  browser player is not shown when no audio exists.
- Coexistence: the player does not touch the article metadata `<details>` or the
  collections chips; keyboard tab order is header meta → player → content; the
  player's buttons are 24×24 px or larger and follow the webui focus ring
  (`base.css:131–135`), not `.doc-title`'s outline suppression.

#### 5.4.1 Karaoke, rolling captions and follow-along

The plan already carries block ids and character offsets, so syncing needs no
new backend data: the page maps offsets to DOM ranges.

- Two presentations, decided per segment:
  - **Inline highlight** when the spoken text matches the block's displayed
    text (prose, quote, list item, and a heading whose text matches). Use the
    CSS Custom Highlight API over `Range`s, never DOM edits -- the editor's
    contenteditable must keep its AST round-trip intact. Without Highlight
    support, fall back to a block-level highlight.
  - **Rolling captions** when they differ (tables, formulas, chemistry,
    diagrams, media, code, an authored `speech`, a clipped segment). One fixed
    height window of a few lines; the active line is derived from the spoken
    offset (`CaptionLines.of(text, width)` → `active(offset)`), advanced by
    `translateY` and switched instantly under `prefers-reduced-motion`. The
    window is not a live region (the voice already speaks) and the full
    transcript remains the complete alternative.
- Time source: `onboundary` character indices when the browser provides them;
  otherwise one utterance per sentence, whose `onend` gives a reliable
  boundary. Server audio maps `timeupdate` proportionally to offsets, which is
  an approximation; exact timings are a provider capability.
- Follow-along scrolling is a toggle (off by default, remembered): the active
  range's rect (or the block's rect) is kept inside the middle band of the safe
  area -- the viewport minus the sticky header and the captions window. A block
  taller than the safe area aligns its top (or the active line) instead of
  centring, the result is clamped to `[0, maxScroll]`, the element is resolved
  by id on every tick, focus never moves, and a manual scroll pauses the
  follow for a few seconds. Nothing scrolls while the page is hidden or the
  target is not rendered.
  The move itself is animated, never a hard jump: duration proportional to the
  distance with a floor and a ceiling (about 180–500 ms), ease-in-out easing,
  retargeted (not queued) when the next segment arrives, cancelled by a manual
  scroll. `prefers-reduced-motion: reduce` is the one exception and jumps
  directly: that is the reader asking for less motion, not a default.

### 5.5 API surface

- One Action in `controllers/documents.py` (the file that already declares
  `document.get` at 190–207): `document.narration`, effect `read`, scope
  `DOCUMENTS_READ` (`controllers/documents.py:43–45`), audience filtering the same
  as `document.get`. Output `NarrationView` in `views.py`:
  ```text
  NarrationView = {version_id, language, plan: {segments, total_chars, truncated},
                   audio: NarrationAudioView | null}
  NarrationAudioView = {media_id, url, content_type, duration_seconds,
                        status: pending|ready|failed, voice, generated_at}
  ```
  `voice` is part of the cache identity, not an input field that bypasses policy;
  the input model carries only document id + optional version selector/language.
- Bindings: **REST + Web only**, no MCP. The machine text projection already
  serves models (`document.get` with `format=text|markdown`), and a segments tool
  would duplicate it; this follows the existing "REST-only" precedent
  (`document.version`, `app-shell.md` §4). Add `rest=RestBinding(path=
  "/documents/{document_id}/narration", method="GET")` and a Web JSON route in
  `adapters/web/pages.py` (next to the feed routes, 1118–1130) that calls the same
  action — the player's `data-narration-url` points at it. If the web route were
  absent, the page would have to embed the whole plan as inline JSON (double page
  weight and CSP surface), which is why the lazy JSON route is the recommendation.
- Caching: `ETag` = plan digest (version id + voice + language, like
  `RenderRequest.cache_key`, `rendering.py:381–400`); `If-None-Match` → 304.
  Private/unpublished: `Cache-Control: private, max-age=3600`; public published
  version: `public, max-age=86400, immutable`. Audio URL is content-addressed
  (`media/block_media.py:36–44`) and served `public, max-age=31536000, immutable`
  with `Accept-Ranges: bytes`.
- Feeds: `FeedEntry` (`adapters/feed/feed.py:141–324`) gains one optional
  `narration_audio: HttpUrl | None`; RSS/Atom emit an extra `<enclosure>`/
  `<link rel="enclosure">` only when the row exists (`feed.py:459–469,508–518`).
  Feed rendering does a single indexed lookup per entry and **never** calls TTS;
  `feed_response` (`pages.py:2203–2207`) adds `ETag`/`Last-Modified`/
  `Cache-Control: public, max-age=300` so a poll is a 304 (G25). Adding audio to
  the feed is opt-in per deployment, because it turns the feed into a podcast
  feed and changes subscriber bandwidth.

### 5.6 Privacy, cost and failure policy

- Deployment settings (typed, read once in `settings.py`, same pattern as
  `MediaSettings`/`ArticleMetaField`):

  | Variable | Meaning | Default |
  |---|---|---|
  | `CMS_NARRATION` | `browser` or `off` on the reading page | `browser` |
  | `CMS_TTS_PROVIDER` | `""` (off), `llm-center`, or a named adapter | `""` |
  | `CMS_TTS_BASE_URL` | provider endpoint | — |
  | `CMS_TTS_VOICES` | `en:voice-a,zh-CN:voice-b,…` + fallback | — |
  | `CMS_TTS_MAX_CHARS` | characters per version eligible for audio | `12000` |
  | `CMS_TTS_AUTO` | pre-generate on publish (`off`/`public`) | `off` |
  | `CMS_TTS_MAX_JOBS_PER_HOUR` | generation budget | `20` |
  | `CMS_TTS_FEED` | include audio as a feed enclosure | `off` |
  | `CMS_A11Y_GATE` | `off`/`warn`/`block` publish gate (§2.9) | `warn` |
- Provider injection mirrors the copilot: an `AsyncSpeechSynthesizer` Protocol,
  optional, wired by the composition root (`container.py`, `from_settings(...,
  completion=...)` at 185–231, `copilot_from` 284–288). No provider = the server
  audio branch is absent, the UI hides the audio player, and the browser path is
  unaffected. No 500, no empty `<audio>`, no broken feed enclosure.
- Consent: browser speech never sends content anywhere, so no consent is needed.
  Server audio sends article text to a provider, so it is opt-in twice: the
  deployment enables a provider, and any generation request carries a visible
  notice ("Audio generated by <provider>") with a link to the privacy notice; the
  audio player itself is rendered only when a ready row exists, and listening to
  audio that was generated at publish time sends nothing new. Private drafts are
  never sent: pre-generation is restricted to public publications. If
  reader-triggered generation is ever enabled, the notice becomes an explicit
  consent step before the POST.
- Cost bound: `MAX_CHARS` per version, a per-hour job budget, one cached artifact
  per `(version_id, language, voice, engine_version)` and reuse forever (versions
  are immutable). Rate limit the generation endpoint per principal/subject (and
  by IP only if anonymous generation is ever enabled — it is not in v1).
- New versions: the cache key includes `version_id`, so an edit never reuses old
  audio. On publish, `PublicationService` (a) runs the accessibility gate,
  (b) if `CMS_TTS_AUTO=public` and the version is public and within the char
  budget, calls the synthesizer synchronously with a timeout and records a
  `narration_assets` row (`pending|ready|failed`); (c) publish succeeds even when
  synthesis fails, with the failure recorded and no audio advertised. There is no
  task queue in this process (`serve.py` starts a pool and a server, nothing else),
  so "a job" is either this bounded synchronous step, an operator CLI, or an
  external cron calling the same service — the design must not pretend a worker
  exists.
- Storage: the audio bytes go through the media registry with the existing content
  addressing (`media/block_media.py:52–67`), so the block media id rule holds; the
  `narration_assets` row exists only to answer "does this version already have
  audio" without synthesising. The row stores `document_id`, `version_id`,
  `language`, `voice`, `engine`, `engine_version`, `text_digest`, `media_id`,
  `status`, `byte_size`, `duration_seconds`, `generated_at`, `created_by`.
- The asset table is a cache index, not content: the unique key is
  `(version_id, language, voice, engine, engine_version, plan_digest)`, the
  status machine is `pending → ready | failed` (a failed row may be retried,
  a ready row is never rewritten), and stale `pending` rows expire to
  `failed`. Authored media (uploaded by an author and referenced by a block)
  must be backed up; narration audio is derived and may be skipped by a
  backup and regenerated. Voice catalogues are cached external metadata with
  a TTL and a "system default" fallback, never content.

---

## 6. Keyboard, focus and landmarks

| Item | Today | Decision |
|---|---|---|
| Skip link | absent (G1) | add `<a class="cms-skip" href="#main">` as the first child of `<body>` and `id="main"` on the single `<main>`; hidden until focused, visible on focus |
| Landmarks | header/nav/main on all pages; editor adds a second `<main>` (G2) | exactly one `<main>` per page; the editor canvas becomes `<section aria-labelledby>` or `<div role="region">`; outline/rail stay `<aside>` with `aria-labelledby` (already, `editor.html:55,433`) |
| Focus order | DOM order is outline → canvas → rail, matching the visual grid `cms.css:559–564`; block toolbars are skipped visually but not logically (G18) | make hidden toolbars `inert`/`visibility:hidden` at rest and show them on focus or selection, or keep them visible for keyboard; add a documented canvas tab order: title → toolbar → each block view → block toolbar → rail |
| Focus visible | webui base `button/a:focus-visible` (2px accent) and inputs (`base.css:95–135`); `.doc-title` suppresses it (G20) | remove the outline suppression; keep the tint only as an addition; add an `outline-offset` so the sticky header cannot cover it (anchor offset already exists, `article.css:143–145`) |
| Obscured focus (2.4.11 AA) | sticky topbar; anchor scroll-margin handles jumps | keep; add `scroll-margin-block-start` to the editor block rows as for article anchors |
| Dialog focus trap | diff shortcut sheet is a native `<dialog>` + `showModal`, focus to close, restore on close (`version-diff.js:780–793`) | keep as the pattern; do not add custom modal traps; the reading preferences are `<details>`, not a dialog |
| Keyboard map, article page | only anchor links; article is read-only | player: Space/Enter on the focused button toggles, `Escape` stops; no global single-letter shortcuts; `aria-keyshortcuts` on prev/next is safe. Diff map stays as documented in `version_diff.html:226–233` |
| Dragging (2.5.7 AA, new in 2.2) | reorder has up/down buttons; container membership is drag-only (G28) | add a "move into/out of container" control (a select or two operations) so every drag has a keyboard equivalent; keep the drag affordance |
| Target size (2.5.8) | `.icon-button` 1.5rem = 24px (`cms.css:1029–1033`) | audit at 200% zoom and in RTL; 24×24 is the minimum, not a comfortable target — prefer 28–32px for the player and diff controls |

## 7. Screen-reader semantics for CMS-specific surfaces

### 7.1 Editor canvas

| Element | Must be | Must not be |
|---|---|---|
| Document title | a heading (`<h1>`) plus the editable input, or `<input aria-label>` after the heading | the only page title being an input (G3) |
| Block list `<ol>` | list of blocks; each row labelled by a name that includes type + id/index | an `<ol>` whose numbering is polluted by `<li>` inserters; either hide inserters from AT or move them out of the list |
| Block view | `role=textbox aria-multiline` only while editing; name includes block type/id/index ("Paragraph, block 4 of 12") | a generic "Edit block"/"View block" repeated on every row (G19) |
| Block toolbar | `role=toolbar` with `aria-label`; buttons named by action and target ("Move block 4 up") | visible only on hover with `opacity:0` while focusable (G18) |
| Inserters | one named control per position ("Insert after block 4: Gallery") | N identical "Insert block here" buttons |
| Palette / inserter panel | labelled section; native `<details>` fallback kept (it is) | a modal with no trap or no restore |
| Canvas status | `role=status` (autosave, save result) | colour or icon only |
| Drag handle | `aria-hidden` (already) with a keyboard path | the only way to reparent (G28) |
| Outline | `<nav aria-labelledby>` + current item `aria-current` (already) | an unlabelled list of links |
| Rail tabs | tablist/tabpanel with `aria-selected`, `tabindex` roving (already) | focus entering hidden panels (they use `hidden`, fine) |

### 7.2 Diff page

- Keep: `role=search` with label, `aria-live` counters, `<dialog>` sheet,
  `<del>/<ins>` for values, `aria-keyshortcuts` (`version_diff.html:197–220,235–245`).
- Hide the minimap from AT (`aria-hidden="true"` on the whole `<aside>`, G22): it
  duplicates the chip nav and adds dozens of links; mouse users keep it.
- Change rows: the `kind_marker` text is inside each row and reads "Added"/"Removed"/
  "Changed"; the row's `<summary>` is the name — good. Context gaps already fall
  back to a native `<details>` without JS (`version_diff.html:44–63`); keep that.
- The gap macro's forced `<h2>` (G17) disappears when the second renderer is
  deleted; gap content must use the same fragments as the page.

### 7.3 Collections pages

- Member rows: each `<form>` needs an `aria-label` ("Role of <title>") and each
  button an accessible name with the member ("Move <title> up", "Remove <title>",
  "Save role for <title>", G21). Same for the manifest list.
- The collection header is a `<h1>` plus meta; sections are `<h2>` (`collection.html`);
  keep that order and do not place actions before the heading.
- `cms-badge` states (excluded, unpinned, unreadable) are text, so they are
  announced; ensure the same state is also in the row's accessible name where it
  matters (e.g. "excluded" in the member row name), not colour alone.

### 7.4 Copilot panel

- Composer has a `sr-only` label and an icon-only send button with `aria-label`
  (`editor.html:484–491`); keep.
- Chat log: `role="log"` is right, but `aria-live="off"` plus a full page
  re-render means the answer is never announced (G23). Set the log to
  `aria-live="polite"` with `aria-relevant="additions"`, or wrap the newest answer
  in `role=status`, and move focus to the answer only on explicit user request
  (auto-moving focus is disorienting).
- The unavailable/failed/unknown-reference branches already use `role=status` or
  `role=alert` (`editor.html:467–471`); keep them.
- Reference chips are text; the remove button has an aria-label
  (`editor.js:1036`), keep the target name in it.

## 8. Conformance and verification

### 8.1 Target and mapping

Target WCAG 2.2 AA. Some AA criteria cannot be met until non-text production
exists (notably 1.2.5 audio description and complex 1.1.1 alternatives), so the
programme states them as documented, time-boxed exceptions rather than claiming
conformance it does not have. Everything in slices 1–3 aims at AA for markup,
structure, keyboard, focus, contrast of UI and text alternatives that authoring
can realistically supply.

| Requirement | Mechanism | Phase |
|---|---|---|
| 1.1.1 non-text content | alt (images/structures), `speech` (math/chem/table/diagram), description (complex visuals), transcripts (media), PDF description | 1–2 |
| 1.2.2/1.2.3/1.2.5 captions/transcripts/audio description | CaptionTrack media id, video transcript, gate warnings; audio description explicitly out of scope | 1 (partial) |
| 1.3.1/1.3.2 structure | one renderer, `th scope`, caption, heading check, landmarks, list semantics | 1 |
| 1.4.3/1.4.5/1.4.11 contrast | token contrast test, high-contrast theme, remove authored hex colour, SVG palette follows scheme | 1–2 |
| 1.4.4/1.4.10/1.4.12 resize/reflow/spacing | reading preferences (size/spacing/measure), no fixed-height prose | 2 |
| 2.1.1/2.5.7 keyboard & dragging | up/down buttons (already), reparent control, native dialog, no keyboard trap | 1 |
| 2.4.1/2.4.3/2.4.4/2.4.6/2.4.7 | skip link, one main, focus order, contextual link names, heading hierarchy, focus ring | 1 |
| 3.1.1/3.1.2 language of parts | article `lang/dir` (already) + per-block `lang` | 1 |
| 3.3.1/3.3.2 labels | existing `sr-only` labels and wrapped labels; new player/control labels | 1–3 |
| 4.1.2/4.1.3 name/role/value, status | named controls, `role=status`/`alert` for autosave/conflict/narration/copilot | 1–3 |

### 8.2 Offline CI (no browser) — cheap and mandatory

1. **Markup guard** (`tests/test_a11y_markup.py`, new, stdlib `html.parser`):
   render every page through the existing SQLite/ASGI fixtures and assert:
   one `<main>` with an id and a skip link pointing at it; exactly one `<h1>`;
   no skipped heading level; every `<th>` has `scope`; a numbered table has a
   `<caption>` (unnumbered tables are reported by the findings, not failed here);
   every `<img>` has an `alt` attribute (possibly empty only for decorative);
   every `<iframe>` has a `title`; every `<audio>`/`<video>` has a name; no
   duplicate ids; every button/link has a name; a fixture with `block.lang` produces
   the matching `lang`/`dir`; Arabic pages carry `dir="rtl"` on the article and the
   player's voice filter sees `ar`.
2. **Domain findings** (`tests/test_accessibility_findings.py`): one test per
   code fires on a representative block and stays silent on a compliant one; gate
   `warn` publishes with an ack, `block` refuses until acknowledged, acks are
   append-only and bound to the version.
3. **Narration plan** (`tests/test_narration_plan.py`): segment kinds for every
   family, offsets invariant (`text[s.start:s.end] == s.text`), `speech`
   overrides, generated defaults for absent fields, truncation, article-language
   ordinals (`Section`/`第…节`/`القسم`) and RTL strings, no fabrication for unknown
   kinds.
4. **Narration API** (`tests/test_narration_api.py`): REST 200/304/422, scope
   enforcement, no-provider → `audio: null` and no call recorded (stub provider
   with a counter), feed render never calls the provider, enclosure appears only
   for a `ready` row, cache headers.
5. **Reader preferences** (`tests/test_a11y_preferences.py`): axes persisted and
   applied pre-paint, panel hidden without JS, CSS selectors exist for each axis
   (text-level assertions, as the existing script tests do).
6. **Catalogue completeness**: every new key exists in all ten catalogues
   (`locales/web`), placeholders preserved — there is already a test of this shape
   (`tests/test_web_new_blocks.py:1060`); keys must stay literal, so the finding
   macro maps codes to literal `gettext` calls.
7. **Template guard**: new literal technical attributes (`aria-describedby`,
   `alt`, `aria-label`, `role="math"`) must be added to
   `TECHNICAL_ATTRIBUTES` (`tests/test_web_surface.py:890–935`) or the scan fails.
8. **Token contrast** (`tests/test_theme_contrast.py`, implemented): parse
   `rhosocial-webui` `tokens.css` and every theme the interface menu offers,
   resolve each scheme's cascade and compute WCAG ratios for the text-bearing
   pairs (`text`, `muted`, `accent`, `danger`, `ok`, `warn` over `surface`/`bg`,
   and `on-accent`/`on-danger` over their fills). The three themes that fell
   below AA (solarized most of all, then nord's `danger`/`muted` and dracula's
   `danger`) were fixed in `rhosocial-webui` on 2026-12-23, so the
   `KNOWN_BELOW` snapshot is empty: any new failure fails the test and must be
   fixed there, never added to the snapshot. Other webui themes the CMS menu
   does not offer still carry failures and are webui's own follow-up.
9. **Static CSS/JS assertions**: hidden toolbar uses `inert`/`visibility`; the
   player script has no top-level `speak(`; `smiles-init.js` does not hardcode
   `"light"`; `_macros.render_block` is gone.

### 8.3 Requires a browser (opt-in, not a blocking gate)

- **axe-core / Lighthouse**: run against reading, editor, diff, collections,
  copilot with a seeded SQLite fixture, via Playwright in a dedicated CI job
  tagged `browser` (the default job stays offline; webui forbids CDN assets, so
  axe must be vendored or installed).
- **Manual pass** per release: NVDA + Firefox (reading, editor, diff), VoiceOver +
  Safari (reading, player), TalkBack + Chrome (reading, player), keyboard-only
  (skip link, palette, reparent, diff map, shortcut sheet), 200% zoom + 400%
  reflow, forced-colors mode, Arabic RTL, speech synthesis for `ar`/`zh-CN`
  (voice availability and truncation), MathML and KaTeX announcement, PDF viewer
  availability.
- **Speech tests** need a real browser: browser voices differ by platform and
  cannot be asserted in Python; assert the *contract* (status text, highlight,
  stop on pagehide) and leave voice quality to the manual pass.

### 8.4 Per-page checklist

| Page | Checks |
|---|---|
| Reading (`document.html`) | skip link, one main, h1, per-block `lang`, heading order, table scope/caption, figure alt/description, math/chem labels, media names/transcripts/captions, PDF description, player paused/no autoplay, metadata row and strip unchanged, Arabic direction |
| Preview (`preview.html`) | same as reading, plus `noindex`/`no-store` unaffected |
| Editor (`editor.html`) | one main, h1, tab order, toolbar visibility, block names, inserter names, palette labels, autosave status, conflict alert, copilot announcement, reparent path, 200% zoom |
| Diff (`version_diff.html`) | one main, h1, counters live, dialog trap/restore, minimap hidden from AT, gaps with real heading levels, no second renderer |
| Collections (`collections.html`, `collection.html`) | h1/h2 order, per-member form and button names, badges as text, manifest list semantics |
| Documents list (`documents.html`) | link purpose, translated status/audience text (currently raw enum values, `documents.html:11`) |
| Suggestions (`suggestions.html`) | `render_diff` gap-free after G17, heading levels, before/after labels |
| Feeds | not WCAG-scoped as HTML, but enclosures, cache validators and no TTS on poll |

## 9. Priority and phasing

### 9.1 What is genuinely cheap vs genuinely expensive

Cheap (server markup + CSS, no authoring, no procurement):

- prose narration (browser speech), text size/spacing/measure, high-contrast theme,
  focus ring, skip link, landmarks, `scope`/captions, heading checks, per-block
  `lang` (one optional field), player/control names, diff minimap hiding, copilot
  announcement, contextual button names, removing authored hex colour.

Expensive (needs authoring, production or third-party work):

- alt for complex tables, described figures and diagrams, chemistry structures
  (alt quality, not presence), PDF remediation (tagged PDF or an HTML alternate),
  real captions and transcripts, sign language, audio description of video, and
  real-user testing with disabled people. These are content/production problems,
  not markup problems; the gate can warn, but it cannot create the text.

This is the priority reality: **text narration and display preferences deliver the
largest accessible gain per unit of work**. Non-text alternatives are the long tail
and must not be allowed to block the cheap 80%.

### 9.2 Slices

**Slice 1 — content guarantees + small UI fixes (no content-schema churn beyond
`lang`).** Ship in this order; each item is independently reviewable:

1. Skip link, `main` id, single `<main>` (G1, G2), editor `<h1>` (G3).
2. Delete the second renderer and pass fragments (G17) — prerequisite for the rest.
3. Table `scope` + authored caption render + heading check (G4, G5, G7).
4. Per-block `lang` field + allowlist (`lang`, `dir`) + editor form (G6).
5. Media names, audio transcript link, PDF description (G11, G12, G13).
6. Chemistry reaction label + `role=math`; remove authored `mathcolor` (G9, G16);
   fix double image role and light-only SVG (G15).
7. Editor toolbar `inert`/visibility, block-specific names, inserter names
   (G18, G19); `.doc-title` focus (G20); contextual link names (G21).
8. Diff minimap hidden from AT (G22); copilot answer live region (G23).
9. Markup guard + catalogue keys + template-guard allowlist (§8.2).
10. Domain findings + editor panel + publish gate default `warn`; acks table
    (§2.9) — this can be a sub-PR if the table is considered schema work.

**Slice 2 — reading preferences + contrast/typography.**
High-contrast theme link/menu entry (G26), reading axes in `preferences.js` +
`content.css` (G27), dyslexia font pack, offline token-contrast test, static panel
tests. No schema, no backend.

**Slice 3 — accessibility fields and narration.**
3a: `speech`/`description`/`alternative_id`/table `caption`+`speech`/video
`transcript`/caption `media_id`; findings extended; editor fields; golden fixtures.
3b: browser narration (domain plan, lazy JSON route, player, highlight, no autoplay,
stop on navigation, status announcements). 3c: optional server TTS (provider
Protocol, settings, pre-generation on publish, narration assets, cache headers,
feed enclosures, consent/cost). 3d (optional, later): inline `MathNode.speech`,
exact audio timings, multiple caption tracks.

**Out of scope / explicitly expensive:** tagged PDF remediation, sign language,
audio description tracks, full complex-table alternatives, described-diagram
production at scale.

### 9.3 Dependencies already in the tree

- `BlockSchema.VERSION`/`exclude_if` precedent (`blocks.py:68–79,125–141`) for additive fields.
- `LanguageTag` already exists (`blocks.py:481–506`).
- `NumberLabels` already provides article-language ordinals (`numbering.py:77–174`).
- `preferences.js`/`article.js` already do pre-paint persistence and reduced motion.
- `BlockMedia` already content-addresses media (`media/block_media.py:36–67`).
- `Container` already injects optional services (`container.py:185–231`), the
  copilot `Protocol` is the pattern for a speech provider.
- `FeedEntry.enclosures()` already exists (`adapters/feed/feed.py:280–286`) — only
  the narration field and the row lookup are new.
- The editor already anchors every block (`editor.html:151`); the reading page does
  not (G24), so the "every block id" renderer flag is the only content prerequisite
  for narration highlighting.
- The CaptionTrack gap is a known, documented limitation (once a `media_id` exists,
  `caption_urls` becomes a test seam only).

## 10. Risks and open questions

1. **Second renderer drift** (G17): until it is deleted, every a11y fix lands on
   the reading page only. This is the single highest-risk gap.
2. **Old snapshots and new fields**: any new field must stay optional and
   excluded-when-unset; a required `CaptionTrack.media_id` would make old videos
   unreadable. The gate can warn, never require retroactively.
3. **Inline AST round-trip**: `editor.js` rebuilds nodes from the DOM; a new
   `MathNode.speech` or any node field is lost on edit unless the serialiser is
   taught it. Verify with a DOM → AST test before shipping inline guidance.
4. **MathML/AT behaviour**: browser and screen-reader support for `alttext`,
   `role=math` and KaTeX's annotation is not uniform; the `speech` field is the
   stable contract, the ARIA carrier needs the browser pass (§8.3).
5. **SpeechSynthesis is not scriptable**: no word-boundary guarantees across
   browsers, long-utterance truncation, async voice lists. Segment queueing and
   splitting are the mitigation, not a fix.
6. **Server TTS cost/privacy**: without `MAX_CHARS`, a rate limit and pre-generation,
   a public page could spend money per reader; without consent copy it would send
   content to a provider silently. Both are design gates, not implementation details.
7. **Acknowledgement design**: a gate without acks blocks old content forever; acks
   must be per-version, append-only and attributable. If reviewers prefer a
   stateless "warnings only" v1, the gate can ship `off|warn` first and defer the
   table.
8. **Contrast of tokens**: the seven shipped themes include expressive ones
   (terminal, synthwave, dracula); the offline contrast test may find existing
   failures. Fixing them is token work in `rhosocial-webui`, outside this repo —
   decide whether to exclude a theme from the menu rather than keep a failing one.
9. **`render_hint` temptation**: adding content-level render hints looks cheap but
   lets authors override the reader's display needs. The recommendation stands:
   reader preference + `alternative_id`, no content hint.
