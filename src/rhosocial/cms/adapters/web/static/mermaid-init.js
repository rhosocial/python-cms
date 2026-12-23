// src/rhosocial/cms/adapters/web/static/mermaid-init.js
//
// Draw diagrams with the vendored Mermaid ES-module build, offline. Each
// diagram block carries its source in `data-mermaid-source` and a labelled
// source fallback underneath; this module replaces the fallback with the SVG
// in place, and leaves it untouched when rendering fails or scripts are off.
//
// Only pages whose block view contains a diagram load this file; the script
// tag is emitted by the reading/preview templates when they find
// `data-mermaid-source`.

import mermaid from "./vendor/mermaid/mermaid.esm.min.js";

const SOURCE_ATTRIBUTE = "data-mermaid-source";

function preferredTheme() {
  const scheme = document.documentElement.dataset.scheme || "auto";
  if (scheme === "dark") {
    return "dark";
  }
  if (scheme === "light") {
    return "default";
  }
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  return media.matches ? "dark" : "default";
}

mermaid.initialize({
  startOnLoad: false,
  // Strict is Mermaid's own sanitiser: no HTML labels, no clickable links, no
  // directives that could reach outside the page.
  securityLevel: "strict",
  theme: preferredTheme(),
});

let counter = 0;

for (const container of document.querySelectorAll(`[${SOURCE_ATTRIBUTE}]`)) {
  const source = container.getAttribute(SOURCE_ATTRIBUTE) || "";
  if (!source.trim()) {
    continue;
  }
  counter += 1;
  const id = `cms-mermaid-${counter}`;
  try {
    const rendered = await mermaid.render(id, source);
    // The SVG is inserted after the sanitised source, by our own module: the
    // server allowlist never admits SVG, so this is the only path an SVG can
    // take into the page.
    container.innerHTML = rendered.svg;
    container.classList.add("cms-mermaid--rendered");
  } catch (error) {
    container.classList.add("cms-mermaid--failed");
  }
}
