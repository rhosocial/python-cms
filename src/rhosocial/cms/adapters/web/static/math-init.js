// src/rhosocial/cms/adapters/web/static/math-init.js
//
// Typeset formulas with the vendored KaTeX build. The server renders MathML
// for every formula it can convert, so this module is an enhancement and never
// the source of truth. The authored source travels in `data-latex` on both the
// converted span and the `cms-math--source` fallback a formula outside the
// server subset leaves behind, so KaTeX gets the same chance either way; when
// KaTeX itself refuses, the server output (MathML or the escaped source) stays.
//
// The pass is exported because the editor replaces a block's view with the
// projection the server just rendered; it calls this again over that subtree,
// so a control's result is typeset instead of left as a bare fallback.
//
// Only pages whose block view contains a formula load this file; the script tag
// is emitted by the reading/preview templates when they find `data-latex`, and
// the editor imports it on demand.

import katex from "./vendor/katex/katex.js";
// The mhchem extension registers `\ce` and `\pu` on the same KaTeX instance.
// It ships with the package (offline) and is imported here so every page that
// typesets a formula can also typeset a chemical reaction or formula.
import "./vendor/katex/mhchem.js";

const SOURCE_ATTRIBUTE = "data-latex";
const DISPLAY_CLASS = "cms-math-display";

export function typeset(root = document) {
  for (const element of root.querySelectorAll(`[${SOURCE_ATTRIBUTE}]`)) {
    if (element.classList.contains("cms-math--typeset")) {
      continue;
    }
    const source = element.getAttribute(SOURCE_ATTRIBUTE) || "";
    if (!source.trim()) {
      continue;
    }
    const displayMode = element.classList.contains(DISPLAY_CLASS);
    try {
      katex.render(source, element, {
        displayMode,
        throwOnError: false,
        // `trust: false` (the default) refuses \href and friends: a formula is
        // never allowed to introduce a link, let alone a script.
        trust: false,
        strict: false,
        output: "htmlAndMathml",
      });
      element.classList.add("cms-math--typeset");
      // A typeset fallback is no longer source text; drop the marker so the
      // source styling does not follow the rendered formula.
      element.classList.remove("cms-math--source");
      // KaTeX rewrites the element's children, so the accessible name the
      // server put on the wrapper is copied onto the MathML it just produced.
      const label = element.getAttribute("aria-label");
      if (label) {
        const math = element.querySelector("math");
        if (math) math.setAttribute("alttext", label);
      }
    } catch (error) {
      // Keep the server-rendered MathML (or the escaped source fallback).
      element.classList.add("cms-math--failed");
    }
  }
}

typeset();
