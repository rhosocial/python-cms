// src/rhosocial/cms/adapters/web/static/editor.js
// Progressive enhancement only: the editor form works without JavaScript.
// This debounces the autosave POST (the working copy, never a version) and
// reports its outcome in place instead of navigating away.
(() => {
  const form = document.querySelector("form.cms-editor");
  const status = document.querySelector("[data-autosave-status]");
  const field = 'textarea[name="block_text"], input[name="title"]';
  if (!form || !status) return;

  const messages = {
    dirty: form.dataset.msgDirty,
    saving: form.dataset.msgSaving,
    saved: form.dataset.msgSaved,
    refused: form.dataset.msgRefused,
    failed: form.dataset.msgFailed,
  };
  let timer = null;

  async function autosave() {
    status.textContent = messages.saving;
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        credentials: "same-origin",
        redirect: "follow",
      });
      status.textContent = response.ok
        ? messages.saved
        : messages.refused.replace("%(status)s", String(response.status));
    } catch (error) {
      status.textContent = messages.failed;
    }
  }

  form.addEventListener("input", (event) => {
    if (!event.target.matches(field)) return;
    status.textContent = messages.dirty;
    clearTimeout(timer);
    timer = setTimeout(autosave, 1500);
  });
})();
