// src/rhosocial/cms/adapters/web/static/mermaid-init.js
//
// Draw diagrams with the vendored Mermaid ES-module build, offline. Each
// diagram block carries its source in `data-mermaid-source` and a labelled
// source fallback underneath; this module replaces the fallback with the SVG
// in place, and leaves it untouched when rendering fails or scripts are off.
//
// The pass is exported because the editor replaces a block's view with the
// projection the server just rendered and calls it again over that subtree;
// containers already drawn are skipped, so re-running never doubles a diagram.

import mermaid from "./vendor/mermaid/mermaid.esm.min.js";

const SOURCE_ATTRIBUTE = "data-mermaid-source";
const RENDERED_CLASS = "cms-mermaid--rendered";
const FAILED_CLASS = "cms-mermaid--failed";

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

export async function renderDiagrams(root = document) {
  for (const container of root.querySelectorAll(`[${SOURCE_ATTRIBUTE}]`)) {
    if (container.classList.contains(RENDERED_CLASS) || container.dataset.mermaidPending === "1") {
      continue;
    }
    const source = container.getAttribute(SOURCE_ATTRIBUTE) || "";
    if (!source.trim()) {
      continue;
    }
    container.dataset.mermaidPending = "1";
    counter += 1;
    const id = `cms-mermaid-${counter}`;
    try {
      const rendered = await mermaid.render(id, source);
      // The SVG is inserted after the sanitised source, by our own module: the
      // server allowlist never admits SVG, so this is the only path an SVG can
      // take into the page.
      container.innerHTML = rendered.svg;
      container.classList.add(RENDERED_CLASS);
      container.classList.remove(FAILED_CLASS);
    } catch (error) {
      container.classList.add(FAILED_CLASS);
    } finally {
      delete container.dataset.mermaidPending;
    }
  }
}

void renderDiagrams();
