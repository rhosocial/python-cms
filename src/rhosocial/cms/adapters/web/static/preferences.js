// src/rhosocial/cms/adapters/web/static/preferences.js
// Interface preferences only: theme, colour scheme and font. Language is
// negotiated by the server and chosen with plain links, so it needs no script.
// Each axis is read from localStorage, then a cookie, applied to the html
// element (and to the webui theme/font stylesheets) before first paint, and
// written back on change. It never touches the article content, its versions
// or its rendering.
(() => {
  const root = document.documentElement;
  const script = document.currentScript;
  const path = (script && script.dataset.cookiePath) || "/";
  const axes = {
    theme: {
      values: [
        "default",
        "terminal",
        "synthwave",
        "paper",
        "nord",
        "solarized",
        "dracula",
        "high-contrast",
      ],
      storage: "cms-theme",
      cookie: "RHOSOCIAL_THEME",
      links: "theme",
    },
    scheme: {
      values: ["auto", "light", "dark"],
      storage: "cms-scheme",
      cookie: "RHOSOCIAL_SCHEME",
      links: null,
    },
    font: {
      values: ["sans", "serif", "mono", "humanist", "dyslexic"],
      storage: "cms-font",
      cookie: "RHOSOCIAL_FONT",
      links: "font",
    },
    // Reader display preferences. They are interface state like the three
    // above, but they act on the article's prose: a reader who needs larger
    // text or looser lines sets it once and it follows the cookie.
    "reading-size": {
      values: ["md", "sm", "lg", "xl"],
      storage: "cms-reading-size",
      cookie: "RHOSOCIAL_READING_SIZE",
      links: null,
    },
    "reading-spacing": {
      values: ["normal", "relaxed", "loose"],
      storage: "cms-reading-spacing",
      cookie: "RHOSOCIAL_READING_SPACING",
      links: null,
    },
    "reading-letters": {
      values: ["normal", "wide"],
      storage: "cms-reading-letters",
      cookie: "RHOSOCIAL_READING_LETTERS",
      links: null,
    },
    "reading-measure": {
      values: ["normal", "narrow"],
      storage: "cms-reading-measure",
      cookie: "RHOSOCIAL_READING_MEASURE",
      links: null,
    },
    // Editor disclosure state: a panel opened once stays open on the next
    // editor page. Interface state like the axes above, never content.
    "context-panel": {
      values: ["collapsed", "expanded"],
      storage: "cms-context-panel",
      cookie: "RHOSOCIAL_CONTEXT_PANEL",
      links: null,
    },
  };

  class Preference {
    constructor(key, axis) {
      this.key = key;
      // `data-reading-size` is written as `dataset.readingSize`: the attribute
      // keeps the hyphen, the DOMStringMap property cannot.
      this.property = key.replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
      this.values = axis.values;
      this.storage = axis.storage;
      this.cookie = axis.cookie;
      this.links = axis.links || null;
    }

    static cookie(name) {
      const found = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
      return found ? decodeURIComponent(found[1]) : null;
    }

    get stored() {
      let value = null;
      try {
        value = window.localStorage.getItem(this.storage);
      } catch (error) {
        value = null;
      }
      return value || Preference.cookie(this.cookie);
    }

    get value() {
      const stored = this.stored;
      return this.values.includes(stored) ? stored : this.values[0];
    }

    apply(value) {
      const chosen = this.values.includes(value) ? value : this.values[0];
      root.dataset[this.property] = chosen;
      this.syncLinks(chosen);
      return chosen;
    }

    syncLinks(chosen) {
      if (!this.links) return;
      document.querySelectorAll('link[id^="' + this.links + '-"]').forEach((link) => {
        link.disabled = link.id !== this.links + "-" + chosen;
      });
    }

    choose(value) {
      const chosen = this.apply(value);
      this.mark();
      this.remember();
      return chosen;
    }

    mark() {
      const chosen = root.dataset[this.property];
      document
        .querySelectorAll('[data-preference="' + this.key + '"]')
        .forEach((control) => {
          if (control.tagName === "SELECT") control.value = chosen;
        });
      document
        .querySelectorAll('[data-preference-option="' + this.key + '"]')
        .forEach((option) => {
          const selected = option.dataset.value === chosen;
          option.setAttribute("aria-pressed", String(selected));
          option.classList.toggle("is-current", selected);
          if (!selected) return;
          document
            .querySelectorAll('[data-preference-value="' + this.key + '"]')
            .forEach((label) => {
              label.textContent = option.textContent.trim();
            });
        });
    }

    remember() {
      const value = root.dataset[this.property];
      try {
        window.localStorage.setItem(this.storage, value);
      } catch (error) {
        // Private mode: the cookie below is the fallback.
      }
      document.cookie =
        this.cookie + "=" + value + "; path=" + path + "; max-age=31536000; samesite=lax";
    }

    clear() {
      try {
        window.localStorage.removeItem(this.storage);
      } catch (error) {
        // Nothing stored, or private mode: the cookie is the fallback.
      }
      document.cookie = this.cookie + "=; path=" + path + "; max-age=0; samesite=lax";
      this.apply(this.values[0]);
      this.mark();
    }
  }

  const preferences = Object.fromEntries(
    Object.entries(axes).map(([key, axis]) => [key, new Preference(key, axis)])
  );

  // Before first paint: the html element and the enabled stylesheet decide.
  Object.values(preferences).forEach((preference) => {
    preference.apply(preference.value);
  });

  const closeMenu = (control) => {
    const menu = control.closest("details");
    if (menu) menu.open = false;
  };

  window.addEventListener("DOMContentLoaded", () => {
    // The reading panel can do nothing without this script, so it stays
    // hidden in the markup and appears only once the script runs.
    document.querySelectorAll("[data-reading-panel]").forEach((panel) => {
      panel.hidden = false;
    });
    Object.values(preferences).forEach((preference) => {
      preference.mark();
      document
        .querySelectorAll('[data-preference="' + preference.key + '"]')
        .forEach((control) => {
          control.addEventListener("change", () => preference.choose(control.value));
        });
      document
        .querySelectorAll('[data-preference-option="' + preference.key + '"]')
        .forEach((option) => {
          option.addEventListener("click", () => {
            preference.choose(option.dataset.value);
            closeMenu(option);
          });
        });
    });
    // Reset touches only the reading axes, never theme, scheme or font.
    document.querySelectorAll("[data-reading-reset]").forEach((button) => {
      button.addEventListener("click", () => {
        Object.values(preferences)
          .filter((preference) => preference.key.startsWith("reading-"))
          .forEach((preference) => preference.clear());
      });
    });
    // Disclosure panels (<details>) remember their state through the same
    // preference store; without this script they stay at their markup state.
    document.querySelectorAll("details[data-preference-toggle]").forEach((details) => {
      const preference = preferences[details.dataset.preferenceToggle];
      if (!preference) return;
      details.open = preference.value === "expanded";
      details.addEventListener("toggle", () => {
        preference.choose(details.open ? "expanded" : "collapsed");
      });
    });
  });
})();
