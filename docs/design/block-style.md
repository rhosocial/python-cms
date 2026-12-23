# Block-level style overrides with a global fallback

- Date: 2026-12-22
- Status: proposed (no code in this slice)
- Related: `docs/design/i18n.md`, `docs/design/content-anchor.md`;
  `src/rhosocial/cms/domain/blocks.py`, `src/rhosocial/cms/adapters/web/render.py`,
  `src/rhosocial/cms/adapters/web/static/{cms,content}.css`

## 1. Decision

A block may carry a **typed, role-based style object**: it names *palette roles*
and *shape roles* (`foreground`, `background` or a two-stop gradient,
`border_color`, `border_weight`, `radius`, `text_align`). It never carries a
colour value, a CSS declaration, a font, a spacing, a position or an image.

```
block override (which role)  →  collection/deployment palette (what a role is)
                             →  global theme tokens for the reader's theme+scheme
```

Three consequences, each of which is the point of the decision:

1. **Authors choose intent, not colour.** `background: "accent"` means "the
   accent surface of whatever theme the reader is using"; the reader's theme,
   font and light/dark choice keep working. An authored `#ffffff` cannot.
2. **The override is rendered as data attributes plus fixed stylesheet rules,
   never as an inline `style` attribute or an authored CSS string.** The HTML
   allowlist keeps deciding everything; the declarations stay in
   `cms.css`, written by us.
3. **It is a block field, so it is content: stored in the version snapshot,
   versioned, diffable, carried by suggestions, and dropped by projections that
   cannot express it.**

Rejected, with reasons in §9: free-form CSS per block, arbitrary hex colours,
authored class names, inline HTML attributes, a presentation side-table outside
versions, style inside `meta.x-style`, `url()`/image backgrounds, physical
left/right alignment, and browser-side colour resolution or automatic colour
adjustment.

If the real requirement turns out to be "a highlighted callout", the cheaper
and safer answer is a block *variant* (`variant: "note" | "warning" | …`) or a
style *preset* that expands into the same typed fields at write time. Presets
are sugar (§7.4); they are never stored as a preset name.

---

## 2. Current state

### 2.1 Where the colours come from

`rhosocial-webui` (`rhosocial.webui`) owns the design tokens. The CMS does not
define a colour of its own; every rule in `cms.css` / `content.css` /
`article.css` / `collections.css` / `shell.css` reads a token:

| Layer | File | Content |
|---|---|---|
| tokens | `agentplane-webui/.../static/tokens.css` | `--bg`, `--surface`, `--border`, `--text`, `--muted`, `--accent`, `--danger`, `--ok`, `--warn`, `--on-accent`, `--on-danger`, `--radius*`, `--border-width`, `--space-*`, `--font-*`; light values at `:root`, dark values under `@media (prefers-color-scheme: dark)` |
| theme | `static/themes/*.css` | ~35 themes; `:root[data-theme="x"][data-scheme="light"/"dark"]` remaps the same variable names (some themes are dark-only, e.g. synthwave, dracula) |
| font | `static/fonts/*.css` | `:root[data-font="serif"/"mono"/"humanist"]`, one file per family (`sans` is the token default and has no file) |
| app | `static/cms.css` (all pages), `content.css` (reader + preview), `article.css`, `collections.css`, `version-diff.css` | logical properties only; RTL mirrors without overrides |

`base.html:3` sets `<html … data-theme="default" data-scheme="auto" data-font="sans">`;
`preferences.js:12-31` reads `localStorage` (`cms-theme`, `cms-scheme`,
`cms-font`) then the cookies `RHOSOCIAL_THEME` / `RHOSOCIAL_SCHEME` /
`RHOSOCIAL_FONT`, applies the axis and enables the matching theme/font
stylesheet **before first paint**. `base.html:36-50` offers seven themes and
four fonts; the scheme select offers `auto / light / dark`.

The important fact for this design: **theme, scheme and font are reader state,
chosen per browser, never stored in a document.** Any authored colour is
therefore a promise the author cannot keep.

### 2.2 How styling is rendered today

`BlockRenderer.render_blocks()` (`adapters/web/render.py:2123-2126`) joins each
block's fragment and then runs the whole fragment through
`HtmlAllowlist.sanitize()` once. `HtmlAllowlist` (`render.py:103-517`) is the
single authority for what survives:

| Decision | Where | Rule |
|---|---|---|
| tags | `render.py:140-186` | fixed `ALLOWED` set (+ MathML); `<style>`, `<script>`, `<svg>`, `<object>`, `<embed>`, `<template>`, `<form>` are *suppressed* with their content |
| global attribute | `render.py:193` | `class` only, each token matched by `CLASS_TOKEN` (`render.py:321`) |
| per-tag attributes | `render.py:194-241` | e.g. `div` takes `style`, `role`, `aria-label`, `data-chem*`, `data-mermaid-source`; `span` takes only `data-latex` |
| attribute vocabularies | `ENUM_ATTRIBUTES` `render.py:244-269`, `LIST_ATTRIBUTES` `render.py:277-296` | value must come from a fixed set (e.g. `preload`, `mathvariant`) |
| colours | `COLOR_ATTRIBUTES` / `COLOR_TOKEN` `render.py:299-300` | the only colour attribute is MathML `mathcolor`, and only `#RRGGBB` — a colour *name* can never smuggle an expression |
| lengths | `LENGTH_TOKEN` `render.py:305` | numeric + unit, for MathML spacing only |
| the one `style` attribute | `STYLE_TOKEN` `render.py:309-311` | `^(?:--cms-[a-z-]+: [A-Za-z0-9.]+)(; …)*$` — custom properties only, values limited to alphanumerics and `.` |
| `style` attribute admission | `_attributes_for()` `render.py:409-413` | if `STYLE_TOKEN` does not match the whole value, the attribute is **dropped silently** |
| ids | `ID_TAGS` / `ID_TOKEN` `render.py:315-318` | `block-<id>` on block-level tags only, never a global attribute |

The only `style` the renderer emits today is the container hint wrapper
(`render.py:2879-2894`):

```html
<div class="cms-group-item"
     style="--cms-child-width: 2.5; --cms-child-span: 2; --cms-child-align: end">…</div>
```

`content.css:433-441` and `cms.css:1335-1341` consume those custom properties,
so the hint is a value, not a declaration. `tests/test_web_new_blocks.py:448-457`
already proves the grammar: `--cms-child-*` survives; `background: red` and
`url(javascript:…)` do not.

No HTML page currently sends a `Content-Security-Policy` header (the only CSP
vocabulary in the tree is `site/analytics.py`'s `csp_domains`). The design below
is built so authored styling needs **no inline declaration at all**, which keeps
a future `style-src 'self'` policy viable for content (the pre-existing hint
wrapper is the one thing that would still need a nonce or `'unsafe-inline'`; see
§8.5).

### 2.3 Presentation already inside the payload

Recently added, and directly relevant because it sets the precedent:

| Field | Where | Meaning |
|---|---|---|
| `BaseBlock.width`, `BaseBlock.align` | `blocks.py:191-210`, `LayoutRules` `:125-155`, `BlockAlign` `:144-151` | relative weight (0.01–24) and cross-axis placement inside a group; absent when unset (`exclude_if`) |
| `TableBlock.column_align` | `blocks.py:307-357`, `TableColumnAlign` `:290-296` | one `start/center/end` per column, validated against the table width |
| `TableBlock.emphasis_rows` | same | data rows a reader should notice; emitted as `cms-row--emphasis` (`render.py:2453-2465`) and **dropped in feed mode** |
| `BaseBlock.name`, `BaseBlock.meta` | `blocks.py:191-210` | a document-unique alias; `x-<name>` namespaced JSON round-tripped verbatim by the CMS |

`BaseBlock` is `extra="forbid"`, `frozen=True`. So:
- there is **no** place for a style today, and an unknown key is refused at the
  domain boundary (forms and REST/MCP alike);
- `BaseBlock.meta` is the one unvalidated passthrough — which is why §9 rejects
  `meta.x-style`;
- `width`/`align` show that "presentation as a typed field on the block" is the
  house pattern, with `exclude_if` keeping canonical JSON stable.

### 2.4 What the projections do with presentation

| Projection | Presentation today |
|---|---|
| HTML page / preview / editor canvas | all of it (`BlockRenderer(presentation=PAGE)`, `render.py:2094-2096`) |
| HTML for a feed | emphasis rows and the child-width wrapper are dropped (`render.py:2459`, `:2874-2875`); media becomes a link, no player, no frame |
| `blocks` (JSON) | the full payload, presentation included (`DocumentProjection.detail()` `adapters/text/render.py:379-385`, `model_dump(mode="json")`) |
| `markdown` / `text` | presentation contributes nothing (`BlockTextRenderer`, `render.py:388-...`) |
| `jsonld` | linked data only; presentation is not schema.org data |

### 2.5 How a change becomes visible in the diff

`BlockDiff.between()` (`domain/diff.py:65-121`) compares
`model_dump(mode="json")` of each block, so **any** field difference marks the
block `CHANGED` — including a style-only edit, once style is a field. But the
diff *page* is weaker than the diff:

- `BlockComparison.between()` (`domain/structured_diff.py:1232-1264`) returns
  `None` for paragraphs/headings/quotes/lists: the row falls back to
  `ChangeCategory.TEXT`, an empty source difference and two identical-looking
  rendered sides. **A layout-only change on a paragraph is counted but invisible
  today.**
- `payload_fields()` (`structured_diff.py:1572-1581`) excludes `width` and
  `align` from the field projection, so a group-child layout change already
  renders as "changed" with no listed field.

This is a pre-existing gap the new feature must not inherit: §6.5 says what to
add so a colour change *is* visible.

---

## 3. The model

### 3.1 Roles, not values

Every colour property holds a **role name** from a closed enum; every shape
property holds a **role** too (§3.3). The role vocabulary is the CMS's own
border between author intent and deployment/reader appearance.

| Enum | Values | Resolves to |
|---|---|---|
| `StyleInk` (foreground) | `ink`, `ink-muted`, `accent`, `ok`, `warn`, `danger` | `--text`, `--muted`, `--accent`, `--ok`, `--warn`, `--danger` |
| `StyleInk` (on a fill) | `on-accent`, `on-danger` | `--on-accent`, `--on-danger` |
| `StyleSurface` (background, gradient stop) | `canvas`, `surface`, `accent`, `danger` | `--bg`, `--surface`, `--accent`, `--danger` |
| `StyleBorderRole` | `border`, `accent`, `danger` | `--border`, `--accent`, `--danger` |
| `BorderWeight` | `hairline`, `thick` | `var(--border-width)`, `calc(var(--border-width) * 2)` |
| `RadiusRole` | `none`, `sm`, `md`, `pill` | `0`, `--radius-sm`, `--radius`, `--radius-pill` |
| `StyleAlign` | `start`, `center`, `end` | `text-align: start/center/end` (logical) |
| `GradientDirection` | `to-end`, `to-start`, `to-bottom`, `to-top` | `to right/left/bottom/top`, with an RTL override |

Role names are lowercase tokens (`ink-muted`, `on-accent`): they are data, never
translated, never shown raw in the interface (§7.5 gives the msgids).

### 3.2 The typed object

```python
# src/rhosocial/cms/domain/style.py
class StyleRules:
    """Bounds and pair matrix of one block's presentational roles."""

    #: A gradient may only interpolate between surfaces: one foreground has to
    #: stay readable across the whole sweep.
    GRADIENT_STOPS: ClassVar[frozenset[StyleSurface]] = frozenset(
        {StyleSurface.CANVAS, StyleSurface.SURFACE}
    )
    #: Foreground roles permitted on each (effective) fill.
    ON_FILL: ClassVar[Mapping[StyleSurface | None, frozenset[StyleInk]]] = {...}

    @staticmethod
    def is_unset(value: object) -> bool:
        """Serialise an unset property as absent, keeping payloads stable."""
        return value is None


class Gradient(BaseModel):
    """A two-stop logical gradient between two surface roles."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    direction: GradientDirection = GradientDirection.TO_END
    start: StyleSurface
    end: StyleSurface


class BlockStyle(BaseModel):
    """Presentational overrides one block carries, as role names only.

    A style always carries at least one property: an empty object would mean
    nothing and would only add a key to every payload that reached the form.
    ``background`` and ``gradient`` are exclusive; a border colour without a
    weight is a hairline, and a weight without a colour is refused.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    foreground: StyleInk | None = Field(default=None, exclude_if=StyleRules.is_unset)
    background: StyleSurface | None = Field(default=None, exclude_if=StyleRules.is_unset)
    gradient: Gradient | None = Field(default=None, exclude_if=StyleRules.is_unset)
    border_color: StyleBorderRole | None = Field(default=None, exclude_if=StyleRules.is_unset)
    border_weight: BorderWeight | None = Field(default=None, exclude_if=StyleRules.is_unset)
    radius: RadiusRole | None = Field(default=None, exclude_if=StyleRules.is_unset)
    text_align: StyleAlign | None = Field(default=None, exclude_if=StyleRules.is_unset)
```

and on the block, next to the layout hints:

```python
class BaseBlock(BaseModel):
    ...
    style: BlockStyle | None = Field(default=None, exclude_if=StyleRules.is_unset)
```

Reused (unchanged) decisions from `LayoutRules`: absent means "follow the
global default"; the field is excluded when unset so a block that carries no
style keeps its historical JSON shape (the reason `golden_document.json` keeps
round-tripping, §6.6).

**Model validators** (all in `BlockStyle`, so no controller or form does any of
this, per project rule 13):

1. at least one property is set — `"style": {}` is refused;
2. `background` and `gradient` are mutually exclusive;
3. `gradient.start != gradient.end`, and both stops are in
   `StyleRules.GRADIENT_STOPS`;
4. `border_color` with `border_weight is None` is normalised to `HAIRLINE`;
5. `foreground` must be permitted for the effective fill
   (`ON_FILL[background or None]`; a gradient counts as a surface, so the
   surface set applies); a fill-only ink (`on-accent`, `on-danger`) without its
   fill is refused;
6. `text_align` is not allowed on blocks that carry no text of their own —
   `divider` only (§3.5).

### 3.3 Which properties belong here, and which stay design decisions

**In the typed set** (per block):

| Property | Why it belongs to the author |
|---|---|
| `foreground` | an author legitimately says "this paragraph is a warning" (role, not hue) |
| `background` / `gradient` | distinguishes a callout, a pull-quote, a comparison column |
| `border_color`, `border_weight` | the same emphasis, without inventing a block type |
| `radius` | ties a callout to the article's shape language |
| `text_align` | a pull-quote or an aside is centred; already a logical vocabulary (the table has `start/center/end`) |

**Stays a design decision (never authorable):**

| Excluded | Reason |
|---|---|
| **fonts, font-size, weight, letterspacing** | the reader's *font* preference is an accessibility choice (dyslexia-friendly, monospace); an authored font overrides it. Type scale is the article's rhythm. |
| **spacing (padding, margin, gap, line-height)** | would fight the group's `--space-3` rhythm, the reader's font size, and the RTL-safe block flow; also the source of "why is my block 3px off" support load |
| **width / height / max-*, aspect-ratio** | layout hints already exist (`width`, `align`); absolute sizes break reflow and zoom |
| **position, z-index, float, overflow, transform, opacity, filter, mix-blend-mode** | can overlay, clip or hide content and defeat accessibility checks; `opacity`/`blend` also break contrast guarantees |
| **background images, `url()`, `@import`, `image-set`** | a content field must never fetch a third-party resource (tracking, mixed content, CSP) |
| **per-corner radii, physical left/right, `direction`, `writing-mode`** | RTL correctness (§5.5) |
| **`!important`, custom-property redefinition (`--bg`, `--text`)** | a block must not repaint the interface or the page around it |

The boundary is deliberate: *what a block advertises about its own content* is
authorable; *how the document as a whole reads* is not.

### 3.4 Style lives on the block, not on a presentation record

Rejected alternative: a `block_presentation` table keyed by `(version_id,
block_id)` — or, worse, by `(document_id, block_id)` — holding the colours.

| Requirement | Block field | Side record |
|---|---|---|
| Rule 2, versions are immutable and INSERT-only | a colour change is a new version, like any content change | a colour change would be an `UPDATE` (forbidden) or an append to a *second* table that no rule governs |
| Publication binds a version | the published appearance is the version's | editing the side table would retroactively restyle already-published versions |
| Rule 3, accepting a suggestion creates a version | `proposed_blocks` is a `BlockList`, so a style change is reviewable | a suggestion cannot carry a presentation record; reviewers would approve an invisible restyle |
| Diff | `_payload` compares the whole block, so a style edit is `CHANGED` | the diff has nothing to compare |
| Rollback / restore | the old version carries its old style | restoring a version would leave the newer style in place |
| Export / feed / MCP | one payload, one shape | every consumer needs the join |

The cost of putting it on the block is that every projection that wants to drop
presentation must do so explicitly — which §5.8 requires anyway.

**What immutability freezes, and what it does not.** The block freezes *intent*
(`background: accent`, `radius: md`); it does not freeze the *hex* behind
`accent`. That is the same trade-off as a heading level: the document says
"level 2", the theme says how big that is. A published version cannot be
restyled by editing content, but a deployment palette, a theme or the reader's
scheme still decide how a role looks. Storing a hex would freeze the colour and
break every other theme and both schemes (§9.2).

### 3.5 Scope by block type

The field sits on `BaseBlock`, so every type accepts it. Presentation that the
block itself already paints keeps its own surface:

| Block | Effect of a style |
|---|---|
| paragraph, heading, list, quote, markdown | the wrapper paints the box; text takes the foreground |
| group | the wrapper pads/borders the whole group; children keep their own style (child style wins, it is inner) |
| card | a card inside a group already paints `cms-card--bordered`; the wrapper's background sits behind it — the UI states this |
| code, latex, mermaid, table, image, media | the block's own surface (a `pre`, a `figure`, a `table`) paints over the wrapper background; border/radius on the wrapper still shows. The UI shows a hint (§7.6) |
| `text_align` | refused on `divider` (no text of its own); allowed elsewhere (on an image it aligns the caption) |

This is not a semantic restriction — it is a note about what a reader sees, and
the reason authors should reach for a *variant* when they want a callout.

---

## 4. Precedence

```
1. block.style.<property>        (the authored role override, versioned)
2. collection/deployment palette (role → colour, per scheme; reserved, not in v1)
3. global theme token            (webui tokens for the reader's theme + scheme)
```

- Level 1 selects a **role**. It never selects a colour, so it cannot conflict
  with levels 2–3: there is nothing to "fall back from" except the role's own
  default.
- Level 2 is *not implemented in this slice*. It exists in the model as a
  slot: a deployment (or a collection) may later say "in this publication
  `accent` means our brand blue" by redefining the role → colour mapping.
  Because blocks store role names, that change needs no content migration and
  no renderer change; it is compiled into a served stylesheet (§5.9, §6.3).
- Level 3 is the reader's chosen theme and scheme. It is *reader state*, not
document state, so it always outranks level 2 for the interface around the
article, and level 2 (when it exists) is scoped to `.cms-content` so a palette
cannot repaint the topbar or the editor rail.

Per-property resolution (a block may set one property and inherit the rest):

| Property | Unset means |
|---|---|
| `foreground` | the article's `--text` (whatever the block type already uses) |
| `background` / `gradient` | transparent; the block type's own surface (a `pre`, a card) stays |
| `border_color` / `border_weight` | no border added |
| `radius` | the block type's own radius (`--radius-sm` for a `pre`, etc.) |
| `text_align` | the block type's own alignment (logical `start` for prose) |

Because the override only ever *names* a role, "reset to global" is unambiguous:
clear the property, and the block is byte-identical to one that never had a
style (§6.6).

---

## 5. Security and correctness

### 5.1 Threat model

The author of a block is untrusted input (project rule 5): content arrives from
the web form, MCP and REST. What must be impossible:

1. injecting a declaration, selector, at-rule or resource fetch;
2. escaping the article's scope (repainting the page/interface);
3. hiding or overlaying content (accessibility fraud);
4. producing an unreadable text/background pair in **either** scheme or in any
   shipped theme;
5. breaking RTL rendering;
6. making a render depend on JavaScript (the no-script reading page is a stated
   degradation requirement, `render.py:1-44`).

### 5.2 The allowlist change (the whole security surface)

No author string reaches an attribute value: the renderer writes role names it
read from the typed model. The allowlist is still the second belt, exactly as
for chem/mermaid attributes:

```python
# adapters/web/render.py — additions only
ATTRIBUTES["div"] |= {
    "data-style-fg", "data-style-bg", "data-style-border",
    "data-style-weight", "data-style-radius", "data-style-align",
    "data-style-gradient", "data-style-grad-start", "data-style-grad-end",
}
ENUM_ATTRIBUTES |= {
    "data-style-fg": frozenset({"ink", "ink-muted", "accent", "ok", "warn",
                                "danger", "on-accent", "on-danger"}),
    "data-style-bg": frozenset({"canvas", "surface", "accent", "danger"}),
    "data-style-border": frozenset({"border", "accent", "danger"}),
    "data-style-weight": frozenset({"hairline", "thick"}),
    "data-style-radius": frozenset({"none", "sm", "md", "pill"}),
    "data-style-align": frozenset({"start", "center", "end"}),
    "data-style-gradient": frozenset({"to-end", "to-start", "to-bottom", "to-top"}),
    "data-style-grad-start": frozenset({"canvas", "surface"}),
    "data-style-grad-end": frozenset({"canvas", "surface"}),
}
```

`STYLE_TOKEN` is **not** extended: it stays the container-hint grammar. That is
the difference between "one more word in a values grammar" and "a CSS parser in
the sanitizer".

### 5.3 Why `url()` and `expression()` cannot appear

There is no value grammar to smuggle them into: each attribute is an enumerated
token, and every declaration is written by us in `cms.css` (§6.3). Even the
2010-era `expression()` — which no current browser evaluates — has no slot: no
property of the model is a string that reaches the stylesheet. A hostile attempt
therefore fails twice: Pydantic refuses an unknown role at write time, and the
allowlist drops an unknown attribute value if a future bug let one through.

### 5.4 Contrast

Because level 1 stores roles, **an author cannot create a colour pair at all**;
the pair is decided by the palette. The guarantee is therefore a property of the
palette, verified mechanically:

- **The permitted matrix** is authored by us (`StyleRules.ON_FILL`): the six
  surface-readable inks (`ink`, `ink-muted`, `accent`, `ok`, `warn`, `danger`)
  on `canvas`/`surface`/transparent; `on-accent` on `accent` only; `on-danger`
  on `danger` only. Anything else is refused by the model, so the picker cannot
  even offer it.
- **The matrix is proved by a guard test** over the shipped token tables:
  for every shipped theme × its declared scheme(s), compute WCAG relative
  luminance and assert every permitted pair reaches **at least 4.5:1** (AA for
  normal text). A theme that fails a pair fails the build; the fix is either
  the theme token or the matrix — never the check.
- **Deployment palettes (level 2, when added)** are the only place a real
  colour enters, so `Contrast` is used there at configuration load: every role
  is validated in *both* schemes against the surface roles it may be paired
  with, and a palette that fails AA is refused at startup (an error, never a
  warning: a running site with unreadable text is worse than a failed start).

```python
# src/rhosocial/cms/domain/style.py
class Contrast:
    """WCAG 2.x relative luminance and contrast ratio over hex colours."""

    AA: ClassVar[float] = 4.5
    AA_LARGE: ClassVar[float] = 3.0

    @staticmethod
    def channel(value: int) -> float:
        """One sRGB channel linearised the way WCAG defines it."""
        scaled = value / 255.0
        return scaled / 12.92 if scaled <= 0.03928 else ((scaled + 0.055) / 1.055) ** 2.4

    @classmethod
    def luminance(cls, colour: HexColour) -> float:
        """The relative luminance of a 24-bit colour."""
        red, green, blue = colour.channels()
        return (0.2126 * cls.channel(red) + 0.7152 * cls.channel(green)
                + 0.0722 * cls.channel(blue))

    @classmethod
    def ratio(cls, first: HexColour, second: HexColour) -> float:
        """The contrast ratio, brightest first."""
        high, low = sorted((cls.luminance(first), cls.luminance(second)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    @classmethod
    def passes(cls, ink: HexColour, surface: HexColour, *, large: bool = False) -> bool:
        """Whether the pair reaches the AA threshold the text size needs."""
        return cls.ratio(ink, surface) >= (cls.AA_LARGE if large else cls.AA)
```

`Contrast` is not free-standing logic: it is the one primitive both the guard
test and the future palette validator use, so it is written once. Nothing on the
render path needs it — that is the point.

### 5.5 Gradients

| Rule | Reason |
|---|---|
| two stops, both a surface role from `{canvas, surface}` | one foreground must read across the whole sweep; interpolating into a fill makes any single ink unreadable for part of the block (§5.4) |
| four logical directions (`to-end`, `to-start`, `to-bottom`, `to-top`) | physical `to right` would be wrong in Arabic; the CSS emits `to right` normally and `to left` under `[dir="rtl"]` for the two inline directions |
| no angle, no stop positions, no repeating, no `url()` | an arbitrary angle is a design decision and a stop position is a percentage the author cannot reason about; `url()` is a resource fetch |
| the first stop is also the flat fallback | `background-color: var(--stop-a)` is emitted before the image, so a client without gradient support keeps a readable fill, and print keeps the colour |

### 5.6 RTL

| Concern | Rule |
|---|---|
| `text_align` | `start` / `center` / `end` only — logical values, so Arabic mirrors with no override |
| gradient direction | the only physical mapping in the feature, and the only `[dir="rtl"]` override (`[dir="rtl"] [data-style-gradient="to-end"] { --cms-style-angle: to left }`) |
| radius / border | uniform per corner, symmetric |
| the wrapper box | `margin: 0`, logical padding if any; never `padding-left` |
| CSS variables | the role rules are direction-neutral; no rule uses `[data-style-*] { left: … }` |

RTL is therefore a *grammar* property: physical values are not in the enums at
all (§3.1), which is stronger than a lint rule.

### 5.7 Dark scheme and other themes

- **Roles resolve through the reader's theme**, including the dark-only themes
  (synthwave, dracula declare `color-scheme: dark` and never see a light
  variant). So an authored "accent block" is readable in every theme by
  construction — the theme owner already chose an accent against that theme's
  background.
- **The editor preview needs nothing new**: the editor canvas is the same
  projection and reads the same tokens under the same `html[data-scheme]`, so
  flipping the existing scheme select in the topbar shows the styled block in
  the other scheme before saving.
- **Rejected: automatic adjustment.** Recomputing a hex for each scheme
  (`color-mix()`, relative colour syntax, or a server-side "nearest readable"
  pass) either silently changes the author's choice or produces a colour that
  is off-brand for that theme. **Rejected: per-scheme hex pairs authored by the
  author** — it doubles every field, forces the author to reason about a
  scheme they did not choose, and still ignores the theme (seven palettes, and
  the reader may add their own). The role table is the per-scheme pair, written
  once by the theme.

### 5.8 Feed, text, markdown, jsonld

| Projection | Rule |
|---|---|
| **feed** | `presentation=FEED` omits the wrapper entirely (`render.py:2874-2875` already does this for groups): no `cms-block--styled`, no `data-style-*`. Semantics survive — heading level, list order, table column alignment classes, card title/body/link. Rationale: a subscriber may not load our stylesheet, so a role means nothing there, and `background: accent` without the CSS variable is a dead attribute (the existing test forbids `--cms-child-width` in feed HTML for exactly this reason, `tests/test_web_new_blocks.py:926-968`) |
| **markdown / text** | contribute nothing; the projection is unchanged by a style edit (a round-trip through Markdown must not invent styling, or a copy into another CMS would carry noise) |
| **jsonld** | dropped: presentation is not schema.org data |
| **`blocks` (JSON)** | **kept**, because this projection is the faithful envelope and the MCP consumer may re-render it (`RenderFormat.BLOCKS`, `rendering.py:56`) |
| **`blocks` via REST/MCP read** | kept for the same reason; the read envelope is the only representation that carries it |

### 5.9 Scope: a block cannot repaint the page

The wrapper carries no `--bg`/`--text` redefinition (custom properties are not
authorable at all), and level-2 palettes (when added) are compiled inside
`.cms-content`. The article's own tokens are never written by content.

### 5.10 Semantics must not depend on colour

A role-based style is still colour, so the feature keeps two editorial rules and
enforces them where it can:

- the *meaning* of a block must be carried by its type, its text or its heading
  — a colour is emphasis, never the message (WCAG 1.4.1);
- the diff shows the style change as a diff line (§6.5), so a restyle is a
  reviewable content change rather than an invisible edit.

A "warning" that only exists as a red background is a content defect, not a
styling one; the answer is a block variant (§9.9).

---

## 6. Data and API

### 6.1 JSON shape

Minimal, `exclude_if`-shaped, one property:

```json
{
  "id": "b3",
  "type": "paragraph",
  "content": [{"type": "text", "text": "Everything changes on 1 March."}],
  "style": {"foreground": "danger"}
}
```

A callout with a gradient:

```json
{
  "id": "b7",
  "type": "paragraph",
  "content": [{"type": "text", "text": "…"}],
  "style": {
    "foreground": "ink",
    "gradient": {"direction": "to-end", "start": "surface", "end": "canvas"},
    "border_color": "border",
    "border_weight": "hairline",
    "radius": "md"
  }
}
```

Rules the shape keeps: no resolved colour, no CSS, no empty object, no key on a
block that carries no style (so the historical payload is byte-identical).

### 6.2 Schema version

`BlockSchema` (`blocks.py:68-79`) currently documents v1 = legacy `text`,
v2 = inline AST. The style adds a payload field that a strict reader
(`extra="forbid"`) would reject, so this is a **v3**:

```python
class BlockSchema:
    LEGACY_TEXT: ClassVar[int] = 1
    INLINE_AST: ClassVar[int] = 2
    STYLE: ClassVar[int] = 3
    VERSION: ClassVar[int] = STYLE
```

- v1/v2 rows keep loading unchanged (style absent, `exclude_if` shape);
- new writes are stamped `3`;
- the reader refuses a row whose `block_schema_version > BlockSchema.VERSION`
  with a typed error ("this deployment cannot read a style-bearing version")
  instead of letting Pydantic raise `extra_forbidden` three layers down. That is
  the R3 hazard `blocks.py:71-75` already names, now with a stamp that means
  something.

Test cost: `tests/test_document_get.py:215` asserts `block_schema_version == 2`
and must move to `BlockSchema.VERSION`. `tests/fixtures/golden_document.json`
(version `1`) is unaffected — readers accept old stamps and a style-free block
serialises without the key.

### 6.3 CSS plumbing: attributes and fixed rules, no inline declarations

The renderer wraps a styled block (`presentation=PAGE` only):

```html
<div class="cms-block--styled"
     data-style-fg="on-accent" data-style-bg="accent"
     data-style-radius="md" data-style-align="center">
  <p>Everything changes on 1 March.</p>
</div>
```

and `cms.css` (loaded on every page, so the reading page, the preview and the
editor canvas agree) maps each enumerated attribute to one intermediate
variable, then declares the consuming properties once:

```css
/* src/rhosocial/cms/adapters/web/static/cms.css — block style roles */
.cms-block--styled {
  margin: 0;
  border-style: solid;
  border-width: var(--cms-style-border-w, 0);
  border-color: var(--cms-style-border, transparent);
  border-radius: var(--cms-style-radius, inherit);
  background-color: var(--cms-style-bg, transparent);
  color: var(--cms-style-fg, inherit);
  padding: var(--cms-style-padding, 0);
}

/* one rule per role: a value can only ever set one of these variables */
[data-style-fg="ink"] { --cms-style-fg: var(--text); }
[data-style-fg="on-accent"] { --cms-style-fg: var(--on-accent); }
[data-style-bg="canvas"] { --cms-style-bg: var(--bg); }
[data-style-bg="accent"] { --cms-style-bg: var(--accent); }
[data-style-border="border"] { --cms-style-border: var(--border); }
[data-style-weight="hairline"] { --cms-style-border-w: var(--border-width); }
[data-style-radius="md"] { --cms-style-radius: var(--radius); }
[data-style-align="center"] { text-align: center; }
[data-style-align="start"] { text-align: start; }

/* a gradient paints over the flat first stop */
.cms-block--styled[data-style-gradient] {
  background-image: linear-gradient(
    var(--cms-style-angle, to right),
    var(--cms-style-stop-a, transparent),
    var(--cms-style-stop-b, transparent));
}
[data-style-grad-start="surface"] { --cms-style-stop-a: var(--surface); }
[data-style-grad-end="canvas"] { --cms-style-stop-b: var(--bg); }
[data-style-gradient="to-end"] { --cms-style-angle: to right; }
[dir="rtl"] [data-style-gradient="to-end"] { --cms-style-angle: to left; }
```

Three properties of this plumbing:

1. **No inline `style` at all** for authored styling, so a future
   `style-src 'self'` policy keeps working for content (unlike a hex-per-block
   inline custom property scheme);
2. **no combinatorial rules** — each attribute sets one variable, not one rule
   per (background, foreground, radius) tuple;
3. **the declarations are ours**: even if an attribute value escaped the enum,
   the only possible effect is a variable nobody consumes.

`text_align` is applied to the wrapper, so it inherits into prose, headings and
table cells without overriding an explicit cell alignment (the per-column
`cms-align--*` rule is more specific, `content.css:496-506`).

### 6.4 Forms and the two write paths that exist

- **Web form** (`adapters/web/forms.py`): `BlockRow` gains the seven typed
  fields, `from_values()` parses them, and a `_style()` helper next to
  `_place()` (`controllers/web.py:631-641`) puts an unset property back as
  absent. An invalid value is a `FormValueError` on the field, not a silent
  drop.
- **`block_extra`**: it is a client-controlled JSON carrier
  (`forms.py:136-139`, `controllers/web.py:586`). It stays legal for
  round-tripping, but style must **not** rely on it: the visible inputs are the
  authority, so a bad role is reported against a named field. Because
  `block_extra` feeds `block.model_validate`, the model still validates it as a
  second belt.
- **REST / MCP**: nothing new. A block is an input field of the existing
  `document.save` / `suggestion.propose` actions, so style arrives through the
  same `BlockList` model (project rule 11: one action, no protocol-specific
  copy). No `style.set` action: a second write path would be a second set of
  rules.
- **Editor operations** (server-side, no JS, versioned): `clear-style:<id>`
  removes the style from one block; `copy-style:<id>` stores its properties in
  the autosave draft, `paste-style:<id>` applies them to another block. Copy/paste
  is a server operation so it works with JavaScript off and appears in history
  like any edit.

### 6.5 Diff behaviour (the reason this is content)

Two additions, both in the domain's comparison layer:

1. `BlockComparison.between()` (`structured_diff.py:1232-1264`): a text block
   must no longer return `None` when its payload differs outside `content`. It
   returns `ComparisonView.FIELDS` / `ChangeCategory.STRUCTURE` with the
   presentation fields, and keeps returning `None` when only text changed (the
   inline word diff owns that case). This also fixes the existing invisible
   `width`/`align` change (§2.5).
2. `payload_fields()` (`structured_diff.py:1572-1581`): add `style` and
   `width`/`align` to the projection, as per-property readable strings:

   ```
   style.foreground: "ink"   →  "on-accent"
   style.background:         →  "accent"
   style.radius:             →  "md"
   ```

   One `FieldChange` per property, so the diff names exactly what changed, and
   `version_diff.html`'s `field_label` macro gains the property labels (§7.5).

`BlockDiff.between` needs no change: it already compares the whole payload.

A style-only version is therefore a *reviewable* version: "no text changed; the
callout became an accent block", which is exactly what a reviewer needs, and
what an unversioned presentation record could never show.

### 6.6 Migration

- **No existing style data**: nothing stores presentation beyond `width`,
  `align`, table alignment and emphasis, all of which stay as they are. No
  backfill, no data migration, no schema change in PostgreSQL (blocks live in a
  JSONB snapshot, `blocks.py:2-12`).
- **Old rows** load: `style` is absent, `exclude_if` keeps the shape.
- **Old drafts** keep `block_schema_version=2` and stay valid; the next save
  stamps v3.
- **One-way after v3**: a deployment rolled back to pre-style code must refuse
  v3 rows rather than guess (§6.2). State that in the release note.

### 6.7 Renderer placement

`BlockRenderer.render_block()` (`render.py:2250-2312`) gains one conditional
around the fragment:

```python
def _styled(self, block: Block, fragment: str) -> str:
    """Wrap a fragment in the style box, or leave it untouched."""
    if self._presentation != self.PAGE or block.style is None:
        return fragment
    return f'<div class="cms-block--styled"{self._style_attributes(block.style)}>{fragment}</div>'
```

`_style_attributes()` maps the typed model to the `data-style-*` string in a
fixed order (deterministic output). The wrapper is only added when a style is
present, so the historical fragments — and every existing rendering test — are
unchanged for unstyled blocks. The wrapper needs one extra rule
(`.cms-block--styled { margin: 0 }`) because `cms.css:978-991` zeroes the
margins of the first/last child of `[data-block-view]`; the test in §8.1 covers
it.

---

## 7. UI

### 7.1 Where the controls live

The editor already has three surfaces (`editor.html:142-193`, `:498-572`):

| Surface | Today | With style |
|---|---|---|
| per-row form fields (`cms-block-settings`, `typed_fields` macro `_macros.html:151-…)` | width/align, table alignment, per-type fields | **the authoritative controls**: a `details` disclosure "Style" with the fields |
| block toolbar (`cms-block-toolbar`, `editor.html:155-167`) | inspect / move / duplicate / remove | a "Style" button that opens that row's disclosure (JS affordance, no second input set) and a `styled` badge when a style is set |
| rail inspector (`:498-572`) | read-only `dl` | a read-only style summary (property → role label), plus "jump to block" |

Reason: the editor's rule is that every operation also exists as an ordinary
form control (`editor.js:1-20`). A popover that owned the inputs would break
that; two copies of the same input name would corrupt the form. So the inputs
live once, in the row's disclosure, and the toolbar button is a shortcut to it.

### 7.2 The picker: a role palette, not a colour wheel

- Each colour control is a **`fieldset` of radios styled as swatches**
  (`input[type=radio]` + `label`, `background: var(--accent)` etc. on the
  label). Plain radios are keyboard-operable, group-navigable and work with
  JavaScript off — no custom listbox, no roving tabindex, no focus trap.
- A swatch is shown for every role the *server* permits for the current
  effective fill; forbidden roles are absent, not disabled (the pair matrix is
  the truth, and an absent option cannot be argued with).
- Each swatch carries `aria-label` with the role's translated name and
  `aria-describedby` the field's help text; the selected swatch is `checked`,
  the current value is visible in the disclosure summary
  (`Style: accent background, on-accent ink, md`).
- There is no contrast badge in the browser: the pair is already proved by the
  guard test, and JS would have to resolve tokens to compute it (which varies
  by theme and could disagree with the server).

### 7.3 Radius, border, gradient, alignment

| Control | Widget | Notes |
|---|---|---|
| foreground / background | swatch radio group + "Default (theme)" | "Default" is the empty value, i.e. no property |
| border | colour radio group (`border`/`accent`/`danger`) + weight select (`hairline`/`thick`) | choosing a colour sets the weight to `hairline`; weight `none` is the empty value |
| radius | select `Default`/`Square`/`Small`/`Medium`/`Pill` | `Square` is the explicit `none`, `Default` inherits the block type |
| gradient | checkbox "Use a gradient" + direction select + start/end selects limited to surfaces | the two stop selects exclude `accent`/`danger`, with a help line: "a gradient keeps one text colour across its stops, so it runs between surfaces" |
| text align | select `Default`/`Start`/`Center`/`End` | labelled distinctly from the existing cross-axis `Alignment` (i18n keys differ, §7.5) |

### 7.4 Reset, copy, presets

- **Reset to global**: per property, the "Default" option; for the whole block,
  the `clear-style:<id>` operation (a button in the disclosure).
- **Copy style**: `copy-style:<id>` in the disclosure (copies to the draft);
  a "Paste style" button appears on the block that has a copy pending.
- **Presets** (sugar, §1): a row of preset swatches ("Note", "Warning",
  "Quote highlight") that **expand into typed fields server-side at write time**
  and are then indistinguishable from a hand-set style. Nothing stores a preset
  name, so the diff shows `background: accent` rather than `preset: note`, and
  a preset can be retired without a migration.

### 7.5 i18n keys

Component `web`, existing area `blocks`; the key grammar is
`^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$` (`tests/test_i18n.py:32`). New keys
(none reused, none built from variables):

| Key | English |
|---|---|
| `web.blocks.style` | Style |
| `web.blocks.style_hint` | Colours come from the reader's theme; an override names a role, never a colour. |
| `web.blocks.style_foreground` | Text colour |
| `web.blocks.style_background` | Background |
| `web.blocks.style_gradient` | Gradient |
| `web.blocks.style_gradient_direction` | Gradient direction |
| `web.blocks.style_gradient_start` | Gradient from |
| `web.blocks.style_gradient_end` | Gradient to |
| `web.blocks.style_gradient_hint` | A gradient keeps one text colour across its stops, so it runs between surfaces. |
| `web.blocks.style_border_color` | Border colour |
| `web.blocks.style_border_weight` | Border weight |
| `web.blocks.style_radius` | Corner radius |
| `web.blocks.style_align` | Text alignment |
| `web.blocks.style_default` | Default (theme) |
| `web.blocks.style_reset` | Clear style |
| `web.blocks.style_copy` | Copy style |
| `web.blocks.style_paste` | Paste style |
| `web.blocks.style_badge` | Styled |
| `web.blocks.style_keeps_surface` | This block keeps its own surface; the background shows around it. |
| `web.diff.field_style` | Style |
| `web.diff.field_style_foreground` … `_align` | one per property, for the diff rows |

Role labels (data, not prose — the values stay English in JSON):

| Key | English |
|---|---|
| `web.blocks.role_ink` | Body text |
| `web.blocks.role_ink_muted` | Muted text |
| `web.blocks.role_accent` | Accent |
| `web.blocks.role_ok` | Success |
| `web.blocks.role_warn` | Warning |
| `web.blocks.role_danger` | Danger |
| `web.blocks.role_on_accent` | On accent |
| `web.blocks.role_on_danger` | On danger |
| `web.blocks.role_canvas` | Page background |
| `web.blocks.role_surface` | Panel background |
| `web.blocks.role_border` | Border |
| `web.blocks.style_radius_none` / `_sm` / `_md` / `_pill` | Square / Small / Medium / Pill |
| `web.blocks.style_weight_hairline` / `_thick` | Hairline / Thick |
| `web.blocks.style_direction_to_end` / `_to_start` / `_to_bottom` / `_to_top` | To the end / To the start / Down / Up |
| `web.blocks.style_align_start` / `_center` / `_end` | Start / Center / End |

These go into every shipped catalogue (`locales/web/{en,zh_CN,ar,fr,ru,es,de,
ja,pt,ko}/LC_MESSAGES/messages.po`) and the regenerated `messages.pot`;
`tests/test_i18n.py` then enforces completeness, placeholder preservation and
no mojibake or fuzzy entries. Arabic must read correctly with the numbers and
directions intact (no `%` placeholders in the direction labels; they are plain
nouns).

### 7.6 How a styled block looks in the editor

- It renders **as on the reading page** (same renderer, same `cms.css` rules),
  inside `.cms-block-view`; a scheme flip in the topbar previews dark.
- The toolbar shows the `styled` badge, so a reviewer of the row list sees which
  blocks carry presentation without opening each one.
- Blocks that paint their own surface (code, table, card, media) show the
  "keeps its own surface" hint in the disclosure, so "my background did nothing"
  is explained before it is complained about.
- The row stays one draggable unit: the wrapper is inside the row, never a
  second row.

### 7.7 Keyboard accessibility

| Control | Keyboard path |
|---|---|
| disclosure | `details`/`summary`: Enter/Space opens, Escape closes (native) |
| toolbar "Style" button | tabbable `<button type="button">` with `aria-expanded`/`aria-controls`; opens the disclosure, moves focus to its first radio |
| swatches | one tab stop per radio group; arrow keys move within it (native) |
| selects | native |
| reset / copy / paste | ordinary buttons; the operation is a form submit, so Enter works |
| the styled block itself | `[data-block-view]` already takes `tabindex="0"` (`editor.html:152`) |

No focus trap, no custom key bindings, no Escape hijacking: the editor's own
`editor.js` Escape handler only applies while editing text.

---

## 8. Tests

All local runs stay targeted (project rule 14; ≤180 s).

### 8.1 Model and canonical shape — `tests/test_block_style.py` (new)

| Test | Asserts |
|---|---|
| `test_a_block_without_a_style_has_no_key` | `ParagraphBlock(id=…).model_dump(mode="json")` has no `style`; `test_blocks.py:202`'s exact-key assertion stays green for the same reason (the key is excluded while unset) |
| `test_an_empty_style_is_refused` | `{"style": {}}` raises |
| `test_an_unknown_role_is_refused` | `{"background": "#fff"}`, `{"foreground": "red"}`, `{"background": "url(x)"}` raise |
| `test_background_and_gradient_are_exclusive` | both set raises |
| `test_a_gradient_runs_between_surfaces` | a stop of `accent` raises; equal stops raise |
| `test_a_fill_only_ink_needs_its_fill` | `foreground: on-accent` without `background: accent` raises |
| `test_a_border_colour_defaults_to_hairline` | normalisation |
| `test_the_schema_version_is_three` | `BlockSchema.VERSION == 3`; a new version row is stamped 3 |
| `test_a_style_round_trips_through_a_version` | domain → JSON → domain equality (the style survives a save) |

### 8.2 Allowlist — `tests/test_content_rendering.py` / `tests/test_web_new_blocks.py`

| Test | Asserts |
|---|---|
| `test_style_attributes_survive_the_allowlist` | the nine `data-style-*` attributes on a `div` are kept |
| `test_a_style_attribute_value_outside_the_vocabulary_is_dropped` | `data-style-bg="url(javascript:alert(1))"`, `"#fff"`, `"red"` all vanish |
| `test_style_attributes_are_div_only` | `data-style-fg` on `p`/`span` is dropped |
| `test_the_inline_style_grammar_is_unchanged` | the existing `--cms-child-*` test still passes; `background: red` still dropped |
| `test_a_hostile_style_of_every_block_kind_cannot_escape` | reuses the hostile-sample test shape (`test_content_rendering.py:670-732`) with style payloads |

### 8.3 Rendering — `tests/test_web_new_blocks.py` (extend the layout class) and `tests/test_content_rendering.py`

| Test | Asserts |
|---|---|
| `test_a_styled_paragraph_is_one_wrapper_with_attributes` | wrapper classes + exact attribute string, no `style=` in the fragment |
| `test_an_unstyled_block_has_no_wrapper` | fragment is byte-identical to the pre-feature output (the golden rendering path) |
| `test_a_styled_group_child_keeps_its_layout_hint` | child style and child width coexist (two wrappers, one nested) |
| `test_a_styled_block_has_no_inline_declarations` | the fragment contains no `style="` and no `<style>` |
| `test_the_wrapper_does_not_add_stray_margins` | `cms.css` contains `.cms-block--styled { … margin: 0 }` (static check) |
| `test_a_theme_switch_changes_nothing_in_the_document` | the same blocks render identical attribute values; no hex appears in the page HTML |

### 8.4 Palette contrast guard — `tests/test_style_palette.py` (new)

| Test | Asserts |
|---|---|
| `test_the_shipped_palette_meets_aa_in_every_theme_and_scheme` | parse `tokens.css` + the seven themes linked in `base.html` (default, terminal, synthwave, paper, nord, solarized, dracula), resolve each scheme's hex values, compute `Contrast.ratio`, assert every permitted pair ≥ 4.5 |
| `test_the_pair_matrix_names_only_known_roles` | `StyleRules.ON_FILL` mentions every surface role and no retired one |
| `test_every_linked_theme_defines_the_roles_it_needs` | each theme file declares the variables the matrix reads (catches a new theme that only sets `--bg`) |
| `test_a_deployment_palette_below_aa_is_refused` | the future `StylePalette` validator refuses a pair at 3.9:1 and accepts 4.6:1 (runs as soon as level 2 exists; the test is written with `pytest.importorskip` until then) |

### 8.5 Projections

| File | Test |
|---|---|
| `tests/test_feed.py` | a styled block in a feed entry has no `data-style-*`, no `cms-block--styled`, keeps `<h2>` level, list order and `cms-align--*` |
| `tests/test_text_renderer.py` | Markdown and text bodies are identical with and without a style |
| `tests/test_rest_format.py`, `tests/test_mcp_format.py` | `format=blocks` carries `style` in the head version's blocks; `markdown`/`text`/`html` bodies do not |

### 8.6 Diff

| Test | Asserts |
|---|---|
| `tests/test_diff_nontext.py` | a style-only change marks the block `CHANGED` |
| `tests/test_web_diff_overview.py` / `test_web_diff_interaction.py` | the diff page renders a `style` field row with before/after role names, and both sides are rendered with their own style |
| new in `test_diff_nontext.py` | a text-only change still produces the inline word diff and no field list (no regression) |
| new | a `width`/`align`-only change now lists a field (the pre-existing gap, §2.5) |

### 8.7 Editor and forms

| File | Test |
|---|---|
| `tests/test_web_editor_shell.py` / `test_web_editor_density.py` | each row's style disclosure exists, the fields are named `block_style_*`, the toolbar shows the badge only for styled rows |
| `tests/test_web_editor_ast.py` (or a new `test_web_editor_style.py`) | saving a style through the form produces the typed style; a bad role is a field-level `FormValueError`; `clear-style`/`copy-style`/`paste-style` operations round-trip |
| static render test | the controls are radios inside a `fieldset`, the toolbar button carries `aria-expanded`/`aria-controls` (no browser needed) |

### 8.8 RTL and Arabic

| File | Test |
|---|---|
| `tests/test_web_surface.py` | an Arabic page with a styled block has `<html dir="rtl">`; the fragment contains `data-style-align="center"` and no `text-align: left`; the CSS carries the `[dir="rtl"]` gradient override (static assertion) |
| `tests/test_web_theme_shell.py` | the editor canvas of an Arabic interface keeps the style attributes (direction is a presentation of the page, not of the block) |

### 8.9 i18n

`tests/test_i18n.py` covers the new keys automatically (key shape, component
prefix, source → `en`, no dead key, catalogue completeness per shipped
locale, placeholders, no mojibake). One extra assertion: every role and
radius/weight/direction label has a catalogue entry in all shipped locales,
because a missing label would show the msgid (`docs/design/i18n.md` §3).

---

## 9. Rejected options

| # | Option | Why it is refused |
|---|---|---|
| 1 | **Free-form CSS string per block** (`style: "background: #fc0; border-radius: 8px"`) | bypasses the allowlist by construction; `STYLE_TOKEN` would have to become a CSS parser (the current one admits no `;`, `(`, `#`, `:` beyond the separator); lets a block redefine `--bg`/`--text` and repaint the page; physical properties break RTL; `url()`/`@import` are resource fetches; the value silently disappears when a rule is invalid, so the author's intent is lost without an error; CSP `style-src` cannot then be tightened; no feed/text portability; no contrast guarantee |
| 2 | **Arbitrary hex colours** | unreadable in the other scheme and in six of the seven themes; defeats dark mode and high-contrast themes; cannot be validated across schemes without a per-scheme pair per property; makes the reader's theme preference meaningless |
| 3 | **Per-scheme hex pairs authored by the author** | doubles every field, forces the author to reason about a scheme they did not pick, still ignores the seven theme palettes, and still needs contrast validation at save time (the check §5.4 already does once, for the palette) |
| 4 | **Automatic colour adjustment** (`color-mix()`, relative colours, server-side "nearest readable") | changes the author's choice silently, inconsistently across browsers, and off-brand for the chosen theme; a "adjusted" colour is a new colour nobody reviewed |
| 5 | **Authored class names / `<style>` blocks** | `<style>` is already suppressed; authored classes would collide with ours, could be used for fingerprinting or social engineering ("make it look like an official warning"), and class rules are not part of the diff |
| 6 | **Raw HTML attributes on blocks** (`attrs: {"style": …}`) | the allowlist's per-tag tables stop being the authority; every future attribute would need a second check |
| 7 | **Style in `meta.x-style`** | `BlockMeta` is deliberately unvalidated passthrough (`BlockMetaRules`, `blocks.py:165-188`) for domain applications; storing the authored style there would place it outside every rule in this document |
| 8 | **A presentation side-table outside versions** | breaks rule 2 (an `UPDATE` or an unversioned append), publication reproducibility, suggestion review, restore, and the diff (§3.4) |
| 9 | **Spacing, fonts, sizes in the typed set** | override the reader's font and zoom choices, fight the group rhythm, and are the least portable across feed/text |
| 10 | **Background images / `url()` / `position` / `z-index` / `opacity` / `filter`** | can hide or overlay content (accessibility fraud), fetch third-party resources, and invalidate contrast |
| 11 | **Physical `left`/`right`** | wrong in Arabic; the enums are the guard, not a lint |
| 12 | **Browser-side style resolution or contrast warnings** | the reading page must render without scripts; and JS resolving tokens could disagree with the server's answer |
| 13 | **A "callout" requirement solved by colour** | meaning must not depend on colour (WCAG 1.4.1); a block variant (`note`/`warning`) is semantics, survives feed and text, and is not restyled by a theme |

---

## 10. Risks and open questions

| Risk | Mitigation |
|---|---|
| **The role vocabulary grows into a design system** (each new semantic demand adds a role) | roles are a closed, versioned enum; adding one is additive (old rows unaffected); removing one keeps the value mapped to a fallback role for at least one release |
| **The CMS's role table and the webui theme tokens drift** | the guard test parses the shipped CSS and asserts every linked theme defines the roles the matrix uses (§8.4) |
| **A new theme ships with a failing accent pair** | the guard test fails the build; the fix is the theme token or the matrix, never a skipped check |
| **Authors expect a code block's background to change** | the disclosure states the block keeps its own surface; the guard is a UI hint, not a model restriction |
| **The wrapper changes descendant selectors** (`.cms-content > *` grid, first/last-child margins) | the wrapper resets its own margin and the golden-render test compares an unstyled document byte-for-byte |
| **Rollback to pre-style code** | `block_schema_version = 3` is refused explicitly rather than mismatched (§6.2) |
| **Print** | the gradient falls back to the flat first stop; a print rule may drop backgrounds entirely — meaning must not depend on them (§5.10) |
| **Level 2 (deployment palette) is wanted soon** | the model already reserves it: role names are stored, so a palette only changes the CSS a deployment serves; nothing in content migrates |
| **`text_align` on a table block** | cells without an explicit column alignment inherit the block alignment; if that is surprising, refuse `text_align` on table blocks in a follow-up (an open question, not a v1 restriction) |
| **Migrating the container hint wrapper to attributes** | out of scope; it is the pre-existing inline `style` that a strict CSP would block. Doing it would also simplify the grammar in §6.3, but it touches group layout — a separate slice |
