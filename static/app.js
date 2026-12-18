/* Kosh Bank AI card advisor: browser client.
 *
 * Mic -> Silero VAD in the browser (@ricky0123/vad-web) -> each finished utterance goes
 * to the server as 16 kHz 16-bit PCM over a WebSocket. The server answers with sentence
 * text (JSON) and 24 kHz PCM audio, which we schedule gaplessly with Web Audio.
 * Talking over the agent stops playback at once and tells the server what was heard.
 *
 * Binary frame from the server: [uint32 big-endian header length][JSON header][PCM16 LE]
 * Turn numbers: the server numbers every message we send (turn_start). Agent output for
 * a turn at or below `dropThrough` is stale (interrupted or superseded) and is discarded.
 *
 * The page: a call stage (audio-reactive orb, status, controls), the live transcript with
 * the agent's actions and each reply's response time, and an insights column (card match,
 * eligibility, captured next steps, the card catalogue). Finished conversations are kept in
 * this browser and listed on the start page, where they can be opened again. Below 1360 px
 * the transcript and insights become tabs; below 860 px the stage shrinks to a call bar.
 */
(() => {
  "use strict";

  const VAD_ASSETS = "https://cdn.jsdelivr.net/npm/@ricky0123/vad-web@0.0.31/dist/";
  const ORT_ASSETS = "https://cdn.jsdelivr.net/npm/onnxruntime-web@1.22.0/dist/";
  // Normal listening, and a stricter profile while the agent talks so that speaker
  // echo does not interrupt it (a real interruption still does).
  const VAD_NORMAL = { positiveSpeechThreshold: 0.5, negativeSpeechThreshold: 0.35, minSpeechMs: 250 };
  const VAD_AGENT_TALKING = { positiveSpeechThreshold: 0.8, negativeSpeechThreshold: 0.6, minSpeechMs: 400 };
  const IN_RATE = 16000;
  const MIN_UTTERANCE_SAMPLES = IN_RATE * 0.25;
  const MAX_UTTERANCE_SAMPLES = IN_RATE * 29;
  const MAX_TEXT = 400;
  const REDUCED_MOTION = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const NARROW = window.matchMedia ? window.matchMedia("(max-width: 1359px)") : { matches: false };
  const PHONE = window.matchMedia ? window.matchMedia("(max-width: 860px)") : { matches: false };

  const LANG_NAMES = {
    "en-IN": "English", "hi-IN": "Hindi", "ta-IN": "Tamil", "te-IN": "Telugu", "kn-IN": "Kannada",
    "ml-IN": "Malayalam", "mr-IN": "Marathi", "bn-IN": "Bengali", "gu-IN": "Gujarati", "pa-IN": "Punjabi", "od-IN": "Odia",
  };
  const CARD_LABELS = {
    freedom: "Everyday", cashback_plus: "Cashback", voyager: "Travel", signature: "Lifestyle",
    reserve: "Metal", secure: "Secured", business_edge: "Business",
  };
  const ELIGIBILITY = {
    likely: ["Likely eligible", "ok", "check"],
    borderline: ["Borderline", "warn", "alert"],
    need_more_info: ["Needs a few details", "info", "info"],
    unlikely: ["Unlikely to qualify", "bad", "alert"],
    error: ["Could not check", "bad", "alert"],
  };
  const END_NOTES = {
    time_limit: "Call ended: demo calls are limited to a few minutes.",
    caller_ended: "Call ended",
    goodbye: "Call ended by the advisor",
    turn_limit: "Call ended: this demo limits the number of turns per call.",
  };
  const STATUS = {
    idle: "Ready when you are",
    loading: "Loading voice detection…",
    connecting: "Connecting…",
    listening: "Listening",
    typing: "Text mode · replies are spoken",
    user: "Hearing you…",
    thinking: "Thinking…",
    speaking: "Speaking · interrupt any time",
    muted: "Microphone muted",
    ending: "Wrapping up…",
  };

  const $ = (id) => document.getElementById(id);
  const ui = {
    body: document.body,
    orb: $("orb"), agentName: $("agentName"), status: $("status"), statusText: $("statusText"),
    timer: $("timer"), timerText: $("timerText"), timerFill: $("timerFill"), timerLeft: $("timerLeft"),
    language: $("language"), voicePicker: $("voicePicker"),
    callBtn: $("callBtn"), callBtnText: $("callBtnText"), muteBtn: $("muteBtn"),
    workspace: $("workspace"), tabConversation: $("tabConversation"), tabInsights: $("tabInsights"), insightsDot: $("insightsDot"),
    liveBadge: $("liveBadge"), langChip: $("langChip"), sessionInfo: $("sessionInfo"),
    transcript: $("transcript"), welcome: $("welcome"), welcomeTitle: $("welcomeTitle"), prompts: $("prompts"), jumpBtn: $("jumpBtn"),
    backBtn: $("backBtn"), pastBadge: $("pastBadge"),
    history: $("history"), historyList: $("historyList"), historyMore: $("historyMore"), historyClear: $("historyClear"),
    suggest: $("suggest"), suggestRow: $("suggestRow"), suggestClose: $("suggestClose"),
    textForm: $("textForm"), textInput: $("textInput"), sendBtn: $("sendBtn"),
    matchBody: $("matchBody"), matchTag: $("matchTag"),
    eligCard: $("eligCard"), eligBody: $("eligBody"),
    leadBox: $("leadBox"), leadCount: $("leadCount"),
    cardList: $("cardList"), toasts: $("toasts"),
  };

  // ------------------------------------------------------------------ state
  const S = {
    ws: null,
    phase: "idle", // idle | connecting | live | ending
    loadingVad: false,
    ready: false,
    greeted: false,
    queuedTexts: [],
    queuedRow: null, // the chat row showing queuedTexts until they are sent
    agentName: "Simran",
    voicePref: "female",
    serverState: "idle",
    serverStateTurn: 0,
    serverTurn: 0,
    pendingStarts: 0, // messages sent that the server has not numbered yet
    dropThrough: 0,
    toldServer: new Set(),
    userSpeaking: false,
    vad: null,
    vadProfile: null,
    micOn: false,
    muted: false,
    maxSeconds: 360,
    startedAt: 0,
    timerId: null,
    pingId: null,
    pendingUserRows: [],
    userRowByTurn: new Map(),
    agentRowByTurn: new Map(),
    // per call, for the insights column, the end-of-call summary and the saved history
    leads: [],
    match: null,
    matchData: null,
    eligData: null,
    latencies: [],
    callId: "",
    callStartedAt: 0,
    sessionId: "",
    viewing: null, // id of the saved conversation on screen, if any
    historyAll: false,
    suggestHidden: false,
    visual: "idle",
    cards: new Map(),
  };

  // Audio output
  const A = { ctx: null, gain: null, analyser: null, nextTime: 0, sources: new Set(), turn: 0, heardSeq: 0, timers: [] };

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
    svg.appendChild(use);
    return svg;
  }

  const inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
  const rupees = (n) => "₹" + inr.format(Math.round(Number(n) || 0));
  const fmtMs = (ms) => (ms >= 1000 ? (ms / 1000).toFixed(2) + " s" : Math.round(ms) + " ms");
  const mmss = (s) => String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
  const capitalise = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);
  const median = (arr) => {
    if (!arr.length) return null;
    const s = [...arr].sort((a, b) => a - b);
    const m = Math.floor(s.length / 2);
    return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
  };

  function toast(text, kind = "error", ms = 7000) {
    const node = el("div", "toast " + kind);
    node.setAttribute("role", kind === "error" ? "alert" : "status");
    const close = el("button", "toast-close");
    close.type = "button";
    close.setAttribute("aria-label", "Dismiss");
    close.append(icon("x"));
    node.append(icon(kind === "error" ? "alert" : "info"), el("span", "toast-text", text), close);
    const remove = () => node.remove();
    close.addEventListener("click", remove);
    ui.toasts.append(node);
    while (ui.toasts.children.length > 3) ui.toasts.firstElementChild.remove();
    setTimeout(remove, ms);
  }

  function send(obj) {
    if (S.ws && S.ws.readyState === WebSocket.OPEN) S.ws.send(JSON.stringify(obj));
  }

  // ------------------------------------------------------------------ transcript UI
  const nearBottom = () => {
    const t = ui.transcript;
    return t.scrollHeight - t.scrollTop - t.clientHeight < 160;
  };
  function scrollToEnd() {
    ui.transcript.scrollTop = ui.transcript.scrollHeight;
    ui.jumpBtn.hidden = true;
  }
  function afterGrow(stick) {
    if (stick) scrollToEnd();
    else ui.jumpBtn.hidden = false;
  }

  // The start page (welcome, suggestions, saved conversations) sits in the transcript until a
  // call's first message replaces it. It is kept, so "Back" can show it again.
  const atHome = () => ui.welcome.parentNode === ui.transcript;

  function append(node) {
    if (atHome()) ui.welcome.remove();
    const stick = nearBottom();
    // A typed message waiting for the greeting stays at the foot of the chat until it is sent.
    if (S.queuedRow && S.queuedRow.isConnected && node !== S.queuedRow) ui.transcript.insertBefore(node, S.queuedRow);
    else ui.transcript.appendChild(node);
    afterGrow(stick);
  }

  function addSystem(text) {
    const row = el("div", "sys", text);
    append(row);
    return row;
  }

  function typingDots() {
    const dots = el("span", "dots");
    dots.setAttribute("aria-label", "transcribing");
    dots.append(el("i"), el("i"), el("i"));
    return dots;
  }

  function addUserRow(text, pending) {
    const row = el("div", "msg user" + (pending ? " pending" : ""));
    const bubble = el("div", "bubble");
    if (pending) bubble.append(typingDots());
    else bubble.textContent = text;
    row.append(bubble, el("div", "meta", pending ? "You · transcribing…" : "You · typed"));
    append(row);
    return row;
  }

  function agentRow(turn, lang) {
    let row = S.agentRowByTurn.get(turn);
    if (!row) {
      row = el("div", "msg agent");
      row.dataset.turn = String(turn);
      const body = el("div", "msg-body");
      const name = S.agentName + (lang && LANG_NAMES[lang] && lang !== "en-IN" ? " · " + LANG_NAMES[lang] : "");
      body.append(el("div", "bubble"), el("div", "meta", name));
      row.append(el("div", "msg-avatar", S.agentName.charAt(0)), body);
      append(row);
      S.agentRowByTurn.set(turn, row);
    }
    return row;
  }

  function addAgentSentence(turn, seq, text, lang) {
    const row = agentRow(turn, lang);
    const span = el("span", "sent", text + " ");
    span.dataset.turn = String(turn);
    span.dataset.seq = String(seq);
    const stick = nearBottom();
    row.querySelector(".bubble").appendChild(span);
    afterGrow(stick);
  }

  function sentences(turn) {
    return ui.transcript.querySelectorAll(`.sent[data-turn="${turn}"]`);
  }

  function highlightSentence(turn, seq) {
    sentences(turn).forEach((s) => {
      const n = Number(s.dataset.seq);
      s.classList.toggle("now", n === seq);
      if (n < seq) s.classList.add("heard");
    });
  }

  function clearHighlight() {
    ui.transcript.querySelectorAll(".sent.now").forEach((s) => { s.classList.remove("now"); s.classList.add("heard"); });
  }

  function lastAgentRow(turn) {
    const rows = ui.transcript.querySelectorAll(`.msg.agent[data-turn="${turn}"]`);
    return rows[rows.length - 1] || null;
  }

  function markInterrupted(turn, heard) {
    let cut = false;
    sentences(turn).forEach((s) => {
      s.classList.remove("now");
      if (Number(s.dataset.seq) > heard) { s.classList.add("unheard"); cut = true; } else { s.classList.add("heard"); }
    });
    const row = lastAgentRow(turn);
    if (row && !row.querySelector(".tag-cut")) {
      row.querySelector(".meta").append(el("span", "tag-cut", cut ? "Interrupted" : "Interrupted at the end"));
    }
  }

  /** One of the agent's actions (a tool call or a captured lead) as a row in the transcript. */
  function buildAction(iconName, label, detail, kind) {
    const row = el("div", "action" + (kind ? " " + kind : ""));
    const ic = el("span", "action-icon");
    ic.append(icon(iconName));
    const text = el("span", "action-text");
    text.append(el("span", "action-label", label));
    if (detail) text.append(el("span", "action-detail", detail));
    row.append(ic, text);
    return row;
  }

  function addAction(iconName, label, detail, kind) {
    append(buildAction(iconName, label, detail, kind));
  }

  function describeTool(msg) {
    const d = msg.data || {};
    switch (msg.name) {
      case "recommend_cards": {
        const top = d.top && d.top[0];
        return ["sparkles", "Compared all 7 cards for your spending",
          top ? `Best fit: ${top.card} · about ${rupees(top.net_value_inr)} a year` : msg.summary];
      }
      case "check_eligibility": {
        const label = (ELIGIBILITY[d.status] || ELIGIBILITY.error)[0];
        return ["shield", "Checked eligibility", d.card ? `${d.card}: ${label.toLowerCase()}` : msg.summary];
      }
      case "search_knowledge_base":
        return ["search", "Searched the FAQ",
          d.top_question ? `Found: “${d.top_question}”` : d.query ? `No exact answer for “${d.query}”` : msg.summary];
      case "end_call":
        return ["phone", "Wrapping up the call", ""];
      default:
        return ["zap", msg.name, msg.summary];
    }
  }

  // ------------------------------------------------------------------ insights column
  function flagInsights(card) {
    if (card) {
      card.classList.remove("flash");
      void card.offsetWidth; // restart the animation
      card.classList.add("flash");
    }
    if (NARROW.matches && ui.workspace.dataset.tab !== "insights") ui.insightsDot.hidden = false;
  }

  function cardVisual(id, mini) {
    const meta = S.cards.get(id) || {};
    const c = el("div", "cc" + (mini ? " cc-mini" : ""));
    c.dataset.card = id;
    if (mini) { c.setAttribute("aria-hidden", "true"); return c; }
    const top = el("div", "cc-top");
    top.append(el("span", "cc-bank", "KOSH"), el("span", "cc-tier", CARD_LABELS[id] || meta.tier || ""));
    const mid = el("div", "cc-mid");
    mid.append(el("span", "cc-chip"));
    const bottom = el("div", "cc-bottom");
    bottom.append(el("span", "cc-name", String(meta.name || "").replace(/^Kosh /, "")), el("span", "cc-network", meta.network || ""));
    c.append(top, mid, bottom);
    c.setAttribute("role", "img");
    c.setAttribute("aria-label", (meta.name || id) + " card");
    return c;
  }

  function renderMatch(data, quiet) {
    const list = (data && data.top) || [];
    const top = list[0];
    if (!top) return;
    S.match = top;
    S.matchData = data;
    const box = ui.matchBody;
    box.textContent = "";
    const wrap = el("div", "match");

    const value = el("div", "match-value");
    const label = el("div");
    label.append(el("div", "eyebrow", "Best fit for you"), el("div", "elig-card", top.card));
    const num = el("div", "big-num", rupees(top.net_value_inr));
    num.append(el("small", null, "/ year"));
    value.append(label, num);

    const split = el("dl", "match-split");
    for (const [k, v] of [["Rewards", top.rewards_inr], ["Perks", top.perks_inr], ["Annual fee", top.fee_inr]]) {
      const d = el("div");
      d.append(el("dt", null, k), el("dd", null, rupees(v)));
      split.append(d);
    }

    const why = el("ul", "why");
    for (const reason of top.why || []) {
      const li = el("li");
      li.append(icon("check"), el("span", null, capitalise(reason)));
      why.append(li);
    }

    wrap.append(cardVisual(top.card_id), value, split, why);

    if (list.length > 1) {
      const alts = el("div");
      alts.append(el("div", "alts-title", "Also worth a look"));
      for (const alt of list.slice(1)) {
        const b = el("button", "alt");
        b.type = "button";
        b.dataset.ask = `Tell me more about the ${alt.card}`;
        b.append(cardVisual(alt.card_id, true), el("span", "alt-name", alt.card), el("span", "alt-val", "≈ " + rupees(alt.net_value_inr) + "/yr"));
        alts.append(b);
      }
      wrap.append(alts);
    }
    if (data.assumptions && data.assumptions.length) {
      wrap.append(el("p", "fine", "Estimate assumes " + data.assumptions.join("; ") + ". Net value is rewards plus perks minus fees."));
    }
    box.append(wrap);
    ui.matchTag.hidden = !!quiet;
    if (!quiet) flagInsights(box.closest(".icard"));
  }

  function renderEligibility(data, quiet) {
    if (!data || !data.status) return;
    S.eligData = data;
    const [label, tone, ic] = ELIGIBILITY[data.status] || ELIGIBILITY.error;
    const box = ui.eligBody;
    box.textContent = "";
    const top = el("div", "elig-top");
    const badge = el("span", "badge badge-" + tone);
    badge.append(icon(ic), document.createTextNode(label));
    top.append(el("span", "elig-card", data.card || "Kosh Bank card"), badge);
    box.append(top);
    const notes = [...(data.reasons || [])];
    if (data.missing_info && data.missing_info.length) notes.push("Still needed: " + data.missing_info.join(", ").replace(/_/g, " "));
    if (notes.length) {
      const ul = el("ul", "elig-list");
      for (const n of notes) ul.append(el("li", null, capitalise(n)));
      box.append(ul);
    }
    box.append(el("p", "fine", "Indicative only. Final approval follows Kosh Bank's credit and KYC checks."));
    ui.eligCard.hidden = false;
    if (!quiet) flagInsights(ui.eligCard);
  }

  function renderLeads(quiet) {
    const box = ui.leadBox;
    box.textContent = "";
    if (!S.leads.length) {
      box.append(el("p", "empty-text", "When you agree to apply or ask for a callback, Simran reads your details back and asks for your consent. The request then appears here, with its reference number."));
      ui.leadCount.hidden = true;
      return;
    }
    const list = el("div", "leads");
    for (const lead of S.leads) {
      const isApp = lead.kind === "application";
      const card = el("div", "lead");
      const head = el("div", "lead-head");
      const ic = el("span", "lead-icon");
      ic.append(icon(isApp ? "file" : "calendar"));
      head.append(ic, el("span", "lead-title", isApp ? "Application started" : "Callback booked"), el("span", "lead-ref", lead.reference_id || ""));
      const dl = el("dl", "lead-dl");
      const rows = isApp
        ? [["Card", lead.card], ["Name", lead.full_name], ["Mobile", lead.mobile_number], ["City", lead.city], ["Language", lead.preferred_language]]
        : [["When", lead.callback_at], ["Topic", lead.topic], ["Name", lead.full_name], ["Mobile", lead.mobile_number], ["Language", lead.preferred_language]];
      for (const [k, v] of rows) {
        if (v === undefined || v === null || v === "") continue;
        const d = el("div");
        d.append(el("dt", null, k), el("dd", null, String(v)));
        dl.append(d);
      }
      card.append(head, dl);
      list.append(card);
    }
    box.append(list, el("p", "fine", "Demo only: no SMS or call is made. Details are held in memory and cleared when the server restarts."));
    ui.leadCount.textContent = String(S.leads.length);
    ui.leadCount.hidden = false;
    if (!quiet) flagInsights(box.closest(".icard"));
  }

  /** Split the server's time to first audio into speech-to-text, LLM and TTS parts. */
  function latencyParts(m) {
    const total = m.voice_to_voice_ms;
    const stt = m.stt_ms || 0;
    let llm;
    let tts;
    if (m.first_sentence_ms != null) {
      llm = Math.max(0, m.first_sentence_ms - stt);
      tts = Math.max(0, total - m.first_sentence_ms);
    } else {
      llm = m.llm_first_token_ms || 0;
      tts = Math.max(0, total - stt - llm);
    }
    return { total, stt, llm, tts };
  }

  function showMetrics(turn, m, isGreeting) {
    if (m.voice_to_voice_ms == null || isGreeting) return; // the greeting is cached audio
    const p = latencyParts(m);
    const row = lastAgentRow(turn);
    if (row) {
      const chip = el("span", "lat-chip");
      const parts = [p.stt ? `STT ${Math.round(p.stt)}` : "", `LLM ${Math.round(p.llm)}`, `TTS ${Math.round(p.tts)} ms`].filter(Boolean);
      chip.append(icon("zap"), document.createTextNode(`${fmtMs(p.total)}  ·  ${parts.join(" · ")}`));
      chip.title = "Server time from receiving your words to the first audio of the reply";
      row.querySelector(".meta").append(chip);
    }
    S.latencies.push(p.total);
  }

  function renderCatalog(cards) {
    ui.cardList.textContent = "";
    for (const c of cards) {
      S.cards.set(c.id, c);
      const li = el("li");
      const b = el("button", "cat-item");
      b.type = "button";
      b.dataset.ask = `Tell me about the ${c.name}`;
      const text = el("span", "cat-text");
      text.append(el("b", null, c.name), el("small", null, `${c.fee} · ${c.best_for}`));
      b.title = c.headline;
      b.append(cardVisual(c.id, true), text, icon("chevron", "cat-go"));
      li.append(b);
      ui.cardList.append(li);
    }
  }

  function resetInsights() {
    S.match = null;
    S.matchData = null;
    S.eligData = null;
    S.latencies = [];
    S.leads = [];
    ui.matchTag.hidden = true;
    ui.matchBody.textContent = "";
    const empty = el("div", "empty-mini");
    const ghosts = el("div", "ghost-cards");
    ghosts.setAttribute("aria-hidden", "true");
    ghosts.append(el("i"), el("i"), el("i"));
    empty.append(ghosts, el("p", null, "Tell Simran how you spend. Your best-fit card appears here, with its estimated value per year and why it fits."));
    ui.matchBody.append(empty);
    ui.eligCard.hidden = true;
    ui.eligBody.textContent = "";
    renderLeads();
    ui.insightsDot.hidden = true;
  }

  /** The end-of-call card: rows of [icon, bold part, rest], then a new-call button. */
  function buildSummary(note, timeText, rows) {
    const box = el("div", "summary");
    const head = el("div", "summary-head");
    head.append(icon("check"), document.createTextNode(note || "Call ended"));
    if (timeText) head.append(el("span", null, timeText));
    const ul = el("ul");
    for (const [ic, strong, rest] of rows) {
      const li = el("li");
      const span = el("span");
      if (strong) span.append(el("b", null, strong));
      if (rest) span.append(document.createTextNode(rest));
      li.append(icon(ic), span);
      ul.append(li);
    }
    if (ul.children.length) box.append(head, ul);
    else box.append(head, el("p", "fine", "Start a new call any time."));
    const again = el("button", "btn-secondary");
    again.type = "button";
    again.dataset.action = "new-call";
    again.append(icon("rotate"), document.createTextNode("Start a new call"));
    if (!ul.children.length) again.style.marginTop = "12px";
    box.append(again);
    return box;
  }

  function addSummary(note, seconds) {
    const rows = [];
    if (S.match) rows.push(["sparkles", S.match.card, ` recommended, worth about ${rupees(S.match.net_value_inr)} a year`]);
    for (const lead of S.leads) {
      rows.push([lead.kind === "application" ? "file" : "calendar",
        lead.kind === "application" ? "Application started" : "Callback booked", ` · ${lead.reference_id || ""}`]);
    }
    if (S.latencies.length) rows.push(["zap", fmtMs(median(S.latencies)), ` median response time over ${S.latencies.length} ${S.latencies.length === 1 ? "reply" : "replies"}`]);
    const box = buildSummary(note, seconds > 0 ? mmss(seconds) : "", rows);
    append(box);
    // On phones the whole page scrolls once a call ends, and the stage grows back above the
    // transcript: bring the summary into view rather than leaving it below the fold.
    if (PHONE.matches) box.scrollIntoView({ block: "center", behavior: REDUCED_MOTION ? "auto" : "smooth" });
  }

  // ------------------------------------------------------------------ saved conversations
  // Finished calls are kept in this browser (localStorage), newest first, and listed on the
  // start page. Nothing leaves the browser; long digit runs (phone numbers) are masked first.
  const HISTORY_KEY = "kosh.history";
  const HISTORY_MAX = 20;
  const HISTORY_SHOWN = 5;
  const MODE_LABELS = { voice: "Voice call", text: "Text chat", mixed: "Voice and text" };
  const timeFmt = new Intl.DateTimeFormat("en-IN", { hour: "numeric", minute: "2-digit" });
  const dayFmt = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short" });

  function maskDigits(text) {
    return String(text || "").replace(/\+?\d[\d\s-]{8,}\d/g, (run) => {
      const d = run.replace(/\D/g, "");
      return d.length >= 10 ? d.slice(0, 2) + "X".repeat(d.length - 4) + d.slice(-2) : run;
    });
  }

  function loadHistory() {
    try {
      const list = JSON.parse(localStorage.getItem(HISTORY_KEY) || "[]");
      return Array.isArray(list) ? list.filter((c) => c && typeof c.id === "string" && Array.isArray(c.items)) : [];
    } catch (e) {
      return [];
    }
  }

  function storeHistory(list) {
    // If the browser's storage is full, drop the oldest conversations until the rest fit.
    for (let n = Math.min(list.length, HISTORY_MAX); n > 0; n--) {
      try {
        localStorage.setItem(HISTORY_KEY, JSON.stringify(list.slice(0, n)));
        return;
      } catch (e) { /* full, or storage is off: try with fewer */ }
    }
  }

  const ownText = (node, keepSpaces) => {
    const text = [...node.childNodes].filter((n) => n.nodeType === Node.TEXT_NODE).map((n) => n.textContent).join("");
    return keepSpaces ? text : text.trim();
  };
  const iconOf = (node) => {
    const use = node && node.querySelector("use");
    return use ? (use.getAttribute("href") || "").replace("#i-", "") : "zap";
  };

  /** The conversation on screen as plain data, to save now and draw again later. */
  function snapshotTranscript() {
    const items = [];
    for (const node of ui.transcript.children) {
      if (node.dataset.live) continue;
      const c = node.classList;
      if (c.contains("msg") && c.contains("user")) {
        if (c.contains("pending")) continue;
        items.push({ t: "user", text: maskDigits(node.querySelector(".bubble").textContent), meta: node.querySelector(".meta").textContent });
      } else if (c.contains("msg") && c.contains("agent")) {
        const sents = [...node.querySelectorAll(".sent")].map((s) => [maskDigits(s.textContent), s.classList.contains("unheard") ? 1 : 0]);
        if (!sents.length) continue;
        const meta = node.querySelector(".meta");
        const chip = meta.querySelector(".lat-chip");
        const cut = meta.querySelector(".tag-cut");
        items.push({
          t: "agent", avatar: node.querySelector(".msg-avatar").textContent, name: ownText(meta), sents,
          chip: chip ? chip.textContent : "", cut: cut ? cut.textContent : "",
        });
      } else if (c.contains("action")) {
        const detail = node.querySelector(".action-detail");
        items.push({
          t: "action", icon: iconOf(node.querySelector(".action-icon")), label: node.querySelector(".action-label").textContent,
          detail: detail ? maskDigits(detail.textContent) : "", kind: c.contains("ok") ? "ok" : "",
        });
      } else if (c.contains("sys")) {
        items.push({ t: "sys", text: node.textContent });
      } else if (c.contains("summary")) {
        const head = node.querySelector(".summary-head");
        const time = head.querySelector("span");
        const rows = [...node.querySelectorAll("li")].map((li) => {
          const span = li.querySelector("span");
          const b = span.querySelector("b");
          return [iconOf(li), b ? b.textContent : "", maskDigits(ownText(span, true))];
        });
        items.push({ t: "summary", note: ownText(head), time: time ? time.textContent : "", rows });
      }
    }
    return items;
  }

  function drawItem(item) {
    switch (item.t) {
      case "user": {
        const row = el("div", "msg user");
        row.append(el("div", "bubble", item.text), el("div", "meta", item.meta || "You"));
        return row;
      }
      case "agent": {
        const row = el("div", "msg agent");
        const body = el("div", "msg-body");
        const bubble = el("div", "bubble");
        for (const [text, unheard] of item.sents || []) bubble.append(el("span", unheard ? "sent unheard" : "sent", text));
        const meta = el("div", "meta", item.name || S.agentName);
        if (item.chip) {
          const chip = el("span", "lat-chip");
          chip.append(icon("zap"), document.createTextNode(item.chip));
          meta.append(chip);
        }
        if (item.cut) meta.append(el("span", "tag-cut", item.cut));
        body.append(bubble, meta);
        row.append(el("div", "msg-avatar", item.avatar || "S"), body);
        return row;
      }
      case "action":
        return buildAction(item.icon || "zap", item.label || "", item.detail, item.kind);
      case "sys":
        return el("div", "sys", item.text);
      case "summary":
        return buildSummary(item.note, item.time, Array.isArray(item.rows) ? item.rows : []);
      default:
        return null;
    }
  }

  function saveConversation(seconds, unfinished) {
    const items = snapshotTranscript();
    const said = items.filter((i) => i.t === "user");
    if (!said.length || !S.callId) return; // nothing was said: not worth keeping
    const typed = said.filter((i) => / · typed$/.test(i.meta)).length;
    const langs = [...new Set(said.map((i) => i.meta.replace(/^You · /, "")).filter((l) => l && l !== "typed" && l !== "voice"))];
    const entry = {
      id: S.callId,
      at: S.callStartedAt || Date.now(),
      seconds: Math.max(0, seconds || 0),
      session: S.sessionId,
      mode: typed === said.length ? "text" : typed ? "mixed" : "voice",
      langs,
      first: said[0].text,
      unfinished: !!unfinished,
      items,
      insights: { match: S.matchData, elig: S.eligData, leads: S.leads.slice() },
    };
    storeHistory([entry, ...loadHistory().filter((c) => c.id !== entry.id)]);
  }

  function whenLabel(ts) {
    const d = new Date(ts);
    if (!Number.isFinite(d.getTime())) return "Earlier";
    const now = new Date();
    const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
    const same = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
    const day = same(d, now) ? "Today" : same(d, yesterday) ? "Yesterday" : dayFmt.format(d);
    return `${day}, ${timeFmt.format(d)}`;
  }

  function lengthLabel(s) {
    if (!s) return "";
    return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min` + (s % 60 ? ` ${s % 60} s` : "");
  }

  function historyTags(c) {
    const ins = c.insights || {};
    const tags = [];
    const top = ins.match && Array.isArray(ins.match.top) && ins.match.top[0];
    if (top && top.card) tags.push(["sparkles", top.card, ""]);
    for (const lead of Array.isArray(ins.leads) ? ins.leads : []) {
      tags.push(lead && lead.kind === "application" ? ["file", "Application started", "ok"] : ["calendar", "Callback booked", "ok"]);
    }
    if (!top && ins.elig && ins.elig.status) tags.push(["shield", (ELIGIBILITY[ins.elig.status] || ELIGIBILITY.error)[0], ""]);
    return tags.slice(0, 3);
  }

  function historyItem(c) {
    const b = el("button", "hist-item");
    b.type = "button";
    b.dataset.open = c.id;
    const ic = el("span", "hist-icon");
    ic.append(icon(c.mode === "text" ? "message" : "phone"));
    const text = el("span", "hist-text");
    const langs = (Array.isArray(c.langs) ? c.langs : []).filter((l) => l !== "English").join(", ");
    const meta = [whenLabel(c.at), lengthLabel(c.seconds), MODE_LABELS[c.mode], langs].filter(Boolean).join(" · ");
    text.append(el("span", "hist-title", c.first ? `“${c.first}”` : "Conversation"), el("span", "hist-meta", meta));
    const tags = historyTags(c);
    if (tags.length) {
      const row = el("span", "hist-tags");
      for (const [name, label, tone] of tags) {
        const tag = el("span", "hist-tag" + (tone ? " " + tone : ""));
        tag.append(icon(name), document.createTextNode(label));
        row.append(tag);
      }
      text.append(row);
    }
    b.append(ic, text, icon("chevron", "hist-go"));
    const li = el("li");
    li.append(b);
    return li;
  }

  function renderHistory() {
    const list = loadHistory();
    ui.history.hidden = !list.length;
    ui.historyList.textContent = "";
    for (const c of S.historyAll ? list : list.slice(0, HISTORY_SHOWN)) {
      try { ui.historyList.append(historyItem(c)); } catch (e) { /* skip a damaged entry */ }
    }
    ui.historyMore.hidden = list.length <= HISTORY_SHOWN;
    ui.historyMore.textContent = S.historyAll ? "Show fewer" : `Show all ${list.length}`;
  }

  /** Show a saved conversation, read-only, with the insights it ended with. */
  function openConversation(id) {
    if (S.phase !== "idle") return;
    const c = loadHistory().find((x) => x.id === id);
    if (!c) { renderHistory(); return; }
    S.viewing = id;
    ui.welcome.remove();
    ui.transcript.textContent = "";
    for (const item of c.items) {
      try {
        const node = item && drawItem(item);
        if (node) ui.transcript.append(node);
      } catch (e) { /* skip a damaged item */ }
    }
    if (c.unfinished) ui.transcript.append(el("div", "sys", "The page was closed during this call"));
    ui.transcript.scrollTop = 0;
    ui.jumpBtn.hidden = true;
    ui.langChip.hidden = true;
    resetInsights();
    try {
      const ins = c.insights || {};
      if (ins.match) renderMatch(ins.match, true);
      if (ins.elig) renderEligibility(ins.elig, true);
      if (Array.isArray(ins.leads) && ins.leads.length) {
        S.leads = ins.leads.slice();
        renderLeads(true);
      }
    } catch (e) { /* the transcript still shows */ }
    ui.sessionInfo.textContent = c.session ? "session " + c.session : "";
    ui.pastBadge.textContent = whenLabel(c.at);
    renderState();
    const page = document.querySelector(".app");
    if (PHONE.matches && page) {
      // on phones the whole page scrolls: bring the conversation's header to the top
      page.scrollTop += ui.workspace.getBoundingClientRect().top - page.getBoundingClientRect().top - 8;
    }
    ui.backBtn.focus({ preventScroll: true });
  }

  /** Back to the page shown at the start: welcome, suggestions and saved conversations. */
  function goHome() {
    if (S.phase !== "idle") return;
    S.viewing = null;
    ui.transcript.textContent = "";
    ui.transcript.append(ui.welcome);
    ui.transcript.scrollTop = 0;
    ui.jumpBtn.hidden = true;
    ui.langChip.hidden = true;
    ui.sessionInfo.textContent = "";
    resetInsights();
    renderHistory();
    renderState();
    ui.welcomeTitle.focus({ preventScroll: true });
    const page = document.querySelector(".app");
    if (PHONE.matches) {
      if (page) page.scrollTop = 0; // on phones the whole page scrolls: start at the top
    } else if (!ui.history.hidden) {
      // Glide down to the saved conversations below the suggestions.
      const t = ui.transcript.getBoundingClientRect();
      const h = ui.history.getBoundingClientRect();
      const by = Math.min(h.bottom - t.bottom + 20, h.top - t.top - 12);
      if (by > 0) ui.transcript.scrollTo({ top: ui.transcript.scrollTop + by, behavior: REDUCED_MOTION ? "auto" : "smooth" });
    }
  }

  // ------------------------------------------------------------------ audio output
  function ensureAudioContext() {
    if (!A.ctx) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      A.ctx = new Ctx({ latencyHint: "interactive" });
      A.analyser = A.ctx.createAnalyser(); // drives the orb while the agent speaks
      A.analyser.fftSize = 512;
      A.analyser.smoothingTimeConstant = 0.5;
      A.analyser.connect(A.ctx.destination);
      A.gain = A.ctx.createGain();
      A.gain.connect(A.analyser);
    }
    if (A.ctx.state === "suspended") A.ctx.resume().catch(() => {});
    return A.ctx;
  }

  function playChunk(turn, seq, sampleRate, pcmBuffer) {
    if (!A.ctx) return;
    if (turn !== A.turn) {
      if (A.sources.size) stopPlayback();
      A.turn = turn;
      A.heardSeq = 0;
    }
    const int16 = new Int16Array(pcmBuffer);
    if (!int16.length) return;
    const buffer = A.ctx.createBuffer(1, int16.length, sampleRate);
    const ch = buffer.getChannelData(0);
    for (let i = 0; i < int16.length; i++) ch[i] = int16[i] / 32768;
    const src = A.ctx.createBufferSource();
    src.buffer = buffer;
    src.connect(A.gain);
    const now = A.ctx.currentTime;
    if (A.nextTime < now + 0.02) A.nextTime = now + 0.08; // small cushion when (re)starting
    const startAt = A.nextTime;
    src.start(startAt);
    A.nextTime = startAt + buffer.duration;
    A.sources.add(src);
    src.onended = () => {
      A.sources.delete(src);
      if (!A.sources.size) { clearHighlight(); renderState(); }
    };
    A.timers.push(setTimeout(() => {
      if (turn === A.turn && seq > A.heardSeq) { A.heardSeq = seq; highlightSentence(turn, seq); }
    }, Math.max(0, (startAt - now) * 1000)));
    if (A.sources.size === 1) renderState();
  }

  function stopPlayback() {
    A.timers.forEach(clearTimeout);
    A.timers = [];
    const old = [...A.sources];
    A.sources.clear();
    A.nextTime = 0;
    if (A.ctx && A.gain) {
      const g = A.gain;
      old.forEach((s) => { s.onended = null; });
      g.gain.setTargetAtTime(0, A.ctx.currentTime, 0.015); // quick fade avoids a click
      setTimeout(() => {
        old.forEach((s) => { try { s.stop(); } catch (e) { /* already stopped */ } });
        try { g.disconnect(); } catch (e) { /* ignore */ }
      }, 90);
      A.gain = A.ctx.createGain();
      A.gain.connect(A.analyser);
    }
    renderState();
  }

  function duck(on) {
    if (A.ctx && A.gain) A.gain.gain.setTargetAtTime(on ? 0.3 : 1, A.ctx.currentTime, 0.04);
  }

  function whenPlaybackDone(cb, maxMs = 20000) {
    const t0 = Date.now();
    const check = () => {
      if (!A.sources.size || Date.now() - t0 > maxMs) cb();
      else setTimeout(check, 150);
    };
    check();
  }

  function agentSpeaking() {
    return A.sources.size > 0 || (S.serverState === "speaking" && S.serverStateTurn > S.dropThrough);
  }

  // ------------------------------------------------------------------ orb animation
  // --level (0..1) scales the orb: the agent's output level while it speaks, the
  // caller's mic level while they talk. Runs only during a call.
  let rafId = 0;
  let micLevel = 0;
  let orbLevel = 0;
  let levelBuf = null;

  function startOrb() {
    if (rafId || REDUCED_MOTION) return;
    const tick = () => {
      rafId = requestAnimationFrame(tick);
      let target = 0;
      if (S.visual === "speaking" && A.analyser) {
        if (!levelBuf) levelBuf = new Uint8Array(A.analyser.fftSize);
        A.analyser.getByteTimeDomainData(levelBuf);
        let sum = 0;
        for (let i = 0; i < levelBuf.length; i += 2) {
          const v = (levelBuf[i] - 128) / 128;
          sum += v * v;
        }
        target = Math.min(1, Math.sqrt(sum / (levelBuf.length / 2)) * 3.4);
      } else if (S.visual === "user") {
        target = micLevel;
      } else if (S.visual === "listening") {
        target = micLevel * 0.35;
      }
      micLevel *= 0.86;
      orbLevel += (target - orbLevel) * (target > orbLevel ? 0.5 : 0.12);
      if (orbLevel < 0.003) orbLevel = 0;
      ui.orb.style.setProperty("--level", orbLevel.toFixed(3));
    };
    rafId = requestAnimationFrame(tick);
  }

  function stopOrb() {
    if (rafId) cancelAnimationFrame(rafId);
    rafId = 0;
    orbLevel = 0;
    micLevel = 0;
    ui.orb.style.setProperty("--level", "0");
  }

  // ------------------------------------------------------------------ interruptions
  function tellServer(turn, heard) {
    if (S.toldServer.has(turn)) return;
    S.toldServer.add(turn);
    send({ type: "barge_in", turn, heard_seq: heard });
  }

  /** Stop the agent: playback now, generation on the server. */
  function interrupt() {
    if (A.sources.size) {
      const turn = A.turn;
      const heard = A.heardSeq;
      stopPlayback();
      S.dropThrough = Math.max(S.dropThrough, turn);
      markInterrupted(turn, heard);
      tellServer(turn, heard);
    } else if (
      S.pendingStarts === 0 &&
      S.serverTurn > S.dropThrough &&
      S.serverStateTurn === S.serverTurn &&
      (S.serverState === "thinking" || S.serverState === "speaking")
    ) {
      const turn = S.serverTurn;
      const heard = A.turn === turn ? A.heardSeq : 0;
      S.dropThrough = turn;
      markInterrupted(turn, heard);
      tellServer(turn, heard);
    }
    renderState();
  }

  // ------------------------------------------------------------------ voice activity detection
  let vadPromise = null;

  function loadVad() {
    if (vadPromise) return vadPromise;
    if (!window.vad || !window.vad.MicVAD) return Promise.reject(new Error("The voice detection library did not load."));
    vadPromise = window.vad.MicVAD.new({
      model: "v5",
      startOnLoad: false,
      baseAssetPath: VAD_ASSETS,
      onnxWASMBasePath: ORT_ASSETS,
      ...VAD_NORMAL,
      redemptionMs: 600,
      preSpeechPadMs: 320,
      submitUserSpeechOnPause: false,
      onSpeechStart,
      onSpeechRealStart,
      onVADMisfire,
      onSpeechEnd,
      onFrameProcessed,
    }).catch((err) => { vadPromise = null; throw err; });
    return vadPromise;
  }

  function applyVadProfile() {
    if (!S.vad || !S.micOn) return;
    const profile = agentSpeaking() ? VAD_AGENT_TALKING : VAD_NORMAL;
    if (S.vadProfile === profile) return;
    S.vadProfile = profile;
    try { S.vad.setOptions(profile); } catch (e) { /* ignore */ }
  }

  function onSpeechStart() {
    if (S.phase !== "live" || S.muted) return;
    if (A.sources.size) duck(true);
  }

  function onSpeechRealStart() {
    if (S.phase !== "live" || S.muted || !S.micOn) return;
    S.userSpeaking = true;
    dropQueuedText(); // speaking takes over; the typed words go back to the message box
    S.greeted = true;
    interrupt();
  }

  function onVADMisfire() {
    S.userSpeaking = false;
    duck(false);
    renderState();
  }

  function onSpeechEnd(audio) {
    S.userSpeaking = false;
    duck(false);
    sendUtterance(audio);
    renderState();
  }

  function onFrameProcessed(probs, frame) {
    if (S.phase !== "live" || S.muted || !frame) return;
    let sum = 0;
    let n = 0;
    for (let i = 0; i < frame.length; i += 4) { sum += frame[i] * frame[i]; n++; }
    const level = Math.min(1, Math.sqrt(sum / Math.max(1, n)) * 9);
    if (level > micLevel) micLevel = level;
  }

  function micErrorMessage(err) {
    const name = err && err.name;
    if (name === "NotAllowedError" || name === "SecurityError") return "Microphone access was blocked. Allow it from the address bar to talk, or type your messages instead.";
    if (name === "NotFoundError" || name === "OverconstrainedError") return "No microphone was found. You can type your messages instead.";
    return "Voice input could not start (" + ((err && err.message) || "unknown error") + "). You can type your messages instead.";
  }

  // ------------------------------------------------------------------ sending
  function sendUtterance(audio) {
    if (S.phase !== "live" || !S.ready || S.muted || !S.ws || S.ws.readyState !== WebSocket.OPEN) return;
    const n = Math.min(audio.length, MAX_UTTERANCE_SAMPLES);
    if (n < MIN_UTTERANCE_SAMPLES) return;
    const pcm = new Int16Array(n);
    for (let i = 0; i < n; i++) {
      const s = audio[i] < -1 ? -1 : audio[i] > 1 ? 1 : audio[i];
      pcm[i] = s < 0 ? s * 32768 : s * 32767;
    }
    S.pendingUserRows.push(addUserRow("", true));
    S.dropThrough = Math.max(S.dropThrough, S.serverTurn + S.pendingStarts);
    S.pendingStarts++;
    S.ws.send(pcm.buffer);
  }

  function sendTextNow(text, row) {
    interrupt();
    if (row) {
      // The queued row becomes the sent message, in the place it already holds at the foot of the chat.
      row.classList.remove("queued");
      row.querySelector(".meta").textContent = "You · typed";
    }
    S.pendingUserRows.push(row || addUserRow(text, false));
    S.dropThrough = Math.max(S.dropThrough, S.serverTurn + S.pendingStarts);
    S.pendingStarts++;
    send({ type: "text", text });
    renderState();
  }

  function sendText(raw) {
    const text = String(raw || "").trim().slice(0, MAX_TEXT);
    if (!text) return;
    if (S.phase === "idle") {
      startCall(); // clears the page first (synchronously), so the queued row lands on the new chat
      queueText(text);
      return;
    }
    if (S.phase !== "live" || !S.ready) { queueText(text); return; }
    if (S.queuedTexts.length) {
      // Something typed earlier is still waiting for the greeting: send both now, in the order typed.
      queueText(text);
      flushQueuedText();
      return;
    }
    sendTextNow(text);
  }

  /** Typed before the call is ready: shown at once, sent when the greeting has finished. */
  function queueText(text) {
    S.queuedTexts.push(text);
    const joined = S.queuedTexts.join(" ").slice(0, MAX_TEXT);
    if (!S.queuedRow) {
      S.queuedRow = addUserRow(joined, false);
      S.queuedRow.classList.add("queued");
      S.queuedRow.querySelector(".meta").textContent = `You · typed · sends after ${S.agentName}'s greeting`;
    } else {
      S.queuedRow.querySelector(".bubble").textContent = joined;
    }
  }

  function flushQueuedText() {
    const text = S.queuedTexts.join(" ").slice(0, MAX_TEXT);
    const row = S.queuedRow;
    S.queuedTexts = [];
    S.queuedRow = null;
    if (text && S.phase === "live") sendTextNow(text, row);
    else if (row) row.remove();
  }

  /** The queued words won't be sent (the person spoke, or the call ended): take the row away and
   *  put the words back in the message box, so nothing typed is lost. */
  function dropQueuedText() {
    const text = S.queuedTexts.join(" ").slice(0, MAX_TEXT);
    S.queuedTexts = [];
    if (S.queuedRow) S.queuedRow.remove();
    S.queuedRow = null;
    if (text && !ui.textInput.value.trim()) {
      ui.textInput.value = text;
      ui.sendBtn.disabled = false;
    }
  }

  // ------------------------------------------------------------------ server messages
  function onBinary(buf) {
    if (buf.byteLength < 4) return;
    const headerLen = new DataView(buf).getUint32(0, false);
    if (4 + headerLen > buf.byteLength) return;
    let header;
    try { header = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 4, headerLen))); } catch (e) { return; }
    const turn = Number(header.turn) || 0;
    const seq = Number(header.seq) || 0;
    if (turn <= S.dropThrough || turn < A.turn) {
      tellServer(turn, A.turn === turn ? A.heardSeq : 0);
      return;
    }
    if (S.userSpeaking) {
      // Never talk over the caller: their new words replace this answer.
      S.dropThrough = Math.max(S.dropThrough, turn);
      markInterrupted(turn, 0);
      tellServer(turn, 0);
      return;
    }
    // slice() copies, so the Int16Array view starts on an even byte boundary
    playChunk(turn, seq, Number(header.sr) || 24000, buf.slice(4 + headerLen));
  }

  function onJson(msg) {
    switch (msg.type) {
      case "ready": {
        S.ready = true;
        S.phase = "live";
        S.maxSeconds = msg.max_session_seconds || 360;
        setAgentName(msg.agent_name || S.agentName);
        S.sessionId = msg.session || "";
        ui.sessionInfo.textContent = msg.session ? "session " + msg.session : "";
        startTimer();
        startOrb();
        // a live-call hint: not kept in the saved conversation
        addSystem(S.micOn ? "Call connected · speak any time, you can interrupt" : "Connected in text mode · replies are spoken aloud").dataset.live = "1";
        break;
      }
      case "turn_start": {
        if (msg.source === "audio" || msg.source === "text") {
          S.pendingStarts = Math.max(0, S.pendingStarts - 1);
          const row = S.pendingUserRows.shift();
          if (row) S.userRowByTurn.set(msg.turn, row);
          // The server is working on a caller turn from its first moment (no "listening" flicker).
          S.serverState = "thinking";
          S.serverStateTurn = msg.turn;
        }
        if (msg.source === "greeting") S.greetingTurn = msg.turn;
        S.serverTurn = Math.max(S.serverTurn, msg.turn);
        break;
      }
      case "state": {
        const turn = Number(msg.turn) || 0;
        if (turn <= S.dropThrough && (msg.state === "speaking" || msg.state === "thinking")) break;
        S.serverState = msg.state;
        S.serverStateTurn = turn;
        break;
      }
      case "transcript": {
        let row = S.userRowByTurn.get(msg.turn);
        if (!row) {
          row = addUserRow(msg.text, false);
          S.userRowByTurn.set(msg.turn, row);
        } else {
          row.classList.remove("pending");
          row.querySelector(".bubble").textContent = msg.text;
        }
        const lang = LANG_NAMES[msg.lang] || msg.lang || "";
        row.querySelector(".meta").textContent = msg.typed ? "You · typed" : "You · " + (lang || "voice");
        if (!msg.typed && lang) {
          ui.langChip.textContent = "";
          ui.langChip.append(icon("globe"), document.createTextNode("Hearing " + lang));
          ui.langChip.hidden = false;
        }
        // Earlier words the server folded into this turn, and utterances it dropped
        // unanswered, no longer need their own bubbles.
        const merged = new Set(msg.merged_turns || []);
        for (const [t, r] of S.userRowByTurn) {
          if (t < msg.turn && r !== row && (merged.has(t) || r.classList.contains("pending"))) {
            r.remove();
            S.userRowByTurn.delete(t);
          }
        }
        break;
      }
      case "agent_text": {
        if (msg.turn <= S.dropThrough) break;
        addAgentSentence(msg.turn, msg.seq, msg.text, msg.lang);
        break;
      }
      case "tool": {
        const [ic, label, detail] = describeTool(msg);
        addAction(ic, label, detail);
        if (msg.name === "recommend_cards") renderMatch(msg.data);
        else if (msg.name === "check_eligibility") renderEligibility(msg.data);
        S.agentRowByTurn.delete(msg.turn); // later sentences start a new bubble below the action
        break;
      }
      case "lead": {
        const lead = msg.lead || {};
        S.leads.unshift(lead);
        renderLeads();
        addAction(lead.kind === "application" ? "file" : "calendar",
          lead.kind === "application" ? "Application started" : "Callback booked", lead.reference_id || "", "ok");
        S.agentRowByTurn.delete(msg.turn);
        break;
      }
      case "turn_end": {
        const m = msg.metrics || {};
        const isGreeting = msg.turn === S.greetingTurn;
        if (m.empty) {
          for (const [t, r] of S.userRowByTurn) {
            if (t <= msg.turn && r.classList.contains("pending")) { r.remove(); S.userRowByTurn.delete(t); }
          }
        } else {
          showMetrics(msg.turn, m, isGreeting);
        }
        if (!S.greeted) {
          S.greeted = true;
          if (S.queuedTexts.length) whenPlaybackDone(flushQueuedText);
        }
        break;
      }
      case "error": {
        toast(msg.message || "Something went wrong.");
        if (msg.fatal) endCall(msg.message, false);
        break;
      }
      case "session_end": {
        endCall(END_NOTES[msg.reason] || "Call ended", true);
        break;
      }
      default:
        break; // pong and anything unknown
    }
    renderState();
  }

  // ------------------------------------------------------------------ call lifecycle
  function resetCallState() {
    Object.assign(S, {
      ready: false, greeted: false, serverState: "idle", serverStateTurn: 0, serverTurn: 0,
      pendingStarts: 0, dropThrough: 0, userSpeaking: false, micOn: false, muted: false, vadProfile: null,
      startedAt: 0, greetingTurn: 0,
    });
    S.toldServer = new Set();
    S.pendingUserRows = [];
    S.userRowByTurn = new Map();
    S.agentRowByTurn = new Map();
    A.turn = 0;
    A.heardSeq = 0;
  }

  /** A new call starts on a clean page: transcript, insights and language chip. From the
   *  start page, the welcome stays up until the call's first message replaces it. */
  function resetConversationUI() {
    if (!atHome()) ui.transcript.textContent = "";
    S.viewing = null;
    ui.jumpBtn.hidden = true;
    ui.langChip.hidden = true;
    ui.sessionInfo.textContent = "";
    resetInsights();
  }

  async function startCall() {
    if (S.phase !== "idle") return;
    resetCallState();
    resetConversationUI();
    S.callId = Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    S.callStartedAt = Date.now();
    S.sessionId = "";
    S.phase = "connecting";
    ensureAudioContext(); // inside the click, so the browser lets us play audio
    renderState();

    let mic = false;
    if (window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
      try {
        S.loadingVad = true;
        renderState();
        const v = await loadVad();
        S.loadingVad = false;
        renderState();
        if (S.phase !== "connecting") return;
        v.options.audioContext = A.ctx; // one shared context for mic and playback
        await v.start(); // asks for microphone permission
        S.vad = v;
        mic = true;
      } catch (err) {
        S.loadingVad = false;
        console.warn("Voice input unavailable:", err);
        try {
          const v = await vadPromise;
          if (v && v.errored) { vadPromise = null; S.vad = null; v.destroy().catch(() => {}); }
        } catch (e) { /* ignore */ }
        toast(micErrorMessage(err), "error", 9000);
      }
    } else {
      toast("Voice needs a secure (https) page with microphone access. You can still type your messages.", "error", 9000);
    }
    if (S.phase !== "connecting") { if (mic && S.vad) S.vad.pause().catch(() => {}); return; }
    S.micOn = mic;
    applyVadProfile();
    connect();
  }

  function connect() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws`);
    ws.binaryType = "arraybuffer";
    S.ws = ws;
    ws.onopen = () => {
      ws.send(JSON.stringify({ type: "start", language: ui.language.value, voice: S.voicePref, audio_out: true }));
      S.pingId = setInterval(() => send({ type: "ping" }), 20000);
    };
    ws.onmessage = (ev) => {
      if (S.ws !== ws) return;
      if (typeof ev.data === "string") {
        let msg;
        try { msg = JSON.parse(ev.data); } catch (e) { return; }
        onJson(msg);
      } else {
        onBinary(ev.data);
      }
    };
    ws.onclose = () => {
      if (S.ws !== ws) return;
      endCall(S.ready ? "Connection closed" : "Could not connect to the server. Please try again.", true);
    };
  }

  /** End the call; with `graceful`, let any audio still queued (a goodbye) finish first. */
  function endCall(note, graceful) {
    if (S.phase === "idle" || S.phase === "ending") return;
    if (S.vad && S.micOn) S.vad.pause().catch(() => {});
    S.micOn = false;
    S.userSpeaking = false;
    const wasLive = S.ready && S.startedAt > 0;
    const finish = () => {
      const seconds = wasLive ? Math.floor((Date.now() - S.startedAt) / 1000) : 0;
      teardown();
      if (wasLive) {
        addSummary(note, seconds);
        saveConversation(seconds);
      } else if (note) {
        addSystem(note);
      }
    };
    if (graceful && A.sources.size) {
      S.phase = "ending";
      renderState();
      whenPlaybackDone(finish);
    } else {
      finish();
    }
  }

  function teardown() {
    const ws = S.ws;
    S.ws = null;
    if (ws) {
      try {
        if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "end" }));
        ws.close();
      } catch (e) { /* ignore */ }
    }
    stopPlayback();
    clearHighlight(); // the call is over: no sentence is "now playing"
    clearInterval(S.timerId);
    clearInterval(S.pingId);
    if (S.vad) S.vad.pause().catch(() => {});
    dropQueuedText();
    S.phase = "idle";
    S.ready = false;
    S.micOn = false;
    S.muted = false;
    S.userSpeaking = false;
    S.pendingUserRows.forEach((row) => row.remove());
    S.pendingUserRows = [];
    ui.timer.hidden = true;
    stopOrb();
    renderState();
  }

  async function toggleMute() {
    if (S.phase !== "live" || !S.vad) return;
    if (!S.muted) {
      S.muted = true;
      S.userSpeaking = false;
      duck(false);
      micLevel = 0;
      renderState();
      await S.vad.pause().catch(() => {});
    } else {
      try {
        await S.vad.start();
        S.muted = false;
      } catch (err) {
        toast(micErrorMessage(err));
      }
      renderState();
    }
  }

  function startTimer() {
    clearInterval(S.timerId);
    S.startedAt = Date.now();
    ui.timer.hidden = false;
    const tick = () => {
      const s = Math.floor((Date.now() - S.startedAt) / 1000);
      const left = Math.max(0, S.maxSeconds - s);
      ui.timerText.textContent = mmss(s);
      ui.timerLeft.textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} left`;
      ui.timerFill.style.width = Math.min(100, (100 * s) / Math.max(1, S.maxSeconds)) + "%";
      ui.timer.classList.toggle("warn", left <= 60);
    };
    tick();
    S.timerId = setInterval(tick, 1000);
  }

  function setAgentName(name) {
    S.agentName = name;
    ui.agentName.textContent = name;
  }

  // ------------------------------------------------------------------ render
  function visualState() {
    if (S.phase === "idle") return "idle";
    if (S.phase === "connecting") return S.loadingVad ? "loading" : "connecting";
    if (S.phase === "ending") return "ending";
    if (S.userSpeaking) return "user";
    if (agentSpeaking()) return "speaking";
    if (S.pendingStarts > 0 || (S.serverState === "thinking" && S.serverStateTurn > S.dropThrough)) return "thinking";
    if (S.muted) return "muted";
    return S.micOn ? "listening" : "typing";
  }

  function renderState() {
    const state = visualState();
    S.visual = state;
    ui.body.dataset.phase = S.phase;
    ui.orb.dataset.state = state;
    ui.status.dataset.state = state;
    // A muted caller cannot cut in by voice, so don't promise it while Simran talks.
    const statusText = state === "speaking" && S.muted ? "Speaking · mic muted" : STATUS[state];
    if (ui.statusText.textContent !== statusText) ui.statusText.textContent = statusText;

    const idle = S.phase === "idle";
    const live = S.phase === "live" || S.phase === "ending";
    const home = atHome();
    ui.body.dataset.view = home ? "home" : S.viewing ? "past" : "call";
    ui.backBtn.hidden = home || !idle;
    ui.pastBadge.hidden = !(S.viewing && idle);
    const label = idle ? "Start call" : S.phase === "connecting" ? "Cancel" : "End call";
    if (ui.callBtnText.textContent !== label) ui.callBtnText.textContent = label;
    ui.callBtn.setAttribute("aria-label", label);

    const canMute = S.phase === "live" && !!S.vad && (S.micOn || S.muted);
    ui.muteBtn.hidden = !canMute;
    ui.muteBtn.setAttribute("aria-pressed", String(S.muted));
    const muteLabel = S.muted ? "Unmute microphone" : "Mute microphone";
    ui.muteBtn.setAttribute("aria-label", muteLabel);
    ui.muteBtn.title = muteLabel;
    const use = ui.muteBtn.querySelector("use");
    const want = S.muted ? "#i-mic-off" : "#i-mic";
    if (use.getAttribute("href") !== want) use.setAttribute("href", want);

    ui.language.disabled = !idle;
    ui.voicePicker.querySelectorAll(".seg").forEach((b) => { b.disabled = !idle; });
    ui.liveBadge.hidden = !live;
    ui.suggest.hidden = !(S.phase === "live" && !S.suggestHidden);
    ui.textInput.placeholder = idle
      ? (PHONE.matches ? "Or type a message to start" : "Prefer typing? Type a message to start")
      : S.micOn && !S.muted ? "Type instead of speaking…" : "Type your message…";
    applyVadProfile();
  }

  // ------------------------------------------------------------------ wiring
  ui.callBtn.addEventListener("click", () => {
    if (S.phase === "idle") startCall();
    else if (S.phase === "connecting") {
      teardown();
      if (!ui.transcript.children.length) goHome(); // cancelled before anything was said
    }
    else endCall("Call ended", false); // teardown() tells the server
  });

  ui.muteBtn.addEventListener("click", toggleMute);

  ui.textInput.addEventListener("input", () => { ui.sendBtn.disabled = !ui.textInput.value.trim(); });
  ui.textForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const text = ui.textInput.value;
    ui.textInput.value = "";
    ui.sendBtn.disabled = true;
    sendText(text);
  });

  ui.prompts.addEventListener("click", (ev) => {
    const b = ev.target.closest(".prompt");
    if (b) sendText(b.dataset.text);
  });
  ui.suggestRow.addEventListener("click", (ev) => {
    const chip = ev.target.closest(".chip");
    if (chip) sendText(chip.textContent);
  });
  ui.suggestClose.addEventListener("click", () => { S.suggestHidden = true; renderState(); });

  // "Ask about this card" buttons in the insights column, and "Start a new call" in the summary
  document.addEventListener("click", (ev) => {
    const ask = ev.target.closest("[data-ask]");
    if (ask) { sendText(ask.dataset.ask); return; }
    const again = ev.target.closest('[data-action="new-call"]');
    if (again && S.phase === "idle") startCall();
  });

  ui.transcript.addEventListener("scroll", () => { if (nearBottom()) ui.jumpBtn.hidden = true; }, { passive: true });
  ui.jumpBtn.addEventListener("click", scrollToEnd);

  function pickVoice(voice) {
    if (S.phase !== "idle") return;
    S.voicePref = voice === "male" ? "male" : "female";
    ui.voicePicker.querySelectorAll(".seg").forEach((b) => {
      const on = b.dataset.voice === S.voicePref;
      b.setAttribute("aria-checked", String(on));
      b.tabIndex = on ? 0 : -1;
    });
    setAgentName(S.voicePref === "male" ? "Shubh" : "Simran");
  }
  ui.voicePicker.addEventListener("click", (ev) => {
    const b = ev.target.closest(".seg");
    if (b) pickVoice(b.dataset.voice);
  });
  ui.voicePicker.addEventListener("keydown", (ev) => {
    if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(ev.key)) return;
    ev.preventDefault();
    pickVoice(S.voicePref === "male" ? "female" : "male");
    ui.voicePicker.querySelector('[aria-checked="true"]').focus();
  });

  function selectTab(tab) {
    ui.workspace.dataset.tab = tab;
    for (const b of [ui.tabConversation, ui.tabInsights]) {
      const on = b.dataset.tab === tab;
      b.setAttribute("aria-selected", String(on));
      b.tabIndex = on ? 0 : -1;
    }
    if (tab === "insights") ui.insightsDot.hidden = true;
  }
  [ui.tabConversation, ui.tabInsights].forEach((b) => {
    b.addEventListener("click", () => selectTab(b.dataset.tab));
    b.addEventListener("keydown", (ev) => {
      if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") return;
      const next = ui.workspace.dataset.tab === "insights" ? "conversation" : "insights";
      selectTab(next);
      (next === "insights" ? ui.tabInsights : ui.tabConversation).focus();
    });
  });

  // Saved conversations: open one, go back to the start page, show all, clear
  ui.backBtn.addEventListener("click", goHome);
  ui.historyList.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-open]");
    if (b) openConversation(b.dataset.open);
  });
  ui.historyMore.addEventListener("click", () => { S.historyAll = !S.historyAll; renderHistory(); });
  ui.historyClear.addEventListener("click", () => {
    if (!window.confirm("Delete all saved conversations from this browser?")) return;
    try { localStorage.removeItem(HISTORY_KEY); } catch (e) { /* ignore */ }
    S.historyAll = false;
    renderHistory();
    ui.welcomeTitle.focus({ preventScroll: true });
  });

  // Leaving during a call (for example through the top menu) asks first: the browser shows its own
  // "Leave site?" prompt, so a stray click doesn't drop the call.
  window.addEventListener("beforeunload", (ev) => {
    if (S.phase !== "live") return;
    ev.preventDefault();
    ev.returnValue = "";
  });
  window.addEventListener("pagehide", () => {
    // A call still running when the page goes is saved as it stands, and the server is told.
    if (S.phase === "live" || S.phase === "ending") {
      saveConversation(S.startedAt ? Math.floor((Date.now() - S.startedAt) / 1000) : 0, true);
    }
    if (S.ws) send({ type: "end" });
  });

  // "Ask Simran" links on the other pages open this page with ?ask=<question>. The question waits in
  // the message box; nothing starts (and no credit is used) until the person sends it.
  (function prefillAsk() {
    const params = new URLSearchParams(location.search);
    if (!params.has("ask")) return;
    const text = (params.get("ask") || "").replace(/\s+/g, " ").trim().slice(0, MAX_TEXT);
    params.delete("ask"); // keep any other setting in the address, such as review mode
    const rest = params.toString();
    history.replaceState(null, "", location.pathname + (rest ? "?" + rest : "") + location.hash);
    if (!text) return;
    ui.textInput.value = text;
    ui.textInput.dispatchEvent(new Event("input", { bubbles: true }));
    ui.textInput.focus();
  })();

  fetch("/api/cards")
    .then((r) => (r.ok ? r.json() : []))
    .then(renderCatalog)
    .catch(() => {});

  // Load the VAD model in the background now; the microphone is only requested on "Start call".
  if (window.isSecureContext) {
    setTimeout(() => { loadVad().catch((e) => console.warn("VAD preload failed:", e)); }, 300);
  }

  renderHistory();
  renderState();
})();
