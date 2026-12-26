// src/rhosocial/cms/adapters/web/static/smiles-init.js
//
// Draw molecular structures with the vendored SmilesDrawer build. The server
// renders a costly-to-miss fallback first -- the required alt text, the
// notation and the source, all escaped -- so a reader without JavaScript, or a
// structure the parser refuses, still gets the information. This module only
// replaces that fallback with an SVG when parsing succeeds; it never throws and
// never removes the fallback on a failure.
//
// Only SMILES is a notation SmilesDrawer can parse; an InChI or a molfile keeps
// its fallback and gains a warning, exactly like an invalid SMILES.

import SmilesDrawer from "./vendor/smiles-drawer/smiles-drawer.min.mjs";

const SOURCE_ATTRIBUTE = "data-smiles-source";
const NOTATION_ATTRIBUTE = "data-chem-notation";
const MESSAGE_ATTRIBUTE = "data-msg-structure-failed";
const FALLBACK_CLASS = "cms-chem-fallback";
const WARNING_CLASS = "cms-chem-warning";
const DRAWING_CLASS = "cms-chem-svg";

const drawer = new SmilesDrawer.SvgDrawer({
  width: 320,
  height: 220,
  padding: 10,
  bondThickness: 0.7,
  bondLength: 18,
  fontSizeLarge: 9,
  fontSizeSmall: 6,
});

const markFailed = (target) => {
  target.classList.add("cms-chem--failed");
  if (target.querySelector(`.${WARNING_CLASS}`)) {
    return;
  }
  const message = (target.getAttribute(MESSAGE_ATTRIBUTE) || "").trim();
  if (!message) return;
  const warning = document.createElement("p");
  warning.className = WARNING_CLASS;
  warning.setAttribute("role", "status");
  warning.textContent = message;
  target.append(warning);
};

// SmilesDrawer only knows "light" and "dark". The page's chosen scheme is on
// the html element; "auto" resolves through the same media query the
// stylesheet uses, so the drawing follows the reader's scheme instead of a
// hard-coded palette.
const scheme = () => {
  const chosen = document.documentElement.dataset.scheme || "auto";
  if (chosen !== "auto") return chosen === "dark" ? "dark" : "light";
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
};

const draw = (target, tree) => {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", DRAWING_CLASS);
  // The wrapper already carries role="img" and the accessible name, so the
  // drawing itself stays presentational: one image role, never two.
  svg.setAttribute("aria-hidden", "true");
  target.append(svg);
  drawer.draw(tree, svg, scheme());
  target.classList.remove("cms-chem--failed");
  target.classList.add("cms-chem--drawn");
  const fallback = target.querySelector(`.${FALLBACK_CLASS}`);
  if (fallback) fallback.remove();
};

//: Draw every structure in one subtree. The editor replaces a block's view
//: with the projection the server just rendered and calls this again over it;
//: an already drawn structure is skipped, so a refresh never doubles a SVG.
export function renderStructures(root = document) {
  for (const target of root.querySelectorAll(`[${SOURCE_ATTRIBUTE}]`)) {
    if (target.classList.contains("cms-chem--drawn") || target.dataset.chemPending === "1") {
      continue;
    }
    const source = (target.getAttribute(SOURCE_ATTRIBUTE) || "").trim();
    const notation = (target.getAttribute(NOTATION_ATTRIBUTE) || "").toLowerCase();
    if (notation !== "smiles" || !source) {
      markFailed(target);
      continue;
    }
    target.dataset.chemPending = "1";
    const settle = () => {
      delete target.dataset.chemPending;
    };
    try {
      SmilesDrawer.parse(
        source,
        (tree) => {
          try {
            draw(target, tree);
          } catch (error) {
            markFailed(target);
          }
          settle();
        },
        () => {
          markFailed(target);
          settle();
        }
      );
    } catch (error) {
      markFailed(target);
      settle();
    }
  }
}

renderStructures();
