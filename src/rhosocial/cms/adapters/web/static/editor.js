// src/rhosocial/cms/adapters/web/static/editor.js
// Progressive enhancement only: every operation below also exists as an
// ordinary form button, so the editor works without JavaScript.
//
// What this file adds:
//   * a client-side undo/redo history of this editing session (in memory, not
//     a version and never sent to the server);
//   * drag-and-drop reordering of block rows (the no-JS fallback is ↑ / ↓);
//   * palette buttons that insert a block template at the chosen position;
//   * debounced autosave of the working copy (never a version), with the
//     returned draft revision kept in sync so the next autosave is accepted.
(() => {
  const form = document.querySelector("form.cms-editor");
  if (!form) return;
  const list = form.querySelector("[data-block-list]");
  const status = document.querySelector("[data-autosave-status]");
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
    failed: form.dataset.msgFailed,
  };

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
      this.list.innerHTML = state.blocks;
      this.title.value = state.title;
    }
  }

  const history = new SessionHistory(list, title);
  const updateHistoryButtons = () => {
    if (undoButton) undoButton.disabled = history.past.length === 0;
    if (redoButton) redoButton.disabled = history.future.length === 0;
  };

  // --- autosave (working copy only, debounced) -----------------------------
  let timer = null;
  const scheduleAutosave = () => {
    clearTimeout(timer);
    timer = setTimeout(autosave, 1500);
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

  async function autosave() {
    status.textContent = messages.saving;
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        credentials: "same-origin",
        redirect: "follow",
      });
      const text = await response.text();
      if (response.ok) {
        status.textContent = messages.saved;
        absorbRevision(text);
      } else if (response.status === 409) {
        status.textContent = messages.conflict;
      } else {
        status.textContent = messages.refused.replace("%(status)s", String(response.status));
      }
    } catch (error) {
      status.textContent = messages.failed;
    }
  }

  // --- drag and drop -------------------------------------------------------
  let dragged = null;
  list.addEventListener("dragstart", (event) => {
    const item = event.target.closest("li.cms-block");
    if (!item) return;
    dragged = item;
    item.classList.add("cms-dragging");
    if (event.dataTransfer) {
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", item.dataset.blockId || "");
    }
  });
  list.addEventListener("dragover", (event) => {
    if (!dragged) return;
    event.preventDefault();
    const over = event.target.closest("li.cms-block");
    if (!over || over === dragged) return;
    const box = over.getBoundingClientRect();
    const after = event.clientY > box.top + box.height / 2;
    over.parentNode.insertBefore(dragged, after ? over.nextSibling : over);
  });
  list.addEventListener("dragend", () => {
    if (!dragged) return;
    dragged.classList.remove("cms-dragging");
    dragged = null;
    history.commit();
    updateHistoryButtons();
    scheduleAutosave();
  });

  // --- palette insertion ---------------------------------------------------
  const newType = form.querySelector('select[name="new_type"]');
  const insertPosition = () => {
    const select = form.querySelector('select[name="insert_position"]');
    const value = select ? Number.parseInt(select.value, 10) : Number.NaN;
    return Number.isNaN(value) ? list.children.length : value;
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
  };
  form.querySelectorAll("[data-insert-type]").forEach((button) => {
    button.addEventListener("click", () => {
      const kind = button.dataset.insertType;
      const template = form.querySelector(`template[data-block-template="${kind}"]`);
      if (!template) return;
      const fragment = template.content.cloneNode(true);
      const item = fragment.querySelector("li.cms-block");
      if (!item) return;
      assignId(item);
      const siblings = [...list.children];
      list.insertBefore(fragment, siblings[insertPosition()] || null);
      const field = item.querySelector("textarea");
      if (field) field.focus();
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
      field.hidden = field.dataset.newField !== kind;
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
    status.textContent = messages.dirty;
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
      (active.tagName === "TEXTAREA" || active.tagName === "INPUT" || active.tagName === "SELECT")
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
