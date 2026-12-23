// src/rhosocial/cms/adapters/web/static/article.js
// Reading-page affordances, shared by every article:
//   * the reader's article-metadata choice (which fields the row shows) is read
//     from localStorage, then a cookie, and written back through both. The
//     script runs in the head, so the root element carries the choice before
//     the body is painted; the stylesheet then hides or shows each field.
//   * an in-page anchor click (outline entry, reference, footnote marker or
//     heading) smooth-scrolls to the target and flashes it. Without this file
//     the link is an ordinary fragment jump, which still works.
// Every user-facing string is translated by the template; this file adds none.
(() => {
  "use strict";

  const root = document.documentElement;
  const script = document.currentScript;
  const cookiePath = (script && script.dataset.cookiePath) || "/";

  const FIELDS = ["updated", "words", "reading_time", "version", "author"];
  const STORAGE_KEY = "cms-article-meta";
  const COOKIE_NAME = "RHOSOCIAL_ARTICLE_META";
  const FLASH_CLASS = "cms-anchor-flash";
  const FLASH_MS = 1500;

  const onReady = (callback) => {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", callback, { once: true });
    } else {
      callback();
    }
  };

  // --- the reader's metadata choice ----------------------------------------
  class MetaPreference {
    static cookie(name) {
      const found = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
      return found ? decodeURIComponent(found[1]) : null;
    }

    // null means "nothing stored": the server's defaults stay in force.
    static stored() {
      let value = null;
      try {
        value = window.localStorage.getItem(STORAGE_KEY);
      } catch (error) {
        value = null;
      }
      if (value !== null) return value;
      return MetaPreference.cookie(COOKIE_NAME);
    }

    static parse(raw) {
      if (raw === null) return null;
      if (!raw.trim()) return [];
      const tokens = raw
        .split(",")
        .map((token) => token.trim())
        .filter((token) => FIELDS.includes(token));
      // A value with no known field is not a choice: keep the deployment's
      // defaults instead of hiding everything.
      return tokens.length ? tokens : null;
    }

    static apply(values) {
      FIELDS.forEach((field) => {
        root.setAttribute("data-meta-" + field, values.includes(field) ? "on" : "off");
      });
    }

    static remember(values) {
      const raw = values.join(",");
      try {
        window.localStorage.setItem(STORAGE_KEY, raw);
      } catch (error) {
        // Private mode: the cookie below is the fallback.
      }
      document.cookie =
        COOKIE_NAME + "=" + encodeURIComponent(raw) + "; path=" + cookiePath +
        "; max-age=31536000; samesite=lax";
    }
  }

  // Applied while the head is parsed: no article fields are in the DOM yet, but
  // the stylesheet honours these root attributes as soon as the body arrives.
  const stored = MetaPreference.parse(MetaPreference.stored());
  if (stored !== null) MetaPreference.apply(stored);

  const wireMetaControl = () => {
    const toggles = Array.from(document.querySelectorAll("[data-meta-toggle]"));
    if (!toggles.length) return;
    const checked = () =>
      toggles.filter((toggle) => toggle.checked).map((toggle) => toggle.dataset.metaToggle);
    const values = stored !== null ? stored : checked();
    toggles.forEach((toggle) => {
      toggle.checked = values.includes(toggle.dataset.metaToggle);
      toggle.addEventListener("change", () => {
        const chosen = checked();
        MetaPreference.apply(chosen);
        MetaPreference.remember(chosen);
      });
    });
    MetaPreference.apply(values);
  };

  // --- anchored jumps -------------------------------------------------------
  const reduceMotion = () =>
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const headerOffset = () => {
    const header = document.querySelector(".cms-topbar, .editor-topbar");
    const height = header ? header.getBoundingClientRect().height : 0;
    return Math.max(0, Math.round(height + 12));
  };

  const syncOffset = () => {
    root.style.setProperty("--cms-anchor-offset", headerOffset() + "px");
  };

  const flash = (target) => {
    target.classList.remove(FLASH_CLASS);
    // Reflow so a repeated jump replays the animation instead of continuing it.
    void target.offsetWidth;
    target.classList.add(FLASH_CLASS);
    window.setTimeout(() => target.classList.remove(FLASH_CLASS), FLASH_MS);
  };

  const jump = (target, hash) => {
    syncOffset();
    const offset = headerOffset();
    const top = target.getBoundingClientRect().top + window.scrollY - offset;
    window.scrollTo({
      top: Math.max(0, top),
      behavior: reduceMotion() ? "auto" : "smooth",
    });
    // The fragment stays in the URL without a second, native jump.
    if (hash && window.location.hash !== hash) window.history.pushState(null, "", hash);
    flash(target);
  };

  const targetOf = (hash) => {
    if (!hash || hash.length < 2) return null;
    try {
      return document.getElementById(decodeURIComponent(hash.slice(1)));
    } catch (error) {
      return null;
    }
  };

  const wireAnchors = () => {
    syncOffset();
    window.addEventListener("resize", syncOffset);
    document.addEventListener("click", (event) => {
      if (event.defaultPrevented || event.button !== 0) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const element = event.target instanceof Element ? event.target : null;
      const link = element ? element.closest("a[href]") : null;
      if (!link) return;
      if (link.target && link.target !== "_self") return;
      const href = link.getAttribute("href") || "";
      if (!href.startsWith("#")) return;
      const target = targetOf(href);
      if (!target) return;
      event.preventDefault();
      jump(target, href);
    });
    const initial = targetOf(window.location.hash);
    if (initial) window.requestAnimationFrame(() => jump(initial, null));
  };

  onReady(() => {
    wireMetaControl();
    wireAnchors();
  });
})();
