// src/rhosocial/cms/adapters/web/static/version-diff.js
// Progressive enhancement for the version timeline and the version diff page.
// Without this file the timeline's GET form still compares two versions and
// the diff page still lists every change; everything here is additive:
//   * picking a timeline card as start/target mirrors into the compare
//     selects, and changing a select checks the matching card;
//   * the diff page gains a client-side inline / side-by-side switch (the
//     list and the shell carry one data-diff-view state the stylesheet keys
//     off), previous / next change navigation (buttons and keyboard)
//     with a counter, a compact index strip that marks the current chip,
//     collapsed context gaps with step-by-step expansion, and an overview
//     strip beside the list whose band mirrors the native scrollbar;
//   * a changed block's two sides get word-level inline highlights: the same
//     script-aware tokenisation as the domain's InlineDiff (words for spaced
//     scripts, characters for CJK), aligned with an LCS and wrapped in
//     del / ins around the existing rendered text nodes.
// Every user-facing string comes from the template (labels, the counter
// template and the gap count template in data attributes); this file adds no
// text of its own.
(() => {
  "use strict";

  const onReady = (callback) => {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", callback, { once: true });
    } else {
      callback();
    }
  };

  // --- timeline: card selection mirrors the compare controls ---------------
  const enhanceTimeline = () => {
    const compare = document.querySelector("[data-version-compare]");
    const cards = [...document.querySelectorAll("[data-version-card]")];
    if (!compare || !cards.length) return;
    const selects = {
      from: compare.querySelector('[data-version-select="from"]'),
      to: compare.querySelector('[data-version-select="to"]'),
    };
    const picks = {
      from: [...document.querySelectorAll('[data-version-pick="from"]')],
      to: [...document.querySelectorAll('[data-version-pick="to"]')],
    };
    if (!selects.from || !selects.to) return;

    const cardOf = (input) => input.closest("[data-version-card]");
    const mark = () => {
      cards.forEach((card) => {
        card.classList.toggle(
          "is-from",
          picks.from.some((input) => input.checked && cardOf(input) === card)
        );
        card.classList.toggle(
          "is-to",
          picks.to.some((input) => input.checked && cardOf(input) === card)
        );
      });
    };
    const mirror = (side) => {
      const other = side === "from" ? "to" : "from";
      const checked = picks[side].find((input) => input.checked);
      if (!checked) return;
      if (checked.value === selects[other].value) {
        // The same version picked twice swaps the other end instead of
        // leaving an empty comparison.
        const previous = selects[side].value;
        selects[other].value = previous;
        const swapped = picks[other].find((input) => input.value === previous);
        if (swapped) swapped.checked = true;
      }
      selects[side].value = checked.value;
      mark();
    };
    Object.entries(picks).forEach(([side, inputs]) => {
      inputs.forEach((input) => input.addEventListener("change", () => mirror(side)));
    });
    Object.entries(selects).forEach(([side, select]) => {
      select.addEventListener("change", () => {
        const match = picks[side].find((input) => input.value === select.value);
        if (match) match.checked = true;
        mark();
      });
    });
    mark();
  };

  // --- inline diff inside a changed block ----------------------------------
  // Same granularity as the server-side InlineDiff: East Asian wide forms are
  // single tokens, runs of letters/digits are words, whitespace and
  // punctuation are their own tokens, so concatenating tokens rebuilds the
  // text exactly and both sides stay aligned.
  const WIDE = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}\u3000-\u303F\uFF00-\uFF60]/u;
  const MARK = /^\p{M}$/u;
  const WORD = /^[\p{L}\p{N}_]$/u;
  const SPACE = /^\s$/u;
  const MAX_WORK = 250000;

  const tokenize = (text) => {
    const tokens = [];
    let index = 0;
    while (index < text.length) {
      const char = String.fromCodePoint(text.codePointAt(index));
      if (MARK.test(char) && tokens.length) {
        tokens[tokens.length - 1] += char;
        index += char.length;
      } else if (WIDE.test(char)) {
        tokens.push(char);
        index += char.length;
      } else if (SPACE.test(char)) {
        let end = index + char.length;
        while (end < text.length && SPACE.test(text[end])) end += 1;
        tokens.push(text.slice(index, end));
        index = end;
      } else if (WORD.test(char)) {
        let end = index + char.length;
        while (end < text.length) {
          const next = String.fromCodePoint(text.codePointAt(end));
          if (!(WORD.test(next) || MARK.test(next)) || WIDE.test(next)) break;
          end += next.length;
        }
        tokens.push(text.slice(index, end));
        index = end;
      } else {
        tokens.push(char);
        index += char.length;
      }
    }
    return tokens;
  };

  // Token index pairs that are kept, in order. Bounded: a token product over
  // MAX_WORK falls back to the common prefix and suffix only.
  const matchPairs = (before, after) => {
    const pairs = [];
    if (!before.length || !after.length) return pairs;
    if (before.length * after.length > MAX_WORK) {
      let prefix = 0;
      while (
        prefix < before.length &&
        prefix < after.length &&
        before[prefix] === after[prefix]
      ) {
        prefix += 1;
      }
      let suffix = 0;
      while (
        suffix < before.length - prefix &&
        suffix < after.length - prefix &&
        before[before.length - 1 - suffix] === after[after.length - 1 - suffix]
      ) {
        suffix += 1;
      }
      for (let index = 0; index < prefix; index += 1) pairs.push([index, index]);
      for (let index = 0; index < suffix; index += 1) {
        pairs.push([before.length - suffix + index, after.length - suffix + index]);
      }
      return pairs;
    }
    const table = Array.from(
      { length: before.length + 1 },
      () => new Uint32Array(after.length + 1)
    );
    for (let i = before.length - 1; i >= 0; i -= 1) {
      for (let j = after.length - 1; j >= 0; j -= 1) {
        table[i][j] =
          before[i] === after[j]
            ? table[i + 1][j + 1] + 1
            : Math.max(table[i + 1][j], table[i][j + 1]);
      }
    }
    let i = 0;
    let j = 0;
    while (i < before.length && j < after.length) {
      if (before[i] === after[j]) {
        pairs.push([i, j]);
        i += 1;
        j += 1;
      } else if (table[i + 1][j] >= table[i][j + 1]) {
        i += 1;
      } else {
        j += 1;
      }
    }
    return pairs;
  };

  const offsets = (tokens) => {
    const starts = [];
    let offset = 0;
    tokens.forEach((token) => {
      starts.push(offset);
      offset += token.length;
    });
    starts.push(offset);
    return starts;
  };

  // Character ranges (one list per side) that are inserted or deleted.
  const changedRanges = (before, after) => {
    const pairs = matchPairs(before, after);
    const beforeStarts = offsets(before);
    const afterStarts = offsets(after);
    const ranges = { before: [], after: [] };
    let i = 0;
    let j = 0;
    pairs.forEach(([pi, pj]) => {
      if (pi > i) ranges.before.push([beforeStarts[i], beforeStarts[pi]]);
      if (pj > j) ranges.after.push([afterStarts[j], afterStarts[pj]]);
      i = pi + 1;
      j = pj + 1;
    });
    if (i < before.length) ranges.before.push([beforeStarts[i], beforeStarts[before.length]]);
    if (j < after.length) ranges.after.push([afterStarts[j], afterStarts[after.length]]);
    return ranges;
  };

  const textNodes = (root) => {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const nodes = [];
    let node = walker.nextNode();
    while (node) {
      nodes.push(node);
      node = walker.nextNode();
    }
    return nodes;
  };

  const textOf = (root) => textNodes(root).map((node) => node.data).join("");

  // Wrap one character range of a pane in a new element, splitting the text
  // nodes it crosses. Only text content is touched: element markup survives.
  const wrapRange = (root, start, end, tagName, className) => {
    if (end <= start) return;
    const targets = [];
    let offset = 0;
    textNodes(root).forEach((node) => {
      const length = node.data.length;
      const from = Math.max(start - offset, 0);
      const to = Math.min(end - offset, length);
      if (from < to) targets.push([node, from, to]);
      offset += length;
    });
    for (let index = targets.length - 1; index >= 0; index -= 1) {
      const [node, from, to] = targets[index];
      if (to < node.data.length) node.splitText(to);
      const middle = from > 0 ? node.splitText(from) : node;
      const wrapper = document.createElement(tagName);
      wrapper.className = className;
      middle.parentNode.replaceChild(wrapper, middle);
      wrapper.appendChild(middle);
    }
  };

  const enhanceInlineDiff = () => {
    document.querySelectorAll("[data-diff-change]").forEach((row) => {
      const before = row.querySelector('[data-inline-diff="before"]');
      const after = row.querySelector('[data-inline-diff="after"]');
      if (!before || !after) return;
      const beforeText = textOf(before);
      const afterText = textOf(after);
      if (beforeText === afterText) return;
      const ranges = changedRanges(tokenize(beforeText), tokenize(afterText));
      ranges.before
        .slice()
        .reverse()
        .forEach(([start, end]) => wrapRange(before, start, end, "del", "cms-diff-del"));
      ranges.after
        .slice()
        .reverse()
        .forEach(([start, end]) => wrapRange(after, start, end, "ins", "cms-diff-ins"));
    });
  };

  // --- diff: view switch, overview strip and change navigation --------------
  // The view toggle writes one value to the list and the shell: the panes key
  // off the list, the minimap keys off the shell, and both are the same state.
  // Reading the attribute back at startup is what keeps the buttons'
  // aria-pressed honest when the server starts on another view.
  const VIEW_ATTRIBUTE = "data-diff-view";
  const VIEW_FALLBACK = "inline";
  // The server marks the diff rich or small; the script may promote it.
  const OVERVIEW_ATTRIBUTE = "data-diff-overview";

  // >> pure-band-math
  // The glance band is the native scrollbar's twin: the same visible fraction
  // and the same position ratio, both over the scrolling element's clientHeight
  // and scrollHeight. Percentages keep it on the strip's own scale; the band
  // never exceeds the strip and never shrinks below a grabbable height. When
  // the content fits, the band fills the strip and dragging has nothing to do.
  const glanceBand = (clientHeight, scrollHeight, scrollTop, minBandPercent) => {
    if (!(clientHeight > 0) || !(scrollHeight > 0) || scrollHeight <= clientHeight) {
      return { start: 0, size: 100, fits: true };
    }
    const size = Math.min(100, Math.max(minBandPercent, (clientHeight / scrollHeight) * 100));
    const travel = Math.max(0, Math.min(scrollHeight - clientHeight, scrollTop));
    const start = Math.min(100 - size, (travel / scrollHeight) * 100);
    return { start, size, fits: false };
  };
  // << pure-band-math

  // >> pure-match-math
  // The query is literal and case-insensitive: whitespace is collapsed so a
  // phrase that wraps a line still matches, and nothing is read as a regex or
  // parsed out of the markup.
  const normaliseText = (value) => String(value).replace(/\s+/g, " ").toLowerCase();
  const normaliseQuery = (value) => normaliseText(value).trim();

  // A hit is counted once per row: both rendered sides matching is one "both",
  // a single side is "new" (added rows, or only the newer text) or "old" (removed
  // rows, or only the older text). A row with no matching side is no hit.
  const classifyHit = (inBefore, inAfter) =>
    inBefore && inAfter ? "both" : inAfter ? "new" : inBefore ? "old" : null;
  // << pure-match-math

  // A grabbable band is at least 1.5rem tall, three blocks open per press, and
  // a list 1.5 screens tall earns the strip even when the counts are small.
  const BAND_MIN_PX = 24;
  const GAP_STEP = 3;
  const OVERVIEW_TALL = 1.5;
  const FLASH_MS = 900;

  // Reduced motion gets an instant jump and a still outline instead of the
  // smooth scroll and the fade.
  const reduceMotion = () =>
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const enhanceDiff = () => {
    const list = document.querySelector("[data-diff-list]");
    if (!list) return;
    const shell = list.closest(".cms-diff-shell");
    // The page keeps scrolling natively: the strip mirrors the document
    // scroller's scrollbar and never replaces it, so find-in-page, keyboard
    // paging, gestures and anchor links behave as they always did.
    const scroller = document.scrollingElement || document.documentElement;
    const rows = [...list.querySelectorAll("[data-diff-change]")];
    const controls = document.querySelector("[data-diff-controls]");
    const counter = document.querySelector("[data-diff-counter]");
    const previous = document.querySelector("[data-diff-prev]");
    const next = document.querySelector("[data-diff-next]");
    const viewButtons = [...document.querySelectorAll("[data-diff-view-button]")];
    const minimap = document.querySelector("[data-diff-minimap]");
    const track = minimap ? minimap.querySelector("[data-diff-minimap-track]") : null;
    const viewport = track ? track.querySelector("[data-diff-minimap-viewport]") : null;
    const grip = viewport ? viewport.querySelector("[data-diff-minimap-grip]") : null;
    // Chips and overview ticks carry the same jump hook, so one mark keeps
    // them and the counter in agreement.
    const jumps = [...document.querySelectorAll("[data-diff-jump]")];
    const template = (counter && counter.dataset.counterTemplate) || "%(current)s / %(total)s";
    let current = 0;
    let frame = 0;

    const label = (value, total) =>
      template.replace("%(current)s", String(value)).replace("%(total)s", String(total));

    // A programmatic scroll owns the counter until the row it aimed at
    // arrives: otherwise the scroll it just started would report the change
    // above it and a second click on Next would step backwards. Any manual
    // scroll gives the counter back to the reading position.
    let pending = null;
    const releasePending = () => {
      pending = null;
    };

    // Marking is separate from showing: the overview follows the scroll, so
    // the current change can change without moving the list.
    const mark = (index) => {
      if (!rows.length) return;
      current = Math.max(0, Math.min(index, rows.length - 1));
      rows.forEach((row, position) => {
        const active = position === current;
        row.classList.toggle("is-current", active);
        row.toggleAttribute("data-diff-current", active);
      });
      jumps.forEach((jump) => {
        const active = Number(jump.dataset.diffJump) - 1 === current;
        jump.classList.toggle("is-current", active);
        if (active) jump.setAttribute("aria-current", "true");
        else jump.removeAttribute("aria-current");
      });
      if (counter) counter.textContent = label(current + 1, rows.length);
    };

    // A search hit flashes the row for a moment: transient, and no fill stays
    // behind once the animation ends.
    const flash = (row) => {
      row.classList.remove("cms-diff-flash");
      // Reflow so a repeated jump replays the flash instead of continuing it.
      void row.offsetWidth;
      row.classList.add("cms-diff-flash");
      window.setTimeout(() => row.classList.remove("cms-diff-flash"), FLASH_MS);
    };

    const show = (index, { scroll = false, focus = false } = {}) => {
      if (!rows.length) return;
      mark(index);
      const row = rows[current];
      const details = row.querySelector("details");
      if (details) details.open = true;
      if (scroll) {
        pending = current;
        row.scrollIntoView({ block: "start", behavior: reduceMotion() ? "auto" : "smooth" });
      }
      if (focus) {
        const summary = row.querySelector("summary");
        if (summary) summary.focus({ preventScroll: true });
      }
    };

    // --- view toggle -------------------------------------------------------
    const views = viewButtons.map((button) => button.dataset.diffViewButton);
    const applyView = (view) => {
      const nextView = views.includes(view) ? view : views[0] || VIEW_FALLBACK;
      list.setAttribute(VIEW_ATTRIBUTE, nextView);
      // The overview switches with the panes: the shell carries the same state
      // so two-column and one-column ticks follow the view without a second
      // source of truth.
      if (shell) shell.setAttribute(VIEW_ATTRIBUTE, nextView);
      viewButtons.forEach((button) =>
        button.setAttribute(
          "aria-pressed",
          String(button.dataset.diffViewButton === nextView)
        )
      );
    };
    viewButtons.forEach((button) => {
      button.addEventListener("click", () => applyView(button.dataset.diffViewButton));
    });
    if (viewButtons.length) applyView(list.getAttribute(VIEW_ATTRIBUTE) || VIEW_FALLBACK);

    // --- overview strip: the glance band -----------------------------------
    const trackHeight = () => (track ? track.clientHeight : 0);

    // A row is "reached" when its top edge is at the reading landmark: the
    // page's own top bar plus a hair. `show` scrolls a row to the same offset,
    // so a jump, a drag, a search hit and the scroll-spy all agree on which
    // change is current.
    // What covers the top of the viewport once the page is scrolled: the top
    // bar while it is sticky, and the sticky chip strip. A static header
    // scrolls away and contributes nothing (the diff page's bar is static).
    const stickyHeight = (element) => {
      if (!element) return 0;
      const position = window.getComputedStyle(element).position;
      return position === "sticky" || position === "fixed"
        ? element.getBoundingClientRect().height
        : 0;
    };

    const headerOffset = () => {
      const header = document.querySelector(".cms-topbar, .editor-topbar");
      const index = document.querySelector(".cms-diff-index");
      return Math.max(0, Math.round(stickyHeight(header) + stickyHeight(index) + 12));
    };

    const syncOffset = () => {
      list.style.setProperty("--cms-anchor-offset", `${headerOffset()}px`);
    };

    // The change being read is the last one whose row has reached the
    // landmark, and the first one before any has.
    const currentRow = () => {
      if (!rows.length) return current;
      const landmark = headerOffset();
      let found = 0;
      rows.forEach((row, position) => {
        if (row.getBoundingClientRect().top <= landmark) found = position;
      });
      return found;
    };

    // One state, two views: the band is computed from the scroller the page
    // really uses, so the native thumb and the band always agree.
    const syncBand = () => {
      if (!viewport || !trackHeight()) return false;
      const minPercent = (BAND_MIN_PX / trackHeight()) * 100;
      const band = glanceBand(
        scroller.clientHeight,
        scroller.scrollHeight,
        scroller.scrollTop,
        minPercent
      );
      viewport.style.setProperty("--cms-viewport-start", `${band.start}%`);
      viewport.style.setProperty("--cms-viewport-size", `${band.size}%`);
      minimap.toggleAttribute("data-diff-static", band.fits);
      minimap.setAttribute("data-diff-ready", "true");
      return true;
    };

    // The strip earns its column: the server counts the changes and blocks,
    // and the reader's own expansion can promote a short diff once the page is
    // much taller than one screen. The page height is the honest measure: it
    // does not depend on the strip itself being present.
    const promoteBand = () => {
      if (!minimap || minimap.getAttribute(OVERVIEW_ATTRIBUTE) === "rich") return;
      if (!scroller.clientHeight) return;
      if (scroller.scrollHeight > scroller.clientHeight * OVERVIEW_TALL) {
        minimap.setAttribute(OVERVIEW_ATTRIBUTE, "rich");
        syncBand();
      }
    };

    // A pending scroll keeps the counter on the change it aimed at until that
    // row reaches the landmark.
    const follow = () => {
      if (frame) return;
      frame = window.requestAnimationFrame(() => {
        frame = 0;
        syncBand();
        promoteBand();
        if (pending !== null) {
          if (rows[pending].getBoundingClientRect().top > headerOffset()) return;
          pending = null;
        }
        mark(currentRow());
      });
    };

    // Dragging the band (or pressing the bare track) scrolls the page itself,
    // so the native scrollbar moves with it and there is still exactly one
    // scroll position.
    const dropTo = (clientY) => {
      if (minimap && minimap.hasAttribute("data-diff-static")) return;
      const height = trackHeight();
      if (!height) return;
      const trackBox = track.getBoundingClientRect();
      if (!trackBox.height) return;
      const ratio = Math.max(0, Math.min(1, (clientY - trackBox.top) / trackBox.height));
      const travel = scroller.scrollHeight - scroller.clientHeight;
      if (travel <= 0) return;
      const wanted = ratio * scroller.scrollHeight - scroller.clientHeight / 2;
      window.scrollTo({ top: Math.max(0, Math.min(travel, wanted)), behavior: "auto" });
      follow();
    };

    if (viewport && track && grip) {
      grip.addEventListener("pointerdown", (event) => {
        if (event.pointerType === "mouse" && event.button !== 0) return;
        event.preventDefault();
        // A pointer can already be gone when the press arrives; capturing it
        // is an optimisation, not a requirement for the drag to start.
        try {
          grip.setPointerCapture(event.pointerId);
        } catch (error) {
          // Nothing to capture: the moves still arrive while over the grip.
        }
        grip.classList.add("is-dragging");
      });
      grip.addEventListener("pointermove", (event) => {
        if (!grip.hasPointerCapture(event.pointerId)) return;
        dropTo(event.clientY);
      });
      const endDrag = (event) => {
        if (grip.hasPointerCapture(event.pointerId)) {
          grip.releasePointerCapture(event.pointerId);
        }
        grip.classList.remove("is-dragging");
      };
      grip.addEventListener("pointerup", endDrag);
      grip.addEventListener("pointercancel", endDrag);
      track.addEventListener("pointerdown", (event) => {
        if (event.target !== track) return;
        event.preventDefault();
        releasePending();
        dropTo(event.clientY);
      });
      window.addEventListener("wheel", releasePending, { passive: true });
      window.addEventListener("touchstart", releasePending, { passive: true });
      // The band follows the native scroll, and the content height changes
      // when a gap opens or a row is toggled: observe all three sources.
      window.addEventListener("scroll", follow, { passive: true });
      window.addEventListener("resize", () => {
        syncOffset();
        follow();
      });
      if (typeof window.ResizeObserver === "function") {
        const observer = new window.ResizeObserver(() => {
          syncOffset();
          follow();
        });
        observer.observe(document.documentElement);
        observer.observe(list);
      }
      list.addEventListener("toggle", follow, true);
    }

    // --- context gaps ------------------------------------------------------
    // Without the script a gap is a plain details that lists its blocks. With
    // it the details gives way to the compact bar: the count, a step upward
    // and a step downward, and "show all". A step reveals GAP_STEP blocks, from
    // the top of the gap upward and from its bottom downward until they meet.
    // The gap's bottom edge is held still while content grows above it, so an
    // expansion never jumps the reading position.
    list.querySelectorAll("[data-diff-gap]").forEach((gap) => {
      const details = gap.querySelector("[data-diff-gap-details]");
      const blocks = gap.querySelector("[data-diff-gap-blocks]");
      const bar = gap.querySelector("[data-diff-gap-controls]");
      if (!details || !blocks || !bar) return;
      // One render of the context: the list moves out of the disclosure and
      // the disclosure goes away, so no block is rendered twice.
      gap.insertBefore(blocks, bar);
      details.remove();
      bar.hidden = false;
      const gapCount = bar.querySelector("[data-diff-gap-count]");
      const gapLabel = bar.querySelector("[data-diff-gap-label]");
      const gapTemplate = bar.dataset.gapTemplate || "%(count)s";
      const gapLabelTemplate = bar.dataset.gapLabelTemplate || gapTemplate;
      const upButton = bar.querySelector("[data-diff-gap-up]");
      const downButton = bar.querySelector("[data-diff-gap-down]");
      const allButton = bar.querySelector("[data-diff-gap-all]");
      const items = [...blocks.querySelectorAll("[data-diff-gap-block]")];
      const total = items.length;
      let up = 0;
      let down = 0;

      const paint = () => {
        items.forEach((item, index) => {
          item.hidden = index >= up && index < total - down;
        });
        const left = Math.max(0, total - up - down);
        if (gapCount) gapCount.textContent = gapTemplate.replace("%(count)s", String(left));
        if (gapLabel) gapLabel.textContent = gapLabelTemplate.replace("%(count)s", String(left));
        bar.hidden = left === 0;
      };

      const expand = (mutate) => {
        const before = gap.getBoundingClientRect().bottom;
        mutate();
        paint();
        const after = gap.getBoundingClientRect().bottom;
        if (after !== before) window.scrollBy(0, after - before);
        follow();
        promoteBand();
      };

      if (upButton) {
        upButton.addEventListener("click", () =>
          expand(() => {
            up = Math.min(total, up + GAP_STEP);
          })
        );
      }
      if (downButton) {
        downButton.addEventListener("click", () =>
          expand(() => {
            down = Math.min(total, down + GAP_STEP);
          })
        );
      }
      if (allButton) {
        allButton.addEventListener("click", () =>
          expand(() => {
            up = total;
            down = 0;
          })
        );
      }
      paint();
    });

    // --- diff search --------------------------------------------------------
    // The browser's own find stays untouched: this searches only the rendered
    // sides of the change rows, counts them by side and walks the hits. The
    // input is form-free and lives in the hidden-until-script toolbar, so
    // without the script it does nothing at all.
    const search = document.querySelector("[data-diff-search]");
    const query = search ? search.querySelector("[data-diff-query]") : null;
    const matchPosition = search ? search.querySelector("[data-diff-match-position]") : null;
    const matchCounter = search ? search.querySelector("[data-diff-match-counter]") : null;
    const matchNotice = search ? search.querySelector("[data-diff-match-notice]") : null;
    const matchPrev = search ? search.querySelector("[data-diff-match-prev]") : null;
    const matchNext = search ? search.querySelector("[data-diff-match-next]") : null;
    const matchTemplate = (search && search.dataset.matchTemplate) || "%(total)s";
    const noneLabel = (search && search.dataset.matchNone) || "";
    const wrapLabel = (search && search.dataset.matchWrap) || "";
    const positionTemplate =
      (matchPosition && matchPosition.dataset.positionTemplate) || "%(current)s / %(total)s";
    let matches = [];
    let counts = { both: 0, new: 0, old: 0 };
    let matchIndex = -1;
    let notice = "";

    const sideText = (row, selector) => {
      const pane = row.querySelector(selector);
      return pane ? normaliseText(textOf(pane)) : null;
    };

    const paintMatches = () => {
      if (matchCounter) {
        matchCounter.textContent = matches.length
          ? matchTemplate
              .replace("%(total)s", String(matches.length))
              .replace("%(both)s", String(counts.both))
              .replace("%(new)s", String(counts.new))
              .replace("%(old)s", String(counts.old))
          : "";
      }
      if (matchPosition) {
        matchPosition.textContent =
          matches.length && matchIndex >= 0
            ? positionTemplate
                .replace("%(current)s", String(matchIndex + 1))
                .replace("%(total)s", String(matches.length))
            : "";
      }
      if (matchNotice) matchNotice.textContent = notice;
    };

    const recount = () => {
      matches = [];
      counts = { both: 0, new: 0, old: 0 };
      matchIndex = -1;
      notice = "";
      const needle = normaliseQuery(query ? query.value : "");
      if (needle) {
        rows.forEach((row, index) => {
          const before = sideText(row, ".cms-diff-before");
          const after = sideText(row, ".cms-diff-after");
          const hit = classifyHit(
            before !== null && before.includes(needle),
            after !== null && after.includes(needle)
          );
          if (!hit) return;
          matches.push(index);
          counts[hit] += 1;
        });
        if (!matches.length) notice = noneLabel;
      }
      paintMatches();
    };

    // A hit is a change row: selecting one opens it, marks it current (the
    // chips and the change counter follow), scrolls it to the reading offset
    // and flashes it. The ends wrap around with a notice.
    const selectMatch = (step) => {
      if (!matches.length) {
        paintMatches();
        return;
      }
      const total = matches.length;
      const from = matchIndex < 0 ? (step >= 0 ? -1 : total) : matchIndex;
      let index = from + step;
      let wrapped = false;
      if (index < 0) {
        index = total - 1;
        wrapped = true;
      } else if (index >= total) {
        index = 0;
        wrapped = true;
      }
      matchIndex = index;
      notice = wrapped ? wrapLabel : "";
      paintMatches();
      show(matches[index], { scroll: true });
      flash(rows[matches[index]]);
    };

    const clearSearch = () => {
      if (query) query.value = "";
      recount();
    };

    if (query) {
      query.addEventListener("input", recount);
      query.addEventListener("search", recount);
      query.addEventListener("keydown", (event) => {
        if (event.isComposing) return;
        if (event.key === "Enter") {
          event.preventDefault();
          selectMatch(event.shiftKey ? -1 : 1);
        } else if (event.key === "Escape") {
          event.preventDefault();
          clearSearch();
          query.blur();
        }
      });
    }
    if (matchPrev) matchPrev.addEventListener("click", () => selectMatch(-1));
    if (matchNext) matchNext.addEventListener("click", () => selectMatch(1));
    recount();

    // --- shortcut sheet -----------------------------------------------------
    // A native dialog: the browser owns the focus trap, the backdrop and Esc.
    // It stays closed until asked for, so it costs nothing without the script.
    const sheet = document.querySelector("[data-diff-sheet]");
    const sheetOpen = search ? search.querySelector("[data-diff-sheet-open]") : null;
    const sheetClose = sheet ? sheet.querySelector("[data-diff-sheet-close]") : null;
    const openSheet = () => {
      if (!sheet || sheet.open) return;
      if (typeof sheet.showModal === "function") sheet.showModal();
      else sheet.setAttribute("open", "");
      if (sheetClose) sheetClose.focus();
    };
    const closeSheet = () => {
      if (!sheet) return;
      if (typeof sheet.close === "function" && sheet.open) sheet.close();
      else sheet.removeAttribute("open");
    };
    if (sheetOpen) sheetOpen.addEventListener("click", openSheet);
    if (sheetClose) sheetClose.addEventListener("click", closeSheet);
    if (sheet) {
      sheet.addEventListener("close", () => {
        if (sheetOpen) sheetOpen.focus();
      });
    }

    if (controls) controls.hidden = rows.length === 0;
    if (previous) {
      previous.addEventListener("click", () => show(current - 1, { scroll: true, focus: true }));
    }
    if (next) {
      next.addEventListener("click", () => show(current + 1, { scroll: true, focus: true }));
    }
    jumps.forEach((jump) => {
      jump.addEventListener("click", () => show(Number(jump.dataset.diffJump) - 1));
    });
    document.addEventListener("keydown", (event) => {
      if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
      // IME composition keeps every key to itself.
      if (event.isComposing || event.key === "Process") return;
      const target = event.target;
      if (
        target instanceof Element &&
        (target.isContentEditable ||
          target.closest("input, select, textarea, [contenteditable]"))
      ) {
        return;
      }
      // An open sheet owns the keyboard until Esc closes it.
      if (sheet && sheet.open) {
        if (event.key === "Escape") {
          event.preventDefault();
          closeSheet();
        }
        return;
      }
      if (event.key === "Escape") {
        if (query && (query.value || document.activeElement === query)) {
          event.preventDefault();
          clearSearch();
          query.blur();
        }
        return;
      }
      if (event.key === "?") {
        event.preventDefault();
        openSheet();
      } else if (event.key === "/") {
        event.preventDefault();
        if (query) query.focus();
      } else if (event.key === "ArrowDown" || event.key === "j") {
        event.preventDefault();
        show(current + 1, { scroll: true, focus: true });
      } else if (event.key === "ArrowUp" || event.key === "k") {
        event.preventDefault();
        show(current - 1, { scroll: true, focus: true });
      } else if (event.key === "Home" || event.key === "End") {
        event.preventDefault();
        show(event.key === "Home" ? 0 : rows.length - 1, { scroll: true, focus: true });
      } else if ([" ", "PageDown", "PageUp"].includes(event.key)) {
        // The browser scrolls the page itself; the counter follows it.
        releasePending();
      }
    });
    syncOffset();
    syncBand();
    promoteBand();
    mark(currentRow());
  };

  onReady(() => {
    enhanceTimeline();
    enhanceDiff();
    enhanceInlineDiff();
  });
})();
