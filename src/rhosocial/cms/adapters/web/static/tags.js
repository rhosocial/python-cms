/* src/rhosocial/cms/adapters/web/static/tags.js
   Enhances the editor's tag textarea only. The form already works without
   JavaScript: this script fetches the bounded prefix suggestions from
   /tags/autocomplete and reports unknown names in the aria-live status line.
   It never submits anything itself, so there is still one source of truth. */

(function () {
  "use strict";

  const form = document.querySelector("[data-tag-form]");
  if (!form) return;
  const input = form.querySelector("[data-tag-input]");
  const status = form.querySelector("[data-tag-status]");
  const script = document.querySelector("script[data-tags-autocomplete]");
  const endpoint = script ? script.dataset.tagsAutocomplete : "";
  if (!input || !endpoint) return;

  const DEBOUNCE_MS = 250;

  const names = function () {
    return input.value
      .split(/[\n,]/)
      .map(function (value) { return value.trim(); })
      .filter(function (value) { return value.length > 0; });
  };

  const report = function (text) {
    if (status) status.textContent = text;
  };

  let timer = null;

  const suggest = function (query) {
    if (!query) {
      report("");
      return;
    }
    const address = endpoint + "?q=" + encodeURIComponent(query);
    fetch(address, { headers: { Accept: "application/json" }, credentials: "same-origin" })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (payload) {
        if (!payload || !payload.items) return;
        const known = names().map(function (value) { return value.toLowerCase(); });
        const suggestions = payload.items
          .filter(function (item) { return known.indexOf(item.name.toLowerCase()) === -1; })
          .slice(0, 10);
        report(suggestions.length ? suggestions.map(function (item) { return item.name; }).join(", ") : "");
      })
      .catch(function () { report(""); });
  };

  input.addEventListener("input", function () {
    if (timer) clearTimeout(timer);
    const query = names().pop() || "";
    timer = setTimeout(function () { suggest(query); }, DEBOUNCE_MS);
  });
})();
