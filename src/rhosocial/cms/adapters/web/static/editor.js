// src/rhosocial/cms/adapters/web/static/editor.js
// Progressive enhancement only: every operation below also exists as a plain
// form post, which is the no-JavaScript path.
//
// The editing model is one sentence: the authored source is the block's truth
// and the rendered view above it is a projection. Clicking a block opens a
// panel anchored over the blocks below (the document never reflows) holding
// the type ribbon, the style ribbon and the source field; every keystroke in
// that field rewrites the inline AST and re-derives the projection, so the
// view is the live preview.
//
// What the script owns:
//   * the source -> AST codec (InlineMarkup), the one place a marker like
//     `**bold**`, `$math$` or a link becomes a typed node;
//   * the live projection (inline prose, LaTeX, code, basic markdown);
//   * the type ribbon mirroring the block's own submitted fields, so the
//     quick controls never invent a second write path;
//   * undo/redo over the session, drag reordering, and the palette;
//   * debounced autosave of the working copy (never a version), keeping the
//     returned draft revision in sync so the next autosave is accepted.
(() => {
  const form = document.querySelector("#cms-editor-form");
  if (!form) return;
  const list = form.querySelector("[data-block-list]");
  const status = document.querySelector("[data-autosave-status]");
  const conflict = document.querySelector("[data-editor-conflict]");
  const title = form.querySelector('input[name="title"]');
  const undoButton = document.querySelector("[data-editor-undo]");
  const redoButton = document.querySelector("[data-editor-redo]");
  if (!list || !status || !title) return;

  const messages = {
    dirty: form.dataset.msgDirty,
    saving: form.dataset.msgSaving,
    saved: form.dataset.msgSaved,
    refused: form.dataset.msgRefused,
    conflict: form.dataset.msgConflict,
    conflictHelp: form.dataset.msgConflictHelp,
    conflictRevision: form.dataset.msgConflictRevision,
    conflictCopied: form.dataset.msgConflictCopied,
    conflictCopyFailed: form.dataset.msgConflictCopyFailed,
    conflictReloadConfirm: form.dataset.msgConflictReloadConfirm,
    failed: form.dataset.msgFailed,
    view: form.dataset.msgView,
    edit: form.dataset.msgEdit,
    insertHere: form.dataset.msgInsertHere,
    blockName: form.dataset.msgBlockName,
    blockToolbar: form.dataset.msgBlockToolbar,
    insertAfter: form.dataset.msgInsertAfter,
    moveUp: form.dataset.msgActionMoveUp,
    moveDown: form.dataset.msgActionMoveDown,
    duplicate: form.dataset.msgActionDuplicate,
    remove: form.dataset.msgActionRemove,
    inspect: form.dataset.msgActionInspect,
    done: form.dataset.msgActionDone,
    busySaving: form.dataset.msgBusySaving,
    busyBlock: form.dataset.msgBusyBlock,
    sessionSuperseded: form.dataset.msgSessionSuperseded,
    sessionStale: form.dataset.msgSessionStale,
    sessionFlush: form.dataset.msgSessionFlush,
    sessionReload: form.dataset.msgSessionReload,
    sessionStateUrl: form.dataset.sessionStateUrl,
  };

  // Fill the named-control templates with the view's current context. A
  // control name stays useful after a dynamic insert or reorder only when it
  // is rebuilt from the row's type and position.
  const fill = (template, values) =>
    Object.entries(values).reduce(
      (text, [name, value]) => text.split(`%(${name})s`).join(String(value)),
      template || ""
    );

  const rowOf = (node) => (node && node.closest ? node.closest("[data-block-row]") : null);

  // Hooks the canvas installs later; the history keeps working without them.
  let syncCanvas = () => {};
  let forgetCanvas = () => {};

  // --- session history (undo / redo) ---------------------------------------
  class SessionHistory {
    constructor(list, title, limit = 50) {
      this.list = list;
      this.title = title;
      this.limit = limit;
      this.past = [];
      this.future = [];
      this.current = this.snapshot();
    }

    // Reflect live control state into attributes so innerHTML round-trips it.
    prepared() {
      this.list.querySelectorAll("textarea").forEach((field) => {
        field.textContent = field.value;
      });
      this.list.querySelectorAll("input").forEach((field) => {
        if (field.type === "checkbox" || field.type === "radio") {
          field.toggleAttribute("checked", field.checked);
        } else {
          field.setAttribute("value", field.value);
        }
      });
      this.list.querySelectorAll("select").forEach((field) => {
        [...field.options].forEach((option) => {
          option.toggleAttribute("selected", option.selected);
        });
      });
      return { blocks: this.list.innerHTML, title: this.title.value };
    }

    snapshot() {
      syncCanvas();
      return this.prepared();
    }

    commit() {
      const next = this.snapshot();
      if (next.blocks === this.current.blocks && next.title === this.current.title) return;
      this.past.push(this.current);
      if (this.past.length > this.limit) this.past.shift();
      this.future = [];
      this.current = next;
    }

    undo() {
      if (!this.past.length) return false;
      this.future.push(this.current);
      this.current = this.past.pop();
      this.restore(this.current);
      return true;
    }

    redo() {
      if (!this.future.length) return false;
      this.past.push(this.current);
      this.current = this.future.pop();
      this.restore(this.current);
      return true;
    }

    restore(state) {
      forgetCanvas();
      this.list.innerHTML = state.blocks;
      this.title.value = state.title;
    }
  }

  const history = new SessionHistory(list, title);
  const updateHistoryButtons = () => {
    if (undoButton) undoButton.disabled = history.past.length === 0;
    if (redoButton) redoButton.disabled = history.future.length === 0;
  };

  // --- source markup <-> inline AST ----------------------------------------
  // The authored source is the only truth of an inline block, exactly as in a
  // plain text editor: it is what the panel shows and what the author types.
  // The AST is derived from it (never the other way round), so a change cannot
  // lose information the projection could not express.
  //
  // Vocabulary: **strong**, *emphasis*, `code`, [text](href), $math$, and a
  // backslash escaping the next character so a literal marker survives.
  class InlineMarkup {
    static STRONG = "**";
    static EMPHASIS = "*";
    static CODE = "`";
    static MATH = "$";

    static escape(text) {
      return (text || "").replace(/[&<>"]/g, (c) => ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
      })[c]);
    }

    static plain(nodes) {
      return nodes.map((node) => InlineMarkup.plainNode(node)).join("");
    }

    static plainNode(node) {
      switch (node.kind) {
        case "text":
        case "code":
          return node.text || "";
        case "math":
          return node.source || "";
        case "reference":
          return `@${node.target}`;
        case "footnote_ref":
          return `[^${node.target}]`;
        default:
          return Array.isArray(node.children) ? InlineMarkup.plain(node.children) : "";
      }
    }

    static toAst(source) {
      const text = source || "";
      const nodes = InlineMarkup.parse(text, 0, null);
      if (nodes.cursor !== text.length) return InlineMarkup.normalize(nodes.nodes);
      return InlineMarkup.normalize(nodes.nodes);
    }

    static normalize(nodes) {
      const out = [];
      nodes.forEach((node) => {
        if (node.kind === "text") {
          if (!node.text) return;
          const last = out[out.length - 1];
          if (last && last.kind === "text") {
            last.text += node.text;
            return;
          }
        }
        if (Array.isArray(node.children)) {
          node = { ...node, children: InlineMarkup.normalize(node.children) };
          if (!node.children.length) return;
        }
        out.push(node);
      });
      return out;
    }

    static parse(text, index, closing) {
      const nodes = [];
      let buffer = "";
      while (index < text.length) {
        if (closing && text.startsWith(closing, index)) {
          if (buffer) nodes.push({ kind: "text", text: buffer });
          return { nodes, cursor: index + closing.length };
        }
        const character = text[index];
        if (character === "\\" && index + 1 < text.length) {
          buffer += text[index + 1];
          index += 2;
          continue;
        }
        if (character === InlineMarkup.MATH) {
          const closeAt = text.indexOf(InlineMarkup.MATH, index + 1);
          if (closeAt > index) {
            if (buffer) nodes.push({ kind: "text", text: buffer });
            buffer = "";
            nodes.push({ kind: "math", source: text.slice(index + 1, closeAt), display: false });
            index = closeAt + 1;
            continue;
          }
        }
        if (character === InlineMarkup.CODE) {
          const closeAt = text.indexOf(InlineMarkup.CODE, index + 1);
          if (closeAt > index) {
            if (buffer) nodes.push({ kind: "text", text: buffer });
            buffer = "";
            nodes.push({ kind: "code", text: text.slice(index + 1, closeAt) });
            index = closeAt + 1;
            continue;
          }
        }
        if (character === "[" ) {
          const labelEnd = text.indexOf("]", index + 1);
          if (labelEnd > index && text[labelEnd + 1] === "(") {
            const hrefEnd = text.indexOf(")", labelEnd + 2);
            if (hrefEnd > labelEnd) {
              if (buffer) nodes.push({ kind: "text", text: buffer });
              buffer = "";
              const label = text.slice(index + 1, labelEnd);
              const inner = InlineMarkup.parse(label, 0, null).nodes;
              nodes.push({
                kind: "link",
                href: text.slice(labelEnd + 2, hrefEnd),
                children: InlineMarkup.normalize(inner),
              });
              index = hrefEnd + 1;
              continue;
            }
          }
        }
        let opened = false;
        for (const marker of [InlineMarkup.STRONG, InlineMarkup.EMPHASIS]) {
          if (text.startsWith(marker, index)) {
            if (buffer) nodes.push({ kind: "text", text: buffer });
            buffer = "";
            const inner = InlineMarkup.parse(text, index + marker.length, marker);
            nodes.push({
              kind: marker === InlineMarkup.STRONG ? "strong" : "emphasis",
              children: InlineMarkup.normalize(inner.nodes),
            });
            index = inner.cursor;
            opened = true;
            break;
          }
        }
        if (opened) continue;
        buffer += character;
        index += 1;
      }
      if (closing) return { nodes, cursor: text.length + 1 };
      if (buffer) nodes.push({ kind: "text", text: buffer });
      return { nodes, cursor: index };
    }

    static htmlNode(node) {
      switch (node.kind) {
        case "text":
          return InlineMarkup.escape(node.text).replace(/\n/g, "<br>");
        case "code":
          return `<code>${InlineMarkup.escape(node.text)}</code>`;
        case "strong":
          return `<strong>${node.children.map(InlineMarkup.htmlNode).join("")}</strong>`;
        case "emphasis":
          return `<em>${node.children.map(InlineMarkup.htmlNode).join("")}</em>`;
        case "link":
          return `<a href="${InlineMarkup.escape(node.href)}" rel="noopener noreferrer">${node.children
            .map(InlineMarkup.htmlNode)
            .join("")}</a>`;
        case "math":
          return `<span class="cms-math" data-latex="${InlineMarkup.escape(node.source)}"></span>`;
        default:
          return "";
      }
    }

    static toHtml(source) {
      return InlineMarkup.toAst(source).map(InlineMarkup.htmlNode).join("");
    }

    // Blank lines separate paragraphs in a prose block; everything else is one
    // run, so a single newline never invents a paragraph the source lacks.
    static paragraphs(source) {
      return (source || "")
        .split(/\n{2,}/)
        .map((part) => part.trim())
        .filter(Boolean)
        .map((part) => InlineMarkup.toHtml(part));
    }
  }

  // --- the hybrid canvas ---------------------------------------------------
  class TableText {
    //: The same three delimiting rules the server parses with. A format switch
    //: rewrites the source instead of only relabelling it, so the cells keep
    //: their columns whichever delimiter the author chooses.
    static DELIMITERS = { csv: ",", tsv: "\t", semicolon: ";" };

    static delimiter(format) {
      return TableText.DELIMITERS[format] || ",";
    }

    static parse(text, format) {
      const delimiter = TableText.delimiter(format);
      const rows = [];
      let cells = [];
      let value = "";
      let quoted = false;
      const flushRow = () => {
        cells.push(value.trim());
        if (cells.some((cell) => cell !== "")) rows.push(cells);
        cells = [];
        value = "";
      };
      for (let index = 0; index < text.length; index += 1) {
        const character = text[index];
        if (quoted) {
          if (character === '"') {
            if (text[index + 1] === '"') {
              value += '"';
              index += 1;
            } else {
              quoted = false;
            }
          } else {
            value += character;
          }
          continue;
        }
        if (character === '"') {
          quoted = true;
        } else if (character === delimiter) {
          cells.push(value.trim());
          value = "";
        } else if (character === "\n" || character === "\r") {
          if (character === "\r" && text[index + 1] === "\n") index += 1;
          flushRow();
        } else {
          value += character;
        }
      }
      flushRow();
      return rows;
    }

    static compose(rows, format) {
      const delimiter = TableText.delimiter(format);
      const cell = (value) => {
        const text = String(value);
        return text.includes(delimiter) || /[",\r\n]/u.test(text)
          ? `"${text.replaceAll('"', '""')}"`
          : text;
      };
      return rows.map((row) => row.map(cell).join(delimiter)).join("\n");
    }

    static convert(text, from, to) {
      return TableText.compose(TableText.parse(text, from), to);
    }
  }

  // The three projection enhancers (KaTeX with mhchem, Mermaid, SmilesDrawer)
  // are ES modules. The editor imports each one on demand and runs its exported
  // pass again after a view refresh, so a saved control is drawn -- not left as
  // the server's MathML/source fallback.
  const moduleCache = new Map();
  const importModule = (url) => {
    if (!url) return Promise.resolve(null);
    if (!moduleCache.has(url)) {
      moduleCache.set(
        url,
        import(url).catch(() => null)
      );
    }
    return moduleCache.get(url);
  };
  const projectionUrls = () => {
    const list = document.querySelector("[data-block-list]");
    return {
      math: list ? list.dataset.mathModule : "",
      mermaid: list ? list.dataset.mermaidModule : "",
      smiles: list ? list.dataset.smilesModule : "",
    };
  };
  const typesetMath = (container) => {
    const urls = projectionUrls();
    if (!container || !urls.math) return;
    void importModule(urls.math).then((module) => {
      if (module && module.typeset) module.typeset(container);
    });
  };
  const enhanceProjections = () => {
    const list = document.querySelector("[data-block-list]");
    if (!list) return;
    const urls = projectionUrls();
    if (urls.math) {
      void importModule(urls.math).then((module) => {
        if (module && module.typeset) module.typeset(list);
      });
    }
    if (urls.mermaid && list.querySelector("[data-mermaid-source]")) {
      void importModule(urls.mermaid).then((module) => {
        if (module && module.renderDiagrams) module.renderDiagrams(list);
      });
    }
    if (urls.smiles && list.querySelector("[data-smiles-source]")) {
      void importModule(urls.smiles).then((module) => {
        if (module && module.renderStructures) module.renderStructures(list);
      });
    }
  };

  class CanvasEditor {
    constructor(list) {
      this.list = list;
      this.editing = null;
      this.pendingPosition = null;
      this.list.dataset.enhanced = "true";
      this.rows().forEach((row) => this.prepare(row));
    }

    rows() {
      return [...this.list.querySelectorAll("[data-block-row]")];
    }

    view(row) {
      return row.querySelector("[data-block-view]");
    }

    textField(row) {
      return row.querySelector('[name="block_text"]');
    }

    firstField(row) {
      return row.querySelector(
        '[data-block-edit] textarea, [data-block-edit] input:not([type="hidden"]), [data-block-edit] select'
      );
    }

    prepare(row) {
      const view = this.view(row);
      if (!view) return;
      // The rendered projection is read-only; clicking it opens the panel.
      view.setAttribute("tabindex", "0");
    }

    sourceField(row) {
      return row.querySelector("[data-block-source]");
    }

    level(row) {
      const field = row.querySelector('[name="block_level"]');
      return field && field.value ? Math.min(6, Math.max(1, Number(field.value))) : 2;
    }

    position(row) {
      return this.rows().indexOf(row);
    }

    relabel(row) {
      const rows = this.rows();
      const index = rows.indexOf(row);
      if (index < 0) return;
      const label = row.querySelector(".cms-block-toolbar__type");
      const values = {
        type: (label && label.textContent.trim()) || row.dataset.blockType || "",
        number: index + 1,
        total: rows.length,
      };
      const view = this.view(row);
      if (view && messages.blockName) {
        view.setAttribute("aria-label", fill(messages.blockName, values));
      }
      const toolbar = row.querySelector("[data-block-toolbar]");
      if (toolbar && messages.blockToolbar) {
        toolbar.setAttribute("aria-label", fill(messages.blockToolbar, values));
      }
      const actions = {
        "move-up": messages.moveUp,
        "move-down": messages.moveDown,
        duplicate: messages.duplicate,
        remove: messages.remove,
      };
      row.querySelectorAll('button[name^="operation"]').forEach((button) => {
        const name = (button.getAttribute("value") || "").split(":")[0];
        const template = actions[name];
        if (template) button.setAttribute("aria-label", fill(template, values));
      });
      const inspect = row.querySelector("[data-block-inspect]");
      if (inspect && messages.inspect) {
        inspect.setAttribute("aria-label", fill(messages.inspect, values));
      }
      const done = row.querySelector("[data-block-done]");
      if (done && messages.done) {
        done.setAttribute("aria-label", fill(messages.done, values));
      }
    }

    // The inserter is a position control: its name comes from the block above
    // it, so it is rebuilt whenever the order changes.
    relabelInserter(item) {
      const button = item.querySelector("[data-insert-open]");
      const row = item.previousElementSibling;
      if (!button || !row || !row.matches("[data-block-row]")) return;
      const index = this.rows().indexOf(row);
      if (index < 0) return;
      const label = row.querySelector(".cms-block-toolbar__type");
      const template = messages.insertAfter || messages.insertHere || "";
      const name = fill(template, {
        type: (label && label.textContent.trim()) || row.dataset.blockType || "",
        number: index + 1,
      });
      if (name) {
        button.setAttribute("aria-label", name);
        button.setAttribute("title", name);
      }
    }

    relabelAll() {
      this.rows().forEach((row) => this.relabel(row));
      this.list.querySelectorAll("[data-inserter]").forEach((item) => this.relabelInserter(item));
    }

    announce(row) {
      this.list.dispatchEvent(
        new CustomEvent("cms-block-selected", {
          bubbles: true,
          detail: { id: row.dataset.blockId || "" },
        })
      );
    }

    begin(row) {
      if (!row || this.editing === row) return;
      if (this.editing) this.finish(this.editing);
      this.editing = row;
      row.classList.add("is-editing");
      row.draggable = false;
      this.announce(row);
      // The panel carries every control; opening it never moves the document,
      // because it is anchored over the blocks below (see cms.css). The view
      // keeps the server's rendering while untouched -- only typing in the
      // source re-derives it, so the section number and anchors stay put.
      const source = this.sourceField(row);
      if (source) {
        source.focus();
        source.setSelectionRange(source.value.length, source.value.length);
        return;
      }
      const field = this.firstField(row);
      if (field) field.focus();
    }

    // Closing a block reports whether its source had been touched at all: an
    // opened-then-closed block must never look like an edit, or every click
    // would autosave.
    finish(row, options = {}) {
      if (!row || !row.classList.contains("is-editing")) return false;
      const dirty = row.dataset.sourceDirty === "true";
      if (options.sync !== false && dirty) {
        this.sync(row);
        delete row.dataset.sourceDirty;
      }
      row.classList.remove("is-editing");
      row.draggable = true;
      if (this.editing === row) this.editing = null;
      return dirty;
    }

    // A pointer outside the open row dismisses its floating panel. The layer is
    // not modal: it never traps focus, and the page stays usable.
    // Closing the panel focuses the rendered block again. That focus fires the
    // focusin hook that opens it, so the row is marked for exactly this call:
    // otherwise "done" and Escape would reopen what they just closed.
    focusView(row) {
      const view = this.view(row);
      if (!view) return;
      this._focusing = row;
      view.focus();
      this._focusing = null;
    }

    isFocusing(row) {
      return this._focusing === row;
    }

    dismissOutside(target) {
      const row = this.editing;
      if (!row || row.contains(target)) return;
      if (this.finish(row)) this.changed();
    }

    contentField(row) {
      return row.querySelector('[name="block_content"]');
    }

    // Anchor block id -> authored target, handed over by the server.
    targets() {
      const raw = this.list.dataset.inlineTargets;
      if (!raw) return {};
      try {
        const parsed = JSON.parse(raw);
        return parsed && typeof parsed === "object" ? parsed : {};
      } catch (error) {
        return {};
      }
    }


    // Every projection is derived from the source, so previewing an edit is
    // just re-deriving it. Inline prose, LaTeX and code can be rebuilt here;
    // markdown, Mermaid and chemistry keep their server projection until the
    // next autosave, which is the same rendering path a reader gets.
    renderPreview(row) {
      if (!row) return;
      const view = this.view(row);
      const source = this.sourceField(row);
      if (!view || !source) return;
      const kind = row.dataset.blockType || "";
      if (row.dataset.editMode === "inline") {
        this.renderInline(row, view, source.value);
        return;
      }
      if (kind === "latex") {
        this.renderLatex(row, view, source.value);
        return;
      }
      if (kind === "code") {
        this.renderCode(view, source.value);
        return;
      }
      if (kind === "markdown") {
        this.renderMarkdown(row, view, source.value);
      }
    }

    renderInline(row, view, source) {
      const kind = row.dataset.blockType || "";
      const paragraphs = InlineMarkup.paragraphs(source);
      const body = (part) => `<p>${part}</p>`;
      if (kind === "heading") {
        const level = this.level(row);
        const number = view.querySelector(".cms-section-number");
        const existing = view.querySelector("h1, h2, h3, h4, h5, h6");
        const heading = document.createElement(`h${Math.min(6, Math.max(1, level))}`);
        if (existing && existing.id) heading.id = existing.id;
        if (number) {
          heading.append(number.cloneNode(true));
          heading.append(document.createTextNode(" "));
        }
        heading.insertAdjacentHTML("beforeend", paragraphs.join(" "));
        view.replaceChildren(heading);
      } else if (kind === "quote") {
        // Keep the attribution footer the server rendered; only the prose is
        // replaced, in source order.
        const quote = view.querySelector("blockquote") || view;
        const footer = quote.querySelector("footer");
        quote.querySelectorAll("p").forEach((node) => node.remove());
        paragraphs.forEach((part) => {
          const paragraph = document.createElement("p");
          paragraph.innerHTML = part;
          quote.insertBefore(paragraph, footer || null);
        });
      } else {
        view.innerHTML = paragraphs.map(body).join("") || "<p><br></p>";
      }
      this.typeset(view);
    }

    renderCode(view, source) {
      const code = view.querySelector("pre code") || view.querySelector("code");
      if (code) code.textContent = source;
    }

    renderLatex(row, view, source) {
      const span = view.querySelector(".cms-math");
      if (!span) return;
      const display = Boolean(row.querySelector('[name="block_display"]')?.value);
      span.dataset.latex = source.trim();
      span.classList.toggle("cms-math-display", display);
      span.textContent = "";
      this.typeset(view);
    }

    renderMarkdown(row, view, source) {
      const blocks = (source || "").split(/\n{2,}/).map((part) => part.trim()).filter(Boolean);
      const html = blocks.map((part) => {
        const heading = part.match(/^(#{1,6})\s+(.*)$/);
        if (heading) {
          const level = Math.min(6, heading[1].length + 1);
          return `<h${level}>${InlineMarkup.toHtml(heading[2])}</h${level}>`;
        }
        if (part.split("\n").every((line) => /^[-*+]\s/.test(line.trim()))) {
          const items = part
            .split("\n")
            .map((line) => line.replace(/^[-*+]\s+/, ""))
            .map((line) => `<li>${InlineMarkup.toHtml(line)}</li>`)
            .join("");
          return `<ul>${items}</ul>`;
        }
        return `<p>${InlineMarkup.toHtml(part.replace(/\n/g, " "))}</p>`;
      });
      view.innerHTML = html.join("");
      this.typeset(view);
    }

    // KaTeX (with mhchem for \ce) replaces the server's fallback; an unsupported
    // formula keeps its MathML or escaped source instead of disappearing.
    typeset(container) {
      typesetMath(container);
    }

    // A rendered formula is edited as `$...$` in the source; clicking it puts
    // the caret on that exact span, so the panel and the view stay in step.
    focusMath(row, span) {
      const source = this.sourceField(row);
      if (!source) return;
      if (!row.classList.contains("is-editing")) this.begin(row);
      const latex = span.dataset.latex || "";
      const needle = `$${latex}$`;
      const at = source.value.indexOf(needle);
      source.focus();
      if (at >= 0) source.setSelectionRange(at, at + needle.length);
    }

    // Insertions are text edits at the caret: the source is what the author
    // writes, and the projection follows. A selection becomes the formula body.
    insertMath(row) {
      this.insertAround(row, "$", "$", "x");
    }

    wrapSelection(row, kind) {
      const markers = { bold: "**", italic: "*", code: "`" };
      const marker = markers[kind];
      if (!marker) return;
      this.insertAround(row, marker, marker, kind === "code" ? "code" : "text");
    }

    insertAround(row, opening, closing, placeholder) {
      if (!row || row.dataset.editMode !== "inline") return;
      const source = this.sourceField(row);
      if (!source) return;
      if (!row.classList.contains("is-editing")) this.begin(row);
      const start = source.selectionStart ?? source.value.length;
      const end = source.selectionEnd ?? start;
      let body = source.value.slice(start, end);
      // Re-applying the same marker over its own body removes it, so the same
      // button formats and clears, exactly like a word processor.
      const before = source.value.slice(Math.max(0, start - opening.length), start);
      const after = source.value.slice(end, end + closing.length);
      if (before === opening && after === closing) {
        source.value =
          source.value.slice(0, start - opening.length) +
          body +
          source.value.slice(end + closing.length);
        source.focus();
        source.setSelectionRange(start - opening.length, start - opening.length + body.length);
      } else {
        if (!body) body = placeholder;
        source.value =
          source.value.slice(0, start) + opening + body + closing + source.value.slice(end);
        source.focus();
        source.setSelectionRange(start + opening.length, start + opening.length + body.length);
      }
      source.dispatchEvent(new Event("input", { bubbles: true }));
    }

    // The AST is derived from the source, never read back from the DOM.
    sync(row) {
      if (!row || row.dataset.editMode !== "inline") return;
      if (row.dataset.sourceDirty !== "true") return;
      const source = this.sourceField(row);
      if (!source) return;
      const nodes = InlineMarkup.toAst(source.value);
      const content = this.contentField(row);
      const text = this.textField(row);
      if (content) content.value = nodes.length ? JSON.stringify(nodes) : "";
      if (text) text.value = InlineMarkup.plain(nodes);
    }

    syncAll() {
      this.rows().forEach((row) => {
        if (row.dataset.editMode === "inline") this.sync(row);
      });
    }

    markDirty(row) {
      if (row) row.dataset.sourceDirty = "true";
    }

    forget() {
      this.editing = null;
      this.rows().forEach((row) => {
        row.classList.remove("is-editing");
        row.draggable = true;
      });
    }

    changed() {
      this.list.dispatchEvent(new CustomEvent("cms-canvas-change", { bubbles: true }));
    }

    openPalette(position) {
      const section = form.querySelector("[data-block-palette]");
      const select = form.querySelector('select[name="insert_position"]');
      const details = form.querySelector("[data-palette-fallback]");
      if (position !== undefined) {
        this.pendingPosition = position;
        const option =
          select && [...select.options].some((item) => item.value === String(position));
        if (select && option) select.value = String(position);
      }
      if (details) details.open = true;
      if (section) section.scrollIntoView({ block: "nearest", behavior: "smooth" });
      const type = form.querySelector('select[name="new_type"]');
      if (type) type.focus();
    }
  }

  const canvas = new CanvasEditor(list);
  enhanceProjections();
  syncCanvas = () => canvas.syncAll();
  forgetCanvas = () => canvas.forget();

  list.addEventListener("cms-canvas-change", () => {
    history.commit();
    updateHistoryButtons();
    scheduleAutosave();
  });

  // A click on a block's rendered view opens it for editing; the toolbar and
  // the typed controls keep their own behaviour.
  list.addEventListener("click", (event) => {
    if (event.target.closest("a, button, input, select, textarea, label")) return;
    const row = rowOf(event.target);
    if (row) canvas.begin(row);
  });

  list.addEventListener("click", (event) => {
    const button = event.target.closest("[data-insert-open]");
    if (!button) return;
    const item = button.closest("[data-inserter]");
    const position = item
      ? canvas
          .rows()
          .filter((row) => row.compareDocumentPosition(item) & Node.DOCUMENT_POSITION_FOLLOWING)
          .length
      : canvas.rows().length;
    canvas.openPalette(position);
  });

  list.addEventListener("click", (event) => {
    const button = event.target.closest("[data-block-insert-math]");
    if (!button) return;
    event.preventDefault();
    const row = rowOf(button);
    if (!row) return;
    canvas.insertMath(row);
  });

  // Any control inside a block's panel writes a document field; the payload is
  // saved (and its projection refreshed) even for controls without a handler
  // of their own -- a style role, a caption, a media id.
  const panelEdited = (event) => {
    if (!event.target.closest("[data-block-edit]")) return;
    scheduleAutosave();
  };
  list.addEventListener("input", panelEdited);
  list.addEventListener("change", panelEdited);

  list.addEventListener("click", (event) => {
    const math = event.target.closest(".cms-math");
    if (!math) return;
    const row = rowOf(math);
    if (!row || row.dataset.editMode !== "inline") return;
    event.preventDefault();
    event.stopPropagation();
    canvas.focusMath(row, math);
  });

  // Typing in the source panel is the one content edit: it rewrites the AST
  // and re-derives the projection, so the view above follows every keystroke.
  list.addEventListener("input", (event) => {
    const source = event.target.closest("[data-block-source]");
    if (!source) return;
    const row = rowOf(source);
    if (!row) return;
    // Only a touched row is rewritten: the stored AST of a block the author
    // never opened must survive an autosave byte for byte.
    row.dataset.sourceDirty = "true";
    canvas.sync(row);
    canvas.renderPreview(row);
    canvas.changed();
  });

  list.addEventListener("click", (event) => {
    const done = event.target.closest("[data-block-done]");
    if (!done) return;
    const row = rowOf(done);
    if (!row) return;
    if (canvas.finish(row)) canvas.changed();
    canvas.focusView(row);
  });

  list.addEventListener("focusin", (event) => {
    const row = rowOf(event.target);
    if (!row) return;
    if (event.target.matches("[data-block-view]") && row.dataset.editMode === "inline") {
      if (canvas.isFocusing(row)) return;
      canvas.begin(row);
    }
  });

  list.addEventListener("keydown", (event) => {
    const row = rowOf(event.target);
    if (!row) return;
    if (event.key === "Escape") {
      event.preventDefault();
      if (canvas.finish(row)) canvas.changed();
      canvas.focusView(row);
      return;
    }
    if (event.key === "Enter" && event.target === canvas.view(row)) {
      event.preventDefault();
      canvas.begin(row);
      return;
    }
    // Ctrl/Cmd+B, I and U act on the source selection, so formatting is
    // reachable without leaving the keyboard.
    if ((event.ctrlKey || event.metaKey) && !event.altKey) {
      const kind = { b: "bold", i: "italic", u: "code" }[event.key.toLowerCase()];
      const source = event.target.closest("[data-block-source]");
      if (kind && source) {
        event.preventDefault();
        canvas.wrapSelection(row, kind);
      }
    }
  });

  list.addEventListener("focusout", (event) => {
    const row = rowOf(event.target);
    if (!row) return;
    const next = event.relatedTarget;
    if (next && row.contains(next)) return;
    window.setTimeout(() => {
      if (row.contains(document.activeElement)) return;
      if (canvas.finish(row)) canvas.changed();
    }, 0);
  });

  // A click anywhere else (the rail, the title, another block) dismisses the
  // floating editor; the capture phase sees it before the target reacts.
  document.addEventListener(
    "pointerdown",
    (event) => canvas.dismissOutside(event.target),
    true
  );

  form.addEventListener("submit", (event) => {
    canvas.syncAll();
    // A row-scoped operation (move, duplicate, remove, done) locks its own
    // block while the request runs; the pageshow handler releases leftovers.
    const row = event.submitter ? rowOf(event.submitter) : null;
    if (row) busy.lock(row, busyMessage(messages.busyBlock, row));
  });

  // --- busy regions --------------------------------------------------------
  // A write in flight locks only its target block: data-busy/aria-busy on the
  // row, inert on the editable region, a decorative overlay, and one polite
  // status line. Every lock has a lease and is also released on page show /
  // hide, so a block can never stay locked forever.
  class BusyRegions {
    constructor(status, leaseMs = 60000) {
      this.status = status;
      this.leaseMs = leaseMs;
      this.locks = new Map();
    }

    lock(row, message) {
      if (!row) return;
      const id = row.dataset.blockId || "";
      if (!id || this.locks.has(id)) return;
      row.setAttribute("data-busy", "true");
      row.setAttribute("aria-busy", "true");
      row.querySelectorAll("[data-block-edit], [data-block-view]").forEach((region) => {
        region.setAttribute("inert", "");
      });
      const overlay = row.querySelector("[data-busy-overlay]");
      if (overlay) overlay.hidden = false;
      const timer = window.setTimeout(() => this.release(id), this.leaseMs);
      this.locks.set(id, { row, timer });
      this.announce(message);
    }

    release(id) {
      const lock = this.locks.get(id);
      if (!lock) return;
      window.clearTimeout(lock.timer);
      lock.row.removeAttribute("data-busy");
      lock.row.removeAttribute("aria-busy");
      lock.row.querySelectorAll("[data-block-edit], [data-block-view]").forEach((region) => {
        region.removeAttribute("inert");
      });
      const overlay = lock.row.querySelector("[data-busy-overlay]");
      if (overlay) overlay.hidden = true;
      this.locks.delete(id);
      if (!this.locks.size) this.announce("");
    }

    releaseAll() {
      [...this.locks.keys()].forEach((id) => this.release(id));
    }

    announce(message) {
      if (this.status) this.status.textContent = message || "";
    }
  }

  const busy = new BusyRegions(document.querySelector("[data-busy-status]"));
  const busyMessage = (template, row) =>
    fill(template, { number: canvas.rows().indexOf(row) + 1 });
  window.addEventListener("pageshow", () => busy.releaseAll());
  window.addEventListener("pagehide", () => busy.releaseAll());

  // A copilot turn locks the blocks it carries: the composer's chips and the
  // @mentions in the message are exactly the references the server resolves.
  const assistForm = document.querySelector("#copilot-form");
  if (assistForm) {
    assistForm.addEventListener("submit", () => {
      const ids = new Set(
        [...assistForm.querySelectorAll("[data-reference]")].map((chip) => chip.dataset.reference)
      );
      const text = assistForm.querySelector('[name="message"]');
      const mentions = text ? text.value.match(/@([A-Za-z0-9][A-Za-z0-9._-]*)/g) || [] : [];
      mentions.forEach((mention) => ids.add(mention.slice(1)));
      ids.forEach((id) => {
        const row = document.getElementById(`block-${id}`);
        if (row) busy.lock(row, busyMessage(messages.busyBlock, row));
      });
      if (!ids.size) busy.announce(messages.busySaving);
    });
    // The streamed turn ends (answer, failure or stop) or the connection gives
    // up: the locks were a request-time guess and must not outlive the turn.
    assistForm.addEventListener("cms-assist-finished", () => busy.releaseAll());
  }

  // The topbar writes (save, publish, unpublish) target the whole document and
  // navigate away: they announce the state on the polite line instead of
  // locking one block that is not the only thing being written.
  document.querySelectorAll(".editor-topbar__form").forEach((topbarForm) => {
    topbarForm.addEventListener("submit", () => busy.announce(messages.busySaving));
  });

  // --- quick toolbar: a per-type strip bound to the row's own fields ------
  // The strip never introduces new form names: it mirrors the value the block
  // already submits, so the write path stays exactly as it was. Delegation
  // keeps it working after undo/redo rewrites the list and for inserted rows.
  const mirrorField = (row, name, value) => {
    const field = row.querySelector(`[name="${name}"]`);
    if (!field) return;
    // Alignment lives on the block's styled wrapper (the element the stylesheet
    // reads), not on the outer canvas view: writing the view's own text-align
    // is invisible while the wrapper still carries its attribute.
    if (name === "block_style_align") {
      const view = row.querySelector("[data-block-view]");
      const styled = view ? view.querySelector(".cms-block--styled") : null;
      if (styled) {
        if (value) styled.setAttribute("data-style-align", value);
        else styled.removeAttribute("data-style-align");
      } else if (view) {
        view.style.textAlign = value || "";
      }
    }
    if (field.value === value) return;
    field.value = value;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
    // The projection reads the field, so it is rebuilt only after the value
    // it reads has been written.
    if (name === "block_level" || name === "block_display") canvas.renderPreview(row);
    canvas.changed();
  };

  list.addEventListener("change", (event) => {
    const control = event.target.closest("[data-cms-quick]");
    if (!control) return;
    const row = rowOf(control);
    if (!row) return;
    // A table's format describes the text, so switching it rewrites the source
    // with the same cells in the same columns.
    if (control.dataset.cmsQuick === "block_table_format") {
      const field = row.querySelector('[name="block_table_format"]');
      const source = row.querySelector('[name="block_table_source"]');
      if (field && source && control.value !== field.value) {
        source.value = TableText.convert(source.value, field.value || "csv", control.value);
        source.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }
    mirrorField(row, control.dataset.cmsQuick, control.value);
  });

  list.addEventListener("input", (event) => {
    const control = event.target.closest("[data-cms-quick]");
    if (!control || control.tagName !== "INPUT" || control.dataset.cmsQuickValue) return;
    const row = rowOf(control);
    if (!row) return;
    mirrorField(row, control.dataset.cmsQuick, control.value);
  });

  // The ribbon's icon toggles (alignment, formula layout, list style) mirror
  // the row's submitted field and keep one command pressed.
  list.addEventListener("click", (event) => {
    const segment = event.target.closest("[data-cms-quick-value]");
    if (!segment) return;
    const row = rowOf(segment);
    if (!row) return;
    event.preventDefault();
    const name = segment.dataset.cmsQuickValue;
    // A one-button group (the table's header row) toggles: pressing it again
    // clears the value, the same field the form already submits.
    const toggle = segment.dataset.cmsToggle === "1";
    const value = toggle && segment.getAttribute("aria-pressed") === "true" ? "" : segment.dataset.value;
    row.querySelectorAll(`[data-cms-quick-value="${name}"]`).forEach((button) => {
      const pressed = toggle ? value !== "" : button === segment;
      button.setAttribute("aria-pressed", String(pressed));
    });
    mirrorField(row, name, value);
  });

  // The ribbon's dialog launcher opens the advanced fields as a sibling band
  // under the source, so a tall field is never part of the command row.
  list.addEventListener("click", (event) => {
    const toggle = event.target.closest("[data-block-settings-toggle]");
    if (!toggle) return;
    const row = rowOf(toggle);
    const settings = row ? row.querySelector("[data-block-settings]") : null;
    if (!settings) return;
    event.preventDefault();
    const open = settings.dataset.open !== "true";
    settings.dataset.open = String(open);
    toggle.setAttribute("aria-expanded", String(open));
  });

  const quickActions = {
    "inline-math": (row) => canvas.insertMath(row),
    "inline-bold": (row) => canvas.wrapSelection(row, "bold"),
    "inline-italic": (row) => canvas.wrapSelection(row, "italic"),
    "inline-code": (row) => canvas.wrapSelection(row, "code"),
  };

  list.addEventListener("click", (event) => {
    const button = event.target.closest("[data-cms-quick-action]");
    if (!button) return;
    const row = rowOf(button);
    const run = quickActions[button.dataset.cmsQuickAction];
    if (!row || !run) return;
    event.preventDefault();
    if (!row.classList.contains("is-editing")) canvas.begin(row);
    run(row);
  });

  // --- read aloud ----------------------------------------------------------
  // The server hands out the deterministic plan (one segment per block, with
  // the article's display numbers); the browser speaks it with its own engine
  // and highlights the block being read, so every rendition follows the same
  // segmentation a future server-side voice would use.
  class Narration {
    constructor(button) {
      this.button = button;
      this.speaking = false;
    }

    rows() {
      return [...list.querySelectorAll("[data-block-row]")];
    }

    highlight(id) {
      this.rows().forEach((row) => row.classList.remove("is-narrating"));
      const row = list.querySelector(`[data-block-row][data-block-id="${id}"]`);
      if (!row) return;
      row.classList.add("is-narrating");
      row.scrollIntoView({ block: "center", behavior: "smooth" });
    }

    clear() {
      this.rows().forEach((row) => row.classList.remove("is-narrating"));
    }

    stop() {
      if ("speechSynthesis" in window) window.speechSynthesis.cancel();
      this.speaking = false;
      this.button.setAttribute("aria-pressed", "false");
      this.clear();
    }

    unsupported() {
      this.button.disabled = true;
      this.button.setAttribute("aria-pressed", "false");
      this.button.textContent = this.button.dataset.msgNarrationUnsupported || "?";
    }

    async start() {
      if (!("speechSynthesis" in window) || typeof SpeechSynthesisUtterance === "undefined") {
        this.unsupported();
        return;
      }
      const response = await fetch(this.button.dataset.narrationStart, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      });
      if (!response.ok) return;
      const view = await response.json();
      const segments = (view && view.plan && view.plan.segments) || [];
      if (!segments.length) return;
      this.speaking = true;
      this.button.setAttribute("aria-pressed", "true");
      const language = view.language || document.documentElement.lang || "en";
      const queue = [...segments];
      const next = () => {
        const segment = queue.shift();
        if (!segment) {
          this.stop();
          return;
        }
        this.highlight(segment.block_id);
        const utterance = new SpeechSynthesisUtterance(segment.text);
        utterance.lang = language;
        utterance.onend = next;
        utterance.onerror = next;
        window.speechSynthesis.speak(utterance);
      };
      next();
    }

    toggle() {
      if (this.speaking) this.stop();
      else void this.start();
    }
  }

  const narrationButton = document.querySelector("[data-narration-start]");
  if (narrationButton) {
    const narration = new Narration(narrationButton);
    narrationButton.addEventListener("click", () => narration.toggle());
    // A pointer on any other block stops the reading: the author is working on
    // something else, and a voice over it would only fight the edit.
    list.addEventListener("pointerdown", () => {
      if (narration.speaking) narration.stop();
    });
  }

  // --- autosave (working copy only, debounced) -----------------------------
  let timer = null;
  // A conflict stops further autosaves: retrying with the stale revision would
  // only produce more 409s, and absorbing the server's revision would silently
  // overwrite the working copy the local edits were made against.
  let conflicted = false;
  let saving = false;
  let pendingSave = false;
  let readOnly = false;
  const saveWaiters = [];
  const settleWaiters = () => {
    saveWaiters.splice(0).forEach((resolve) => resolve());
  };
  const scheduleAutosave = () => {
    if (conflicted || readOnly) return;
    clearTimeout(timer);
    timer = setTimeout(requestAutosave, 1500);
  };

  // Two saves must never overlap: the second would carry the revision the
  // first is about to replace, so the server would refuse it with a 409 and the
  // editor would stop saving over a conflict it caused itself.
  const requestAutosave = async () => {
    if (saving) {
      pendingSave = true;
      return null;
    }
    saving = true;
    try {
      return await autosave();
    } finally {
      saving = false;
      settleWaiters();
      if (pendingSave && !conflicted) {
        pendingSave = false;
        scheduleAutosave();
      }
    }
  };

  // The save button asks for the screen, not for the last landed autosave: a
  // flush cancels the debounce, waits for the request in flight and then saves
  // once more, so the version carries every keystroke.
  const flushAutosave = async () => {
    clearTimeout(timer);
    pendingSave = false;
    if (saving) {
      await new Promise((resolve) => saveWaiters.push(resolve));
    }
    if (conflicted || readOnly) return null;
    saving = true;
    try {
      return await autosave();
    } finally {
      saving = false;
      settleWaiters();
    }
  };

  // The projection the server rendered after the save: swap each view whose
  // HTML changed, rebuild the outline (a heading's level renumbers it) and
  // store the new revision. This is why every control is WYSIWYG: the browser
  // never imitates a renderer, it shows the one the article itself uses.
  const renderOutline = (entries) => {
    if (!entries) return;
    const listNode = document.querySelector(".outline-list");
    if (!listNode) return;
    const current = listNode.querySelector('[aria-current="true"]');
    const currentId = current ? current.dataset.outlineTarget : "";
    listNode.replaceChildren(
      ...entries.map((entry) => {
        const level = Math.min(6, Math.max(1, Number(entry.level) || 2));
        const item = document.createElement("li");
        item.className = "outline-list__item outline-list__item--" + level;
        const link = document.createElement("a");
        link.className = "outline-link";
        link.href = "#block-" + entry.id;
        link.dataset.outlineTarget = entry.id;
        link.textContent = entry.text;
        if (entry.id === currentId) link.setAttribute("aria-current", "true");
        item.append(link);
        return item;
      })
    );
  };

  const applyViews = (reply) => {
    if (!reply) return;
    const views = reply.views || {};
    Object.keys(views).forEach((id) => {
      const row = document.querySelector('[data-block-row][data-block-id="' + CSS.escape(id) + '"]');
      const view = row ? row.querySelector("[data-block-view]") : null;
      if (view && view.innerHTML !== views[id]) view.innerHTML = views[id];
    });
    if (reply.reference_targets) {
      const targets = document.querySelector("[data-block-list]");
      if (targets) targets.dataset.inlineTargets = JSON.stringify(reply.reference_targets);
    }
    renderOutline(reply.outline);
    enhanceProjections();
    const revision = form.querySelector("[data-draft-revision]");
    const base = form.querySelector("[data-base-version]");
    if (revision && reply.draft_revision !== null && reply.draft_revision !== undefined) {
      revision.value = String(reply.draft_revision);
    }
    if (base && reply.base_version_id !== null && reply.base_version_id !== undefined) {
      base.value = reply.base_version_id;
    }
  };

  const absorbRevision = (text) => {
    const parsed = new DOMParser().parseFromString(text, "text/html");
    const revision = parsed.querySelector("[data-draft-revision]");
    const base = parsed.querySelector("[data-base-version]");
    const ownRevision = form.querySelector("[data-draft-revision]");
    const ownBase = form.querySelector("[data-base-version]");
    if (revision && ownRevision) ownRevision.value = revision.value;
    if (base && ownBase) ownBase.value = base.value;
  };

  // The recovery path of a conflict: the server revision, the local content
  // kept in a file or on the clipboard, and an explicit reload link.
  const conflictActions = document.querySelector("[data-conflict-actions]");
  const conflictRevision = document.querySelector("[data-conflict-revision]");
  const conflictCopy = document.querySelector("[data-conflict-copy]");
  const conflictDownload = document.querySelector("[data-conflict-download]");
  const conflictReload = document.querySelector("[data-conflict-reload]");

  const serverRevision = (text) => {
    const parsed = new DOMParser().parseFromString(text, "text/html");
    const field = parsed.querySelector("[data-draft-revision]");
    return field && field.value ? field.value : "";
  };

  const reportConflict = (text) => {
    conflicted = true;
    if (!conflictActions) return;
    conflictActions.hidden = false;
    const revision = serverRevision(text);
    if (conflictRevision && revision) {
      conflictRevision.textContent = (messages.conflictRevision || "").replace(
        "%(revision)s",
        revision
      );
    }
  };

  // Everything the canvas currently holds, as one restorable JSON document.
  const localSnapshot = () => {
    const field = (row, selector) => {
      const found = row.querySelector(selector);
      return found ? found.value : "";
    };
    const blocks = canvas.rows().map((row) => {
      const content = field(row, '[name="block_content"]');
      let parsed = null;
      if (content) {
        try {
          parsed = JSON.parse(content);
        } catch (error) {
          parsed = content;
        }
      }
      return {
        id: field(row, '[name="block_id"]'),
        type: row.dataset.blockType || "",
        text: field(row, '[name="block_text"]'),
        content: parsed,
      };
    });
    const revision = form.querySelector("[data-draft-revision]");
    return {
      document: form.dataset.documentId || "",
      title: title.value,
      draft_revision: revision ? revision.value : "",
      blocks,
    };
  };

  const localText = () => JSON.stringify(localSnapshot(), null, 2);

  if (conflictCopy) {
    conflictCopy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(localText());
        status.textContent = messages.conflictCopied;
      } catch (error) {
        status.textContent = messages.conflictCopyFailed;
      }
    });
  }

  if (conflictDownload) {
    conflictDownload.addEventListener("click", () => {
      const blob = new Blob([localText()], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `cms-local-blocks-${form.dataset.documentId || "document"}.json`;
      link.click();
      URL.revokeObjectURL(url);
    });
  }

  if (conflictReload) {
    conflictReload.addEventListener("click", (event) => {
      if (window.confirm(messages.conflictReloadConfirm || "")) return;
      event.preventDefault();
    });
  }

  async function autosave() {
    canvas.syncAll();
    status.textContent = messages.saving;
    const targets = canvas.rows().filter((row) => row.classList.contains("is-editing"));
    targets.forEach((row) => busy.lock(row, busyMessage(messages.busyBlock, row)));
    if (!targets.length) busy.announce(messages.busySaving);
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        credentials: "same-origin",
        redirect: "follow",
        headers: { "X-CMS-Views": "1" },
      });
      const text = await response.text();
      if (response.ok) {
        status.textContent = messages.saved;
        if (conflict) conflict.hidden = true;
        if (conflictActions) conflictActions.hidden = true;
        const type = response.headers.get("content-type") || "";
        if (type.includes("application/json")) {
          const reply = JSON.parse(text);
          applyViews(reply);
          return reply;
        }
        absorbRevision(text);
        return null;
      } else if (response.status === 409) {
        // Keep the local edits: the server's working copy is never pasted
        // over the canvas, and the stale revision is not absorbed.
        status.textContent = messages.conflict;
        if (conflict) {
          conflict.hidden = false;
          conflict.textContent = [messages.conflict, messages.conflictHelp]
            .filter(Boolean)
            .join(" ");
        }
        reportConflict(text);
        return null;
      } else {
        status.textContent = messages.refused.replace("%(status)s", String(response.status));
        return null;
      }
    } catch (error) {
      status.textContent = messages.failed;
      return null;
    } finally {
      // Completion or failure releases the lock immediately; the lease only
      // covers a request that never settles.
      targets.forEach((row) => busy.release(row.dataset.blockId));
      if (!targets.length) busy.announce("");
    }
  }

  // --- explicit save: flush the screen, then commit ------------------------
  const saveForm = document.querySelector('form[action$="/save"]');
  if (saveForm) {
    saveForm.addEventListener("submit", async (event) => {
      if (!messages.sessionStateUrl) return;
      event.preventDefault();
      if (readOnly) {
        status.textContent = messages.sessionStale;
        return;
      }
      status.textContent = messages.saving;
      const reply = await flushAutosave();
      if (!reply) {
        if (!conflicted) status.textContent = messages.sessionFlush;
        return;
      }
      const draftField = saveForm.querySelector("[data-expected-draft-revision]");
      if (draftField && reply.draft_revision !== null && reply.draft_revision !== undefined) {
        draftField.value = String(reply.draft_revision);
      }
      saveForm.submit();
    });
  }

  // --- session holder check -------------------------------------------------
  // The holder secret lives in an HttpOnly cookie, so the page cannot prove
  // ownership itself; this endpoint says whether the session is still open and
  // still this browser's. A takeover disables writing and points back to the
  // picker, where the current copy can be loaded.
  const sessionBanner = document.querySelector("[data-session-banner]");
  const sessionField = form.querySelector("[data-session-id]");
  const showSessionNotice = (text, reload) => {
    if (!sessionBanner) return;
    sessionBanner.replaceChildren(document.createTextNode(text || ""));
    if (reload && messages.sessionReload) {
      const link = document.createElement("a");
      link.href = window.location.pathname;
      link.textContent = messages.sessionReload;
      sessionBanner.append(document.createTextNode(" "), link);
    }
    sessionBanner.hidden = false;
  };
  const disableEditing = () => {
    readOnly = true;
    if (!saveForm) return;
    saveForm.querySelectorAll('button[type="submit"]').forEach((button) => {
      button.disabled = true;
    });
  };
  const checkSession = async () => {
    if (!messages.sessionStateUrl || !sessionField) return;
    try {
      const response = await fetch(
        messages.sessionStateUrl + "?session=" + encodeURIComponent(sessionField.value),
        { credentials: "same-origin", headers: { Accept: "application/json" } }
      );
      if (!response.ok) return;
      const state = await response.json();
      if (state.status !== "open") {
        disableEditing();
        showSessionNotice(messages.sessionStale || "", true);
        return;
      }
      if (!state.is_holder) {
        disableEditing();
        showSessionNotice(
          fill(messages.sessionSuperseded, {
            client: state.client_description || state.holder_label || "",
            when: state.last_seen_at || "",
          }),
          true
        );
      }
    } catch (error) {
      // Offline: the autosave path still refuses a write it cannot make.
    }
  };
  if (messages.sessionStateUrl && sessionField) {
    window.addEventListener("focus", () => void checkSession());
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) void checkSession();
    });
  }

  // --- drag and drop -------------------------------------------------------
  let dragged = null;
  let draggedSubtree = [];
  // A container drags its whole subtree: the children rows follow their
  // parent in the flat list, so they must move with it to stay in order.
  const subtreeOf = (item) => {
    const rows = canvas.rows();
    const depth = Number(item.dataset.blockDepth || 0);
    const subtree = [];
    for (const row of rows.slice(rows.indexOf(item) + 1)) {
      if (Number(row.dataset.blockDepth || 0) <= depth) break;
      subtree.push(row);
    }
    return subtree;
  };
  list.addEventListener("dragstart", (event) => {
    const item = rowOf(event.target);
    if (!item) return;
    dragged = item;
    draggedSubtree = subtreeOf(item);
    item.classList.add("cms-dragging");
    if (event.dataTransfer) {
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", item.dataset.blockId || "");
    }
  });
  list.addEventListener("dragover", (event) => {
    if (!dragged) return;
    event.preventDefault();
    const over = rowOf(event.target);
    if (!over || over === dragged) return;
    // Reordering stays inside one container: dragging a child out of its
    // parent would leave the block_parent field disagreeing with the DOM.
    if ((over.dataset.blockParent || "") !== (dragged.dataset.blockParent || "")) return;
    const box = over.getBoundingClientRect();
    const after = event.clientY > box.top + box.height / 2;
    over.parentNode.insertBefore(dragged, after ? over.nextSibling : over);
    let anchor = dragged;
    draggedSubtree.forEach((row) => {
      anchor.after(row);
      anchor = row;
    });
  });
  list.addEventListener("dragend", () => {
    if (!dragged) return;
    dragged.classList.remove("cms-dragging");
    dragged = null;
    draggedSubtree = [];
    canvas.relabelAll();
    history.commit();
    updateHistoryButtons();
    scheduleAutosave();
  });

  // --- palette insertion ---------------------------------------------------
  const newType = form.querySelector('select[name="new_type"]');
  const insertPosition = () => {
    if (canvas.pendingPosition !== null) return canvas.pendingPosition;
    const select = form.querySelector('select[name="insert_position"]');
    const value = select ? Number.parseInt(select.value, 10) : Number.NaN;
    return Number.isNaN(value) ? canvas.rows().length : value;
  };
  const randomId = () => {
    const source =
      window.crypto && window.crypto.randomUUID
        ? window.crypto.randomUUID().replaceAll("-", "")
        : Math.random().toString(16).slice(2).padEnd(12, "0");
    return `b${source.slice(0, 12)}`;
  };
  const assignId = (item) => {
    const id = randomId();
    item.dataset.blockId = id;
    const field = item.querySelector('input[name="block_id"]');
    if (field) field.value = id;
    item.querySelectorAll('button[name="operation"]').forEach((button) => {
      const operation = button.value.split(":")[0];
      button.value = `${operation}:${id}`;
    });
    const label = item.querySelector("[data-block-label]");
    if (label) label.textContent = id;
    const edit = item.querySelector("[data-block-edit]");
    if (edit) edit.id = `block-edit-${id}`;
  };
  // A new row joins the parent of the row it is inserted before: inserting
  // after a child keeps the new block inside the same container.
  const place = (item, parentId, depth) => {
    item.dataset.blockParent = parentId;
    item.dataset.blockDepth = String(depth);
    const field = item.querySelector('input[name="block_parent"]');
    if (field) field.value = parentId;
  };
  form.querySelectorAll("[data-insert-type]").forEach((button) => {
    button.addEventListener("click", () => {
      const kind = button.dataset.insertType;
      const template = form.querySelector(`template[data-block-template="${kind}"]`);
      if (!template) return;
      const fragment = template.content.cloneNode(true);
      const item = fragment.querySelector("[data-block-row]");
      if (!item) return;
      const siblings = canvas.rows();
      const position = insertPosition();
      const before = siblings[position] || null;
      const parent = before ? before.dataset.blockParent || "" : "";
      const depth = before ? Number(before.dataset.blockDepth || 0) : 0;
      assignId(item);
      place(item, parent, depth);
      canvas.prepare(item);
      list.insertBefore(fragment, before);
      const inserter = document.createElement("li");
      inserter.className = "cms-block-inserter";
      inserter.dataset.inserter = "";
      inserter.setAttribute("role", "presentation");
      const opener = document.createElement("button");
      opener.type = "button";
      opener.className = "cms-inserter-button";
      opener.dataset.insertOpen = "";
      opener.textContent = "＋";
      inserter.append(opener);
      item.after(inserter);
      canvas.relabelAll();
      const view = canvas.view(item);
      if (item.dataset.editMode === "inline" && view) {
        view.textContent = "";
      }
      canvas.begin(item);
      canvas.pendingPosition = null;
      history.commit();
      updateHistoryButtons();
      scheduleAutosave();
    });
  });
  const fallback = form.querySelector("[data-palette-fallback]");
  if (fallback) fallback.open = false;

  // --- type-specific palette fields ----------------------------------------
  const syncNewFields = () => {
    const kind = newType ? newType.value : "";
    form.querySelectorAll("[data-new-field]").forEach((field) => {
      const kinds = (field.dataset.newField || "").split(/\s+/).filter(Boolean);
      field.hidden = !kinds.includes(kind);
    });
  };
  if (newType) {
    newType.addEventListener("change", syncNewFields);
    syncNewFields();
  }

  // --- input wiring --------------------------------------------------------
  let historyTimer = null;
  form.addEventListener("input", (event) => {
    if (!event.target.closest("li.cms-block, .cms-palette, .cms-field")) return;
    // A pending conflict keeps its message: further typing cannot be saved
    // until the user reloads (or keeps a copy and reloads).
    if (!conflicted) status.textContent = messages.dirty;
    clearTimeout(historyTimer);
    historyTimer = setTimeout(() => {
      history.commit();
      updateHistoryButtons();
    }, 400);
    scheduleAutosave();
  });
  form.addEventListener("change", (event) => {
    if (event.target.matches("select")) {
      history.commit();
      updateHistoryButtons();
      scheduleAutosave();
    }
  });

  const undo = () => {
    history.commit();
    if (!history.undo()) return;
    updateHistoryButtons();
    scheduleAutosave();
  };
  const redo = () => {
    if (!history.redo()) return;
    updateHistoryButtons();
    scheduleAutosave();
  };
  if (undoButton) undoButton.addEventListener("click", undo);
  if (redoButton) redoButton.addEventListener("click", redo);
  document.addEventListener("keydown", (event) => {
    if (!(event.ctrlKey || event.metaKey)) return;
    if (!form.contains(document.activeElement)) return;
    const active = document.activeElement;
    // Inside a text control the browser's own undo is finer grained.
    if (
      active &&
      (active.tagName === "TEXTAREA" ||
        active.tagName === "INPUT" ||
        active.tagName === "SELECT")
    ) {
      return;
    }
    const key = event.key.toLowerCase();
    if (key !== "z" && key !== "y") return;
    event.preventDefault();
    if (key === "y" || event.shiftKey) redo();
    else undo();
  });

  updateHistoryButtons();
})();

// The article shell's progressive enhancements. Without JavaScript every one
// of them has a server-rendered equivalent: outline links jump to anchors, the
// inspector is selected with ?block=, the tabs are ordinary links and @mentions
// typed into the composer are parsed by the server.
(() => {
  const shell = document.querySelector("[data-article-shell]");
  if (!shell) return;

  const rows = [...shell.querySelectorAll("[data-block-row][data-block-id]")];
  const composer = document.querySelector("#copilot-form");
  const input = composer ? composer.querySelector("[data-composer-input]") : null;
  const references = composer ? composer.querySelector("[data-reference-list]") : null;
  const removeLabel =
    (composer && composer.dataset.msgRemoveReference) || "Remove reference %(id)s";
  let selected =
    (shell.querySelector("[data-block-row].is-selected") || {}).dataset?.blockId ||
    (rows[0] ? rows[0].dataset.blockId : "");

  const select = (id, options = {}) => {
    if (!id) return;
    selected = id;
    rows.forEach((row) => row.classList.toggle("is-selected", row.dataset.blockId === id));
    shell.querySelectorAll("[data-inspector]").forEach((panel) => {
      panel.hidden = panel.dataset.inspector !== id;
    });
    shell.querySelectorAll("[data-outline-target]").forEach((link) => {
      link.setAttribute("aria-current", String(link.dataset.outlineTarget === id));
    });
    if (options.scroll) {
      const row = document.getElementById(`block-${id}`);
      if (row) row.scrollIntoView({ block: "start", behavior: "smooth" });
    }
  };

  // The canvas announces the block it opened, so the rail follows it.
  shell.addEventListener("cms-block-selected", (event) => {
    if (event.detail && event.detail.id) select(event.detail.id);
  });

  rows.forEach((row) => {
    row.addEventListener("click", (event) => {
      if (event.target.closest("a, button, input, select, textarea, label")) return;
      select(row.dataset.blockId);
    });
  });

  shell.querySelectorAll("[data-outline-target]").forEach((link) => {
    link.addEventListener("click", (event) => {
      event.preventDefault();
      select(link.dataset.outlineTarget, { scroll: true });
    });
  });

  const tabs = [...shell.querySelectorAll("[data-tab]")];
  const activate = (name, options = {}) => {
    tabs.forEach((tab) => {
      const active = tab.dataset.tab === name;
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
      const panel = document.getElementById(`panel-${tab.dataset.tab}`);
      if (panel) panel.hidden = !active;
    });
    if (options.push) window.history.replaceState(null, "", `#panel-${name}`);
  };
  tabs.forEach((tab) => {
    tab.addEventListener("click", (event) => {
      event.preventDefault();
      activate(tab.dataset.tab, { push: true });
    });
  });
  if (window.location.hash.startsWith("#panel-")) {
    activate(window.location.hash.slice(1), { push: false });
  }

  const addReference = (id) => {
    if (!references || !id) return;
    if (references.querySelector(`[data-reference="${id}"]`)) return;
    const chip = document.createElement("span");
    chip.className = "reference-chip";
    chip.dataset.reference = id;
    const title = document.createElement("span");
    title.className = "reference-chip__title mono";
    title.textContent = `@${id}`;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "reference-chip__remove";
    remove.setAttribute("aria-label", removeLabel.replace("%(id)s", id));
    remove.textContent = "×";
    remove.addEventListener("click", () => {
      chip.remove();
      references.hidden = references.children.length === 0;
    });
    const field = document.createElement("input");
    field.type = "hidden";
    field.name = "references";
    field.value = id;
    chip.append(title, field, remove);
    references.append(chip);
    references.hidden = false;
  };

  document.addEventListener("keydown", (event) => {
    if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== "j") return;
    event.preventDefault();
    if (!selected) return;
    addReference(selected);
    if (input) {
      const start = input.selectionStart ?? input.value.length;
      const end = input.selectionEnd ?? start;
      input.setRangeText(`@${selected} `, start, end, "end");
      input.focus();
    }
  });

  select(selected);
})();

// --- copilot turns: start, stream, render, stop ----------------------------
// The composer posts one turn and then follows its stored event stream over
// SSE. Model text becomes text nodes while it streams; only when the turn is
// over does a small Markdown renderer (DOM nodes, never innerHTML) and a code
// highlighter run over it. The stop button cancels the turn itself, not just
// the connection, and a dropped EventSource resumes from the last event id.
(() => {
  const composer = document.querySelector("#copilot-form");
  const log = document.querySelector(".chat-messages");
  if (!composer || !log || typeof window.EventSource !== "function") return;

  const status = document.querySelector("[data-assist-status]");
  const stop = composer.querySelector("[data-assist-stop]");
  const input = composer.querySelector("[data-composer-input]");
  const labels = composer.dataset;
  const reduceMotion =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  let source = null;
  let lastEventId = "";
  let active = null;
  let announceTimer = null;
  let pendingAnnouncement = "";
  let announcedAt = 0;

  // Polite announcements are throttled: streaming events arrive faster than a
  // screen reader could finish them, so only the newest text is spoken.
  const announce = (text) => {
    pendingAnnouncement = text || "";
    if (announceTimer) return;
    const wait = Math.max(0, 500 - (Date.now() - announcedAt));
    announceTimer = window.setTimeout(() => {
      announceTimer = null;
      announcedAt = Date.now();
      if (status) status.textContent = pendingAnnouncement;
      pendingAnnouncement = "";
    }, wait);
  };

  const element = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  };

  const message = (role, text) => {
    const item = element("li", `chat-message chat-message--${role}`);
    item.append(element("p", "chat-message__author small muted", text));
    log.append(item);
    return item;
  };

  const notice = (role, text) => {
    const item = element("li", `chat-message chat-message--${role}`, text);
    log.append(item);
    return item;
  };

  const startAssistant = () => {
    const item = element("li", "chat-message chat-message--assistant chat-message--streaming");
    item.setAttribute("aria-busy", "true");
    item.append(
      element("p", "chat-message__author small muted", labels.msgAssistCopilot || "Copilot")
    );
    const body = element("p", "chat-message__body");
    const tools = element("ul", "chat-tools");
    item.append(body, tools);
    log.append(item);
    return { item, body, tools, parts: new Map(), order: [], text: "", cancelUrl: null };
  };

  const appendText = (event) => {
    if (!active || !event.part || event.part.kind !== "text") return;
    if (!active.parts.has(event.part.id)) active.order.push(event.part.id);
    active.parts.set(event.part.id, event.part.text || "");
    active.text = active.order.map((id) => active.parts.get(id)).join("");
    active.body.textContent = active.text;
    announce(labels.msgAssistStreaming || "");
  };

  const toolChip = (event) => {
    if (!active) return;
    const id = event.call_id || "";
    let row = active.tools.querySelector(`[data-call="${id}"]`);
    if (!row) {
      row = element("li", "chat-tool");
      row.dataset.call = id;
      row.append(element("span", "chat-tool__name", (event.display && event.display.title) || id));
      active.tools.append(row);
    }
    row.dataset.state = event.state || "";
    const state = row.querySelector(".chat-tool__state") || element("span", "chat-tool__state");
    state.textContent = event.state || "";
    row.append(state);
  };

  const applyEvent = (event) => {
    switch (event.kind) {
      case "part.created":
      case "part.updated":
        appendText(event);
        break;
      case "tool.state":
        toolChip(event);
        break;
      case "suggestion.created":
        if (active) active.tools.append(element("li", "chat-tool", event.suggestion_id || ""));
        break;
      case "error": {
        const code = event.code || "copilot_failed";
        const text =
          {
            unknown_reference: labels.msgAssistUnknownReference,
            copilot_unavailable: labels.msgAssistUnavailable,
          }[code] ||
          labels.msgAssistFailed ||
          code;
        notice("error", text);
        break;      }
      default:
        break;
    }
  };

  // Inline Markdown: code spans, strong and emphasis -- always as text nodes.
  const inline = (parent, text) => {
    const pattern = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*)/g;
    let index = 0;
    let match;
    while ((match = pattern.exec(text)) !== null) {
      if (match.index > index) {
        parent.append(document.createTextNode(text.slice(index, match.index)));
      }
      const token = match[0];
      if (token.startsWith("`")) parent.append(element("code", "", token.slice(1, -1)));
      else if (token.startsWith("**")) parent.append(element("strong", "", token.slice(2, -2)));
      else parent.append(element("em", "", token.slice(1, -1)));
      index = match.index + token.length;
    }
    if (index < text.length) parent.append(document.createTextNode(text.slice(index)));
  };

  const KEYWORDS = {
    python: new Set(
      "and as assert async await break class continue def del elif else except False finally for from global if import in is lambda None nonlocal not or pass raise return True try while with yield".split(
        " "
      )
    ),
    javascript: new Set(
      "async await break case catch class const continue default delete do else export extends false finally for from function if import in instanceof let new null of return static super switch this throw true try typeof undefined var void while yield".split(
        " "
      )
    ),
    sql: new Set(
      "and as by case create delete desc distinct drop else end from group having in index insert into is join left limit not null on or order outer primary references right select set table then union update values when where".split(
        " "
      )
    ),
  };

  const highlight = (code, language, source) => {
    const keywords = KEYWORDS[(language || "").toLowerCase()];
    if (!keywords) {
      code.textContent = source;
      return;
    }
    const pattern = /("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|#.*$|\/\/.*$|\b\d+(?:\.\d+)?\b|\b[A-Za-z_]\w*\b)/gm;
    let index = 0;
    let match;
    while ((match = pattern.exec(source)) !== null) {
      if (match.index > index) code.append(document.createTextNode(source.slice(index, match.index)));
      const token = match[0];
      let kind = "";
      if (token.startsWith('"') || token.startsWith("'")) kind = "string";
      else if (token.startsWith("#") || token.startsWith("//")) kind = "comment";
      else if (/^\d/.test(token)) kind = "number";
      else if (keywords.has(token)) kind = "keyword";
      if (kind) code.append(element("span", `tok tok--${kind}`, token));
      else code.append(document.createTextNode(token));
      index = match.index + token.length;
    }
    if (index < source.length) code.append(document.createTextNode(source.slice(index)));
  };

  const markdown = (target, text) => {
    target.textContent = "";
    let paragraph = [];
    let fence = null;
    const flush = () => {
      if (!paragraph.length) return;
      const node = element("p");
      inline(node, paragraph.join(" "));
      target.append(node);
      paragraph = [];
    };
    for (const line of text.split(/\r?\n/)) {
      if (line.startsWith("```")) {
        if (fence === null) {
          flush();
          fence = { language: line.slice(3).trim(), lines: [] };
        } else {
          const pre = element("pre", "assist-code");
          const code = element("code", fence.language ? `language-${fence.language}` : "");
          highlight(code, fence.language, fence.lines.join("\n"));
          pre.append(code);
          target.append(pre);
          fence = null;
        }
        continue;
      }
      if (fence !== null) fence.lines.push(line);
      else if (line.trim()) paragraph.push(line.trim());
      else flush();
    }
    if (fence !== null) {
      const pre = element("pre", "assist-code");
      const code = element("code");
      highlight(code, fence.language, fence.lines.join("\n"));
      pre.append(code);
      target.append(pre);
    }
    flush();
  };

  const finish = (state) => {
    if (!active) return;
    const current = active;
    active = null;
    current.item.classList.remove("chat-message--streaming");
    current.item.removeAttribute("aria-busy");
    if (stop) stop.hidden = true;
    if (source) {
      source.close();
      source = null;
    }
    if (state === "cancelled") {
      notice("notice", labels.msgAssistCancelled || "");
      announce(labels.msgAssistCancelled || "");
    } else if (state === "failed" || state === "interrupted") {
      announce(labels.msgAssistFailed || "");
    } else {
      announce(labels.msgAssistAnswered || "");
    }
    if (!reduceMotion) current.item.classList.add("chat-message--settled");
    markdown(current.body, current.text);
    composer.dispatchEvent(new CustomEvent("cms-assist-finished", { bubbles: true }));
  };

  const connect = (url) => {
    if (source) source.close();
    const address = lastEventId
      ? `${url}?last_event_id=${encodeURIComponent(lastEventId)}`
      : url;
    const created = new EventSource(address);
    source = created;
    created.onmessage = (incoming) => {
      if (!incoming.data) return;
      if (incoming.lastEventId) lastEventId = incoming.lastEventId;
      let event;
      try {
        event = JSON.parse(incoming.data);
      } catch (error) {
        return;
      }
      applyEvent(event);
    };
    created.addEventListener("done", (incoming) => {
      let state = "completed";
      try {
        state = JSON.parse(incoming.data).state || state;
      } catch (error) {
        state = "interrupted";
      }
      if (incoming.lastEventId) lastEventId = incoming.lastEventId;
      finish(state);
    });
    created.onerror = () => {
      if (!active) return;
      announce(labels.msgAssistReconnecting || "");
      // EventSource reconnects by itself while CONNECTING (sending its own
      // Last-Event-ID); only a CLOSED source has to be rebuilt here.
      if (created.readyState === EventSource.CLOSED) {
        const current = active;
        window.setTimeout(() => {
          if (active === current) connect(url);
        }, 1000);
      }
    };
  };

  const decode = (events) =>
    (events || []).forEach((event) => {
      try {
        applyEvent(typeof event === "string" ? JSON.parse(event) : event);
      } catch (error) {
        return;
      }
    });

  const submit = async () => {
    if (active) return;
    const text = input ? input.value.trim() : "";
    if (!text) return;
    lastEventId = "";
    message("user", labels.msgAssistUser || "");
    log.lastElementChild.append(element("p", "chat-message__body", text));
    active = startAssistant();
    announce(labels.msgAssistStreaming || "");
    try {
      const response = await fetch(composer.action, {
        method: "POST",
        body: new FormData(composer),
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      const type = response.headers.get("content-type") || "";
      if (!type.includes("application/json")) {
        window.location.reload();
        return;
      }
      const data = await response.json();
      if (active === null) return;
      active.cancelUrl = data.cancel_url;
      if (data.turn_id && data.events_url) {
        if (stop) stop.hidden = false;
        connect(data.events_url);
        return;
      }
      decode(data.events);
      const terminal =
        {
          answered: "completed",
          unavailable: "failed",
          unknown_reference: "failed",
          failed: "failed",
          cancelled: "cancelled",
        }[data.outcome] || "completed";
      finish(terminal);
    } catch (error) {
      if (active) finish("failed");
    }
  };

  composer.addEventListener("submit", (event) => {
    event.preventDefault();
    submit();
  });

  if (stop) {
    stop.addEventListener("click", async () => {
      if (!active || !active.cancelUrl) return;
      stop.disabled = true;
      const token = composer.querySelector('input[name="csrf_token"]');
      try {
        await fetch(active.cancelUrl, {
          method: "POST",
          headers: {
            "X-CSRF-Token": token ? token.value : "",
            Accept: "application/json",
          },
          credentials: "same-origin",
        });
      } finally {
        stop.disabled = false;
      }
    });
  }
})();
