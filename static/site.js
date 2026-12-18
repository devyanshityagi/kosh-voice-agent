/* Kosh Bank self-serve pages: cards, card details, eligibility, apply and FAQ.
 *
 * One page shell (site.html) serves /cards, /cards/<id>, /eligibility, /apply and /faq. This
 * script draws the section the address names, from the same data and rules the voice agent
 * uses: /api/catalog, /api/faq, /api/eligibility and /api/applications. No model is called on
 * these pages, so they cost no API credit.
 */
(() => {
  "use strict";

  const main = document.getElementById("main");
  const PATH = location.pathname.replace(/\/+$/, "") || "/";
  const [, SECTION = "", ITEM = "", ...EXTRA] = PATH.split("/");
  // Only /cards/<id> has a second part; anything longer, or unknown, is "Page not found".
  const KNOWN_PAGE = ["cards", "eligibility", "apply", "faq"].includes(SECTION) && !EXTRA.length && (!ITEM || SECTION === "cards");
  const PARAMS = new URLSearchParams(location.search);
  const REVIEW = PARAMS.get("review") === "1";
  const PROFILE_KEY = "kosh.profile"; // how you earn and your income, kept for this tab only

  // ------------------------------------------------------------------ labels
  const CARD_LABELS = {
    freedom: "Everyday", cashback_plus: "Cashback", voyager: "Travel", signature: "Lifestyle",
    reserve: "Metal", secure: "Secured", business_edge: "Business",
  };
  const CATEGORY = {
    online_shopping: "Online shopping", groceries: "Groceries", dining_entertainment: "Dining and entertainment",
    travel: "Travel", upi_everyday: "UPI and everyday", business: "Business spends", fuel: "Fuel", other: "Everything else",
  };
  const EMPLOYMENT = [
    ["salaried", "Salaried"], ["self_employed", "Self-employed"], ["student", "Student"],
    ["homemaker", "Homemaker"], ["retired", "Retired"], ["other", "Other"],
  ];
  const EMPLOYMENT_NAME = Object.fromEntries(EMPLOYMENT);
  const STATUS = {
    likely: { label: "Likely eligible", tone: "ok", icon: "check", rank: 0 },
    borderline: { label: "Borderline", tone: "warn", icon: "alert", rank: 1 },
    need_more_info: { label: "Needs a few details", tone: "info", icon: "info", rank: 2 },
    unlikely: { label: "Unlikely to qualify", tone: "bad", icon: "alert", rank: 3 },
  };
  const MISSING = {
    employment_type: "how you earn", monthly_income_inr: "your monthly income",
    "annual_itr_inr or monthly_income_inr": "your yearly income",
  };
  const FILTERS = [
    ["all", "All cards", () => true],
    ["free", "Lifetime free", (c) => c.annual_fee_inr === 0],
    ["cashback", "Cashback", (c) => c.reward_type === "cashback"],
    // Built for travel: a low forex markup or air miles (Voyager, Reserve). Premium is the tier.
    ["travel", "Travel", (c) => c.forex_markup_pct <= 1.5 || c.reward_type === "miles"],
    ["premium", "Premium", (c) => /premium/i.test(c.tier)],
    ["first", "First card", (c) => c.eligibility.new_to_credit_ok],
    ["business", "Business", (c) => c.eligibility.employment_types.join() === "self_employed"],
  ];

  // ------------------------------------------------------------------ helpers
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }
  const SVG_NS = "http://www.w3.org/2000/svg";
  function icon(name, cls) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", "icon" + (cls ? " " + cls : ""));
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(SVG_NS, "use");
    use.setAttribute("href", "#i-" + name);
    svg.append(use);
    return svg;
  }
  const add = (node, parts) => {
    for (const p of parts) if (p !== null && p !== undefined && p !== false) node.append(typeof p === "string" ? document.createTextNode(p) : p);
    return node;
  };
  // Links inside the site keep review mode on while it is in use.
  function withReview(href) {
    if (!REVIEW || !href.startsWith("/")) return href;
    const url = new URL(href, location.origin);
    url.searchParams.set("review", "1");
    return url.pathname + url.search + url.hash;
  }
  function link(href, cls, ...parts) {
    const a = add(el("a", cls), parts);
    a.href = withReview(href);
    return a;
  }
  function button(cls, ...parts) {
    const b = add(el("button", cls), parts);
    b.type = "button";
    return b;
  }
  const capitalise = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);
  // A hand-typed address can hold a broken %-escape; read it as it is rather than failing.
  function safeDecode(s) {
    try { return decodeURIComponent(s); } catch (e) { return s; }
  }
  function rupees(amount) {
    if (amount === null || amount === undefined || Number.isNaN(Number(amount))) return "–";
    const a = Number(amount);
    if (a >= 1e7) return `₹${+(a / 1e7).toFixed(2)} crore`;
    if (a >= 1e5) return `₹${+(a / 1e5).toFixed(2)} lakh`;
    return "₹" + Math.round(a).toLocaleString("en-IN");
  }
  const pct = (n) => `${Math.round(n * 100) / 100}%`;
  const askHref = (question) => "/?ask=" + encodeURIComponent(question);
  function setTitle(title) { document.title = title ? `${title} · Kosh Bank` : "Kosh Bank credit cards"; }
  function readProfile() {
    try { return JSON.parse(sessionStorage.getItem(PROFILE_KEY) || "{}") || {}; } catch (e) { return {}; }
  }
  function saveProfile(profile) {
    try { sessionStorage.setItem(PROFILE_KEY, JSON.stringify(profile)); } catch (e) { /* storage off */ }
  }

  async function getJSON(url) {
    const r = await fetch(url, { headers: { accept: "application/json" } });
    if (!r.ok) throw new Error("HTTP " + r.status);
    return r.json();
  }
  async function postJSON(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    let data = null;
    try { data = await r.json(); } catch (e) { /* no JSON body */ }
    return { status: r.status, data };
  }

  // ------------------------------------------------------------------ card facts
  const feeText = (c) => (c.annual_fee_inr === 0 ? "Lifetime free" : `${rupees(c.annual_fee_inr)} + GST`);
  const joiningText = (c) => (c.joining_fee_inr === 0 ? "None" : `${rupees(c.joining_fee_inr)} + GST`);
  const topRate = (c) => Math.max(...Object.values(c.reward_rates_pct));
  const rewardsShort = (c) => (c.reward_type === "cashback"
    ? `Up to ${pct(topRate(c))} cashback`
    : `Up to ${pct(topRate(c))} back in ${c.reward_type === "miles" ? "miles" : "points"}`);
  const capText = (c) => (c.reward_monthly_cap_inr ? `Capped at ${rupees(c.reward_monthly_cap_inr)} a month` : "No monthly cap");
  const waiverText = (c) => {
    if (c.annual_fee_inr === 0) return "No joining or annual fee";
    return c.fee_waiver_annual_spend_inr ? `Waived when you spend ${rupees(c.fee_waiver_annual_spend_inr)} a year` : "";
  };
  // 99 in the data means unlimited.
  function loungeDetail(c) {
    const d = c.lounge_domestic_per_year || 0;
    const i = c.lounge_international_per_year || 0;
    if (!d && !i) return "No lounge access";
    if (d >= 99 && i >= 99) return "Unlimited, in India and abroad";
    const part = (n, where) => (n >= 99 ? `unlimited ${where}` : `${n} ${where}`);
    const parts = [];
    if (d) parts.push(part(d, "domestic"));
    if (i) parts.push(part(i, "international"));
    const counted = (d && d < 99) || (i && i < 99);
    return capitalise(parts.join(" and ")) + (counted ? " visits a year" : "");
  }
  function loungeShort(c) {
    const d = c.lounge_domestic_per_year || 0;
    const i = c.lounge_international_per_year || 0;
    if (!d && !i) return "None";
    if (d >= 99 && i >= 99) return "Unlimited";
    if (d >= 99) return i ? `Unlimited + ${i} abroad` : "Unlimited in India";
    return `${d + i} visits a year`;
  }
  function employmentText(c) {
    const types = c.eligibility.employment_types;
    if (types.length === EMPLOYMENT.length) return "Anyone, including students and homemakers";
    return capitalise(types.map((t) => EMPLOYMENT_NAME[t].toLowerCase()).join(", ").replace(/, ([^,]*)$/, " and $1"));
  }
  function incomeText(c) {
    const e = c.eligibility;
    if (e.requires_fixed_deposit_inr) return `No income proof: a Kosh Bank fixed deposit of ${rupees(e.requires_fixed_deposit_inr)} or more`;
    const parts = [];
    if (e.min_monthly_income_salaried_inr && e.employment_types.includes("salaried")) {
      parts.push(`${rupees(e.min_monthly_income_salaried_inr)} a month if salaried` + (e.employment_types.includes("retired") ? " (or as a pension if retired)" : ""));
    }
    if (e.min_annual_itr_self_employed_inr && e.employment_types.includes("self_employed")) parts.push(`${rupees(e.min_annual_itr_self_employed_inr)} a year (ITR) if self-employed`);
    return parts.join("; ") || "–";
  }
  // As in app/catalog.py: self-employed and retired applicants can have their own upper age;
  // every other profile a card accepts uses the salaried one.
  function ageText(c) {
    const e = c.eligibility;
    const maxFor = (t) => t === "self_employed" ? e.max_age_self_employed
      : t === "retired" ? (e.max_age_retired ?? e.max_age_salaried) : e.max_age_salaried;
    const base = maxFor(e.employment_types[0]);
    const others = e.employment_types.filter((t) => maxFor(t) !== base)
      .map((t) => `${maxFor(t)} if ${EMPLOYMENT_NAME[t].toLowerCase()}`);
    return `${e.min_age} to ${base}` + (others.length ? ` (up to ${others.join(", ")})` : "");
  }
  const scoreText = (c) => (c.eligibility.recommended_credit_score
    ? `${c.eligibility.recommended_credit_score} or more preferred` + (c.eligibility.new_to_credit_ok ? "; first-time borrowers welcome" : "")
    : "No credit history needed");

  const COMPARE_ROWS = [
    ["Annual fee", feeText],
    ["Joining fee", joiningText],
    ["Annual fee waived", (c) => (c.fee_waiver_annual_spend_inr ? `When you spend ${rupees(c.fee_waiver_annual_spend_inr)} a year` : "–")],
    ["Rewards", rewardsShort],
    ["Monthly reward cap", (c) => (c.reward_monthly_cap_inr ? rupees(c.reward_monthly_cap_inr) : "No cap")],
    ["Airport lounges", loungeDetail],
    ["Forex markup", (c) => pct(c.forex_markup_pct)],
    ["Interest-free period", (c) => `Up to ${c.interest_free_days} days`],
    ["Interest if you carry a balance", (c) => `${pct(c.interest_rate_monthly_pct)} a month`],
    ["Who can apply", employmentText],
    ["Income needed", incomeText],
    ["Credit score", scoreText],
    ["Networks", (c) => c.networks.join(", ")],
  ];

  /** The same card art as the voice page. */
  function cardVisual(card, mini) {
    const c = el("div", "cc" + (mini ? " cc-mini" : ""));
    c.dataset.card = card.id;
    if (mini) { c.setAttribute("aria-hidden", "true"); return c; }
    const top = el("div", "cc-top");
    top.append(el("span", "cc-bank", "KOSH"), el("span", "cc-tier", CARD_LABELS[card.id] || card.tier));
    const mid = el("div", "cc-mid");
    mid.append(el("span", "cc-chip"));
    const bottom = el("div", "cc-bottom");
    bottom.append(el("span", "cc-name", card.name.replace(/^Kosh /, "")), el("span", "cc-network", card.networks[0] || ""));
    c.append(top, mid, bottom);
    c.setAttribute("role", "img");
    c.setAttribute("aria-label", `${card.name} card`);
    return c;
  }

  // ------------------------------------------------------------------ page parts
  function render(...nodes) {
    main.textContent = "";
    main.append(add(el("div", "wrap"), nodes));
  }

  function pageHead(iconName, eyebrow, title, sub) {
    const head = el("header", "page-head");
    const pill = el("p", "eyebrow-pill");
    pill.append(icon(iconName), document.createTextNode(eyebrow));
    head.append(pill, el("h1", "page-title", title));
    if (sub) head.append(el("p", "page-sub", sub));
    return head;
  }

  function askBand(question) {
    const band = el("section", "ask-band");
    band.setAttribute("aria-labelledby", "askTitle");
    const orb = el("div", "ask-orb");
    orb.setAttribute("aria-hidden", "true");
    const text = el("div", "ask-text");
    const h2 = el("h2", null, "Prefer to talk it through?");
    h2.id = "askTitle";
    text.append(h2, el("p", null, "Simran explains any card, checks your eligibility and can start your application, in English, Hindi and nine more Indian languages."));
    band.append(orb, text, link(question ? askHref(question) : "/", "btn btn-light", icon("mic"), "Talk to Simran"));
    return band;
  }

  function statePanel(iconName, title, text, action) {
    const box = el("section", "panel state-panel");
    box.append(icon(iconName, "state-icon"), el("h1", "state-title", title), el("p", "state-text", text));
    if (action) box.append(action);
    return box;
  }

  function showError() {
    setTitle("Something went wrong");
    const retry = button("btn btn-primary", icon("rotate"), "Try again");
    retry.addEventListener("click", () => location.reload());
    render(statePanel("alert", "Something went wrong", "This page couldn't load. Check your connection and try again.", retry));
  }

  function scrollToHash() {
    const id = safeDecode(location.hash.slice(1));
    const target = id && document.getElementById(id);
    if (!target) return;
    if (target.tagName === "DETAILS") target.open = true;
    target.scrollIntoView({ block: "start" });
  }

  // ------------------------------------------------------------------ form parts
  /** A labelled field with optional hint, prefix or suffix and a slot for its error. */
  function field(name, label, input, opts = {}) {
    const wrap = el("div", "fld");
    wrap.dataset.field = name;
    if (opts.show) wrap.dataset.show = opts.show.join(" ");
    const id = "f-" + name;
    input.id = id;
    input.name = name;
    const lab = el("label", "fld-label", label);
    lab.htmlFor = id;
    if (opts.optional) lab.append(el("small", null, "Optional"));
    const err = el("p", "fld-error");
    err.id = id + "-error";
    err.hidden = true;
    const described = [err.id];
    let hint = null;
    if (opts.hint) {
      hint = el("p", "fld-hint", opts.hint);
      hint.id = id + "-hint";
      described.unshift(hint.id);
    }
    input.setAttribute("aria-describedby", described.join(" "));
    let control = input;
    if (opts.prefix || opts.suffix) {
      control = el("div", "affix");
      if (opts.prefix) { control.classList.add("has-pre"); control.append(el("span", "affix-pre", opts.prefix)); }
      control.append(input);
      if (opts.suffix) { control.classList.add("has-post"); control.append(el("span", "affix-post", opts.suffix)); }
    }
    wrap.append(lab, control);
    if (hint) wrap.append(hint);
    wrap.append(err);
    return wrap;
  }

  function textInput(attrs) {
    const input = el("input", "fld-input");
    input.type = "text";
    for (const [k, v] of Object.entries(attrs || {})) input.setAttribute(k, v);
    return input;
  }
  const moneyInput = () => textInput({ inputmode: "numeric", autocomplete: "off", maxlength: "14" });

  function radioChips(name, legend, options) {
    const set = el("fieldset", "fld fld-set");
    set.dataset.field = name;
    set.append(el("legend", "fld-label", legend));
    const row = el("div", "radio-chips");
    for (const [value, label] of options) {
      const lab = el("label", "radio-chip");
      const input = el("input");
      input.type = "radio";
      input.name = name;
      input.value = value;
      lab.append(input, el("span", null, label));
      row.append(lab);
    }
    const err = el("p", "fld-error");
    err.id = `f-${name}-error`;
    err.hidden = true;
    set.setAttribute("aria-describedby", err.id);
    set.append(row, err);
    return set;
  }

  const numberOf = (text) => {
    const clean = String(text || "").replace(/[,\s₹]/g, "");
    if (!clean) return null;
    const n = Number(clean);
    return Number.isFinite(n) ? n : NaN;
  };

  /** Show each field's error (or clear it); focus the first problem. Returns true when clean. */
  function showErrors(form, errors) {
    for (const wrap of form.querySelectorAll("[data-field]")) {
      const message = errors[wrap.dataset.field];
      const err = wrap.querySelector(".fld-error");
      if (err) {
        err.textContent = "";
        err.hidden = !message;
        if (message) err.append(icon("alert"), document.createTextNode(message));
      }
      for (const input of wrap.querySelectorAll("input, select")) {
        if (message) input.setAttribute("aria-invalid", "true");
        else input.removeAttribute("aria-invalid");
      }
    }
    const first = form.querySelector('[aria-invalid="true"]');
    if (first) first.focus();
    return !first;
  }

  /** A field's error goes away as soon as the person changes that field. */
  function clearErrorsOnEdit(form) {
    const clear = (ev) => {
      const wrap = ev.target.closest("[data-field]");
      if (!wrap) return;
      const err = wrap.querySelector(".fld-error");
      if (err && !err.hidden) {
        err.hidden = true;
        err.textContent = "";
      }
      for (const input of wrap.querySelectorAll("[aria-invalid]")) input.removeAttribute("aria-invalid");
    };
    form.addEventListener("input", clear);
    form.addEventListener("change", clear);
  }

  function formAlert(tone, title, ...body) {
    const box = el("div", "form-alert form-alert-" + tone);
    box.setAttribute("role", "alert");
    const text = el("div", "form-alert-text");
    text.append(el("b", null, title));
    add(text, body.map((part) => (typeof part === "string" ? el("p", null, part) : part)));
    box.append(icon(tone === "bad" ? "alert" : "info"), text);
    return box;
  }

  function setBusy(btn, busy, label) {
    btn.disabled = busy;
    btn.setAttribute("aria-busy", String(busy));
    if (label) btn.lastChild.textContent = label;
  }

  // ------------------------------------------------------------------ /cards
  function cardTile(c) {
    const tile = el("article", "card-tile");
    const art = link(`/cards/${c.id}`, "tile-art", cardVisual(c));
    art.tabIndex = -1;
    art.setAttribute("aria-hidden", "true");
    const body = el("div", "tile-body");
    const h3 = el("h3", "tile-name");
    h3.append(link(`/cards/${c.id}`, null, c.name));
    body.append(el("p", "tile-tier", c.tier), h3, el("p", "tile-headline", c.headline));
    const facts = el("dl", "tile-facts");
    for (const [k, v] of [["Annual fee", feeText(c)], ["Rewards", rewardsShort(c)], ["Lounges", loungeShort(c)]]) {
      const row = el("div");
      row.append(el("dt", null, k), el("dd", null, v));
      facts.append(row);
    }
    body.append(facts, add(el("p", "tile-best"), [el("b", null, "Best for: "), c.best_for]));
    const details = link(`/cards/${c.id}`, "btn btn-outline btn-sm", "Details");
    details.setAttribute("aria-label", `${c.name} details`);
    const apply = link(`/apply?card=${c.id}`, "btn btn-primary btn-sm", "Apply");
    apply.setAttribute("aria-label", `Apply for ${c.name}`);
    const actions = el("div", "tile-actions");
    actions.append(details, apply);
    tile.append(art, body, actions);
    return tile;
  }

  function compareSection(cards) {
    const sec = el("section", "compare");
    sec.id = "compare";
    sec.setAttribute("aria-labelledby", "compareTitle");
    const h2 = el("h2", "sec-title", "Compare all cards");
    h2.id = "compareTitle";
    const scroller = el("div", "table-scroll");
    scroller.tabIndex = 0;
    scroller.setAttribute("role", "region");
    scroller.setAttribute("aria-labelledby", "compareTitle");
    const table = el("table", "compare-table");
    const head = el("tr");
    const corner = el("th", "sticky-col");
    corner.scope = "col";
    corner.append(el("span", "visually-hidden", "Feature"));
    head.append(corner);
    for (const c of cards) {
      const th = el("th");
      th.scope = "col";
      th.append(cardVisual(c, true), link(`/cards/${c.id}`, "compare-name", c.name.replace(/^Kosh /, "")));
      head.append(th);
    }
    const thead = el("thead");
    thead.append(head);
    const tbody = el("tbody");
    for (const [label, fn] of COMPARE_ROWS) {
      const tr = el("tr");
      const th = el("th", "sticky-col", label);
      th.scope = "row";
      tr.append(th);
      for (const c of cards) tr.append(el("td", null, fn(c)));
      tbody.append(tr);
    }
    table.append(thead, tbody);
    scroller.append(table);
    sec.append(h2, el("p", "sec-sub", "Every fee, reward and eligibility rule side by side."), scroller);
    return sec;
  }

  function cardsPage(data) {
    setTitle("Credit cards");
    const head = pageHead("card", "Credit cards", "Seven cards, one for every way you spend",
      "Compare features, fees, rewards and eligibility, then start your application online.");
    const bar = el("div", "filter-bar");
    bar.setAttribute("role", "group");
    bar.setAttribute("aria-label", "Show cards");
    const count = el("p", "filter-count");
    count.setAttribute("role", "status");
    const grid = el("ul", "card-grid");
    const tiles = data.cards.map((c) => {
      const li = el("li");
      li.append(cardTile(c));
      grid.append(li);
      return [c, li];
    });
    function choose(key, remember) {
      const test = (FILTERS.find((f) => f[0] === key) || FILTERS[0])[2];
      let shown = 0;
      for (const [c, li] of tiles) {
        li.hidden = !test(c);
        if (!li.hidden) shown += 1;
      }
      for (const b of bar.children) b.setAttribute("aria-pressed", String(b.dataset.filter === key));
      count.textContent = key === "all" ? `${shown} cards` : `${shown} of ${tiles.length} cards`;
      if (remember) {
        // Kept in the address, so a reload, Back or a shared link shows the same cards.
        const url = new URL(location.href);
        if (key === "all") url.searchParams.delete("filter");
        else url.searchParams.set("filter", key);
        history.replaceState(null, "", url.pathname + url.search + url.hash);
      }
    }
    for (const [key, label] of FILTERS) {
      const b = button("filter-chip", label);
      b.dataset.filter = key;
      b.addEventListener("click", () => choose(key, true));
      bar.append(b);
    }
    const asked = PARAMS.get("filter");
    choose(FILTERS.some((f) => f[0] === asked) ? asked : "all", false);
    const tools = el("div", "cards-tools");
    tools.append(bar, count);
    render(head, tools, el("h2", "visually-hidden", "All cards"), grid, compareSection(data.cards), askBand(null));
  }

  // ------------------------------------------------------------------ /cards/<id>
  function dsec(id, iconName, title, ...content) {
    const s = el("section", "dsec");
    s.id = id;
    s.setAttribute("aria-labelledby", id + "Title");
    const h2 = el("h2", "dsec-title");
    h2.id = id + "Title";
    h2.append(icon(iconName), document.createTextNode(title));
    s.append(h2);
    return add(s, content);
  }

  function ticks(items) {
    const ul = el("ul", "ticks");
    for (const t of items) {
      const li = el("li");
      li.append(icon("check"), el("span", null, t));
      ul.append(li);
    }
    return ul;
  }

  function factsTable(rows, caption) {
    const table = el("table", "facts-table");
    if (caption) table.append(el("caption", "visually-hidden", caption));
    const tbody = el("tbody");
    for (const [k, v] of rows) {
      const tr = el("tr");
      const th = el("th", null, k);
      th.scope = "row";
      tr.append(th, el("td", null, v));
      tbody.append(tr);
    }
    table.append(tbody);
    return table;
  }

  function lateFeeTable(slabs) {
    const table = el("table", "facts-table slabs");
    const head = el("tr");
    for (const h of ["Total amount due", "Late fee"]) {
      const th = el("th", null, h);
      th.scope = "col";
      head.append(th);
    }
    const thead = el("thead");
    thead.append(head);
    const tbody = el("tbody");
    let from = 0;
    for (const s of slabs) {
      const range = s.total_due_upto === null
        ? `Above ${rupees(from - 1)}`
        : from === 0 ? `Up to ${rupees(s.total_due_upto)}` : `${rupees(from)} to ${rupees(s.total_due_upto)}`;
      const tr = el("tr");
      tr.append(el("td", null, range), el("td", null, s.fee ? rupees(s.fee) : "Nil"));
      tbody.append(tr);
      if (s.total_due_upto !== null) from = s.total_due_upto + 1;
    }
    table.append(thead, tbody);
    return table;
  }

  function rewardsSection(c) {
    const bars = el("ul", "rate-bars");
    const rates = Object.entries(c.reward_rates_pct).filter(([, r]) => r > 0).sort((a, b) => b[1] - a[1]);
    const none = Object.entries(c.reward_rates_pct).filter(([, r]) => r <= 0).map(([k]) => CATEGORY[k] || k);
    for (const [cat, rate] of rates) {
      const li = el("li", "rate-row");
      const bar = el("span", "rate-bar");
      const fill = el("i");
      fill.style.width = Math.min(100, (rate / 5) * 100) + "%";
      bar.append(fill);
      bar.setAttribute("aria-hidden", "true");
      li.append(el("span", "rate-label", CATEGORY[cat] || cat), bar, el("span", "rate-val", pct(rate)));
      bars.append(li);
    }
    const notes = [c.reward_type === "cashback"
      ? "Cashback as a share of what you spend."
      : "Points and miles shown at their best redemption value, as a share of what you spend."];
    if (none.length) notes.push(`No rewards on ${none.join(" and ").toLowerCase()}.`);
    if (c.reward_monthly_cap_inr) notes.push(`Rewards are capped at ${rupees(c.reward_monthly_cap_inr)} a month.`);
    return dsec("rewards", "gift", "Rewards", el("p", "dsec-lead", capitalise(c.rewards_summary) + "."), bars, el("p", "fine", notes.join(" ")));
  }

  function feesSection(c, common) {
    const m = c.interest_rate_monthly_pct;
    const rows = [
      ["Joining fee", joiningText(c)],
      ["Annual fee", feeText(c) + (c.fee_waiver_annual_spend_inr ? `, waived when you spend ${rupees(c.fee_waiver_annual_spend_inr)} in a year` : "")],
      ["Interest if you carry a balance", `${pct(m)} a month (${pct(m * 12)} a year)`],
      ["Interest-free period", `Up to ${c.interest_free_days} days on purchases`],
      ["Foreign currency markup", pct(c.forex_markup_pct)],
      ["Cash withdrawal", capitalise(common.cash_advance_fee)],
      ["Minimum amount due", capitalise(common.minimum_amount_due)],
    ];
    const late = el("details", "late-fees");
    const summary = el("summary");
    summary.append(el("span", null, "Late payment charges"), icon("chevron", "faq-chev"));
    late.append(summary, lateFeeTable(common.late_payment_fee_slabs_inr),
      el("p", "fine", "Charged only if the minimum amount due isn't paid within 3 days of the due date."));
    return dsec("fees", "percent", "Fees and charges", factsTable(rows, `${c.name} fees and charges`), late,
      el("p", "fine", `GST of ${common.gst_pct}% applies to fees and interest. Pay the full amount due each month and you pay no interest on purchases.`));
  }

  function eligibilitySection(c) {
    const e = c.eligibility;
    const rows = [["Who can apply", employmentText(c)], ["Age", ageText(c)], ["Income", incomeText(c)]];
    if (e.min_business_vintage_years) rows.push(["Business", `At least ${e.min_business_vintage_years} years in business`]);
    rows.push(["Credit score", scoreText(c)]);
    const check = link(`/eligibility?card=${c.id}`, "btn btn-outline", icon("shield"), "Check if you qualify");
    const cta = el("div", "dsec-cta");
    cta.append(check, el("span", "fine", "Takes a minute. It doesn't affect your credit score."));
    return dsec("eligibility", "shield", "Eligibility", factsTable(rows, `Who can get the ${c.name}`), cta);
  }

  function similarSection(c, cards) {
    const others = cards.filter((x) => x.id !== c.id)
      .sort((a, b) => Math.abs(a.annual_fee_inr - c.annual_fee_inr) - Math.abs(b.annual_fee_inr - c.annual_fee_inr))
      .slice(0, 3);
    const ul = el("ul", "similar");
    for (const o of others) {
      const li = el("li");
      const a = link(`/cards/${o.id}`, "similar-item", cardVisual(o, true));
      const text = el("span", "similar-text");
      text.append(el("b", null, o.name), el("small", null, `${feeText(o)} · ${o.best_for}`));
      a.append(text, icon("chevron", "similar-go"));
      li.append(a);
      ul.append(li);
    }
    return dsec("more", "card", "Other cards you might like", ul);
  }

  function cardPage(data, id) {
    const c = data.cards.find((x) => x.id === id);
    if (!c) {
      setTitle("Card not found");
      render(statePanel("card", "We couldn't find that card", "It may have been renamed. Here are all seven Kosh Bank cards.",
        link("/cards", "btn btn-primary", "See all cards")));
      return;
    }
    setTitle(c.name);
    const crumbs = el("nav", "crumbs");
    crumbs.setAttribute("aria-label", "Breadcrumb");
    const ol = el("ol");
    const home = el("li");
    home.append(link("/cards", null, "Cards"));
    const here = el("li");
    const current = el("span", null, c.name);
    current.setAttribute("aria-current", "page");
    here.append(current);
    ol.append(home, here);
    crumbs.append(ol);

    const hero = el("section", "detail-hero");
    hero.setAttribute("aria-labelledby", "cardTitle");
    const art = el("div", "detail-art");
    art.append(cardVisual(c));
    const intro = el("div", "detail-intro");
    const h1 = el("h1", "detail-name", c.name);
    h1.id = "cardTitle";
    const best = el("p", "detail-best");
    best.append(icon("user"), document.createTextNode(c.best_for));
    const nets = el("ul", "net-list");
    nets.setAttribute("aria-label", "Card networks");
    for (const n of c.networks) nets.append(el("li", null, n));
    const ctas = el("div", "detail-ctas");
    ctas.append(
      link(`/apply?card=${c.id}`, "btn btn-primary btn-lg", "Apply now", icon("arrow-right")),
      link(`/eligibility?card=${c.id}`, "btn btn-outline btn-lg", icon("shield"), "Check eligibility"),
      link(askHref(`Tell me about the ${c.name}`), "btn btn-text btn-lg", icon("mic"), "Ask Simran"),
    );
    intro.append(el("p", "tile-tier", c.tier), h1, el("p", "detail-headline", c.headline), best, nets, ctas);
    hero.append(art, intro);

    const facts = el("dl", "key-facts");
    for (const [ic, label, value, sub] of [
      ["card", "Annual fee", feeText(c), waiverText(c)],
      ["gift", "Rewards", rewardsShort(c), capText(c)],
      ["plane", "Airport lounges", loungeShort(c), loungeShort(c) === "None" ? "" : loungeShort(c) === "Unlimited" ? "In India and abroad" : loungeDetail(c)],
      ["globe", "Forex markup", pct(c.forex_markup_pct), "On spends in other currencies"],
    ]) {
      const row = el("div", "fact");
      const dt = el("dt");
      dt.append(icon(ic), document.createTextNode(label));
      const dd = el("dd");
      dd.append(el("b", null, value));
      if (sub) dd.append(el("small", null, sub));
      row.append(dt, dd);
      facts.append(row);
    }

    const toc = el("nav", "detail-toc");
    toc.setAttribute("aria-label", "On this page");
    for (const [anchor, label] of [["benefits", "Benefits"], ["rewards", "Rewards"], ["fees", "Fees and charges"], ["eligibility", "Eligibility"]]) {
      toc.append(link("#" + anchor, null, label));
    }

    render(crumbs, hero, facts, toc,
      dsec("benefits", "sparkles", "Features and benefits", ticks(c.benefits.map(capitalise))),
      rewardsSection(c), feesSection(c, data.common), eligibilitySection(c), similarSection(c, data.cards),
      askBand(`Tell me about the ${c.name}`));
    scrollToHash();
    watchSections(toc);
  }

  /** Highlights the "On this page" link for the section being read. */
  function watchSections(toc) {
    if (!("IntersectionObserver" in window)) return;
    const links = new Map([...toc.querySelectorAll("a")].map((a) => [a.getAttribute("href").slice(1), a]));
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        for (const a of links.values()) a.removeAttribute("aria-current");
        const current = links.get(entry.target.id);
        if (!current) continue;
        current.setAttribute("aria-current", "true");
        // On a phone the strip scrolls sideways: bring the highlighted link into view (sideways only).
        if (toc.scrollWidth > toc.clientWidth) {
          const strip = toc.getBoundingClientRect();
          const box = current.getBoundingClientRect();
          const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
          toc.scrollBy({ left: box.left + box.width / 2 - (strip.left + strip.width / 2), behavior: reduce ? "auto" : "smooth" });
        }
      }
    }, { rootMargin: "-140px 0px -55% 0px" });
    for (const id of links.keys()) {
      const section = document.getElementById(id);
      if (section) observer.observe(section);
    }
  }

  // ------------------------------------------------------------------ /eligibility
  function eligibilityPage(data) {
    const byId = Object.fromEntries(data.cards.map((c) => [c.id, c]));
    const preset = byId[PARAMS.get("card")] || null;
    setTitle(preset ? `${preset.name} eligibility` : "Check your eligibility");
    const head = pageHead("shield", "Eligibility", preset ? `Can you get the ${preset.name}?` : "Check which cards you can get",
      "Answer a few questions to see your chances for every Kosh Bank card. It takes a minute and doesn't affect your credit score.");

    const form = el("form", "panel elig-form");
    form.noValidate = true;
    form.setAttribute("aria-labelledby", "eligFormTitle");
    const formTitle = el("h2", "box-title", "About you");
    formTitle.id = "eligFormTitle";
    const employment = radioChips("employment_type", "How do you earn?", EMPLOYMENT);
    const age = field("age", "Age", textInput({ inputmode: "numeric", maxlength: "3", autocomplete: "off" }), { suffix: "years" });
    const income = field("monthly_income_inr", "Net monthly income", moneyInput(), { prefix: "₹", hint: "Take-home pay or pension", show: ["salaried", "retired"] });
    const itr = field("annual_itr_inr", "Income on your last tax return", moneyInput(), { prefix: "₹", hint: "Yearly income as shown on your ITR", show: ["self_employed"] });
    const years = field("business_vintage_years", "Years in business", textInput({ inputmode: "numeric", maxlength: "2", autocomplete: "off" }), { suffix: "years", optional: true, show: ["self_employed"] });
    const score = field("credit_score", "Credit score", textInput({ inputmode: "numeric", maxlength: "3", autocomplete: "off" }), { optional: true, hint: "300 to 900, from CIBIL or another bureau. Leave it blank if you don't know." });
    const fd = field("has_fixed_deposit_inr", "Fixed deposit you could open", moneyInput(), { prefix: "₹", optional: true, hint: "Kosh Secure is issued against a deposit of ₹10,000 or more, with no income proof." });
    const submit = el("button", "btn btn-primary btn-lg btn-block");
    submit.type = "submit";
    submit.append(icon("shield"), el("span", null, "Check eligibility"));
    form.append(formTitle, employment, age, income, itr, years, score, fd, submit,
      el("p", "fine", "Indicative only. Final approval follows Kosh Bank's credit assessment and KYC."));

    const results = el("section", "elig-results");
    results.setAttribute("aria-labelledby", "resultsTitle");
    results.setAttribute("aria-live", "polite");
    const emptyTitle = el("h2", "box-title", "Your results");
    emptyTitle.id = "resultsTitle";
    const ghosts = el("div", "ghost-cards");
    ghosts.setAttribute("aria-hidden", "true");
    ghosts.append(el("i"), el("i"), el("i"));
    const empty = el("div", "panel results-empty");
    empty.append(ghosts, emptyTitle, el("p", null, preset
      ? `Fill in the form to see if the ${preset.name} suits you, and which other cards you can get.`
      : "Fill in the form to see your chances for all seven cards."));
    results.append(empty);

    const layout = el("div", "elig-layout");
    layout.append(form, results);
    render(head, layout, askBand(preset ? `Am I eligible for the ${preset.name}?` : "Am I eligible for a Kosh Bank card?"));

    const employmentNow = () => (form.querySelector('input[name="employment_type"]:checked') || {}).value || "";
    function syncFields() {
      const emp = employmentNow();
      for (const wrap of form.querySelectorAll("[data-show]")) wrap.hidden = !wrap.dataset.show.split(" ").includes(emp);
    }
    form.addEventListener("change", (ev) => { if (ev.target.name === "employment_type") syncFields(); });
    clearErrorsOnEdit(form);

    // Start from what was entered earlier in this tab.
    const profile = readProfile();
    if (profile.employment_type) {
      const radio = form.querySelector(`input[name="employment_type"][value="${profile.employment_type}"]`);
      if (radio) radio.checked = true;
    }
    for (const name of ["age", "monthly_income_inr", "annual_itr_inr", "business_vintage_years", "credit_score", "has_fixed_deposit_inr"]) {
      if (profile[name] !== undefined && profile[name] !== null) form.elements[name].value = profile[name];
    }
    syncFields();

    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const emp = employmentNow();
      const errors = {};
      const payload = { employment_type: emp };
      if (!emp) errors.employment_type = "Choose how you earn";
      const limits = {
        age: [14, 110, "Enter your age in years"],
        monthly_income_inr: [0, 1e8, "Enter your monthly income in rupees"],
        annual_itr_inr: [0, 1e10, "Enter your yearly income in rupees"],
        business_vintage_years: [0, 80, "Enter the number of years"],
        credit_score: [300, 900, "Credit scores run from 300 to 900"],
        has_fixed_deposit_inr: [0, 1e9, "Enter an amount in rupees"],
      };
      const required = { age: true, monthly_income_inr: ["salaried", "retired"].includes(emp), annual_itr_inr: emp === "self_employed" };
      for (const [name, [low, high, message]] of Object.entries(limits)) {
        const wrap = form.querySelector(`[data-field="${name}"]`);
        if (wrap.hidden) continue;
        const value = numberOf(form.elements[name].value);
        if (value === null) {
          if (required[name]) errors[name] = message;
          continue;
        }
        if (Number.isNaN(value) || value < low || value > high) errors[name] = message;
        else payload[name] = value;
      }
      if (!showErrors(form, errors)) return;
      saveProfile(payload);
      setBusy(submit, true, "Checking…");
      try {
        const res = await postJSON("/api/eligibility", payload);
        if (res.status === 400 && res.data && res.data.errors) { showErrors(form, res.data.errors); return; }
        if (res.status !== 200 || !res.data) throw new Error("HTTP " + res.status);
        drawResults(res.data);
      } catch (e) {
        results.textContent = "";
        results.append(formAlert("bad", "We couldn't check right now.", "Please try again in a moment."));
      } finally {
        setBusy(submit, false, "Check eligibility");
      }
    });

    function drawResults(res) {
      const order = res.results.slice().sort((a, b) => {
        if (preset && (a.card_id === preset.id || b.card_id === preset.id)) return a.card_id === preset.id ? -1 : 1;
        return (STATUS[a.status] || STATUS.need_more_info).rank - (STATUS[b.status] || STATUS.need_more_info).rank;
      });
      const likely = res.results.filter((r) => r.status === "likely").length;
      results.textContent = "";
      const title = el("h2", "box-title results-title", likely
        ? `You're likely eligible for ${likely} of ${res.results.length} cards`
        : "None of the cards looks likely yet");
      title.id = "resultsTitle";
      title.tabIndex = -1;
      const counts = el("p", "results-sub");
      const tally = {};
      for (const r of res.results) tally[r.status] = (tally[r.status] || 0) + 1;
      counts.textContent = Object.keys(STATUS).filter((k) => tally[k]).map((k) => `${tally[k]} ${STATUS[k].label.toLowerCase()}`).join(" · ");
      const list = el("div", "results-list");
      for (const r of order) if (byId[r.card_id]) list.append(resultItem(r, byId[r.card_id], preset && r.card_id === preset.id));
      results.append(title, counts, list, el("p", "fine", res.note));
      title.focus({ preventScroll: true });
      // Bring the results into view if the submit button left them off screen.
      const top = results.getBoundingClientRect().top;
      if (top < 64 || top > innerHeight * 0.5) results.scrollIntoView({ block: "start" });
    }

    function resultItem(r, card, asked) {
      const s = STATUS[r.status] || STATUS.need_more_info;
      const item = el("article", "elig-result" + (asked ? " asked" : ""));
      item.dataset.status = r.status;
      const top = el("div", "er-top");
      const name = el("div", "er-name");
      if (asked) name.append(el("span", "er-asked", "You asked about"));
      const h3 = el("h3");
      h3.append(link(`/cards/${card.id}`, null, card.name));
      name.append(h3, el("span", "er-fee", feeText(card)));
      const badge = el("span", "badge badge-" + s.tone);
      badge.append(icon(s.icon), document.createTextNode(s.label));
      top.append(cardVisual(card, true), name, badge);
      item.append(top);
      const notes = (r.reasons || []).map(capitalise);
      if (r.missing_info && r.missing_info.length) notes.push("We'd also need " + r.missing_info.map((m) => MISSING[m] || m.replace(/_/g, " ")).join(" and "));
      if (notes.length) {
        const ul = el("ul", "er-notes");
        for (const n of notes) ul.append(el("li", null, n));
        item.append(ul);
      }
      const actions = el("div", "er-actions");
      if (r.status !== "unlikely") {
        const apply = link(`/apply?card=${card.id}`, "btn btn-primary btn-sm", "Apply");
        apply.setAttribute("aria-label", `Apply for ${card.name}`);
        actions.append(apply);
      }
      const view = link(`/cards/${card.id}`, "btn btn-text btn-sm", "View card");
      view.setAttribute("aria-label", `View ${card.name}`);
      actions.append(view);
      item.append(actions);
      return item;
    }
  }

  // ------------------------------------------------------------------ /apply
  // Starts an application and stops there: a card, three contact details and consent give a
  // reference number. KYC, the income check and the credit decision come later, off this site.
  function applyPage(data) {
    const byId = Object.fromEntries(data.cards.map((c) => [c.id, c]));
    let chosen = byId[PARAMS.get("card")] || null;
    setTitle(chosen ? `Apply for ${chosen.name}` : "Apply");
    const head = pageHead("file", "Apply", "Start your application",
      "Choose a card and share your name, mobile number and city. You get a reference number straight away.");

    const form = el("form", "panel apply-form");
    form.noValidate = true;
    form.setAttribute("aria-label", "Application form");

    // the card
    const cardPart = el("section", "form-step");
    cardPart.setAttribute("aria-labelledby", "stepCard");
    const cardTitle = el("h2", "step-title", "Choose your card");
    cardTitle.id = "stepCard";
    const choice = el("fieldset", "fld fld-set");
    choice.dataset.field = "card_id";
    choice.setAttribute("aria-labelledby", "stepCard"); // the step's heading names the group
    const grid = el("div", "card-choice");
    for (const c of data.cards) {
      const lab = el("label", "choice");
      const input = el("input");
      input.type = "radio";
      input.name = "card_id";
      input.value = c.id;
      if (chosen && chosen.id === c.id) input.checked = true;
      const text = el("span", "choice-text");
      text.append(el("b", null, c.name), el("small", null, feeText(c)));
      lab.append(input, cardVisual(c, true), text);
      grid.append(lab);
    }
    const cardErr = el("p", "fld-error");
    cardErr.id = "f-card_id-error";
    cardErr.hidden = true;
    choice.setAttribute("aria-describedby", cardErr.id);
    choice.append(grid, cardErr);
    cardPart.append(cardTitle, choice);

    // the person, their consent and the button
    const detailsPart = el("section", "form-step");
    detailsPart.setAttribute("aria-labelledby", "stepDetails");
    const detailsTitle = el("h2", "step-title", "Your details");
    detailsTitle.id = "stepDetails";
    const nameField = field("full_name", "Full name", textInput({ autocomplete: "name", maxlength: "80", autocapitalize: "words" }), { hint: "As it appears on your ID" });
    nameField.classList.add("fld-wide");
    const fields = el("div", "fld-grid");
    fields.append(
      nameField,
      field("mobile_number", "Mobile number", textInput({ inputmode: "tel", autocomplete: "tel-national", maxlength: "18" }), { prefix: "+91" }),
      field("city", "City", textInput({ autocomplete: "address-level2", maxlength: "60" })),
    );
    const consentWrap = el("div", "fld");
    consentWrap.dataset.field = "consent_given";
    const consentLab = el("label", "check");
    const consent = el("input");
    consent.type = "checkbox";
    consent.name = "consent_given";
    consent.id = "f-consent_given";
    consent.setAttribute("aria-describedby", "f-consent_given-error");
    consentLab.append(consent, el("span", null, "I confirm these details are correct and agree to Kosh Bank using them to start my application."));
    const consentErr = el("p", "fld-error");
    consentErr.id = "f-consent_given-error";
    consentErr.hidden = true;
    consentWrap.append(consentLab, consentErr);
    const privacy = el("p", "privacy-note");
    privacy.append(icon("lock"), document.createTextNode("We never ask for OTPs, PINs, CVVs, PAN, Aadhaar or card numbers in this form. "),
      link("/faq?q=personal%20data", null, "How we protect your data"));
    const alertSlot = el("div", "alert-slot");
    const submit = el("button", "btn btn-primary btn-lg btn-block");
    submit.type = "submit";
    submit.append(el("span", null, "Start application"));
    detailsPart.append(detailsTitle, fields, consentWrap, privacy, alertSlot, submit);
    form.append(cardPart, detailsPart);

    // the chosen card, beside the form on wide screens
    const aside = el("aside", "apply-aside");
    aside.setAttribute("aria-label", "Your card");
    function drawAside() {
      aside.textContent = "";
      const box = el("div", "panel aside-card");
      if (!chosen) {
        const ghosts = el("div", "ghost-cards");
        ghosts.setAttribute("aria-hidden", "true");
        ghosts.append(el("i"), el("i"), el("i"));
        box.append(ghosts, el("p", "aside-empty", "Choose a card to see its fees and benefits here."),
          link("/eligibility", "btn btn-text btn-sm", icon("shield"), "Not sure? Check your eligibility"));
      } else {
        const facts = el("dl", "aside-facts");
        for (const [k, v] of [["Annual fee", feeText(chosen)], ["Rewards", rewardsShort(chosen)], ["Lounges", loungeShort(chosen)]]) {
          const row = el("div");
          row.append(el("dt", null, k), el("dd", null, v));
          facts.append(row);
        }
        box.append(cardVisual(chosen), el("h2", "aside-name", chosen.name), el("p", "aside-headline", chosen.headline), facts,
          ticks(chosen.benefits.slice(0, 3).map(capitalise)), link(`/cards/${chosen.id}`, "btn btn-text btn-sm", "Full card details", icon("arrow-right")));
      }
      aside.append(box);
    }
    drawAside();

    const layout = el("div", "apply-layout");
    layout.append(form, aside);
    render(head, layout, askBand(chosen ? `I want to apply for the ${chosen.name}` : "Help me choose a card to apply for"));

    function syncCards() {
      for (const lab of grid.querySelectorAll(".choice")) lab.classList.toggle("is-checked", lab.querySelector("input").checked);
    }
    form.addEventListener("change", (ev) => {
      if (ev.target.name !== "card_id") return;
      chosen = byId[ev.target.value] || null;
      syncCards();
      drawAside();
    });
    clearErrorsOnEdit(form);
    syncCards();

    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      alertSlot.textContent = "";
      const f = form.elements;
      const errors = {};
      const payload = {
        card_id: chosen ? chosen.id : "",
        full_name: f.full_name.value.trim(),
        mobile_number: f.mobile_number.value.trim(),
        city: f.city.value.trim(),
        consent_given: consent.checked,
      };
      if (!payload.card_id) errors.card_id = "Choose a card";
      if (payload.full_name.length < 2 || /\d/.test(payload.full_name)) errors.full_name = "Enter your full name";
      const digits = payload.mobile_number.replace(/\D/g, "").replace(/^(91|0)(?=\d{10}$)/, "");
      if (!/^[6-9]\d{9}$/.test(digits)) errors.mobile_number = "Enter a 10-digit mobile number starting with 6, 7, 8 or 9";
      else payload.mobile_number = digits;
      if (payload.city.length < 2) errors.city = "Enter your city";
      if (!payload.consent_given) errors.consent_given = "Please confirm to continue";
      if (!showErrors(form, errors)) return;

      setBusy(submit, true, "Starting…");
      try {
        const res = await postJSON("/api/applications", payload);
        const body = res.data || {};
        if (res.status === 200 && body.status === "started") { started(body, payload.full_name); return; }
        if (res.status === 400 && body.errors) { showErrors(form, body.errors); return; }
        if (res.status === 429) { alertSlot.append(formAlert("bad", body.message || "Please try again later.")); return; }
        throw new Error("HTTP " + res.status);
      } catch (e) {
        alertSlot.append(formAlert("bad", "We couldn't start your application.", "Check your connection and try again."));
      } finally {
        setBusy(submit, false, "Start application");
        if (alertSlot.firstChild) alertSlot.scrollIntoView({ block: "nearest" });
      }
    });

    function started(body, fullName) {
      setTitle("Application started");
      const card = byId[body.card_id];
      const box = el("section", "panel success");
      box.setAttribute("aria-labelledby", "successTitle");
      const mark = el("div", "success-mark");
      mark.append(icon("check"));
      const title = el("h2", "success-title", "Application started");
      title.id = "successTitle";
      title.tabIndex = -1;
      const first = fullName.split(/\s+/)[0];
      const ref = el("div", "ref-box");
      const copy = button("btn btn-outline btn-sm", icon("copy"), el("span", null, "Copy"));
      copy.setAttribute("aria-label", "Copy the reference number");
      copy.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(body.reference_id);
          copy.lastChild.textContent = "Copied";
        } catch (e) {
          copy.lastChild.textContent = "Copy failed";
        }
      });
      ref.append(el("span", "ref-label", "Reference number"), el("strong", "ref-code", body.reference_id), copy);
      const who = el("div", "success-card");
      if (card) who.append(cardVisual(card, true));
      const whoText = el("span");
      whoText.append(el("b", null, body.card), el("small", null, `Mobile ${body.lead && body.lead.mobile_number ? body.lead.mobile_number : ""}`));
      who.append(whoText);
      const ctas = el("div", "success-ctas");
      ctas.append(link("/cards", "btn btn-outline", "Explore other cards"), link("/", "btn btn-primary", icon("mic"), "Talk to Simran"));
      box.append(mark, title, el("p", "success-sub", `Thank you, ${first}. Your application for the ${body.card} has been started. Here is your reference number.`),
        ref, who, ctas);
      head.hidden = true; // the "Start your application" heading has done its job
      layout.textContent = "";
      layout.classList.add("done");
      layout.append(box);
      window.scrollTo({ top: 0 });
      title.focus({ preventScroll: true });
    }
  }

  // ------------------------------------------------------------------ /faq
  const STOP = new Set(("a an and are as at be by can do does for from has have how i if in is it its me my of on or our so " +
    "that the their them there these this to was what when where which who why will with you your would could should " +
    "about any get kosh bank card cards credit").split(" "));
  const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const stem = (t) => (t.length > 4 ? t.replace(/(ing|es|s)$/, "") : t);
  const tokens = (q) => q.toLowerCase().split(/[^a-z0-9]+/).filter((t) => t && !STOP.has(t)).map(stem);
  const hasWord = (hay, t) => new RegExp("(^|[^a-z0-9])" + escapeRe(t)).test(hay);

  function highlight(node, text, words) {
    if (!words.length) { node.textContent = text; return; }
    const re = new RegExp(`(^|[^a-z0-9])(${words.map(escapeRe).join("|")})`, "gi");
    let last = 0;
    let m;
    while ((m = re.exec(text))) {
      const start = m.index + m[1].length;
      const end = start + m[2].length;
      if (start > last) node.append(text.slice(last, start));
      node.append(el("mark", null, text.slice(start, end)));
      last = end;
      if (re.lastIndex === m.index) re.lastIndex += 1;
    }
    node.append(text.slice(last));
  }

  function faqPage(faq) {
    setTitle("FAQ");
    const head = pageHead("help", "Help", "Frequently asked questions",
      `${faq.count} answers about fees, rewards, eligibility, applying, using your card and staying safe.`);
    const entries = faq.categories.flatMap((cat) => cat.entries.map((e) => ({
      ...e, category: cat.name, q: e.question.toLowerCase(), t: e.tags.join(" ").toLowerCase(), a: e.answer.toLowerCase(),
    })));

    const search = el("div", "search-box");
    const input = el("input", "search-input");
    input.type = "search";
    input.id = "faqSearch";
    input.placeholder = "Search, for example: late fee, lounge, CIBIL";
    input.autocomplete = "off";
    input.setAttribute("aria-label", "Search the FAQ");
    input.setAttribute("enterkeyhint", "search");
    const clear = button("search-clear", icon("x"));
    clear.setAttribute("aria-label", "Clear the search");
    clear.hidden = true;
    search.append(icon("search", "search-icon"), input, clear);

    const chips = el("div", "filter-bar");
    chips.setAttribute("role", "group");
    chips.setAttribute("aria-label", "Topics");
    const topics = [["all", "All topics", faq.count], ...faq.categories.map((c) => [c.name, c.name, c.entries.length])];
    for (const [key, label, n] of topics) {
      const b = button("filter-chip", label, el("span", "chip-n", String(n)));
      b.dataset.topic = key;
      chips.append(b);
    }
    const status = el("p", "faq-count");
    status.setAttribute("role", "status");
    // Shown when a search has text but no word the FAQ can look up ("the", "?", or another script).
    const hint = el("p", "faq-hint");
    hint.hidden = true;
    const list = el("div", "faq-list");
    const empty = el("div", "panel faq-empty");
    empty.hidden = true;
    const tools = el("div", "faq-tools");
    tools.append(search, chips);
    const band = askBand(null);
    render(head, tools, status, hint, list, empty, band);

    let topic = "all";
    function draw() {
      const query = input.value.trim();
      const words = tokens(query);
      let shown = entries.filter((e) => topic === "all" || e.category === topic);
      list.textContent = "";
      if (words.length) {
        shown = shown
          .map((e) => {
            let score = 0;
            for (const w of words) {
              const s = (hasWord(e.q, w) ? 3 : 0) + (hasWord(e.t, w) ? 2 : 0) + (hasWord(e.a, w) ? 1 : 0);
              if (!s) return [0, e]; // every word must match somewhere
              score += s;
            }
            return [score, e];
          })
          .filter(([s]) => s > 0)
          .sort((a, b) => b[0] - a[0])
          .map(([, e]) => e);
        if (shown.length) {
          const group = el("section", "faq-group");
          group.append(el("h2", "faq-group-title", "Best matches"));
          shown.forEach((e, i) => group.append(faqItem(e, words, i === 0)));
          list.append(group);
        }
      } else {
        for (const cat of faq.categories) {
          const items = shown.filter((e) => e.category === cat.name);
          if (!items.length) continue;
          const group = el("section", "faq-group");
          group.append(el("h2", "faq-group-title", cat.name));
          items.forEach((e) => group.append(faqItem(e, words, false)));
          list.append(group);
        }
      }
      status.textContent = words.length
        ? `${shown.length} ${shown.length === 1 ? "answer" : "answers"} for “${query}”`
        : query ? `Showing all ${shown.length} questions` : `${shown.length} questions`;
      hint.textContent = "";
      hint.hidden = !query || words.length > 0;
      if (!hint.hidden) {
        // Letters from another script (Devanagari, Tamil…) get pointed to Simran; anything else
        // (only "the", "card" or punctuation) gets example words.
        const otherScript = /\p{L}/u.test(query.replace(/[a-zÀ-ɏ]/gi, ""));
        if (!otherScript) {
          hint.append("Try a more specific word, such as “lounge”, “late fee” or “CIBIL”.");
        } else {
          hint.append("Search works with English words. ", link(askHref(query), null, "Ask Simran in your language"), ".");
        }
      }
      empty.hidden = shown.length > 0;
      empty.textContent = "";
      if (!shown.length) {
        empty.append(icon("search", "state-icon"), el("h2", "state-title", "No answers match"),
          el("p", "state-text", "Try fewer or different words, or ask Simran: she can answer in your language."),
          link(askHref(query || "I have a question"), "btn btn-primary", icon("mic"), "Ask Simran"));
      }
      clear.hidden = !input.value;
      for (const b of chips.children) b.setAttribute("aria-pressed", String(b.dataset.topic === topic));
      const cta = band.querySelector("a");
      cta.href = withReview(query ? askHref(query) : "/");
    }

    function faqItem(e, words, open) {
      const d = el("details", "faq-item");
      d.id = e.id;
      d.open = open;
      const s = el("summary");
      const q = el("span", "faq-q");
      highlight(q, e.question, words);
      s.append(q, icon("chevron", "faq-chev"));
      const body = el("div", "faq-answer");
      const p = el("p");
      highlight(p, e.answer, words);
      body.append(p, link(askHref(e.question), "faq-ask", icon("mic"), "Ask Simran about this"));
      d.append(s, body);
      d.addEventListener("toggle", () => {
        if (d.open) history.replaceState(null, "", location.pathname + location.search + "#" + e.id);
      });
      return d;
    }

    input.addEventListener("input", () => {
      if (input.value.trim()) topic = "all"; // a search looks through every topic
      draw();
    });
    clear.addEventListener("click", () => { input.value = ""; draw(); input.focus(); });
    chips.addEventListener("click", (ev) => {
      const b = ev.target.closest("[data-topic]");
      if (!b) return;
      topic = b.dataset.topic;
      draw();
    });
    // A link to one answer (#faq-12) followed on this page: clear any search hiding it, then open it.
    window.addEventListener("hashchange", () => {
      const id = safeDecode(location.hash.slice(1));
      if (id && !document.getElementById(id) && entries.some((e) => e.id === id)) {
        input.value = "";
        topic = "all";
        draw();
      }
      scrollToHash();
    });
    const q = PARAMS.get("q");
    if (q) input.value = q.slice(0, 80);
    draw();
    scrollToHash();
  }

  // ------------------------------------------------------------------ start
  function notFound() {
    setTitle("Page not found");
    const actions = el("div", "state-actions");
    actions.append(link("/", "btn btn-primary", icon("mic"), "Talk to Simran"), link("/cards", "btn btn-outline", "See all cards"));
    render(statePanel("help", "Page not found", "This page doesn't exist. Check the address, or carry on from here.", actions));
  }

  async function start() {
    if (!KNOWN_PAGE) {
      notFound();
      return;
    }
    try {
      if (SECTION === "faq") {
        faqPage(await getJSON("/api/faq"));
        return;
      }
      const data = await getJSON("/api/catalog");
      if (SECTION === "cards" && ITEM) cardPage(data, safeDecode(ITEM));
      else if (SECTION === "cards") cardsPage(data);
      else if (SECTION === "eligibility") eligibilityPage(data);
      else applyPage(data);
      if (location.hash && SECTION === "cards" && !ITEM) scrollToHash();
    } catch (e) {
      showError();
    }
  }
  start();
})();
