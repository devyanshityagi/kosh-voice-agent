/* Review mode: leave notes on any part of the Kosh Bank pages (local copy only).
 *
 * Loaded only when the URL has ?review=1, and it stays off unless the server allows saving
 * notes (REVIEW_NOTES=1, never set on the public site). Press "Add note" (or N), click any
 * part of the page and type. Notes get numbered pins, are kept in this browser, and
 * "Save for Claude" writes all of them to review/notes.md in the project folder.
 * Between notes the page works as usual, so you can start a call or switch tabs first.
 */
(() => {
  "use strict";
  if (window.__koshReview) return;
  window.__koshReview = true;

  const API = "/api/review-notes";
  const KEY_NOTES = "kosh.review.notes";
  const KEY_UNSAVED = "kosh.review.unsaved";
  const KEY_BAR = "kosh.review.bar";
  const PAGE = location.pathname;
  const PAGE_NAMES = {
    "/": "Demo page", "/architecture": "Architecture note", "/cards": "Cards page",
    "/eligibility": "Eligibility page", "/apply": "Apply page", "/faq": "FAQ page",
  };
  const pageName = (path) => PAGE_NAMES[path] || (path.startsWith("/cards/") ? `Card page (${path.slice(7)})` : path);
  const TOUCH = matchMedia("(hover: none)").matches; // phones and tablets: tap, and no N shortcut
  const UNSTABLE_CLASS = /^(now|heard|unheard|flash|pending|empty|warn|dev|open|is-checked|asked|done)$/; // state classes: not part of a selector
  // Names for parts of the pages. "@h3" means "use the text of this element's first h3".
  const AREAS = [
    [".topbar", "Top bar"],
    ["section.stage", "Call panel"],
    [".setup", "Call settings"],
    [".controls", "Call buttons"],
    [".tabs", "Tabs"],
    ["#conversation", "Conversation"],
    ["#insights", "Insights"],
    [".footer", "Footer"],
    [".hero", "Header"],
    [".diagram", "Diagram"],
    [".icard", "@h3"],
    [".card", "@h2"],
    [".guard", "@b"],
    [".welcome", "Welcome"],
    ["#prompts", "Suggested questions"],
    [".prompt", "@b"],
    [".history", "Your conversations"],
    [".hist-item", "@.hist-title"],
    [".msg.agent", "Simran's message"],
    [".msg.user", "Your message"],
    [".action", "Activity row"],
    [".summary", "Call summary"],
    [".suggest", "Suggestions"],
    [".composer", "Message box"],
    [".lead", "@.lead-title"],
    [".cat-item", "@b"],
    // cards, eligibility, apply and FAQ pages
    [".site-nav", "Navigation"],
    [".page-head", "Page header"],
    [".cards-tools", "Card filters"],
    [".card-tile", "@.tile-name"],
    [".compare", "Comparison table"],
    [".crumbs", "Breadcrumb"],
    [".detail-hero", "@h1"],
    [".key-facts", "Key facts"],
    [".detail-toc", "On this page"],
    [".dsec", "@h2"],
    [".elig-form", "Eligibility form"],
    [".elig-results", "Results"],
    [".elig-result", "@h3"],
    [".apply-form", "Application form"],
    [".form-step", "@h2"],
    [".apply-aside", "Card summary"],
    [".success", "Application started"],
    [".faq-tools", "FAQ search"],
    [".faq-group", "@h2"],
    [".faq-item", "@summary"],
    [".ask-band", "Talk to Simran band"],
    [".site-foot", "Footer"],
    // architecture note (one slide)
    [".deck-top", "Top bar"],
    [".slide", "@.slide-name"],
    [".slide-foot .note", "@b"],
    [".slide-foot", "Notes"],
  ];

  const clip = (s, n) => {
    s = String(s || "").replace(/\s+/g, " ").trim();
    return s.length > n ? s.slice(0, n - 1) + "…" : s;
  };
  const clamp01 = (v) => Math.min(1, Math.max(0, v));
  // innerText keeps the gaps between blocks ("Find my card “I shop…”"); SVG elements only have textContent
  const textOf = (el) => (el.innerText != null ? el.innerText : el.textContent) || "";
  const uid = () => Math.random().toString(36).slice(2, 9) + Date.now().toString(36).slice(-5);
  const inUI = (el) => !!(el && el.closest && el.closest("#kr-root"));
  const isTyping = (el) => !!(el && (el.isContentEditable || /^(input|textarea|select)$/i.test(el.tagName || "")));
  const withReview = (path) => path + (path.includes("?") ? "&" : "?") + "review=1";
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

  // ------------------------------------------------------------------ notes store
  function readNotes() {
    try {
      const v = JSON.parse(localStorage.getItem(KEY_NOTES) || "[]");
      return Array.isArray(v) ? v.filter((n) => n && typeof n === "object") : [];
    } catch (e) {
      return [];
    }
  }
  let notes = readNotes();
  let unsaved = localStorage.getItem(KEY_UNSAVED) === "1";
  function persist() {
    localStorage.setItem(KEY_NOTES, JSON.stringify(notes));
    unsaved = true;
    localStorage.setItem(KEY_UNSAVED, "1");
  }
  const nextNumber = () => notes.reduce((m, n) => Math.max(m, n.n || 0), 0) + 1;

  // ------------------------------------------------------------------ describing elements
  function ownName(el) {
    const aria = el.getAttribute && el.getAttribute("aria-label");
    if (aria) return clip(aria, 48);
    const text = clip(textOf(el), 48);
    if (text) return "“" + text + "”";
    if (el.localName === "svg") return "icon";
    const cls = [...(el.classList || [])].find((c) => !UNSTABLE_CLASS.test(c));
    return el.localName + (cls ? "." + cls : "");
  }

  function describe(el) {
    const names = [];
    let named = false;
    for (let e = el; e && e.nodeType === 1 && e !== document.body; e = e.parentElement) {
      const hit = AREAS.find(([sel]) => e.matches(sel));
      if (!hit) continue;
      let name = hit[1];
      if (name.startsWith("@")) {
        const h = e.querySelector(name.slice(1));
        name = h ? clip(h.textContent, 40) : null;
      }
      if (name && names[0] !== name) names.unshift(name);
      if (e === el) named = true;
    }
    if (!named) {
      const own = ownName(el);
      if (own && own !== names[names.length - 1]) names.push(own);
    }
    return names.join(" › ") || el.localName;
  }

  function cssPath(el) {
    const parts = [];
    for (let e = el; e && e.nodeType === 1 && e !== document.documentElement; e = e.parentElement) {
      if (e.id) {
        parts.unshift("#" + CSS.escape(e.id));
        break;
      }
      let part = e.localName;
      const cls = [...e.classList].filter((c) => !UNSTABLE_CLASS.test(c) && !c.startsWith("kr-")).slice(0, 3);
      if (cls.length) part += "." + cls.map((c) => CSS.escape(c)).join(".");
      const parent = e.parentElement;
      if (parent) {
        const same = [...parent.children].filter((c) => c.localName === e.localName);
        if (same.length > 1) part += `:nth-of-type(${same.indexOf(e) + 1})`;
      }
      parts.unshift(part);
      if (e === document.body) break;
    }
    return parts.join(" > ");
  }

  function find(note) {
    if (note.page !== PAGE || !note.selector) return null;
    let el = null;
    try {
      el = document.querySelector(note.selector);
    } catch (e) {
      return null;
    }
    // Transcript rows are numbered by position, so a later call reuses the same selectors:
    // only trust one that still holds the text the note was left on.
    // (Compare the start only: a reply that was still arriving when the note was left grows later.)
    if (el && note.selector.startsWith("#transcript") && note.snippet) {
      const start = note.snippet.replace(/…$/, "").slice(0, 60);
      if (!clip(textOf(el), 200).startsWith(start)) return null;
    }
    return el;
  }

  /** The element a click means: the whole icon, button or link rather than a shape inside it. */
  function meaningful(el) {
    if (!el || el.nodeType !== 1 || inUI(el)) return null;
    const icon = el.closest("svg.icon, .logo");
    if (icon) el = icon;
    const control = el.closest("button, a, select, input, textarea, label, [role='tab'], [role='radio']");
    if (control) el = control;
    return el === document.documentElement ? document.body : el;
  }

  function pickAt(x, y) {
    const hit = document.elementsFromPoint(x, y).find((e) => !inUI(e));
    return meaningful(hit);
  }

  function widerOf(el) {
    const p = el && el.parentElement;
    return p && p !== document.documentElement && !inUI(p) ? p : null;
  }

  function context() {
    const ctx = {
      viewport: `${innerWidth}×${innerHeight}`,
      scheme: matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light",
    };
    if (document.body.dataset.phase) ctx.phase = document.body.dataset.phase;
    const status = document.getElementById("status");
    if (status && status.dataset.state) ctx.state = status.dataset.state;
    const tabs = document.querySelector(".tabs");
    const workspace = document.getElementById("workspace");
    if (tabs && workspace && getComputedStyle(tabs).display !== "none") ctx.tab = workspace.dataset.tab;
    if (document.getElementById("devToggle")) ctx.details = document.body.classList.contains("dev");
    return ctx;
  }

  function metaLine(note) {
    return [
      pageName(note.page),
      note.viewport,
      note.phase && note.phase !== "idle" ? "during a call" : null,
      note.tab ? note.tab + " tab" : null,
      note.scheme === "dark" ? "dark mode" : null,
    ].filter(Boolean).join(" · ");
  }

  // ------------------------------------------------------------------ UI
  const style = document.createElement("style");
  style.id = "kr-style";
  style.textContent = `
html.kr-placing, html.kr-placing body, html.kr-placing body * { cursor: crosshair !important; }
html.kr-placing #kr-root, html.kr-placing #kr-root * { cursor: auto !important; }
#kr-root button, #kr-root a, html.kr-placing #kr-root button { cursor: pointer !important; }
#kr-root { font: 500 13.5px/1.45 "Inter Variable", Inter, ui-sans-serif, system-ui, "Segoe UI", sans-serif; color: #f2f3ff; -webkit-font-smoothing: antialiased; }
#kr-root *, #kr-root *::before, #kr-root *::after { box-sizing: border-box; }
#kr-root [hidden] { display: none !important; }
#kr-root button { font: inherit; color: inherit; margin: 0; }
#kr-root :focus-visible { outline: 2px solid #f5b54f; outline-offset: 2px; }
.kr-layer { position: fixed; inset: 0; z-index: 2147483001; pointer-events: none; }
.kr-pin { position: absolute; left: 0; top: 0; width: 26px; height: 26px; padding: 0; border-radius: 50% 50% 50% 3px; border: 2px solid #fff;
  display: grid; place-items: center; background: #f5b54f; color: #241a00; font-size: 12px; font-weight: 800; line-height: 1;
  box-shadow: 0 4px 14px -2px rgba(0,0,0,.45), 0 0 0 3px rgba(245,181,79,.3); pointer-events: auto; }
.kr-pin:hover { box-shadow: 0 4px 14px -2px rgba(0,0,0,.45), 0 0 0 5px rgba(245,181,79,.45); }
.kr-pin-active, .kr-ping { animation: kr-pulse 1.1s ease-out infinite; }
.kr-ping { animation-iteration-count: 3; }
@keyframes kr-pulse { 0% { box-shadow: 0 0 0 0 rgba(245,181,79,.75); } 100% { box-shadow: 0 0 0 16px rgba(245,181,79,0); } }
.kr-hl { position: fixed; z-index: 2147483000; pointer-events: none; border: 2px solid #f5b54f; border-radius: 8px; background: rgba(245,181,79,.1); }
.kr-hl.kr-focus { box-shadow: 0 0 0 100vmax rgba(8,10,25,.28); }
.kr-hl-label { position: absolute; left: -2px; bottom: 100%; margin-bottom: 4px; max-width: min(440px, 90vw); padding: 3px 8px; border-radius: 6px;
  background: #f5b54f; color: #241a00; font-size: 12px; font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.kr-hl.kr-below .kr-hl-label { bottom: auto; top: 100%; margin: 4px 0 0; }
.kr-scrim { position: fixed; inset: 0; z-index: 2147483002; }
.kr-pop { position: fixed; z-index: 2147483004; padding: 14px; border-radius: 16px; background: #14172e; border: 1px solid rgba(255,255,255,.14);
  box-shadow: 0 24px 60px -18px rgba(0,0,0,.75); }
.kr-pop-head { display: flex; align-items: center; gap: 9px; margin-bottom: 10px; min-width: 0; }
.kr-pop-n, .kr-item-n { flex: none; width: 24px; height: 24px; padding: 0; border: 0; border-radius: 50%; display: grid; place-items: center;
  background: #f5b54f; color: #241a00; font-weight: 800; font-size: 12px; line-height: 1; }
.kr-pop-title { font-size: 12.5px; color: #c9cbe6; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.kr-text { display: block; width: 100%; min-height: 96px; resize: vertical; margin: 0; padding: 10px 12px; border-radius: 10px;
  border: 1px solid rgba(255,255,255,.16); background: #0d1024; color: #fff; font: inherit; font-size: 14px; line-height: 1.5; outline: none; }
.kr-text:focus { border-color: #f5b54f; box-shadow: 0 0 0 3px rgba(245,181,79,.25); }
.kr-text::placeholder { color: #8b8fb0; }
.kr-pop-actions { display: flex; align-items: center; gap: 6px; margin-top: 10px; }
.kr-grow { flex: 1; }
.kr-hint { margin: 8px 0 0; font-size: 11.5px; color: #8b8fb0; }
.kr-btn { display: inline-flex; align-items: center; gap: 6px; height: 34px; padding: 0 12px; border-radius: 10px; border: 1px solid rgba(255,255,255,.14);
  background: rgba(255,255,255,.06); font-size: 13px; font-weight: 650; white-space: nowrap; }
.kr-btn:hover { background: rgba(255,255,255,.12); }
.kr-btn:disabled { opacity: .5; }
.kr-primary { background: #f5b54f; border-color: #f5b54f; color: #241a00 !important; }
.kr-primary:hover { background: #ffc566; }
.kr-btn[aria-pressed="true"] { background: #fff; border-color: #fff; color: #14172e !important; }
.kr-icon { width: 34px; height: 34px; padding: 0; border: 0; border-radius: 10px; background: transparent; display: grid; place-items: center;
  font-size: 17px; line-height: 1; color: #c9cbe6 !important; }
.kr-icon:hover { background: rgba(255,255,255,.1); color: #fff !important; }
.kr-link { border: 0; background: none; padding: 4px 6px; border-radius: 6px; font-size: 12.5px; font-weight: 650; color: #c9cbe6 !important; text-decoration: none; }
.kr-link:hover { background: rgba(255,255,255,.08); color: #fff !important; }
.kr-danger { color: #ff9a9a !important; }
.kr-bar { position: fixed; left: 50%; bottom: 14px; transform: translateX(-50%); z-index: 2147483003; display: flex; align-items: center; gap: 6px;
  padding: 6px; border-radius: 16px; background: #14172e; border: 1px solid rgba(255,255,255,.14); box-shadow: 0 18px 44px -14px rgba(0,0,0,.65); }
#kr-root.kr-top .kr-bar { bottom: auto; top: 10px; }
.kr-tag { padding: 0 6px 0 8px; font-size: 11px; font-weight: 800; letter-spacing: .08em; text-transform: uppercase; color: #f5b54f; }
.kr-dot { width: 8px; height: 8px; border-radius: 50%; background: #f5b54f; display: inline-block; }
.kr-short { display: none; }
.kr-list { position: fixed; top: 0; right: 0; bottom: 0; z-index: 2147483005; width: min(380px, 100vw); display: flex; flex-direction: column;
  background: #14172e; border-left: 1px solid rgba(255,255,255,.12); box-shadow: -24px 0 60px -24px rgba(0,0,0,.6); }
.kr-list-head { display: flex; align-items: center; gap: 4px; padding: 12px 10px 12px 16px; border-bottom: 1px solid rgba(255,255,255,.1); }
.kr-list-head b { font-size: 15px; }
.kr-items { list-style: none; margin: 0; padding: 8px; overflow-y: auto; flex: 1; display: grid; align-content: start; gap: 6px; }
.kr-item { display: grid; grid-template-columns: 24px minmax(0, 1fr); gap: 4px 10px; padding: 10px; border-radius: 12px;
  background: rgba(255,255,255,.04); border: 1px solid rgba(255,255,255,.07); }
.kr-item-label { font-size: 12px; color: #a9acd0; overflow-wrap: anywhere; }
.kr-item-text { margin-top: 2px; font-size: 14px; color: #fff; white-space: pre-wrap; overflow-wrap: anywhere; }
.kr-item-meta { margin-top: 4px; font-size: 11.5px; color: #8b8fb0; }
.kr-item-actions { grid-column: 2; display: flex; gap: 2px; margin-left: -6px; }
.kr-empty { margin: 0; padding: 18px 16px; color: #a9acd0; font-size: 13.5px; }
.kr-toast { position: fixed; left: 50%; bottom: 72px; transform: translateX(-50%); z-index: 2147483006; width: max-content; max-width: min(520px, 92vw);
  padding: 10px 14px; border-radius: 12px; background: #23274a; border: 1px solid rgba(255,255,255,.14); box-shadow: 0 18px 44px -14px rgba(0,0,0,.6);
  font-size: 13.5px; text-align: center; pointer-events: none; }
#kr-root.kr-top .kr-toast { bottom: auto; top: 66px; }
.kr-toast.kr-error { background: #4a1d24; border-color: rgba(255,120,120,.4); }
.kr-shake { animation: kr-shake .3s; }
@keyframes kr-shake { 25% { transform: translateX(-5px); } 75% { transform: translateX(5px); } }
@media (max-width: 600px) {
  .kr-long, .kr-tag { display: none; }
  .kr-short { display: inline; }
  .kr-bar { gap: 4px; padding: 5px; }
  .kr-list { width: 100vw; border-left: 0; }
}
@media (prefers-reduced-motion: reduce) { .kr-pin-active, .kr-ping, .kr-shake { animation: none !important; } }
`;

  const root = document.createElement("div");
  root.id = "kr-root";
  root.innerHTML = `
    <div class="kr-layer"></div>
    <div class="kr-hl" hidden><span class="kr-hl-label"></span></div>
    <div class="kr-scrim" hidden></div>
    <div class="kr-pop" role="dialog" aria-modal="true" aria-labelledby="kr-pop-title" hidden>
      <div class="kr-pop-head"><span class="kr-pop-n"></span><span class="kr-pop-title" id="kr-pop-title"></span></div>
      <textarea class="kr-text" rows="4" maxlength="4000" placeholder="What should change here?" aria-label="Note"></textarea>
      <div class="kr-pop-actions">
        <button type="button" class="kr-link" data-kr="wider" title="Choose the surrounding area instead">Wider area</button>
        <button type="button" class="kr-link kr-danger" data-kr="delete">Delete</button>
        <span class="kr-grow"></span>
        <button type="button" class="kr-btn" data-kr="cancel">Cancel</button>
        <button type="button" class="kr-btn kr-primary" data-kr="ok">Save note</button>
      </div>
      <p class="kr-hint">Ctrl+Enter saves · Esc cancels</p>
    </div>
    <aside class="kr-list" aria-label="Review notes" hidden>
      <div class="kr-list-head">
        <b>Notes</b>
        <span class="kr-grow"></span>
        <button type="button" class="kr-link" data-kr="copy">Copy as text</button>
        <button type="button" class="kr-link kr-danger" data-kr="clear">Clear all</button>
        <button type="button" class="kr-icon" data-kr="close-list" aria-label="Close the notes list">×</button>
      </div>
      <ol class="kr-items"></ol>
      <p class="kr-empty">No notes yet. Press “Add note”, then pick any part of the page.</p>
    </aside>
    <div class="kr-bar" role="toolbar" aria-label="Review mode">
      <span class="kr-tag">Review</span>
      <button type="button" class="kr-btn kr-primary" data-kr="add" aria-pressed="false" title="Add a note (N)">+ <span class="kr-long">Add note</span><span class="kr-short">Note</span></button>
      <button type="button" class="kr-btn" data-kr="list" aria-expanded="false" title="See all notes"><span class="kr-count">0</span><span class="kr-long kr-count-word"> notes</span></button>
      <button type="button" class="kr-btn" data-kr="save" title="Save all notes to review/notes.md for Claude"><i class="kr-dot" hidden></i><span class="kr-long">Save for Claude</span><span class="kr-short">Save</span></button>
      <button type="button" class="kr-icon" data-kr="move" title="Move this bar to the other edge" aria-label="Move this bar to the other edge">⇅</button>
      <button type="button" class="kr-icon" data-kr="exit" title="Leave review mode" aria-label="Leave review mode">×</button>
    </div>
    <div class="kr-toast" role="status" aria-live="polite" hidden></div>`;

  const $ = (sel) => root.querySelector(sel);
  const button = (name) => root.querySelector(`[data-kr="${name}"]`);
  const layer = $(".kr-layer");
  const hl = $(".kr-hl");
  const hlLabel = $(".kr-hl-label");
  const scrim = $(".kr-scrim");
  const pop = $(".kr-pop");
  const popN = $(".kr-pop-n");
  const popTitle = $(".kr-pop-title");
  const textBox = $(".kr-text");
  const list = $(".kr-list");
  const items = $(".kr-items");
  const empty = $(".kr-empty");
  const toastEl = $(".kr-toast");
  if (TOUCH) $(".kr-hint").hidden = true; // keyboard shortcuts mean nothing on a phone

  let placing = false;
  let hoverEl = null;
  let editing = null; // { note, isNew, el, px, py, retargeted }
  let flashUntil = 0;
  let flashEl = null;

  let toastTimer = 0;
  let toastKind = "";
  function toast(message, isError = false, kind = "") {
    toastEl.textContent = message;
    toastEl.classList.toggle("kr-error", isError);
    toastEl.hidden = false;
    toastKind = kind;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.hidden = true; }, isError ? 7000 : 4200);
  }
  function hideToast(kind = "") {
    if (kind && kind !== toastKind) return;
    clearTimeout(toastTimer);
    toastEl.hidden = true;
  }

  function showHighlight(el, label, focus = false) {
    const r = el && el.getBoundingClientRect();
    if (!r || (!r.width && !r.height)) {
      hl.hidden = true;
      return;
    }
    hl.hidden = false;
    hl.style.left = r.left - 3 + "px";
    hl.style.top = r.top - 3 + "px";
    hl.style.width = r.width + 6 + "px";
    hl.style.height = r.height + 6 + "px";
    hl.classList.toggle("kr-below", r.top < 32);
    hl.classList.toggle("kr-focus", focus);
    hlLabel.textContent = label == null ? describe(el) : label;
  }

  function refreshHighlight() {
    if (editing && editing.el) showHighlight(editing.el, popTitle.textContent, true);
    else if (placing && hoverEl) showHighlight(hoverEl);
    else if (flashEl && Date.now() < flashUntil) showHighlight(flashEl);
    else hl.hidden = true;
  }

  // ------------------------------------------------------------------ placing a note
  function setPlacing(on) {
    placing = on;
    document.documentElement.classList.toggle("kr-placing", on);
    button("add").setAttribute("aria-pressed", String(on));
    hoverEl = null;
    if (on) {
      toggleList(false);
      toast(TOUCH ? "Tap the part of the page you want to comment on." : "Click the part of the page you want to comment on. Esc cancels.", false, "placing");
    } else {
      hideToast("placing");
    }
    refreshHighlight();
  }

  // While placing, the page must not react: swallow presses and clicks before the app sees them.
  const swallow = (ev) => {
    if (!placing || inUI(ev.target)) return false;
    ev.preventDefault();
    ev.stopPropagation();
    ev.stopImmediatePropagation();
    return true;
  };
  ["pointerdown", "mousedown", "pointerup", "mouseup", "dblclick", "auxclick", "contextmenu"].forEach((type) => {
    window.addEventListener(type, swallow, true);
  });
  window.addEventListener("click", (ev) => {
    if (!swallow(ev)) return;
    setPlacing(false);
    if (ev.detail === 0) {
      // A click from the keyboard (Enter or Space on a focused control) has no pointer position.
      const el = meaningful(ev.target);
      const r = el && el.getBoundingClientRect();
      if (el) openEditor({ isNew: true, el, px: r.left + r.width / 2, py: r.top + r.height / 2 });
      return;
    }
    const el = pickAt(ev.clientX, ev.clientY);
    if (el) openEditor({ isNew: true, el, px: ev.clientX, py: ev.clientY });
  }, true);
  window.addEventListener("pointermove", (ev) => {
    if (!placing) return;
    const el = pickAt(ev.clientX, ev.clientY);
    if (el !== hoverEl) {
      hoverEl = el;
      refreshHighlight();
    }
  }, { passive: true });

  // ------------------------------------------------------------------ editing a note
  function placePopover(px, py) {
    const w = Math.min(340, innerWidth - 16);
    pop.style.width = w + "px";
    const h = pop.offsetHeight || 200;
    // keep clear of the review bar: above it when it sits at the bottom, below it at the top
    const bar = $(".kr-bar").getBoundingClientRect();
    const barOnTop = root.classList.contains("kr-top");
    const minY = barOnTop ? bar.bottom + 8 : 8;
    const maxY = barOnTop ? innerHeight - 8 : bar.top - 8;
    let x;
    let y;
    if (innerWidth < 600 || px == null) {
      x = (innerWidth - w) / 2;
      y = px == null ? Math.max(minY, (innerHeight - h) / 3) : minY;
    } else {
      x = px + 18;
      y = py + 18;
      if (x + w > innerWidth - 8) x = px - w - 18;
      if (y + h > maxY) y = maxY - h;
      x = Math.max(8, x);
      y = Math.max(minY, y);
    }
    pop.style.left = Math.round(x) + "px";
    pop.style.top = Math.round(y) + "px";
  }

  function openEditor({ note, isNew, el, px, py }) {
    if (placing) setPlacing(false);
    if (editing) closeEditor();
    hideToast();
    const draft = note || { id: uid(), n: nextNumber(), page: PAGE };
    editing = { note: draft, isNew: !!isNew, el: el || null, px, py, retargeted: false };
    popN.textContent = draft.n;
    popTitle.textContent = el ? describe(el) : draft.label || "Note";
    textBox.value = draft.text || "";
    button("delete").hidden = !!isNew;
    button("wider").hidden = !widerOf(el);
    scrim.hidden = false;
    pop.hidden = false;
    placePopover(px, py);
    renderPins();
    refreshHighlight();
    setTimeout(() => textBox.focus(), 0);
  }

  function closeEditor() {
    editing = null;
    pop.hidden = true;
    scrim.hidden = true;
    renderPins();
    refreshHighlight();
  }

  function saveEditor() {
    if (!editing) return;
    const value = textBox.value.trim();
    if (!value) {
      pop.classList.remove("kr-shake");
      void pop.offsetWidth;
      pop.classList.add("kr-shake");
      textBox.focus();
      return;
    }
    const { note, isNew, el, px, py, retargeted } = editing;
    note.text = value;
    if (el && (isNew || retargeted)) {
      const r = el.getBoundingClientRect();
      note.selector = cssPath(el);
      note.label = describe(el);
      const snippet = clip(textOf(el), 200);
      if (snippet) note.snippet = snippet;
      else delete note.snippet;
      note.fx = r.width ? +clamp01((px - r.left) / r.width).toFixed(4) : 0.5;
      note.fy = r.height ? +clamp01((py - r.top) / r.height).toFixed(4) : 0.5;
    }
    if (isNew) {
      Object.assign(note, context(), { time: new Date().toISOString() });
      notes.push(note);
    }
    persist();
    closeEditor();
    render();
    toast(isNew ? `Note ${note.n} added. Save for Claude when you're done.` : `Note ${note.n} updated.`);
  }

  function removeNote(note) {
    notes = notes.filter((n) => n !== note && n.id !== note.id);
    persist();
    render();
    toast(`Note ${note.n} deleted.`);
  }

  textBox.addEventListener("keydown", (ev) => {
    ev.stopPropagation(); // keep the page's own shortcuts out of the note box
    if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) {
      ev.preventDefault();
      saveEditor();
    } else if (ev.key === "Escape") {
      ev.preventDefault();
      closeEditor();
    }
  });
  scrim.addEventListener("click", () => {
    if (!textBox.value.trim()) closeEditor();
    else textBox.focus();
  });

  // ------------------------------------------------------------------ pins
  function pinPoint(note) {
    if (editing && editing.note === note) return [editing.px, editing.py];
    const el = find(note);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    if (!r.width && !r.height) return null;
    const x = r.left + (note.fx == null ? 0.5 : note.fx) * r.width;
    const y = r.top + (note.fy == null ? 0.5 : note.fy) * r.height;
    return visibleAt(el, x, y) ? [x, y] : null;
  }

  /** Is (x, y) on screen and not clipped away by a scrolling panel around the element? */
  function visibleAt(el, x, y) {
    if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return false;
    for (let e = el.parentElement; e && e !== document.documentElement; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.visibility === "hidden") return false;
      if (cs.overflowX !== "visible" || cs.overflowY !== "visible") {
        const r = e.getBoundingClientRect();
        if (x < r.left - 1 || x > r.right + 1 || y < r.top - 1 || y > r.bottom + 1) return false;
      }
    }
    return true;
  }

  function renderPins() {
    const shown = notes.filter((n) => n.page === PAGE);
    if (editing && editing.isNew) shown.push(editing.note);
    layer.replaceChildren(...shown.map((note) => {
      const pin = document.createElement("button");
      pin.type = "button";
      pin.className = "kr-pin" + (editing && editing.note === note ? " kr-pin-active" : "");
      pin.textContent = note.n;
      pin.title = note.text ? clip(note.text, 160) : "New note";
      pin.setAttribute("aria-label", `Note ${note.n}` + (note.text ? `: ${clip(note.text, 80)}` : ""));
      pin._note = note;
      return pin;
    }));
    positionPins();
  }

  function positionPins() {
    for (const pin of layer.children) {
      const point = pinPoint(pin._note);
      pin.hidden = !point;
      // the square corner (bottom left) marks the spot
      if (point) pin.style.transform = `translate(${Math.round(point[0]) - 1}px, ${Math.round(point[1]) - 25}px)`;
    }
  }

  layer.addEventListener("click", (ev) => {
    const pin = ev.target.closest(".kr-pin");
    if (!pin || editing) return;
    const r = pin.getBoundingClientRect();
    openEditor({ note: pin._note, isNew: false, el: find(pin._note), px: r.left + r.width / 2, py: r.top + r.height / 2 });
  });

  function showNote(note) {
    if (note.page !== PAGE) {
      if (/^\/(?!\/)/.test(note.page || "")) location.href = withReview(note.page); // this site's own pages only
      return;
    }
    const el = find(note);
    if (el) document.dispatchEvent(new CustomEvent("kr:reveal", { detail: el })); // a slide deck shows the slide that holds it
    const r = el && el.getBoundingClientRect();
    if (!el || (!r.width && !r.height)) {
      const hint = note.phase && note.phase !== "idle" ? "It was left during a call."
        : note.tab === "insights" ? "Try the Insights tab." : "It may need another state of the page.";
      toast(`Note ${note.n}'s spot isn't on screen right now. ${hint}`);
      return;
    }
    if (innerWidth < 600) toggleList(false);
    el.scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    flashEl = el;
    flashUntil = Date.now() + 1800;
    setTimeout(() => {
      const pin = [...layer.children].find((p) => p._note === note);
      if (pin) {
        pin.classList.remove("kr-ping");
        void pin.offsetWidth;
        pin.classList.add("kr-ping");
      }
      refreshHighlight();
    }, 350);
    setTimeout(refreshHighlight, 1900);
  }

  // ------------------------------------------------------------------ list, saving, copying
  function toggleList(show = list.hidden) {
    list.hidden = !show;
    button("list").setAttribute("aria-expanded", String(show));
    if (show) renderList();
  }

  function renderList() {
    const sorted = [...notes].sort((a, b) => (a.n || 0) - (b.n || 0));
    items.replaceChildren(...sorted.map((note) => {
      const li = document.createElement("li");
      li.className = "kr-item";
      li._note = note;
      const num = document.createElement("button");
      num.type = "button";
      num.className = "kr-item-n";
      num.dataset.act = "show";
      num.title = note.page === PAGE ? "Show on the page" : `Open ${pageName(note.page)}`;
      num.textContent = note.n;
      const body = document.createElement("div");
      const label = document.createElement("div");
      label.className = "kr-item-label";
      label.textContent = note.label || "Note";
      const text = document.createElement("div");
      text.className = "kr-item-text";
      text.textContent = note.text;
      const meta = document.createElement("div");
      meta.className = "kr-item-meta";
      meta.textContent = metaLine(note);
      body.append(label, text, meta);
      const actions = document.createElement("div");
      actions.className = "kr-item-actions";
      const act = (name, cls, caption) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = cls;
        b.dataset.act = name;
        b.textContent = caption;
        return b;
      };
      if (note.page === PAGE) actions.append(act("edit", "kr-link", "Edit"));
      else actions.append(act("show", "kr-link", `Open ${pageName(note.page)}`));
      actions.append(act("delete", "kr-link kr-danger", "Delete"));
      li.append(num, body, actions);
      return li;
    }));
    empty.hidden = notes.length > 0;
  }

  items.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-act]");
    if (!b) return;
    const note = b.closest(".kr-item")._note;
    if (b.dataset.act === "show") showNote(note);
    else if (b.dataset.act === "delete") removeNote(note);
    else if (b.dataset.act === "edit") {
      if (innerWidth < 600) toggleList(false);
      const point = pinPoint(note);
      openEditor({ note, isNew: false, el: find(note), px: point ? point[0] : null, py: point ? point[1] : null });
    }
  });

  async function saveAll() {
    const save = button("save");
    save.disabled = true;
    try {
      const res = await fetch(API, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ notes }),
      });
      if (!res.ok) throw new Error("HTTP " + res.status);
      const data = await res.json();
      unsaved = false;
      localStorage.setItem(KEY_UNSAVED, "0");
      renderBar();
      toast(`Saved ${plural(data.saved, "note")} to review/notes.md. Tell Claude in the chat when you're ready.`);
    } catch (e) {
      toast("Couldn't save the notes. Is the local server still running? “Copy as text” in the notes list works too.", true);
    } finally {
      save.disabled = false;
    }
  }

  function asText() {
    const sorted = [...notes].sort((a, b) => (a.n || 0) - (b.n || 0));
    if (!sorted.length) return "No notes.";
    return "Review notes\n\n" + sorted.map((n) => `${n.n}. ${n.label || "Note"}\n   ${String(n.text || "").replace(/\n/g, "\n   ")}\n   (${metaLine(n)})`).join("\n\n");
  }

  async function copyAll() {
    const text = asText();
    try {
      await navigator.clipboard.writeText(text);
    } catch (e) {
      const ta = document.createElement("textarea");
      ta.value = text;
      root.append(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    toast("Notes copied. You can paste them into the chat.");
  }

  function renderBar() {
    $(".kr-count").textContent = notes.length;
    $(".kr-count-word").textContent = notes.length === 1 ? " note" : " notes";
    $(".kr-dot").hidden = !unsaved;
    button("save").title = unsaved ? "Unsaved changes: save all notes to review/notes.md for Claude" : "Save all notes to review/notes.md for Claude";
  }

  function render() {
    renderBar();
    renderPins();
    if (!list.hidden) renderList();
  }

  root.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-kr]");
    if (!b) return;
    switch (b.dataset.kr) {
      case "add":
        if (editing) textBox.focus(); // finish the open note first
        else setPlacing(!placing);
        break;
      case "list": toggleList(); break;
      case "close-list": toggleList(false); break;
      case "save": saveAll(); break;
      case "copy": copyAll(); break;
      case "clear":
        if (notes.length && window.confirm(`Delete all ${plural(notes.length, "note")}? The saved file keeps its last copy until you save again.`)) {
          notes = [];
          persist();
          render();
        }
        break;
      case "move": {
        const top = root.classList.toggle("kr-top");
        localStorage.setItem(KEY_BAR, top ? "top" : "bottom");
        break;
      }
      case "exit": location.href = location.pathname + location.hash; break;
      case "ok": saveEditor(); break;
      case "cancel": closeEditor(); break;
      case "delete": if (editing) { const note = editing.note; closeEditor(); removeNote(note); } break;
      case "wider": {
        const parent = editing && widerOf(editing.el);
        if (parent) {
          editing.el = parent;
          editing.retargeted = true;
          popTitle.textContent = describe(parent);
          button("wider").hidden = !widerOf(parent);
          refreshHighlight();
          textBox.focus();
        }
        break;
      }
      default: break;
    }
  });

  window.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      if (placing) {
        ev.preventDefault();
        setPlacing(false);
      } else if (editing) {
        closeEditor();
      } else if (!list.hidden) {
        toggleList(false);
      }
      return;
    }
    if ((ev.key === "n" || ev.key === "N") && !ev.ctrlKey && !ev.metaKey && !ev.altKey && !editing && !isTyping(ev.target)) {
      ev.preventDefault();
      setPlacing(!placing);
    }
  }, true);

  /** Keep review mode on when moving between the demo and the architecture note. */
  function keepReviewOnLinks() {
    for (const a of document.querySelectorAll('a[href^="/"]')) {
      if (inUI(a)) continue;
      const url = new URL(a.getAttribute("href"), location.origin);
      if (url.pathname.startsWith("/static/") || url.pathname.startsWith("/api/")) continue;
      url.searchParams.set("review", "1");
      a.setAttribute("href", url.pathname + url.search + url.hash);
    }
  }

  let frame = 0;
  function schedule() {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      positionPins();
      refreshHighlight();
    });
  }

  function start() {
    document.head.append(style);
    document.body.append(root);
    if (localStorage.getItem(KEY_BAR) === "top") root.classList.add("kr-top");
    keepReviewOnLinks();
    render();
    window.addEventListener("scroll", schedule, true);
    window.addEventListener("resize", schedule);
    setInterval(schedule, 300); // the page changes under the pins: new messages, tabs, panels
    const add = TOUCH ? "“Add note”" : "“Add note” (or N)";
    toast(notes.length
      ? `Review mode · ${plural(notes.length, "note")} so far. Press ${add} to add more.`
      : `Review mode: press ${add}, then ${TOUCH ? "tap" : "click"} any part of the page.`);
  }

  function notice(message) {
    const n = document.createElement("div");
    n.setAttribute("role", "status");
    n.textContent = message;
    n.style.cssText = "position:fixed;left:50%;bottom:20px;transform:translateX(-50%);z-index:2147483006;max-width:92vw;" +
      "padding:10px 14px;border-radius:12px;background:#23274a;color:#fff;font:500 13.5px/1.45 system-ui,sans-serif;box-shadow:0 18px 44px -14px rgba(0,0,0,.6)";
    document.body.append(n);
    setTimeout(() => n.remove(), 6000);
  }

  fetch(API, { cache: "no-store" })
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null)
    .then((info) => {
      if (info && info.enabled) start();
      else notice("Review mode works only on the local copy of this site, started with REVIEW_NOTES=1.");
    });
})();
