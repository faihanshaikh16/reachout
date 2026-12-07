"use strict";
// Reachout page. Every piece of data goes in with textContent (never as HTML): names, findings and replies are
// untrusted. Every API call carries the per-launch token from the page's meta tag.

const TOKEN = document.querySelector('meta[name="reachout-token"]').content;
const state = { leads: [], counts: {}, status: null, filter: "todo", search: "", dirty: new Set(), tab: "dashboard",
  dash: { leadsAt: 0, mb: null, mbAt: 0, fu: null, fuAt: 0, sig: "", fx: true },
  batch: "", pitch: "", market: "", pincode: "", minReviews: "", channel: "", importInfo: null,
  minRating: "", category: "", area: "", site: "", hasEmail: "", phone: "", priority: "", waFrom: "", imported: "", jobSource: "", sort: "",
  filtersOpen: false, importOpen: null, views: [], fx: true, seenCards: new Set(), firstRender: true, pruned: false, chipKeys: new Set(),
  importPath: "", importBatch: "", importChosen: "", scraperExports: null, scraperLoading: false, selected: new Set() };
const PITCH = { website: "Website-problem message", no_website: "No-website message", hiring: "Hiring-brand message", amazon_audit: "Amazon listing audit" };
// where a job lead was found (the source keys the server uses); also the "Job source" filter on the Leads tab
const JOB_SOURCE_LABEL = { adzuna: "Adzuna", jooble: "Jooble", careerjet: "Careerjet", linkedin: "LinkedIn", indeed: "Indeed", naukri: "Naukri", alert_other: "Other alert" };
const JOB_SOURCE_KEYS = Object.keys(JOB_SOURCE_LABEL);
const JOB_GROUPS = { api: ["adzuna", "jooble", "careerjet"], email: ["linkedin", "indeed", "naukri", "alert_other"] };
const OUTCOMES = ["replied", "interested", "not_interested", "opted_out"];
const STAGE = {
  needs_scan: "Needs a sitecheck scan", ready: "Ready to draft", drafted: "Draft to review",
  approved: "Approved - waiting to send", contacted: "Contacted", followed_up: "Followed up",
  check_manually: "Check manually", replied: "Replied", interested: "Interested", not_interested: "Not interested",
  opted_out: "Opted out", skipped: "Skipped",
};
const FILTERS = [
  ["todo", "To do", (s) => ["ready", "drafted", "check_manually"].includes(s)],
  ["followups", "Follow-ups to approve", (s, l) => l.messages.some((m) => m.kind === "follow_up" && m.status === "draft")],
  ["approved", "Approved", (s) => s === "approved"],
  ["contacted", "Contacted", (s) => ["contacted", "followed_up"].includes(s)],
  ["new_replies", "New replies", (s, l) => s === "replied" && !l.outcome_at],
  ["auto_replies", "Auto-replies", (s, l) => l.reply_guess === "auto_reply" && s !== "replied"],
  ["answered", "Answered", (s) => OUTCOMES.includes(s)],
  ["needs_scan", "Needs scan", (s) => s === "needs_scan"],
  ["skipped", "Skipped", (s) => s === "skipped"],
  ["all", "All", () => true],
];
const GUESS = { interested: "Interested", not_interested: "Not interested", opted_out: "Said stop", stop: "Said stop", unclear: "Not sure", auto_reply: "automatic reply" };
const LANG = { en: "English", mr: "Marathi + English", hi: "Hindi + English" };

// ------------------------------------------------------------------------------------------------ helpers
async function api(path, body) {
  const options = { headers: { "X-Reachout-Token": TOKEN } };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || response.statusText);
  return data;
}

function el(tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "value") node.value = value;
    else if (key === "checked") node.checked = Boolean(value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const kid of kids.flat()) {
    if (kid === undefined || kid === null || kid === false) continue;
    node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return node;
}

function toast(text, bad, extra) {
  const box = document.getElementById("toast");
  box.textContent = text;
  if (extra) box.append(" ", extra);  // e.g. an Undo button
  box.className = bad ? "bad" : "";
  box.hidden = false;
  clearTimeout(toast.timer);
  clearTimeout(toast.hideTimer);
  box.classList.add("show");
  box.classList.remove("leaving");
  toast.timer = setTimeout(() => {
    box.classList.add("leaving");
    toast.hideTimer = setTimeout(() => { box.hidden = true; box.classList.remove("show", "leaving"); }, 200);
  }, bad ? 7000 : (extra ? 9000 : 3500));
}

async function act(promise, okText) {
  try {
    const result = await promise;
    if (okText) toast(typeof okText === "function" ? okText(result) : okText);
    await refreshAll();
    return result;
  } catch (error) {
    toast(error.message, true);
    return null;
  }
}

function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

function put(node, ...kids) {
  node.replaceChildren(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
}

function chip(text, kind) { return el("span", { class: `chip ${kind || ""}`, text }); }

function button(text, onclick, kind) { return el("button", { type: "button", class: kind || "", onclick }, text); }

// ------------------------------------------------------------------------------------------------ "How to fix" help
// Open panels are remembered by key (state.help), so the 5-second re-render redraws them with the same text and
// answers instead of wiping what the user is reading. HELP_NODES points at the newest node of each key.
state.help = {};
const HELP_NODES = new Map();  // key -> Set of nodes (the same message can appear in several rows)

function drawHelp(key, fresh) {
  const nodes = HELP_NODES.get(key);
  if (!nodes) return;
  for (const n of [...nodes]) {
    if (n !== fresh && !n.isConnected) nodes.delete(n);  // drop nodes of earlier renders
    else drawHelpNode(n, key);
  }
}

function drawHelpNode(node, key) {
  const h = state.help[key];
  const link = node.firstChild;
  const panel = node.lastChild;
  link.textContent = h ? "Hide help" : "How to fix";
  if (!h) { panel.replaceChildren(); return; }
  const kids = [];
  if (h.busy === "tips") kids.push(el("p", { class: "muted", text: "Looking it up..." }));
  for (const tip of h.tips || []) {
    kids.push(el("p", {}, el("strong", { text: tip.title })), el("ol", {}, tip.steps.map((st) => el("li", { text: st }))));
  }
  if (h.tips && !h.tips.length && !h.failed) kids.push(el("p", { class: "muted", text: "No ready-made tip for this one yet. Try the AI button below." }));
  if (h.tips && !h.ai && !h.failed && !h.offline) {
    kids.push(el("div", { class: "actions" },
      button(h.busy === "ai" ? "Asking the AI..." : "Ask AI how to fix this", () => askHelp(key), "primary")));
  }
  if (h.error) kids.push(el("p", { class: "note bad", text: h.error }));
  if (h.ai) {
    kids.push(el("p", {}, el("strong", { text: "What the AI thinks: " }), h.ai.cause || "no cause given"));
    if (h.ai.steps.length) kids.push(el("ol", {}, h.ai.steps.map((st) => el("li", { text: st }))));
    if (h.ai.if_not_fixed) kids.push(el("p", {}, el("strong", { text: "If that does not fix it: " }), h.ai.if_not_fixed));
    kids.push(el("p", { class: "muted", text: `(answer by ${h.ai.provider})` }));
  }
  panel.replaceChildren(...kids.filter(Boolean));
}

async function askHelp(key) {
  const h = state.help[key];
  if (!h || h.busy) return;
  h.busy = "ai";
  h.error = "";
  drawHelp(key);
  try {
    const r = await api("/api/help", { text: h.text, ask_ai: true });
    h.ai = r.ai;
    h.tips = r.tips || h.tips;
  } catch (error) {
    h.error = error.message;
  }
  h.busy = "";
  if (state.help[key] === h) drawHelp(key);
}

async function toggleHelp(key, text) {
  if (state.help[key] && state.help[key].text !== text) delete state.help[key];  // the message changed: start fresh
  if (state.help[key]) { delete state.help[key]; drawHelp(key); return; }
  const h = { text, tips: null, ai: null, busy: "tips", error: "", failed: false };
  state.help[key] = h;
  drawHelp(key);
  try {
    h.tips = (await api("/api/help", { text, ask_ai: false })).tips || [];
  } catch (error) {
    h.tips = [];
    h.failed = true;
    h.error = error.message;
    if (key === "status:notconnected") {
      h.error = "";
      h.tips = [{ title: "Reachout has stopped running", steps: [
        "Close this browser window.", "Open Reachout again from the Desktop shortcut.", "Wait about 10 seconds for it to start, then reload this page."] }];
      h.failed = false;
      h.offline = true;
    }
  }
  h.busy = "";
  if (state.help[key] === h) drawHelp(key);
}

// A small "How to fix" link plus the place where its panel opens. Put it right after an error text.
function helpFor(key, text) {
  if (state.help[key] && state.help[key].text !== text) delete state.help[key];  // a new problem in the same place
  const link = el("button", { type: "button", class: "linkbtn", onclick: () => toggleHelp(key, text) }, "How to fix");
  const node = el("span", { class: "helpwrap" }, link, el("div", { class: "helppanel" }));
  if (!HELP_NODES.has(key)) HELP_NODES.set(key, new Set());
  HELP_NODES.get(key).add(node);
  drawHelpNode(node, key);
  return node;
}

// ------------------------------------------------------------------------------------------------ segment switch
// One shared choice for Dashboard, Leads, Follow-ups and Learning: all leads, local businesses or e-commerce brands.
// It is remembered in localStorage and sent to the server as ?segment= (nothing is sent for "All").
const SEG_KEY = "reachout.segment.v1";
const SEGMENTS = [["all", "All"], ["local", "Local businesses"], ["ecom", "E-commerce"]];

function loadSegment() {
  try {
    const v = localStorage.getItem(SEG_KEY);
    if (SEGMENTS.some((x) => x[0] === v)) return v;
  } catch (error) { /* blocked storage: show everything */ }
  return "all";
}
state.segment = loadSegment();

function segUrl(path) {
  if (state.segment === "all") return path;
  return `${path}${path.includes("?") ? "&" : "?"}segment=${state.segment}`;
}

function segSwitch() {
  return el("div", { class: "segswitch" }, el("span", { class: "muted", text: "Show: " }),
    el("div", { class: "seg", role: "group", "aria-label": "Show leads of" },
      SEGMENTS.map(([key, label]) => el("button", { type: "button", class: `seg-btn${state.segment === key ? " on" : ""}`, "data-seg": key,
        "aria-pressed": state.segment === key ? "true" : "false", onclick: () => setSegment(key) }, label))));
}

function setSegment(key) {
  if (state.segment === key) return;
  state.segment = key;
  try { localStorage.setItem(SEG_KEY, key); } catch (error) { /* page works without it */ }
  state.selected.clear();
  state.dash.leadsAt = 0; state.dash.fuAt = 0; state.dash.sig = ""; state.dash.fx = false;
  if (state.tab === "followups") loadFollowups();
  else if (state.tab === "learning") { learn.busy = false; loadLearning(); }
  else refreshAll(true);
}

// ------------------------------------------------------------------------------------------------ tabs
document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

function showTab(name) {
  state.tab = name;
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll("main > section").forEach((s) => { s.hidden = s.id !== `tab-${name}`; });
  const shownSection = document.getElementById(`tab-${name}`);
  if (shownSection) {
    shownSection.classList.remove("tab-enter");
    void shownSection.offsetWidth;  // restart the fade-in
    shownSection.classList.add("tab-enter");
    shownSection.addEventListener("animationend", function done(e) {
      if (e.target !== shownSection) return;  // a card's own animation bubbles up: ignore it
      shownSection.classList.remove("tab-enter");
      shownSection.removeEventListener("animationend", done);
    });
  }
  if (name === "leads") state.fx = true;
  if (name === "dashboard") { state.dash.fx = true; state.dash.sig = ""; renderDashboard(); refreshAll(false); }
  if (name === "followups") loadFollowups();
  if (name === "learning") loadLearning();
  if (name === "jobs") loadEcom();
  if (name === "settings") loadSettings();
  if (name === "send") renderSend();
  if (name === "leads") renderLeads();
}

function helpFocused() {
  const a = document.activeElement;
  return Boolean(a && a.closest && a.closest(".helpwrap"));
}

function selectingText() {
  return Boolean(window.getSelection && String(window.getSelection()).length > 0);
}

function editing() {
  const active = document.activeElement;
  const selecting = window.getSelection && String(window.getSelection()).length > 0;  // do not wipe a selection
  return state.dirty.size > 0 || selecting || (active && ["TEXTAREA", "INPUT", "SELECT"].includes(active.tagName) && active.type !== "checkbox");
}

async function refreshAll(force) {
  try {
    state.status = await api("/api/status");
    renderStatusLine();
    renderUnsubStatus();
    if (state.tab === "send" && !selectingText() && !helpFocused()) renderSend();  // the open mailbox form lives in mbBox, which survives this
    if (state.tab === "dashboard") await refreshDashboardData(force);
    if (state.tab === "leads" && (force || !editing())) {
      const seg = state.segment;
      const data = await api(segUrl("/api/leads"));
      if (seg !== state.segment) return;  // the switch moved while this was loading: a newer fetch is on its way
      state.dash.leadsAt = Date.now();
      state.leads = data.leads;
      state.counts = data.counts;
      pruneStoredFilters();
      renderLeads();
    }
  } catch (error) {
    const text = `Not connected: ${error.message}`;
    put(document.getElementById("statusline"), el("span", { text }), " ", helpFor("status:notconnected", text));
  }
}

function waSummaryChip(list) {
  const on = list.filter((a) => a.enabled && !a.paused_reason).length;
  return chip(`WhatsApp numbers: ${on} on`, on ? "good" : "warn");
}

function renderStatusLine() {
  const s = state.status;
  const line = document.getElementById("statusline");
  put(line, 
    chip(s.sending_enabled ? "Sending ON" : "Sending paused", s.sending_enabled ? "good" : "warn"),
    s.test_mode ? chip("Test mode: only your own number/email", "warn") : null,
    chip(`WhatsApp ${s.today.whatsapp}/${s.caps.whatsapp} today`),
    chip(`Email ${s.today.email}/${s.caps.email} today`),
    s.new_replies > 0 ? el("span", { class: "chip warn clickable", title: "Show the new replies",
      onclick: () => { state.filter = "new_replies"; state.fx = true; saveLeadPrefs(); showTab("leads"); refreshAll(true); }, text: `${s.new_replies} new ${s.new_replies === 1 ? "reply" : "replies"}` }) : null,
    s.wa_accounts ? waSummaryChip(s.wa_accounts) : chip(`WhatsApp window: ${s.sender.wa}`, s.sender.wa === "ready" ? "good" : ""),
    s.drafting.queued || s.drafting.current ? chip(`Drafting ${s.drafting.current || ""} (${s.drafting.queued} queued)`) : null,
    !s.sender_ready ? chip("Fill in your name/business in Settings", "bad") : null,
    !s.ai_key ? chip("No AI key: fixed templates only", "warn") : null,
  );
  const tabBtn = document.querySelector('nav button[data-tab="leads"]');
  if (tabBtn) {
    let badge = tabBtn.querySelector(".badge");
    if (s.new_replies > 0) {
      if (!badge) { badge = el("span", { class: "badge" }); tabBtn.append(badge); }
      badge.textContent = String(s.new_replies);
    } else if (badge) {
      badge.remove();
    }
  }
}

// ------------------------------------------------------------------------------------------------ leads tab
function renderLeads() {
  const root = document.getElementById("tab-leads");
  const importBox = el("input", { type: "text", placeholder: "Path of a MapsScraper or scraper export (.xlsx / .csv), a sitecheck run folder, or the old workbook", class: "grow",
    value: state.importPath, oninput: (e) => { state.importPath = e.target.value; } });
  const doImport = async () => {
    const body = { path: state.importPath };
    if (state.importBatch && state.importPath === state.importChosen) body.batch = state.importBatch;
    const r = await act(api("/api/import", body),
      (x) => (x.summary ? `Imported ${x.batch}` : `Imported (${x.kind}): ${JSON.stringify(x)}`));
    if (r) {
      state.importPath = state.importBatch = state.importChosen = "";
      loadScraperExports();
    }
    if (r && r.summary) {
      state.importInfo = r;
      showOnly({ batch: r.batch, filter: "all" });
      renderLeads();
    }
  };
  const importOpen = state.importOpen === null ? state.leads.length === 0 : state.importOpen;
  const batchCount = new Set(state.leads.map((l) => l.import_batch).filter(Boolean)).size;
  const importer = el("details", { class: "importer", open: importOpen ? true : null,
    ontoggle: (e) => { if (e.target.open !== importOpen) { state.importOpen = e.target.open; saveLeadPrefs(); } } },
    el("summary", {}, "Import leads ",
      el("span", { class: "muted", text: `${state.leads.length} leads · ${batchCount} ${batchCount === 1 ? "import" : "imports"}` })),
    el("div", { class: "toolbar" },
      exportPicker(),
      importBox,
      button("Import", doImport, "primary"),
      button("Export leads that need a scan", exportNeedsScan),
    ));
  const stagebar = el("div", { class: "stagebar", role: "group", "aria-label": "Stage" },
    FILTERS.map(([key, label, test]) => {
      const n = state.leads.filter((l) => test(l.stage, l)).length;
      return el("button", { type: "button", class: `stagepill${state.filter === key ? " active" : ""}`,
        "aria-pressed": state.filter === key ? "true" : "false",
        onclick: () => { state.filter = key; state.fx = true; saveLeadPrefs(); renderLeads(); } },
        label, " ", el("span", { class: "n", text: String(n) }));
    }));
  const list = el("div", { class: "cards" });
  const summary = el("div", { id: "leads-summary" });
  const panel = el("div", { class: `filter-panel${state.filtersOpen ? " open" : ""}` }, el("div", { class: "fp-inner" }, filterGroups()));
  const filtersBtn = el("button", { type: "button", class: "filters-btn", "aria-expanded": state.filtersOpen ? "true" : "false",
    "aria-controls": "leads-filter-panel" });
  panel.id = "leads-filter-panel";
  const setPanel = (open) => {
    state.filtersOpen = open;
    panel.classList.toggle("open", open);  // no redraw: lets the CSS transition play
    filtersBtn.setAttribute("aria-expanded", open ? "true" : "false");
    saveLeadPrefs();
  };
  filtersBtn.addEventListener("click", () => setPanel(!state.filtersOpen));
  panel.querySelectorAll("[data-done]").forEach((b) => b.addEventListener("click", () => setPanel(false)));
  const searchBox = el("input", { type: "search", class: "search", placeholder: "Search name, phone, email, area, PIN", value: state.search,
    oninput: (e) => { state.search = e.target.value; saveLeadPrefs(); renderCards(list); },
    onkeydown: (e) => {
      if (e.key === "Escape" && state.search) { e.target.value = ""; state.search = ""; saveLeadPrefs(); renderCards(list); }
    } });
  const sortSelect = el("select", { "aria-label": "Sort by", "data-fkey": "sort",
    onchange: (e) => { state.sort = e.target.value; state.fx = true; saveLeadPrefs(); renderLeads(); focusControl("sort"); } },
    SORTS.map(([value, label]) => el("option", { value, selected: state.sort === value ? true : null }, label)));
  const viewSelect = viewsMenu();
  const searchrow = el("div", { class: "searchrow" },
    el("span", { class: "searchbox" }, el("span", { class: "search-ico", "aria-hidden": "true" }), searchBox),
    filtersBtn,
    el("label", { class: "sortlabel" }, el("span", { class: "muted", text: "Sort by " }), sortSelect),
    viewSelect);
  put(root, segSwitch(), importer, importBox_(), exportBox(), stagebar, searchrow, panel, summary, list);
  state.listNode = list;
  renderCards(list);
  if (state.scraperExports === null && !state.scraperLoading) loadScraperExports();  // once, not on every refresh
}

// ------------------------------------------------------------------------------------------------ leads filters
const PREFS_KEY = "reachout.leads.filters.v1";
const VIEWS_KEY = "reachout.leads.views.v1";
const SORTS = [["", "Priority"], ["newest", "Newest first"], ["reviews", "Most reviews"], ["rating", "Best rating"], ["name", "Name A–Z"]];
const PANEL_KEYS = ["channel", "batch", "pitch", "market", "pincode", "minReviews", "minRating", "category", "area", "site", "hasEmail",
  "phone", "priority", "waFrom", "imported", "jobSource"];
const ONE_OF = {
  channel: ["", "whatsapp", "email", "none"], pitch: ["", ...Object.keys(PITCH)], market: ["", "india", "intl"],
  minRating: ["", "3.5", "4", "4.5"], site: ["", "yes", "no"], hasEmail: ["", "yes", "no", "bounced"],
  phone: ["", "mobile", "landline", "none"], priority: ["", "1", "2"], imported: ["", "today", "7", "30"],
  jobSource: ["", ...JOB_SOURCE_KEYS, "none"],
  sort: SORTS.map((s) => s[0]), filter: FILTERS.map((f) => f[0]),
};
const FREE_TEXT = ["batch", "category", "area", "waFrom", "pincode", "minReviews", "search"];

// a stored or typed value is used only when it is one the page knows; anything else is ignored
function cleanValue(key, value) {
  if (ONE_OF[key]) return typeof value === "string" && ONE_OF[key].includes(value) ? value : undefined;
  if (key === "minReviews") return typeof value === "string" && /^\d{0,6}$/.test(value) ? value : undefined;
  if (FREE_TEXT.includes(key)) return typeof value === "string" && value.length <= 200 ? value : undefined;
  return undefined;
}

function saveLeadPrefs() {
  try {
    const data = { filter: state.filter, search: state.search, sort: state.sort, filtersOpen: state.filtersOpen, importOpen: state.importOpen };
    PANEL_KEYS.forEach((k) => { data[k] = state[k]; });
    localStorage.setItem(PREFS_KEY, JSON.stringify(data));
  } catch (error) { /* private window or blocked storage: the page works without it */ }
}

function loadLeadPrefs() {
  try {
    const data = JSON.parse(localStorage.getItem(PREFS_KEY) || "null");
    if (data && typeof data === "object") {
      ["filter", "search", "sort", ...PANEL_KEYS].forEach((k) => {
        const v = cleanValue(k, data[k]);
        if (v !== undefined) state[k] = v;
      });
      if (typeof data.filtersOpen === "boolean") state.filtersOpen = data.filtersOpen;
      if (typeof data.importOpen === "boolean") state.importOpen = data.importOpen;
    }
  } catch (error) { /* ignore a damaged stored value */ }
  try {
    const views = JSON.parse(localStorage.getItem(VIEWS_KEY) || "[]");
    if (Array.isArray(views)) {
      state.views = views.filter((v) => v && typeof v.name === "string" && v.name && v.values && typeof v.values === "object")
        .slice(0, 10).map((v) => ({ name: v.name.slice(0, 60), values: cleanValues(v.values) }));
    }
  } catch (error) { state.views = []; }
}

function cleanValues(values) {
  const out = {};
  ["filter", "sort", ...PANEL_KEYS].forEach((k) => {
    const v = cleanValue(k, values[k]);
    if (v !== undefined) out[k] = v;
  });
  return out;
}

function saveViews() {
  try { localStorage.setItem(VIEWS_KEY, JSON.stringify(state.views)); } catch (error) { /* ignore */ }
}

// drop a stored import / category / area / sent-from that no longer exists, so a stale value never empties the list
function pruneStoredFilters() {
  if (state.pruned || !state.leads.length) return;
  state.pruned = true;
  const has = {
    batch: new Set(state.leads.map((l) => l.import_batch)), category: new Set(state.leads.map((l) => l.category)),
    area: new Set(state.leads.map((l) => l.city)),
    waFrom: new Set(state.leads.flatMap((l) => (l.messages || []).map((m) => m.wa_account_label))),
  };
  let changed = false;
  for (const [key, set] of Object.entries(has)) {
    if (state[key] && !set.has(state[key])) { state[key] = ""; changed = true; }
  }
  if (changed) saveLeadPrefs();
}

function resetPanelFilters() {
  PANEL_KEYS.forEach((k) => { state[k] = ""; });
}

// show exactly these leads (an import, "Open these leads"): clear what could hide them, keep the rest as chips
function showOnly(values) {
  resetPanelFilters();
  state.search = "";
  Object.assign(state, values);
  state.fx = true;
  saveLeadPrefs();
}

function focusControl(key, value) {
  const sel = value === undefined ? `[data-fkey="${key}"]` : `[data-fkey="${key}"][data-fval="${value}"]`;
  const node = document.querySelector(`#tab-leads ${sel}`);
  if (node) node.focus({ preventScroll: true });
}

// one test per filter: does this lead match this value? (the active test and the counts both use it)
const MATCH = {
  channel: (l, v) => leadChannel(l) === v,
  batch: (l, v) => l.import_batch === v,
  pitch: (l, v) => l.pitch === v,
  market: (l, v) => l.market === v,
  pincode: (l, v) => (l.pincode || "").startsWith(v),
  minReviews: (l, v) => (l.reviews || 0) >= Number(v),
  minRating: (l, v) => Boolean(l.rating) && Number(l.rating) >= Number(v),
  category: (l, v) => l.category === v,
  area: (l, v) => l.city === v,
  site: (l, v) => (v === "yes" ? Boolean(l.website) : !l.website),
  hasEmail: (l, v) => (v === "bounced" ? l.email_status === "bounced" : v === "yes" ? Boolean(l.email) : !l.email),
  phone: (l, v) => {
    const mobile = Boolean(l.phone_e164) && String(l.phone_type || "").toLowerCase().includes("mobile");
    return v === "mobile" ? mobile : v === "landline" ? Boolean(l.phone_e164) && !mobile : !l.phone_e164;
  },
  priority: (l, v) => (v === "1" ? l.priority === 1 : l.priority === 1 || l.priority === 2),
  waFrom: (l, v) => (l.messages || []).some((m) => m.wa_account_label === v),
  jobSource: (l, v) => (v === "none" ? !l.job_source : l.job_source === v),
  imported: (l, v) => {
    const t = new Date(l.created_at);
    if (isNaN(t)) return false;
    if (v === "today") return t.toDateString() === new Date().toDateString();
    return Date.now() - t.getTime() <= Number(v) * 86400000;
  },
};

function isActive(key) {
  return key === "minReviews" ? Number(state.minReviews) > 0 : Boolean(state[key]);
}

function activeKeys() { return PANEL_KEYS.filter(isActive); }

function stageTest() { return (FILTERS.find((f) => f[0] === state.filter) || FILTERS[0])[2]; }

const SITE_LABEL = { yes: "Has website", no: "No website" };
const MAIL_LABEL = { yes: "Has email", no: "No email", bounced: "Email bounced" };
const WHEN_LABEL = { today: "Imported today", 7: "Imported in the last 7 days", 30: "Imported in the last 30 days" };
const CHIP_LABEL = {
  channel: (v) => ({ whatsapp: "WhatsApp", email: "Email", none: "No way to reach" })[v],
  batch: (v) => `Import: ${v}`, pitch: (v) => PITCH[v] || v, market: (v) => (v === "intl" ? "International" : "India"),
  pincode: (v) => `PIN: ${v}`, minReviews: (v) => `${v}+ reviews`, minRating: (v) => `Rating ${Number(v).toFixed(1)}+`,
  category: (v) => `Category: ${v}`, area: (v) => `Area: ${v}`, site: (v) => SITE_LABEL[v], hasEmail: (v) => MAIL_LABEL[v],
  phone: (v) => ({ mobile: "Mobile phone", landline: "Landline", none: "No phone" })[v],
  priority: (v) => (v === "1" ? "Priority 1" : "Priority 1 and 2"), waFrom: (v) => `Sent from: ${v}`, imported: (v) => WHEN_LABEL[v],
  jobSource: (v) => (v === "none" ? "Not a job lead" : `Job source: ${JOB_SOURCE_LABEL[v] || v}`),
};

// leads that pass every filter except `skip` (a filter key; true = the channel), the stage button and sort not applied
function narrowedLeads(skip) {
  const skipKey = skip === true ? "channel" : skip;
  const keys = activeKeys().filter((k) => k !== skipKey);
  const q = state.search.trim().toLowerCase();
  return state.leads.filter((l) =>
    keys.every((k) => MATCH[k](l, state[k])) &&
    (!q || [l.name, l.category, l.city, l.website, l.address, l.phone_raw, l.phone_e164, l.email, l.pincode]
      .some((x) => x && String(x).toLowerCase().includes(q))));
}

function shownLeads() {
  const test = stageTest();
  const shown = narrowedLeads().filter((l) => test(l.stage, l));
  if (state.sort === "newest") shown.sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")) || b.id - a.id);
  else if (state.sort === "reviews") shown.sort((a, b) => (b.reviews || 0) - (a.reviews || 0));
  else if (state.sort === "rating") {
    shown.sort((a, b) => (Number(b.rating) || -1) - (Number(a.rating) || -1) || (b.reviews || 0) - (a.reviews || 0));
  } else if (state.sort === "name") shown.sort((a, b) => String(a.name || "").localeCompare(String(b.name || "")));
  return shown;
}

// how many leads you would see if `key` were set to `value` (current stage button and every other filter kept)
const countMemo = { stamp: 0, base: {} };
function countFor(key, value) {
  const base = countMemo.base[key] || (countMemo.base[key] = narrowedLeads(key).filter((l) => stageTest()(l.stage, l)));
  return value === "" ? base.length : base.filter((l) => MATCH[key](l, value)).length;
}

// update every count in the panel in place (a text box keeps its focus)
function refreshCounts() {
  countMemo.base = {};
  document.querySelectorAll("#tab-leads [data-ck]").forEach((node) => {
    const n = countFor(node.dataset.ck, node.dataset.cv);
    if (node.tagName === "OPTION") node.textContent = `${node.dataset.label} (${n})`;
    else { const span = node.querySelector(".n"); if (span) span.textContent = String(n); }
  });
}

function setFilter(key, value) {
  state[key] = value;
  state.fx = true;
  saveLeadPrefs();
  renderLeads();
  focusControl(key, value);
}

// a row of segmented buttons (each shows how many leads it would give); inside a group when `sub` is true it carries its own small label
function segControl(key, label, options) {
  return el("div", { class: "seg", role: "group", "aria-label": label },
    options.map(([value, text]) => {
      const on = state[key] === value;
      return el("button", { type: "button", class: `seg-btn${on ? " on" : ""}`, "aria-pressed": on ? "true" : "false",
        "data-fkey": key, "data-fval": value, "data-ck": key, "data-cv": value, onclick: () => setFilter(key, value) },
      text, " ", el("span", { class: "n", text: "" }));
    }));
}

function segGroup(key, label, options) {
  return el("div", { class: "fp-group" }, el("span", { class: "fp-label", text: label }), segControl(key, label, options));
}

function subSeg(key, label, options) {
  return el("span", { class: "fp-sub" }, el("span", { class: "muted", text: `${label} ` }), segControl(key, label, options));
}

function selectControl(key, label, options) {
  return el("select", { "aria-label": label, "data-fkey": key, onchange: (e) => setFilter(key, e.target.value) },
    options.map(([value, text]) => el("option", { value, "data-ck": key, "data-cv": value, "data-label": text,
      selected: state[key] === value ? true : null }, text)));
}

function textBox(key, type, placeholder) {
  return el("input", { type, placeholder, "aria-label": placeholder, class: "short", "data-fkey": key, value: state[key],
    min: type === "number" ? "0" : null,
    oninput: (e) => {
      state[key] = key === "pincode" ? e.target.value.trim() : e.target.value;
      saveLeadPrefs();
      if (state.listNode) renderCards(state.listNode);
    } });
}

function tally(values) {
  const counts = new Map();
  values.filter(Boolean).forEach((v) => counts.set(v, (counts.get(v) || 0) + 1));
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}

function filterGroups() {
  const leads = state.leads;
  const channels = [["", "WhatsApp + email"], ["whatsapp", "WhatsApp"], ["email", "Email"]];
  if (state.channel === "none" || leads.some((l) => leadChannel(l) === "none")) channels.push(["none", "No way to reach"]);
  const categories = tally(leads.map((l) => l.category)), areas = tally(leads.map((l) => l.city));
  const batches = [...new Set(leads.map((l) => l.import_batch).filter(Boolean))].sort();
  const labels = [...new Set(leads.flatMap((l) => (l.messages || []).map((m) => m.wa_account_label)).filter(Boolean))].sort();
  const hasMarket = leads.some((l) => l.market);
  const keep = (key, list) => (state[key] && !list.some(([v]) => v === state[key]) ? [...list, [state[key], state[key]]] : list);
  return [
    segGroup("channel", "Reach by", channels),
    el("div", { class: "fp-group" }, el("span", { class: "fp-label", text: "Business" }),
      selectControl("category", "Category", [["", "Every category"], ...keep("category", categories.map(([v]) => [v, v]))]),
      selectControl("area", "Area", [["", "Every area"], ...keep("area", areas.map(([v]) => [v, v]))]),
      textBox("pincode", "search", "PIN code")),
    el("div", { class: "fp-group" }, el("span", { class: "fp-label", text: "Google rating" }),
      segControl("minRating", "Google rating", [["", "Any"], ["3.5", "3.5+"], ["4", "4.0+"], ["4.5", "4.5+"]]),
      textBox("minReviews", "number", "Min. reviews")),
    el("div", { class: "fp-group" }, el("span", { class: "fp-label", text: "Contact details" }),
      subSeg("site", "Website", [["", "Any"], ["yes", "Yes"], ["no", "No"]]),
      subSeg("hasEmail", "Email", [["", "Any"], ["yes", "Yes"], ["no", "No"], ["bounced", "Bounced"]]),
      subSeg("phone", "Phone", [["", "Any"], ["mobile", "Mobile"], ["landline", "Landline"], ["none", "None"]])),
    el("div", { class: "fp-group" }, el("span", { class: "fp-label", text: "Message" }),
      selectControl("pitch", "Kind of message", [["", "Both kinds of message"], ...Object.entries(PITCH)]),
      labels.length >= 2 ? selectControl("waFrom", "Sent from", [["", "Sent from: any number"], ...labels.map((v) => [v, v])]) : null),
    el("div", { class: "fp-group" }, el("span", { class: "fp-label", text: "Import & market" }),
      selectControl("batch", "Import batch", [["", "Every import"], ...keep("batch", batches.map((b) => [b, b]))]),
      hasMarket ? selectControl("market", "Market", [["", "All markets"], ["india", "India"], ["intl", "International"]]) : null,
      subSeg("priority", "Priority", [["", "Any"], ["1", "P1"], ["2", "P1 + P2"]]),
      subSeg("imported", "Imported", [["", "Any"], ["today", "Today"], ["7", "Last 7 days"], ["30", "Last 30 days"]])),
    el("div", { class: "fp-group" }, el("span", { class: "fp-label", text: "Job source" }),
      selectControl("jobSource", "Job source", [["", "Any job source"], ...JOB_SOURCE_KEYS.map((k) => [k, JOB_SOURCE_LABEL[k]]), ["none", "Not a job lead"]])),
    el("div", { class: "fp-foot" },
      button("Clear all", clearAllFilters),
      button("Save as view…", saveCurrentView),
      el("span", { class: "viewchips" }, state.views.map((v, i) => el("span", { class: "fchip" },
        el("button", { type: "button", class: "fchip-name", onclick: () => applyView(v.values) }, v.name),
        el("button", { type: "button", class: "fchip-x", "aria-label": `Delete view ${v.name}`, onclick: () => deleteView(i) }, "✕")))),
      el("button", { type: "button", class: "primary", "data-done": "1" }, "Done")),
  ];
}

function clearAllFilters() {
  resetPanelFilters();
  state.search = "";
  state.fx = true;
  saveLeadPrefs();
  renderLeads();
}

function applyView(values) {
  resetPanelFilters();
  state.sort = "";
  Object.assign(state, cleanValues(values));
  state.fx = true;
  saveLeadPrefs();
  renderLeads();
}

function saveCurrentView() {
  const name = (prompt("Name for this view?") || "").trim().slice(0, 60);
  if (!name) return;
  const values = { filter: state.filter, sort: state.sort };
  PANEL_KEYS.forEach((k) => { values[k] = state[k]; });
  const at = state.views.findIndex((v) => v.name === name);
  if (at >= 0) state.views[at] = { name, values };
  else if (state.views.length >= 10) { toast("You can keep up to 10 views. Delete one first.", true); return; }
  else state.views.push({ name, values });
  saveViews();
  toast(`View "${name}" saved`);
  renderLeads();
}

function deleteView(i) {
  const v = state.views[i];
  if (!v || !confirm(`Delete the view "${v.name}"?`)) return;
  state.views.splice(i, 1);
  saveViews();
  renderLeads();
}

function readyViews() {
  const list = [
    { name: "Best-rated (4.0+, 20+ reviews)", values: { minRating: "4", minReviews: "20", sort: "rating" } },
    { name: "No website, reachable on WhatsApp", values: { site: "no", channel: "whatsapp" } },
    { name: "Imported today", values: { imported: "today", filter: "all" } },
  ];
  if (state.leads.some((l) => l.market === "intl")) list.push({ name: "International", values: { market: "intl" } });
  return list;
}

function viewsMenu() {
  const ready = readyViews();
  const all = [...ready, ...state.views];
  return el("select", { "aria-label": "Views", class: "views-select",
    onchange: (e) => { const v = all[Number(e.target.value)]; if (v) applyView(v.values); else e.target.value = ""; } },
    el("option", { value: "" }, "Views…"),
    ready.map((v, i) => el("option", { value: String(i) }, v.name)),
    state.views.map((v, i) => el("option", { value: String(ready.length + i) }, v.name)));
}

// the chip row (one chip per active filter) and the "Showing X of Y" line; redrawn with the cards
function fillSummary(shownCount, stageCount) {
  const host = document.getElementById("leads-summary");
  if (!host) return;
  const chips = activeKeys().map((k) => ({ key: k, text: CHIP_LABEL[k](state[k]) }));
  if (state.search.trim()) chips.push({ key: "search", text: `Search: "${state.search.trim()}"` });
  const prev = state.chipKeys;
  state.chipKeys = new Set(chips.map((c) => `${c.key}=${c.text}`));
  const stageLabel = (FILTERS.find((f) => f[0] === state.filter) || FILTERS[0])[1];
  put(host,
    chips.length ? el("div", { class: "chiprow" },
      chips.map((c) => el("span", { class: `fchip${prev.has(`${c.key}=${c.text}`) ? "" : " is-new"}` }, c.text,
        el("button", { type: "button", class: "fchip-x", "aria-label": `Remove filter ${c.text}`, onclick: () => {
          state[c.key] = "";
          state.fx = true;
          saveLeadPrefs();
          renderLeads();
        } }, "✕"))),
      button("Clear all", clearAllFilters)) : null,
    el("p", { class: "resultline", text: `Showing ${shownCount} of ${stageCount} leads in ${stageLabel}` +
      (shownCount > 200 ? " - the first 200 are shown" : "") }));
  const btn = document.querySelector("#tab-leads .filters-btn");
  if (btn) {
    const k = activeKeys().length;
    put(btn, "Filters", k ? [" ", el("span", { class: "n", text: String(k) })] : null);
  }
}

document.addEventListener("keydown", (e) => {
  if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey || state.tab !== "leads") return;
  const a = document.activeElement;
  if (a && (["INPUT", "TEXTAREA", "SELECT"].includes(a.tagName) || a.isContentEditable)) return;
  const box = document.querySelector("#tab-leads input.search");
  if (box) { e.preventDefault(); box.focus(); }
});

(() => {
  const bar = document.querySelector(".topbar");
  if (bar && window.ResizeObserver) {
    new ResizeObserver(() => document.documentElement.style.setProperty("--topbar-h", `${bar.offsetHeight}px`)).observe(bar);
  }
})();

async function loadScraperExports() {
  state.scraperLoading = true;
  try { state.scraperExports = await api("/api/scraper_exports"); }
  catch (error) { state.scraperExports = { folder: "", scraper_running: false, exports: [] }; }
  state.scraperLoading = false;
  if (state.tab === "leads" && !editing()) renderLeads();
}

function exportPicker() {
  const data = state.scraperExports || { exports: [], scraper_running: true };
  const shortDate = (iso) => { const d = new Date(iso); return isNaN(d) ? "" : d.toLocaleDateString([], { day: "numeric", month: "short" }); };
  const onchange = (e) => {
    const value = e.target.value;
    if (value === "refresh") { loadScraperExports(); e.target.value = ""; return; }
    const chosen = data.exports[Number(value)];
    if (!chosen) return;
    state.importPath = state.importChosen = chosen.path;
    state.importBatch = chosen.batch;
    renderLeads();
  };
  return el("select", { onchange, title: data.folder || "" },
    el("option", { value: "" }, "Scraper results…"),
    data.scraper_running ? null : el("option", { value: "none", disabled: true }, "Scraper not running: showing files only"),
    data.exports.map((x, i) => el("option", { value: String(i) },
      `${x.name} · ${shortDate(x.date)} · ${x.places} places${x.imported ? " · already imported" : ""}`)),
    el("option", { value: "refresh" }, "↻ Refresh list"));
}

function importBox_() {
  const r = state.importInfo;
  if (!r) return null;
  return el("div", { class: "card exportbox" },
    el("p", {}, el("strong", { text: `Imported ${r.batch}. ` }), r.summary),
    el("p", { class: "muted", text: "The list below shows only this import (change it with the 'Every import' box). " +
      "Leads that need a scan: click 'Export leads that need a scan'. Leads without a website are ready to draft now." }),
    el("div", { class: "actions" }, button("Hide", () => { state.importInfo = null; renderLeads(); })),
  );
}

function exportBox() {
  const r = state.exportInfo;
  if (!r) return null;
  const folder = r.sitecheck_dir || "C:\\Reachout\\tools\\sitecheck";
  const lines = `cd /d "${folder}"\r\n${r.command}`;
  const copy = (text) => navigator.clipboard.writeText(text).then(
    () => toast("Copied - now paste it"),
    () => toast("Copying did not work: select the text with the mouse and press Ctrl+C", true));
  return el("div", { class: "card exportbox" },
    el("p", {}, el("strong", { text: `${r.count} lead(s) need a sitecheck scan. ` }),
      "Open Command Prompt (Windows key, type cmd, Enter), paste these two lines and press Enter:"),
    el("pre", { text: lines.replace(/\r/g, "") }),
    el("div", { class: "actions" }, button("Copy the two lines", () => copy(lines), "primary")),
    el("p", {}, "It checks each website from the outside (a few minutes for 100 sites). When it says it is done, paste this folder into the box above and click Import:"),
    el("pre", { text: r.then_import }),
    el("div", { class: "actions" },
      button("Copy the folder", () => copy(r.then_import)),
      button("Hide", () => { state.exportInfo = null; renderLeads(); })),
  );
}

// the channel a lead belongs to: its newest message's channel, else the one Reachout would draft on (writer.pick_channel)
function leadChannel(lead) {
  const msg = (lead.messages || []).find((m) => m.status !== "bounced");  // a bounced email no longer decides the lane
  if (msg && msg.channel) return msg.channel === "email" ? "email" : "whatsapp";
  const ch = (state.status && state.status.channels) || { whatsapp: true, email: true, prefer: "whatsapp" };
  const emailOk = !!(ch.email && lead.email && !lead.email_blocked && lead.email_status !== "bounced");
  if (lead.source === "jobs") return emailOk ? "email" : "none";
  const waOk = !!(ch.whatsapp && lead.phone_e164 && lead.wa_status !== "not_on_wa");
  const order = ch.prefer === "email" ? ["email", "whatsapp"] : ["whatsapp", "email"];
  for (const c of order) if ((c === "whatsapp" && waOk) || (c === "email" && emailOk)) return c;
  return "none";
}

// the draft messages a card really shows (leadCard draws the first 3)
function visibleDrafts(lead) { return lead.messages.slice(0, 3).filter((m) => m.status === "draft"); }
function pickable(lead) { return lead.stage === "ready" || visibleDrafts(lead).length > 0; }

// tick/untick the boxes in place (a full redraw would throw away unsaved edits in the cards)
function syncPicks(bar) {
  document.querySelectorAll("#tab-leads input.pick").forEach((box) => {
    const on = state.selected.has(Number(box.dataset.id));
    box.checked = on;
    const card = box.closest("article");
    if (card) card.classList.toggle("picked", on);
  });
  fillBulkBar(bar);
}

function fillBulkBar(bar) {
  const shown = shownLeads().slice(0, 200);
  const pickShown = shown.filter(pickable);
  const chosen = shown.filter((l) => state.selected.has(l.id) && pickable(l));
  const readyChosen = chosen.filter((l) => l.stage === "ready");
  const readyNarrow = narrowedLeads().filter((l) => l.stage === "ready");
  const draftsOf = (leads) => {
    const all = leads.flatMap(visibleDrafts);
    return { ok: all.filter((m) => !state.dirty.has(m.id)), edited: all.filter((m) => state.dirty.has(m.id)).length };
  };
  const selDrafts = draftsOf(chosen), allDrafts = draftsOf(shown);
  const approve = (getInfo) => {
    const info = getInfo();  // recomputed at click time: an edit typed after the bar was drawn must not be approved as the old text
    const ids = info.ok.map((m) => m.id);
    if (!ids.length) { toast("Nothing to approve: the drafts have unsaved edits. Save or approve them one by one.", true); return; }
    const wa = info.ok.filter((m) => m.channel === "whatsapp").length;
    const note = info.edited ? `
${info.edited} ${info.edited === 1 ? "has" : "have"} unsaved edits: approve those one by one` : "";
    const text = `Approve ${ids.length} ${ids.length === 1 ? "draft" : "drafts"} (${wa} WhatsApp, ${ids.length - wa} email)? They go out in the send window.${note}`;
    if (!confirm(text)) return;
    act(api("/api/messages/approve_many", { message_ids: ids }), (r) => {
      state.selected.clear();
      syncPicks(bar);
      const reasons = [...new Set(r.skipped.map((x) => x.reason.includes("Do-Not-Contact") ? "Do-Not-Contact" : x.reason))];
      return `${r.approved} approved` + (r.skipped.length ? ` · ${r.skipped.length} skipped (${reasons.join(", ")})` : "") +
        (info.edited ? ` · ${info.edited} with unsaved edits left for you` : "");
    });
  };
  const draft = (leads) => act(api("/api/draft", { lead_ids: leads.map((l) => l.id), only_ready: true }),
    (r) => { state.selected.clear(); return `${r.queued} lead(s) queued for drafting`; });
  const sized = (label, n, onclick, kind, title) => {
    const b = button(`${label} (${n})`, onclick, kind);
    if (!n) b.disabled = true;
    if (title) b.title = title;
    return b;
  };
  bar.classList.toggle("has-picks", chosen.length > 0);
  put(bar,
    button(`Select all shown (${pickShown.length})`, () => { pickShown.forEach((l) => state.selected.add(l.id)); syncPicks(bar); }),
    chosen.length ? button("Clear selection", () => { state.selected.clear(); syncPicks(bar); }) : null,
    el("span", { class: "muted", text: `${chosen.length} selected` }),
    sized("Draft selected", readyChosen.length, () => draft(readyChosen)),
    sized("Approve selected", selDrafts.ok.length, () => approve(() => draftsOf(chosen))),
    sized("Approve all shown", allDrafts.ok.length, () => approve(() => draftsOf(shown)), "primary"),
    sized("Draft all ready", readyNarrow.length, () => draft(readyNarrow), "", "Drafts the ready leads that match the boxes above"),
    allDrafts.edited ? el("span", { class: "muted", text: `${allDrafts.edited} ${allDrafts.edited === 1 ? "has" : "have"} unsaved edits: approve those one by one` }) : null);
}

function markDirty(id) {
  state.dirty.add(id);
  const bar = document.querySelector("#tab-leads .bulkbar");
  if (bar) fillBulkBar(bar);  // the counts drop the message that now has an unsaved edit
}

function renderCards(list) {
  state.dirty.clear();  // every textarea is rebuilt from the server text below, so no unsaved edit survives a redraw
  const shown = shownLeads();
  const bar = el("div", { class: "bulkbar" });
  fillBulkBar(bar);
  const test = stageTest();
  fillSummary(shown.length, state.leads.filter((l) => test(l.stage, l)).length);
  refreshCounts();
  const cards = shown.slice(0, 200).map(leadCard);
  // animate a card only when it is new to the page (or the user just changed something), never on the 5-second redraw
  cards.forEach((card, i) => {
    const id = shown[i].id;
    const fresh = state.fx || !state.seenCards.has(id);
    if (fresh && (!state.firstRender || i < 12)) card.classList.add("is-new");
  });
  shown.slice(0, 200).forEach((l) => state.seenCards.add(l.id));
  if (state.leads.length) state.firstRender = false;
  state.fx = false;
  const filtered = activeKeys().length > 0 || state.search.trim() !== "";
  const empty = filtered && state.leads.length ? el("div", { class: "empty-state" },
    el("p", { text: "No leads match these filters." }),
    el("div", { class: "actions" }, button("Clear all filters", clearAllFilters, "primary")))
    : el("p", { class: "empty", text: "Nothing here. Import a MapsScraper export, a sitecheck run or the old workbook above." });
  put(list, bar,
    shown.length > 200 ? el("p", { class: "muted", text: `Showing 200 of ${shown.length} - narrow it with the boxes above.` }) : null,
    ...(shown.length ? cards : [empty]));
}

async function exportNeedsScan() {
  const r = await act(api("/api/export_needs_scan", {}), (x) => `${x.count} lead(s) written to ${x.path}`);
  if (r) {
    state.exportInfo = r;
    renderLeads();
  }
}

function leadCard(lead) {
  const findings = (lead.findings || []).map((f) => el("li", {},
    chip(f.severity, `sev-${f.severity}`), " ", f.title,
    f.needs_manual_check ? chip("needs a manual check - not used in messages", "warn") : null));
  const website = /^https?:\/\//i.test(lead.website || "") ?
    el("a", { href: lead.website, target: "_blank", rel: "noopener noreferrer", text: lead.host || lead.website }) :
    (lead.website || "no website");
  const canDraft = ["ready", "drafted", "approved"].includes(lead.stage);
  const langSelect = el("select", { onchange: (e) => act(api(`/api/leads/${lead.id}/language`, { language: e.target.value }), "Language saved") },
    Object.entries(LANG).map(([code, label]) => el("option", { value: code, selected: lead.language === code ? true : null }, label)));
  if (!lead.language) langSelect.prepend(el("option", { value: "", selected: true }, "Language: from website"));
  const guess = ["interested", "not_interested", "stop"].includes(lead.reply_guess) ? lead.reply_guess : "";
  const guessBtn = (key) => (guess === key || (guess === "stop" && key === "opted_out") ? "primary" : "");
  return el("article", { class: `card stage-${lead.stage}${state.selected.has(lead.id) && pickable(lead) ? " picked" : ""}` },
    el("div", { class: "card-head" },
      pickable(lead) ? el("input", { type: "checkbox", class: "pick", "data-id": lead.id, title: "Select this lead", checked: state.selected.has(lead.id),
        onchange: (e) => {
          if (e.target.checked) state.selected.add(lead.id); else state.selected.delete(lead.id);
          const own = e.target.closest("article");
          if (own) own.classList.toggle("picked", e.target.checked);
          const bar = document.querySelector("#tab-leads .bulkbar");
          if (bar) fillBulkBar(bar);
        } }) : null,
      el("h3", { text: lead.name }),
      chip(STAGE[lead.stage] || lead.stage, `st-${lead.stage}`),
      lead.is_test ? chip("TEST", "warn") : null,
      lead.email_status === "bounced" ? chip("email bounced", "bad") : null,
      lead.segment === "ecom" ? chip("E-com") : null,
      lead.country && lead.country.toUpperCase() !== "IN" ? chip(`International - ${lead.country.toUpperCase()}`) : null,
      lead.priority === 1 ? chip("priority 1", "bad") : lead.priority === 2 ? chip("priority 2") : null,
      PITCH[lead.pitch] && !["skipped"].includes(lead.stage) ? chip(PITCH[lead.pitch]) : null,
      lead.display_name !== lead.name ?
        el("span", { class: "muted", text: lead.display_name ? `called "${lead.display_name}" in messages`
          : 'greeted without a name ("Hi,")' }) : null,
    ),
    el("div", { class: "meta" },
      [lead.category, lead.city].filter(Boolean).join(" · "), lead.category || lead.city ? " · " : "",
      lead.phone_raw ? `${lead.phone_raw} (${lead.phone_type || "?"}${lead.wa_status ? ", " + lead.wa_status.replace(/_/g, " ") : ""})` : "no phone",
      " · ", lead.email || "no email",
      lead.email && lead.email_blocked ? el("span", { class: "muted", text: " (not emailed: business address)" }) : null,
      " · ", website,
      lead.has_report ? [" · ", el("a", { href: `/report/${lead.id}`, target: "_blank", rel: "noopener", text: "one-page report" })] : null,
      lead.language ? ` · ${LANG[lead.language] || lead.language}` : "",
    ),
    lead.place_id || lead.rating || lead.address ? el("div", { class: "meta" },
      lead.rating ? `${Number(lead.rating).toFixed(1)}★ (${lead.reviews || 0} reviews)` : "no Google rating",
      lead.pincode ? ` · PIN ${lead.pincode}` : "",
      lead.address ? ` · ${lead.address}` : "",
      lead.listing_status && lead.listing_status !== "Open" ? ` · ${lead.listing_status}` : "",
      /^https:\/\//i.test(lead.maps_url || "") ? [" · ", el("a", { href: lead.maps_url, target: "_blank", rel: "noopener noreferrer", text: "Google Maps" })] : null,
      ["facebook", "instagram"].filter((k) => /^https:\/\//i.test((lead.extra || {})[k] || "")).map((k) =>
        [" · ", el("a", { href: lead.extra[k], target: "_blank", rel: "noopener noreferrer", text: k === "facebook" ? "Facebook" : "Instagram" })]),
    ) : null,
    lead.skip_reason ? el("p", { class: "note", text: `Skipped: ${lead.skip_reason}` }) : null,
    // an earlier real reply is kept; the link click is shown on its own line (unsubscribed_at). An old server sends only reply_channel "email".
    lead.reply_snippet && lead.reply_channel === "email" && !(lead.unsubscribed_at && lead.reply_snippet === "Unsubscribed with the email link") ? el("div", { class: "note reply-box" },
      el("strong", { text: lead.reply_guess === "auto_reply" ? `Auto-reply by email, ${when(lead.reply_at)}:` : `Email reply, ${when(lead.reply_at)}:` }),
      " ", el("span", { text: lead.reply_snippet })) : null,
    lead.reply_snippet && lead.reply_channel !== "email" ? el("div", { class: "note reply-box" },
      el("strong", { text: lead.reply_guess === "auto_reply" ? `Auto-reply on WhatsApp, ${when(lead.reply_at)}:` : `Replied on WhatsApp, ${when(lead.reply_at)}:` }),
      " ", el("span", { text: lead.reply_snippet })) : null,
    lead.unsubscribed_at ? el("div", { class: "note reply-box" },
      el("strong", { text: `Unsubscribed with the email link, ${when(lead.unsubscribed_at || lead.reply_at)}` })) : null,
    lead.reply_guess === "auto_reply" && lead.reply_snippet ? el("p", { class: "note", text:
      `Automatic reply${lead.reply_why ? " (" + lead.reply_why + ")" : ""} - this lead stays in the follow-ups. Press Replied if a person wrote it.` }) :
    lead.reply_guess && lead.reply_snippet ? el("p", { class: "note", text:
      `AI thinks: ${GUESS[lead.reply_guess] || lead.reply_guess}${lead.reply_why ? " — " + lead.reply_why : ""}` }) : null,
    lead.last_error ? el("p", { class: "note bad" }, lead.last_error, " ", helpFor(`lead:${lead.id}:err`, lead.last_error)) : null,
    findings.length ? el("ul", { class: "findings" }, findings) : null,
    lead.legacy_findings ? el("p", { class: "note", text: `Old tool / sitecheck note: ${lead.legacy_findings}` }) : null,
    lead.messages.slice(0, 3).map((m) => messageBlock(m, lead)),
    el("div", { class: "actions" },
      canDraft ? button(lead.messages.some((m) => m.kind === "first") ? "Re-draft" : "Draft message",
        () => act(api("/api/draft", { lead_ids: [lead.id] }), "Queued for drafting"), lead.stage === "ready" ? "primary" : "") : null,
      canDraft ? langSelect : null,
      ["needs_scan", "ready", "drafted", "approved"].includes(lead.stage) ?
        button("Skip this lead", () => {
          if (confirm(`Skip ${lead.name}? It will not be drafted or sent. You can undo this under Skipped.`)) {
            act(api(`/api/leads/${lead.id}/skip`, {}), "Lead skipped");
          }
        }) : null,
      lead.stage === "skipped" ?
        button("Un-skip", () => act(api(`/api/leads/${lead.id}/unskip`, {}), (r) => r.stage === "skipped"
          ? "Still skipped: nothing to message it with" : `Back in: ${r.stage.replace(/_/g, " ")}`)) : null,
      ["replied", "interested"].includes(lead.stage) && lead.can_report ?
        button(lead.has_report ? "Re-make one-page report" : "Make one-page report", () =>
          act(api(`/api/leads/${lead.id}/report`, {}), (r) => r.pdf ? `Report saved: ${r.pdf}` : `Report saved (HTML only): ${r.html}`),
        lead.has_report ? "" : "primary") : null,
      lead.email_status !== "bounced" && (lead.messages || []).some((m) => m.channel === "email" && m.status === "sent") ?
        button("Email bounced", () => emailBounced(lead, true)) : null,
      lead.email_status === "bounced" ? button("Email works again", () => emailBounced(lead, false)) : null,
      ["contacted", "followed_up", "check_manually", "replied"].includes(lead.stage) ? [
        el("span", { class: "label", text: "They answered:" }),
        button("Replied", () => outcome(lead, "replied")),
        button("Interested", () => outcome(lead, "interested"), `good ${guessBtn("interested")}`.trim()),
        button("Not interested", () => outcome(lead, "not_interested"), guessBtn("not_interested")),
        button("Said stop", () => outcome(lead, "opted_out"), `bad ${guessBtn("opted_out")}`.trim()),
      ] : null,
    ),
  );
}

function emailBounced(lead, bounced) {
  if (bounced && !confirm(`Mark ${lead.name}'s email as bounced? Reachout stops emailing this address. ` +
    "If the lead has WhatsApp and the email was its first message, it goes back to Ready to draft for WhatsApp.")) return;
  state.dash.leadsAt = 0;
  act(api(`/api/leads/${lead.id}/email_bounced`, { bounced }), (r) =>
    (bounced ? `${lead.name}: email marked as bounced` : `${lead.name}: email marked as working again`) +
    (r && r.paused_mailbox ? ` · Mailbox ${r.paused_mailbox} paused: too many bounces` : "") + (r && r.note ? ` · ${r.note}` : ""));
}

function outcome(lead, value) {
  if (value === "opted_out" && !confirm(`Put ${lead.name} on the Do-Not-Contact list?`)) return;
  act(api(`/api/leads/${lead.id}/outcome`, { outcome: value }), "Saved");
}

function messageBlock(m, lead) {
  const editable = ["draft", "approved"].includes(m.status);
  const subject = m.channel === "email" && editable ? el("input", { type: "text", value: m.subject, class: "subject",
    oninput: () => markDirty(m.id) }) : null;
  const body = editable ? el("textarea", { rows: Math.min(14, m.body.split("\n").length + 3), value: m.body,
    oninput: () => markDirty(m.id) }) : el("pre", { text: m.body });
  const unsubOn = m.channel === "email" && editable && state.status && state.status.unsubscribe && state.status.unsubscribe.verified;
  const save = async () => {
    await api(`/api/messages/${m.id}/save`, { body: body.value, subject: subject ? subject.value : m.subject });
    state.dirty.delete(m.id);
  };
  const run = (path, okText, extra) => act((async () => {
    if (state.dirty.has(m.id) && path !== "reject") {
      await save();  // saving an edit already turns an approved message back into a draft
      if (path === "unapprove") return { ok: true };
    }
    state.dirty.delete(m.id);
    return api(`/api/messages/${m.id}/${path}`, extra || {});
  })(), okText);
  const reject = () => {
    const why = prompt("Why are you rejecting it? (optional - helps Reachout learn)");
    if (why === null) return;  // Cancel: do nothing
    run("reject", "Rejected", { reason: why.trim() });
  };
  const head = el("div", { class: "msg-head" },
    chip(m.kind === "first" ? "First message" : "Follow-up"), chip(m.channel === "whatsapp" ? "WhatsApp" : "Email"),
    m.wa_account_label ? chip(`from ${m.wa_account_label}`) : null,
    chip(m.status.replace(/_/g, " "), `ms-${m.status}`),
    m.angle ? chip(`angle: ${m.angle.replace(/_/g, " ")}`) : null, chip(m.source),
    m.sent_at ? el("span", { class: "muted", text: `sent ${when(m.sent_at)}` }) : null,
  );
  const buttons = [];
  if (m.status === "draft") {
    buttons.push(button("Approve", () => run("approve", "Approved - it will go out in the send window"), "primary"),
      button("Save edits", () => act(save(), "Saved")), button("Reject", reject));
  } else if (m.status === "approved") {
    buttons.push(button("Un-approve", () => run("unapprove", "Back to draft")), button("Reject", reject));
  } else if (m.status === "failed") {
    buttons.push(button("Try again", () => run("retry", "Queued again")), button("Reject", reject));
  } else if (m.status === "check_manually") {
    buttons.push(el("span", { class: "label", text: "Look at the chat / Sent folder:" }),
      button("It was sent", () => run("confirm", "Marked as sent", { sent: true }), "good"),
      button("It was NOT sent", () => run("confirm", "Marked as not sent", { sent: false })));
  } else if (m.status === "not_on_wa" && lead.email) {
    buttons.push(button("Draft an email instead", () => act(api("/api/draft", { lead_ids: [lead.id] }), "Queued")));
  }
  return el("div", { class: `msg ms-${m.status}` }, head, subject, body,
    unsubOn ? el("p", { class: "muted unsub-note", text: "An unsubscribe link is added under this email when it is sent." }) : null,
    m.learn_note ? el("p", { class: "muted", text: `Learning used: ${m.learn_note}` }) : null,
    m.detail ? el("p", { class: "muted" }, m.detail,
      ["failed", "check_manually", "not_on_wa"].includes(m.status) || /error|fail|could not|refused|blocked|not sent/i.test(m.detail)
        ? [" ", helpFor(`msg:${m.id}:detail`, m.detail)] : null) : null,
    m.guard_notes ? el("p", { class: "muted", text: `Notes: ${m.guard_notes}` }) : null,
    buttons.length ? el("div", { class: "actions" }, buttons) : null);
}

// ------------------------------------------------------------------------------------------------ send tab
function renderSend() {
  const s = state.status;
  if (!s) return;
  const root = document.getElementById("tab-send");
  const days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const channelRow = (ch, label) => el("tr", {},
    el("th", { text: label }),
    el("td", { text: s.channels[ch] ? "on" : "off (Settings)" }),
    el("td", { text: `${s.today[ch]} / ${s.caps[ch]}` }),
    el("td", { text: String(s.waiting[ch]) }),
    el("td", { text: s.sender.next_due[ch] ? when(s.sender.next_due[ch]) : "-" }),
    el("td", {}, s.sender.paused[ch] ? [chip(`paused: ${s.sender.paused[ch]}`, "bad"), " ",
      button("Resume", () => act(api("/api/sender", { action: `resume_${ch}` }), "Resumed")), " ",
      helpFor(`paused:${ch}`, s.sender.paused[ch])] : chip("running", "good")),
  );
  // Only the parts above and below the Mailboxes box are redrawn: moving mbBox out of the page (even for a moment)
  // would drop the cursor out of a half-typed mailbox form every 5 seconds.
  if (!root.contains(mbBox)) put(root, sendTop, el("h3", { text: "Mailboxes" }), mbBox, warmBox, sendBottom);
  put(sendTop, 
    el("div", { class: "toolbar" },
      s.sending_enabled ? button("Pause sending", () => act(api("/api/sender", { action: "pause" }), "Sending paused"), "bad")
        : button("Start sending", () => act(api("/api/sender", { action: "start" }), "Sending started (inside the send window)"), "primary"),
      el("span", { class: "muted", text: `Window: ${s.window.days.map((d) => days[d]).join(", ")} ${s.window.start}-${s.window.end} IST · now ${s.in_window ? "inside" : "outside"} the window${s.sender.awake ? " · keeping the laptop awake" : ""}` }),
    ),
    s.test_mode ? el("p", { class: "note warn", text: "Test mode is ON: only messages to your own number / email (test leads) are sent. Switch it off in Settings for real batches." }) : null,
    el("table", { class: "grid" },
      el("tr", {}, ["Channel", "Enabled", "Sent today / cap", "Approved, waiting", "Next send", "State"].map((h) => el("th", { text: h }))),
      channelRow("whatsapp", "WhatsApp"), channelRow("email", "Email")),
  );
  put(sendBottom,
    s.wa_accounts ? waNumbersBlock(s) : oldWaBlock(s),
    s.replies ? repliesBlock(s.replies) : null,
    el("div", { class: "toolbar" },
      button("Send a test email to me", () => act(api("/api/sender", { action: "test_email" }), "Test email started")),
      button("Add a test lead (my own contacts)", () => act(api("/api/test_lead", {}), "Test lead added - find it under To do")),
    ),
    s.sender.last_test ? el("p", { class: "note" }, s.sender.last_test, " ", helpFor("sender:last_test", s.sender.last_test)) : null,
    el("h3", { text: "Activity" }),
    el("table", { class: "grid log" }, s.log.map((row) => el("tr", { class: `lv-${row.level}` },
      el("td", { text: when(row.at) }),
      el("td", {}, row.msg, ["warn", "error"].includes(row.level) ? [" ", helpFor(`log:${row.at}|${row.msg}`, row.msg)] : null)))),
  );
  loadMailboxes();
  loadWarm();
}

let repliesLockUntil = 0;
function repliesBlock(r) {
  const lines = r.summary || [];
  const check = button("Check replies now", async () => {
    repliesLockUntil = Date.now() + 15000;
    const result = await act(api("/api/replies/check", {}), "Checking replies - the result shows here in a minute or two");
    if (!result) repliesLockUntil = 0;
  }, "primary");
  check.disabled = Boolean(r.running) || Date.now() < repliesLockUntil;
  return el("div", { class: "replies-block" },
    el("h3", { text: "Replies" }),
    el("p", {}, r.last_at ? `Last reply check: ${when(r.last_at)}` : "Not checked yet",
      r.running ? [" ", chip("checking now", "warn")] : null, lines.length ? " — " : "", lines.join("; "),
      /could not|paused/.test(lines.join("; ")) ? [" ", helpFor("replies:summary", lines.join("; "))]
        : r.error ? [" ", helpFor("replies:error", r.error)] : null),
    el("div", { class: "toolbar" }, check));
}

// The old single-number block, drawn only when the server has not been restarted yet (no s.wa_accounts).
function oldWaBlock(s) {
  return el("div", {},
    el("h3", { text: "WhatsApp Web window" }),
    el("p", {}, "State: ", chip(s.sender.wa, s.sender.wa === "ready" ? "good" : "warn"), " ", s.sender.busy ? chip(s.sender.busy) : null),
    el("div", { class: "toolbar" },
      button("Open WhatsApp window (scan the QR code once)", () => act(api("/api/sender", { action: "open_whatsapp" }), "Opening WhatsApp Web...")),
      button("WhatsApp self-test to my number", () => act(api("/api/sender", { action: "test_whatsapp" }), "Self-test started")),
    ));
}

function waStateChip(a) {
  if (a.paused_reason) return chip(`paused: ${a.paused_reason}`, "bad");
  if (!a.enabled) return chip("off");
  if (a.wa === "ready") return chip("ready", "good");
  if (a.wa === "needs_login") return chip("scan the QR code", "warn");
  return chip(a.wa || "window not opened yet", a.wa ? "warn" : "");
}

function editWaNumber(a) {
  const label = prompt("Name for this WhatsApp number:", a.label);
  if (label === null) return;
  const perDay = prompt("Messages per day (a brand-new SIM: start with about 10):", String(a.daily_max));
  if (perDay === null) return;
  act(api(`/api/wa_accounts/${a.id}/save`, { label, daily_max: perDay }), "Saved");
}

function waNumbersBlock(s) {
  const list = s.wa_accounts;
  const run = (a, path, okText) => act(api(`/api/wa_accounts/${a.id}/${path}`, {}), okText);
  const rows = list.map((a) => el("tr", {},
    el("td", { text: a.label }),
    el("td", {}, waStateChip(a), a.paused_reason ? [" ", helpFor(`wapause:${a.id}`, a.paused_reason)] : null,
      a.wa_detail ? [" ", el("span", { class: "muted", text: a.wa_detail })] : null),
    el("td", { text: `${a.sent_today} / ${a.daily_max}` }),
    el("td", { text: String(a.followups_waiting) }),
    el("td", { text: a.next_due ? when(a.next_due) : "-" }),
    el("td", { class: "actions" },
      a.enabled ? button("Open window", () => run(a, "open", "Opening WhatsApp Web...")) : null,
      a.enabled ? button("Self-test", () => run(a, "test", "Self-test started")) : null,
      a.paused_reason ? button("Resume", () => run(a, "resume", "Resumed")) : button("Pause", () => run(a, "pause", "Paused")),
      button("Edit", () => editWaNumber(a)),
      a.enabled ? button("Turn off", () => run(a, "disable", "Turned off")) : button("Turn on", () => run(a, "enable", "Turned on")),
      a.is_original ? null : button("Delete", () => {
        if (confirm(`Delete ${a.label}? This cannot be undone.`)) run(a, "delete", "Deleted");
      }, "bad"))));
  return el("div", {},
    el("h3", { text: "WhatsApp numbers" }),
    s.sender.busy ? el("p", {}, chip(s.sender.busy)) : null,
    list.length ? el("table", { class: "grid" },
      el("tr", {}, ["Number", "State", "Sent today / per day", "Follow-ups waiting", "Next send", ""].map((h) => el("th", { text: h }))), rows)
      : el("p", { class: "note", text: "No WhatsApp number yet: add one to send by WhatsApp." }),
    el("p", { class: "note", text: "Numbers take turns. A follow-up goes from the number that sent the first message. " +
      "A new number starts sending after its Self-test says sent (or after Resume). " +
      "For a brand-new SIM, start with about 10 a day and raise it over a few days." }),
    list.length < (s.max_wa_accounts || 10)
      ? el("div", { class: "toolbar" }, button("Add WhatsApp number", () => act(api("/api/wa_accounts", {}), "Number added - click Open window, scan the QR code, then Self-test"), "primary")) : null);
}

// ------------------------------------------------------------------------------------------------ mailboxes
// mbBox is created once and re-used, so the poller never throws away a half-typed form.
const mbBox = el("div", { class: "mailboxes" });
const sendTop = el("div");
const sendBottom = el("div");
const ROLE = { outreach: "Outreach", warmup_partner: "Warm-up partner" };
const MB_FIELDS = [
  ["label", "Name for this mailbox (only you see it)", "text"],
  ["role", "What it is for", "select", ["outreach", "warmup_partner"],
    ["Outreach (sends to businesses)", "Warm-up partner (only exchanges warm-up mails)"]],
  ["from_name", "From name (shown to the reader)", "text"],
  ["from_email", "From email address", "text"],
  ["smtp_host", "SMTP host (sending server)", "text"],
  ["smtp_port", "SMTP port (465 SSL / 587 STARTTLS)", "number"],
  ["smtp_security", "Security", "select", ["ssl", "starttls"]],
  ["smtp_user", "User name (often the same as the email address)", "text"],
  ["smtp_password", "Password / app password", "password"],
  ["imap_enabled", "This mailbox allows inbox reading (IMAP) - leave it off for free Zoho", "checkbox"],
  ["imap_host", "IMAP host (to check the inbox; empty = guessed from the SMTP host)", "text"],
  ["imap_port", "IMAP port", "number"],
  ["daily_max", "Most outreach emails per day", "number"],
  ["warmup_daily_max", "Most warm-up emails per day", "number"],
  ["warmup_start", "Warm-up started on", "date"],
];

async function loadMailboxes() {
  if (state.mbForm) return;
  let data;
  try { data = await api("/api/mailboxes"); } catch (error) { put(mbBox, el("p", { class: "note bad", text: error.message })); return; }
  if (state.mbForm) return;
  state.mbData = data;
  if (selectingText()) return;  // do not wipe text the user is reading or copying
  renderMailboxes();
}

function mbStateChip(mb) {
  const st = mb.stats;
  if (mb.paused_reason) return chip(`paused: ${mb.paused_reason}`, "bad");
  if (!mb.enabled) return chip("off");
  if (mb.role === "warmup_partner") return chip("warm-up partner", "good");
  if (st && st.outreach_cap <= 0 && st.day <= 14) {
    return chip(`warming up - day ${Math.max(st.day, 0)} of 14, outreach from ${st.outreach_from}`, "warn");
  }
  return chip("sending", "good");
}

function spamPercent(rate) {
  if (rate === null || rate === undefined) return null;
  return Math.round(rate <= 1 ? rate * 100 : rate);
}

function renderMailboxes() {
  const data = state.mbData;
  if (!data || state.mbForm) return;
  const list = data.mailboxes;
  const run = (path, okText) => act(api(path, {}), okText);
  const rows = list.map((mb) => {
    const st = mb.stats || {};
    const pct = spamPercent(st.spam_rate_7d);
    const next = data.next_due[String(mb.id)];
    return el("tr", {},
      el("td", {}, `${mb.from_name || ""} <${mb.from_email}>`, el("br"), el("span", { class: "muted", text: mb.label || "" })),
      el("td", { text: ROLE[mb.role] || mb.role }),
      el("td", {}, mbStateChip(mb),
        mb.paused_reason ? [" ", helpFor(`mbpause:${mb.id}`, mb.paused_reason)] : null,
        null),
      el("td", { text: mb.role === "outreach" ? `${st.outreach_today ?? 0} / ${st.outreach_cap ?? 0}` : "-" }),
      el("td", { text: st.warmup_possible === false ? "-" : `${st.warmup_today ?? 0} / ${st.warmup_cap ?? 0}` }),
      el("td", {}, pct === null ? "-" : pct > 25 && (st.day || 0) > 14 ? chip(`${pct}%`, "bad") : `${pct}%`),
      el("td", { text: !mb.imap_enabled ? "off" : (mb.imap_status || st.imap_status || "-") }),
      el("td", { text: next ? when(next) : (st.next_warmup ? `warm-up ${when(st.next_warmup)}` : "-") }),
      el("td", { class: "actions" },
        button("Test", () => run(`/api/mailboxes/${mb.id}/test`, "Test started - the result appears below")),
        mb.paused_reason ? button("Resume", () => run(`/api/mailboxes/${mb.id}/resume`, "Resumed"))
          : button("Pause", () => run(`/api/mailboxes/${mb.id}/pause`, "Paused")),
        button("Edit", () => openMailboxForm(mb)),
        mb.enabled ? button("Turn off", () => run(`/api/mailboxes/${mb.id}/disable`, "Turned off"))
          : button("Turn on", () => run(`/api/mailboxes/${mb.id}/enable`, "Turned on")),
        button("Delete", () => {
          if (confirm(`Delete the mailbox ${mb.from_email}? This cannot be undone.`)) run(`/api/mailboxes/${mb.id}/delete`, "Deleted");
        }, "bad")));
  });
  const heads = ["Mailbox", "Role", "State", "Outreach today", "Warm-up today", "Spam rate 7 days", "Inbox check", "Next send", ""];
  put(mbBox,
    !list.length ? el("p", { class: "note", text: "No mailbox yet: add one to send emails." }) : null,
    list.length && !list.some((mb) => (mb.stats || {}).warmup_possible) ? el("p", { class: "note",
      text: "Warm-up mail needs a second mailbox or at least one address on the warm-up list below." }) : null,
    list.length ? el("table", { class: "grid" }, el("tr", {}, heads.map((h) => el("th", { text: h }))), rows) : null,
    data.worker && data.worker.busy ? el("p", { class: "muted", text: `Working: ${data.worker.busy}` }) : null,
    data.worker && data.worker.last_test ? el("p", { class: "note" }, data.worker.last_test, " ", helpFor("mb:last_test", data.worker.last_test)) : null,
    el("div", { class: "toolbar" }, button("Add mailbox", () => openMailboxForm(null), "primary")));
}

function openMailboxForm(mb) {
  state.mbForm = true;
  const presets = (state.mbData && state.mbData.presets) || {};
  const defaults = { role: "outreach", smtp_port: 465, smtp_security: "ssl", imap_port: 993, daily_max: 30, warmup_daily_max: 15 };
  const inputs = {};
  const fieldRows = MB_FIELDS.map(([key, label, type, options, labels]) => {
    const value = mb ? mb[key] : defaults[key];
    let input;
    if (type === "select") {
      input = el("select", {}, options.map((o, i) => el("option", { value: o, selected: o === value ? true : null }, (labels && labels[i]) || o)));
    } else if (type === "checkbox") {
      input = el("input", { type: "checkbox", checked: Boolean(value) });
    } else if (type === "password") {
      input = el("input", { type: "password", placeholder: mb && mb.smtp_password ? mb.smtp_password : "not set", autocomplete: "off" });
    } else {
      input = el("input", { type, value: value ?? "" });
    }
    inputs[key] = input;
    return el("label", { class: `field${key === "imap_host" || key === "imap_port" ? " imap-field" : ""}` }, el("span", { text: label }),
      el("span", {}, input, key === "warmup_start" ? el("small", { class: "muted", text: " a date 15+ days ago means this mailbox is already warm" }) : null));
  });
  const showImap = () => {
    fieldRows.forEach((row) => { if (row.classList.contains("imap-field")) row.classList.toggle("hide", !inputs.imap_enabled.checked); });
  };
  inputs.imap_enabled.addEventListener("change", showImap);
  showImap();
  // the login user name follows the From address unless the user typed a different one on purpose
  let lastFrom = inputs.from_email.value;
  inputs.from_email.addEventListener("input", () => {
    const user = inputs.smtp_user.value.trim();
    if (!user || user.toLowerCase() === lastFrom.trim().toLowerCase()) inputs.smtp_user.value = inputs.from_email.value;
    lastFrom = inputs.from_email.value;
  });
  const preset = el("select", { onchange: (e) => {
    const p = presets[e.target.value];
    if (!p) return;
    for (const k of ["smtp_host", "smtp_port", "smtp_security", "imap_host", "imap_port"]) if (p[k] !== undefined) inputs[k].value = p[k];
    if (p.imap_enabled !== undefined) { inputs.imap_enabled.checked = Boolean(p.imap_enabled); showImap(); }
  } }, el("option", { value: "" }, "Pick your email provider (fills in the server details)"),
  Object.entries(presets).map(([k, p]) => el("option", { value: k }, p.label || k)));
  const close = () => { state.mbForm = false; renderMailboxes(); };
  const save = async () => {
    const data = mb ? { id: mb.id } : {};
    for (const [key, input] of Object.entries(inputs)) {
      if (key === "smtp_password" && !input.value) continue;
      if (input.type === "checkbox") { data[key] = input.checked ? 1 : 0; continue; }
      if (input.type === "number" && input.value.trim() === "") continue;  // empty = keep the stored / default value
      data[key] = input.type === "number" ? Number(input.value) : input.value;
    }
    try {
      await api("/api/mailboxes", data);
    } catch (error) { toast(error.message, true); return; }
    toast("Mailbox saved");
    state.mbForm = false;
    refreshAll();
  };
  put(mbBox, el("fieldset", {}, el("legend", { text: mb ? `Edit ${mb.from_email}` : "Add a mailbox" }),
    el("label", { class: "field" }, el("span", { text: "Email provider" }), preset),
    fieldRows,
    el("div", { class: "toolbar" }, button("Save", save, "primary"), button("Cancel", close))));
}

// ------------------------------------------------------------------------------------------------ follow-ups tab
async function loadFollowups() {
  const root = document.getElementById("tab-followups");
  let data;
  const seg = state.segment;
  try { data = await api(segUrl("/api/followups")); } catch (error) { toast(error.message, true); return; }
  if (seg !== state.segment || state.tab !== "followups") return;  // the switch moved: its own load is on the way
  const chan = (c) => (c === "email" ? "Email" : "WhatsApp");
  const draftAll = async () => {
    const r = await act(api("/api/followups/draft_all", {}), (x) =>
      `${x.drafted} follow-up(s) drafted (${x.by.whatsapp} WhatsApp, ${x.by.email} email) - approve them under Leads > Follow-ups to approve` +
      (x.skipped && x.skipped.length ? ` · ${x.skipped.length} skipped` : ""));
    if (!r) return;
    try {
      const fresh = await api(segUrl("/api/leads"));
      state.leads = fresh.leads;
      state.counts = fresh.counts;
    } catch (error) { toast(error.message, true); }
    loadFollowups();
  };
  put(root,
    segSwitch(),
    el("h3", { text: "Due for the one follow-up" }),
    data.due.length ? el("div", { class: "toolbar" }, button(`Draft all due follow-ups (${data.due.length})`, draftAll, "primary")) : null,
    data.due.length ? el("table", { class: "grid" },
      el("tr", {}, ["Business", "First message", "Follow-up by", "Days since first message", ""].map((h) => el("th", { text: h }))),
      data.due.map((d) => el("tr", {},
        el("td", { text: d.name }), el("td", { text: chan(d.channel) }),
        el("td", {}, chan(d.followup_channel), d.note ? el("span", { class: "muted", text: ` (${d.note})` }) : null),
        el("td", { text: String(d.days_since) }),
        el("td", {}, button("Draft follow-up", () => act(api(`/api/leads/${d.id}/followup`, {}), "Follow-up drafted - approve it under Leads > Follow-ups to approve")))))
    ) : el("p", { class: "muted", text: "No follow-ups due." }),
    el("p", { class: "muted", text: "What is working is now on the Learning tab." }),
  );
}

// ------------------------------------------------------------------------------------------------ learning tab
// Not redrawn by the 5-second refresh. While a review runs it re-fetches every 3 s, but never while the owner is typing.
const LEARN_MARKETS = [["india", "India"], ["intl", "International (outside India)"]];
const LEARN_KIND = { website: "Website check", no_website: "No website", hiring: "Hiring brands", amazon_audit: "Amazon listing audit" };
const learn = { data: null, timer: null, busy: false, text: {} };

function learnTyping() {
  const root = document.getElementById("tab-learning");
  const a = document.activeElement;
  if (a && root.contains(a) && ["TEXTAREA", "INPUT"].includes(a.tagName)) return true;
  return Object.values(learn.text).some((t) => t && t.trim());
}

async function loadLearning(quiet) {
  const root = document.getElementById("tab-learning");
  if (learn.busy) return;
  learn.busy = true;
  clearTimeout(learn.timer);
  try {
    let data;
    const seg = state.segment;
    try { data = await api(segUrl("/api/learning")); }
    catch (error) {
      if (state.tab === "learning") put(root, el("p", { class: "note", text: "Restart Reachout to load the Learning tab." }));
      return;
    }
    if (seg !== state.segment) return;
    learn.data = data;
    if (state.tab === "learning" && !(quiet && learnTyping())) renderLearning();
  } finally {
    learn.busy = false;
    const d = learn.data;
    if (state.tab === "learning" && d && (d.running || (d.learner && d.learner.running))) {
      learn.timer = setTimeout(() => loadLearning(true), 3000);
    }
  }
}

function learnStyle(angle) {
  if (!angle) return "";
  return angle === "template" ? "fixed template" : angle.replace(/_/g, " ");
}

function learnMarketBlock(key, title, m) {
  m = m || { stats: [], lessons: [], last_review: null };
  const box = el("textarea", { rows: "2", maxlength: "200", placeholder: "For example: never mention price in the first message",
    "aria-label": `Add a note for the AI (${title})`, value: learn.text[key] || "" });
  const left = el("span", { class: "muted" });
  const addBtn = button("Add", async () => {
    const text = box.value.trim();
    if (!text) { toast("Type a note first", true); return; }
    addBtn.disabled = true;
    try {
      await api("/api/lessons", { market: key, text, segment: state.segment });
      learn.text[key] = "";
      toast("Note added");
      loadLearning();
    } catch (error) { toast(error.message, true); addBtn.disabled = false; }
  }, "primary");
  const count = () => { learn.text[key] = box.value; left.textContent = `${200 - box.value.length} characters left`; };
  box.addEventListener("input", count);
  count();
  const lessonAct = async (l, path, okText) => {
    try { await api(`/api/lessons/${l.id}/${path}`, {}); toast(okText); loadLearning(); }
    catch (error) { toast(error.message, true); }
  };
  const lessons = (m.lessons || []).map((l) => el("li", {},
    el("span", { class: l.status === "off" ? "muted" : "", text: l.text }), " ",
    l.source === "user" ? chip("your note") : null, l.status === "off" ? chip("off", "warn") : null,
    l.why ? el("div", { class: "muted small", text: l.why }) : null,
    el("div", { class: "actions" },
      l.status === "off" ? button("Turn on", () => lessonAct(l, "on", "Turned on")) : button("Turn off", () => lessonAct(l, "off", "Turned off")),
      button("Delete", () => { if (confirm("Delete this lesson? This cannot be undone.")) lessonAct(l, "delete", "Deleted"); }, "bad"))));
  const stats = m.stats || [];
  const rv = m.last_review;
  return el("div", { class: "learn-block" },
    el("h3", { text: title }),
    rv ? el("p", { class: "muted", text: rv.note ? `Last review ${when(rv.at)}: ${rv.note}` : `Last review ${when(rv.at)} - ${rv.lessons_n} lesson${rv.lessons_n === 1 ? "" : "s"}` }) : null,
    lessons.length ? el("ul", { class: "lessons" }, lessons) : el("p", { class: "muted", text: "No lessons yet." }),
    el("label", { class: "label", text: "Add a note for the AI" }), box,
    el("div", { class: "actions" }, addBtn, left),
    el("h3", { text: "What is working" }),
    stats.length ? el("table", { class: "grid" },
      el("tr", {}, ["Channel", "Kind", "Style", "Sent", "Ready to judge", "Replied", "Interested", "Not interested or stop"].map((h) => el("th", { text: h }))),
      stats.map((r) => el("tr", {},
        el("td", { text: r.channel === "email" ? "Email" : "WhatsApp" }),
        el("td", { text: LEARN_KIND[r.pitch] || r.pitch || "" }),
        el("td", { text: learnStyle(r.angle) }),
        [r.sent, r.mature, r.replied, r.interested, r.negative].map((v) => el("td", { text: String(v ?? 0) }))))
    ) : el("p", { class: "muted", text: "Nothing sent yet." }),
    el("p", { class: "muted", text: "Styles are judged only on messages sent 3+ days ago. Treat it as a hint until a style has 40+ sends." }));
}

function renderLearning() {
  const d = learn.data;
  const root = document.getElementById("tab-learning");
  if (!d) return;
  const running = Boolean(d.running || (d.learner && d.learner.running));
  const sw = el("input", { type: "checkbox", id: "learnOn", checked: Boolean(d.on) });
  sw.addEventListener("change", async () => {
    const on = sw.checked;
    try {
      await api("/api/settings", { learning: { on } });
      toast(on ? "New drafts will use what Reachout has learned" : "New drafts will not use lessons");
      loadLearning(true);
    } catch (error) { sw.checked = !on; toast(error.message, true); }
  });
  const review = button(running ? "Reviewing..." : "Review results now", async () => {
    review.disabled = true;
    try { await api("/api/learning/review", { segment: state.segment }); toast("Review started - lessons appear here in a minute or so"); }
    catch (error) { toast(error.message, true); }
    loadLearning();
  }, "primary");
  review.disabled = running;
  const lines = LEARN_MARKETS.map(([key]) => {
    const rv = d.markets && d.markets[key] && d.markets[key].last_review;
    const name = key === "india" ? "India" : "International";
    return el("p", { class: "muted", text: rv ? (rv.note ? `${name}: ${rv.note}` : `${name}: reviewed ${when(rv.at)} - ${rv.lessons_n} lesson${rv.lessons_n === 1 ? "" : "s"}`)
      : `${name}: not reviewed yet` });
  });
  put(root,
    segSwitch(),
    el("p", { class: "muted", text: state.segment === "ecom" ? "Showing the e-commerce lessons (Hiring brands and Amazon sellers)."
      : "Showing the local-business lessons. Choose E-commerce above to see the e-commerce lessons." }),
    el("label", { class: "field" }, el("span", {}, sw, " Use what Reachout has learned when writing new drafts")),
    el("p", { class: "note", text: "Reachout always records your edits and reject reasons; this switch decides whether new drafts use them. Every message still needs your Approve." }),
    el("div", { class: "toolbar" }, review), lines,
    LEARN_MARKETS.map(([key, title]) => learnMarketBlock(key, title, d.markets && d.markets[key])));
}

// ------------------------------------------------------------------------------------------------ settings tab
const FIELDS = [
  ["You (shown in every message)", [
    ["sender.name", "Your name"], ["sender.business", "Business name"], ["sender.city", "City"],
    ["sender.place_abroad", "Place shown to leads outside India (leave empty for none)"],
    ["sender.role", "Job title (one-page report)"],
    ["sender.address", "Street address, PIN (report + email signature)"],
    ["sender.phone", "Phone (report + email signature)"],
    ["sender.email", "Email (report + email signature)"], ["sender.website", "Website (report + email signature)"]]],
  ["Testing", [
    ["test_mode", "Test mode: only send to my own number / email", "checkbox"],
    ["test_phone", "My own WhatsApp number"], ["test_email", "My own email address"]]],
  ["Channels", [
    ["channels.whatsapp", "Send by WhatsApp", "checkbox"], ["channels.email", "Send by email", "checkbox"],
    ["channels.prefer", "First choice when a lead has both", "select", ["whatsapp", "email"]],
    ["channels.followup_other", "Follow-up on the other channel when the lead has both", "checkbox"],
    ["channels.email_personal_only", "Email only Gmail / Yahoo-type addresses (never business-domain addresses)", "checkbox"],
    ["replies.auto", "Check WhatsApp replies every 30 minutes during the send window", "checkbox"]]],
  ["Limits and timing", [
    ["caps.email", "Emails per day, all mailboxes together", "number"],
    ["min_gap_s.whatsapp", "Minimum seconds between WhatsApp messages", "number"],
    ["min_gap_s.email", "Minimum seconds between emails", "number"],
    ["window.start", "Send window start (HH:MM, IST)"], ["window.end", "Send window end (HH:MM, IST)"],
    ["window.days", "Send days", "days"],
    ["followup_days.whatsapp", "WhatsApp follow-up after (days)", "number"],
    ["followup_days.email", "Email follow-up after (days)", "number"]]],
  ["Email replies (one Gmail)", [
    ["email_replies.on", "Read email replies from this Gmail", "checkbox"],
    ["jobs.alerts.imap_user", "Gmail address (same Gmail as Hiring brands > job alerts)"],
    ["jobs.alerts.app_password", "Gmail app password", "password"]]],
  ["Unsubscribe link (email)", [["unsubscribe.url", "Web app URL"]]],
  ["WhatsApp window", [["wa_browser", "Browser", "select", ["chrome", "msedge", ""]]]],
  ["Scraper", [["scraper.folder", "Scraper results folder"]]],
];

const AI_SERVICES = [
  ["gemini", "Gemini", "gemini"], ["chatgpt", "ChatGPT (OpenAI)", "openai"], ["groq", "Groq", "groq"],
  ["openrouter", "OpenRouter", "openrouter"], ["mistral", "Mistral", "mistral"],
  ["bedrock", "Amazon Bedrock", "bedrock"], ["custom", "Custom (any ChatGPT-style service)", "custom"],
];

function aiFields(settings) {
  const fields = [];
  for (const [name, label, group] of AI_SERVICES) {
    const short = group === "custom" ? "Custom" : label;
    if (group === "custom") {
      fields.push([`${group}.name`, "Custom: name of the service"], [`${group}.base_url`, "Custom: web address (https://...)"]);
    }
    fields.push([`${group}.api_key`, `${short} API key`, "password"]);
    if (group === "bedrock") fields.push([`${group}.region`, "Amazon Bedrock region (for example us-east-1 or ap-south-1)"]);
    fields.push([`${group}.model`, `${short} model(s), comma-separated`]);
  }
  const names = AI_SERVICES.map(([n, l, g]) => (g === "custom" ? [n, (settings.custom && settings.custom.name) || "Custom"] : [n, l.replace(" (OpenAI)", "")]));
  fields.push(["ai.use", "Which one writes", "select", ["alternate", ...names.map(([n]) => `${n}_first`)],
    ["Take turns", ...names.map(([, l]) => `${l} first`)]]);
  return ["AI that writes the messages", fields];
}

// ---- Unsubscribe link (email) settings block. The status line is redrawn on every 5-second poll (renderUnsubStatus).
const unsubUi = { status: null, result: null, script: null };

function unsubStatusText(u) {
  const parts = [];
  if (!u.configured) parts.push("Not set up yet.");
  else if (!u.verified) parts.push("Set up but not tested yet: click Test link.");
  else {
    parts.push(`Working${u.last_at ? `: last check ${when(u.last_at)}` : ""}`);
    parts.push(`${u.applied_total || 0} unsubscribed so far`);
    if (u.unknown) parts.push(`${u.unknown} unknown code${u.unknown === 1 ? "" : "s"}`);
  }
  if (u.running) parts.push("checking now");
  return parts.join(" · ");
}

function renderUnsubStatus() {
  const box = unsubUi.status;
  if (!box || !box.isConnected) return;
  const u = state.status && state.status.unsubscribe;
  if (!u) { put(box); box.hidden = true; return; }
  box.hidden = false;
  put(box,
    el("p", { class: "note", text: unsubStatusText(u) }),
    u.error ? el("p", { class: "note bad", text: u.error }) : null,
    u.test_click_at ? el("p", { class: "note", text: `Your test click arrived ${when(u.test_click_at)}` }) : null);
}

function unsubBlock(savedUrl, boxUrl) {
  const result = el("div");
  const script = el("div");
  unsubUi.result = result;
  unsubUi.script = script;
  unsubUi.status = el("div", { hidden: true });
  const say = (text, bad) => put(result, el("p", { class: bad ? "note bad" : "note", text }));
  const copyBtn = button("Copy Google script", async () => {
    put(script);
    try {
      const data = await api("/api/unsubscribe/script");
      try {
        await navigator.clipboard.writeText(data.script);
        say("Copied - paste it in Apps Script");
      } catch (error) {
        const box = el("textarea", { rows: "8", readonly: true, "aria-label": "Google script", value: data.script });
        put(script, box);
        box.focus();
        box.select();
        say("Copying did not work: the script is shown below, press Ctrl+C to copy it, then paste it in Apps Script", true);
      }
    } catch (error) { say(error.message, true); }
  });
  const testBtn = button("Test link", async () => {
    const typed = boxUrl().trim();
    if (!typed) { say("Paste the Web app URL first", true); return; }
    testBtn.disabled = true;
    say("Testing the link...");
    try {
      // the text in the box is sent along: the app saves it (if new) and then tests it
      const r = await api("/api/unsubscribe/test", { url: typed });
      say(`Link works${r.saved ? " and the address was saved" : ""} (${r.rows || 0} unsubscribes so far)`);
      refreshAll();
    } catch (error) { say(error.message, true); }
    testBtn.disabled = false;
  });
  const checkBtn = button("Check unsubscribes now", async () => {
    checkBtn.disabled = true;
    try {
      await api("/api/unsubscribe/check", {});
      say("Checking - the result shows in the status line in a minute or so");
      refreshAll();
    } catch (error) { say(error.message, true); }
    checkBtn.disabled = false;
  });
  setTimeout(renderUnsubStatus, 0);
  return [
    el("p", { class: "muted", text: "Adds a one-click unsubscribe link under every email. People who click it are moved to Said stop and Do-Not-Contact automatically." }),
    el("ol", { class: "unsub-steps" },
      el("li", { text: "Click \"Copy Google script\"." }),
      el("li", { text: "Open a new Google Sheet (go to sheets.new). In it click Extensions > Apps Script - open it from the Sheet, not from script.google.com. Delete what is there, paste, and click Save (the disk icon or Ctrl+S). If Google asks for a project name, accept it." }),
      el("li", { text: "Click Deploy > New deployment. Click the gear next to \"Select type\" and choose Web app. Set Execute as: Me and Who has access: Anyone, then click Deploy." }),
      el("li", { text: "Click Authorize access and pick your Google account. Google asks for access to this spreadsheet only. If it says \"Google hasn't verified this app\", it is your own script: click Advanced, then \"Go to ... (unsafe)\", then Allow." }),
      el("li", { text: "Copy the Web app URL (it ends in /exec), paste it in the Web app URL box below and click Save settings, then \"Test link\"." }),
      el("li", { text: "Click \"Send a test email to me\" (Send tab), click the link in that email, then press \"Check unsubscribes now\" here and wait a minute. The line \"Your test click arrived ...\" then appears under the buttons." })),
    el("p", { class: "muted", text: "The link in the email body always works. Gmail's own Unsubscribe button may show an error even when the request was received." }),
    el("p", { class: "muted", text: "To change the script later: Deploy > Manage deployments > pencil (edit) > Version: New version > Deploy. This keeps the same URL. Never delete the deployment or the Sheet, or the links in emails already sent stop working." }),
    el("div", { class: "toolbar" }, copyBtn, testBtn, checkBtn),
    script, result, unsubUi.status,
  ];
}

// Settings box "Email replies (one Gmail)": the fields are in FIELDS (saved with Save settings); this adds the help text
// and the two buttons. Built fresh with each loadSettings (the 5-second poller never redraws the Settings tab).
function emailRepliesBlock() {
  const out = el("p", { class: "muted", text: "" });
  const say = (text, bad) => put(out, el("span", { class: bad ? "note bad" : "note", text }));
  const run = (label, path, pick) => {
    const btn = button(label, async () => {
      btn.disabled = true;
      say("Working - it can take up to a minute...");
      try {
        const r = await api(path, {});
        say(pick(r), !r.ok);
      } catch (error) { say(error.message, true); }
      btn.disabled = false;
      if (path.endsWith("/check")) refreshAll();
    });
    return btn;
  };
  const testBtn = run("Test login", "/api/email_replies/test", (r) => r.message || (r.ok ? "Login works" : "Login failed"));
  const checkBtn = run("Check email replies now", "/api/email_replies/check", (r) => (r.ok ? (r.summary && r.summary.text) : r.error) || (r.ok ? "Done" : "Could not check"));
  return [
    el("p", { class: "muted", text: "Replies to your outreach emails go to the sending mailbox AND to this Gmail. Reachout reads the Gmail copy every 30 minutes (read-only: it never marks mail read, moves or deletes it). Bounces still come to your Zoho mailboxes - use the Email bounced button." }),
    el("p", { class: "muted", text: "Same Gmail as Hiring brands > job alerts: the address and app password below are the same two values. Click Save settings before testing." }),
    el("ol", { class: "unsub-steps" },
      el("li", { text: "In that Google account turn on 2-Step Verification." }),
      el("li", { text: "Create an app password at myaccount.google.com/apppasswords and paste it above." }),
      el("li", { text: "In Gmail go to Settings > Forwarding and POP/IMAP and choose Enable IMAP." })),
    el("div", { class: "toolbar" }, testBtn, checkBtn), out,
  ];
}

async function testAiKeys(box, buttonNode) {
  buttonNode.disabled = true;
  put(box, el("p", { class: "muted", text: "Testing each key (a few seconds)..." }));
  try {
    const r = await api("/api/ai_test", {});
    if (!r.results.length) {
      put(box, el("p", { class: "note", text: "No AI key is saved yet. Paste a key above, click Save settings, then test again." }));
    } else {
      put(box, r.results.map((x) => el("p", { class: x.ok ? "note" : "note bad",
        text: (x.ok ? `${x.label}: works (model ${x.model})` : `${x.label}: ${x.message}`) +
          (!x.ok && x.tips && x.tips.length ? ` - ${x.tips[0].title}${x.tips[0].steps.length ? ": " + x.tips[0].steps[0] : ""}` : "") })));
    }
  } catch (error) {
    put(box, el("p", { class: "note bad", text: error.message }));
  }
  buttonNode.disabled = false;
}

function getPath(obj, path) { return path.split(".").reduce((o, k) => (o == null ? undefined : o[k]), obj); }
function setPath(obj, path, value) {
  const keys = path.split(".");
  let o = obj;
  keys.slice(0, -1).forEach((k) => { o[k] = o[k] || {}; o = o[k]; });
  o[keys[keys.length - 1]] = value;
}

// Settings box "Security": read-only status lines from GET /api/security, plus the recovery key behind a typed SHOW.
// The key is only ever held in one DOM node, which Hide empties; it is never stored in a variable that outlives the click.
function securityBox() {
  const lines = el("div", { class: "sec-lines" }, el("p", { class: "muted", text: "Checking..." }));
  const keyArea = el("div", { class: "sec-key" });
  const line = (ok, text) => el("p", { class: ok ? "note" : "note bad", text: `${ok ? "✓" : "✗"} ${text}` });
  api("/api/security").then((r) => {
    const clearBtn = r.plain_files ? el("div", { class: "toolbar" }, button("Delete exported lead lists", async () => {
      try { const c = await api("/api/security/clear_exports", {}); toast(`Deleted ${c.removed} file(s).`); } catch (error) { toast(error.message, true); }
    })) : null;
    put(lines,
      line(r.db_encrypted, "Leads database encrypted"),
      line(r.secrets_encrypted, "Passwords and keys encrypted"),
      line(r.backups_total === 0 || r.backups_encrypted === r.backups_total, `Backups encrypted (${r.backups_encrypted} of ${r.backups_total})`),
      line(!r.plain_files, r.plain_files ? `${r.plain_files} scan and export files (exports and scans folders) are NOT encrypted` : "No plain scan or export files"),
      ...(clearBtn ? [clearBtn] : []));
  }).catch((error) => put(lines, el("p", { class: "note bad", text: error.message })));
  const showAsk = () => {
    const input = el("input", { type: "text", placeholder: "Type SHOW to see it", autocomplete: "off" });
    const go = button("Show", async () => {
      go.disabled = true;
      try {
        const r = await api("/api/security/recovery_key", { confirm: input.value.trim() });
        const box = el("pre", { class: "sec-keybox", text: r.key });
        const hide = button("Hide", () => { box.textContent = ""; put(keyArea); });
        put(keyArea, box,
          el("p", { class: "muted", text: "Write this on paper or save it in your phone. It is the only way to open your data if Windows is reinstalled or your Windows password is reset by someone else. It is not stored anywhere else." }),
          el("div", { class: "toolbar" }, hide));
      } catch (error) {
        go.disabled = false;
        toast(error.message, true);
      }
    });
    put(keyArea, el("div", { class: "toolbar" }, input, go));
  };
  const showBtn = button("Show recovery key", showAsk);
  return el("fieldset", {}, el("legend", { text: "Security" }), lines,
    el("div", { class: "toolbar" }, showBtn), keyArea,
    el("p", { class: "muted", text: "On a lost or stolen laptop, the WhatsApp logins (wa-profile folders) are only safe with Windows Device encryption turned on: Settings > Privacy & security > Device encryption." }),
    el("p", { class: "muted", text: "The AI writer is sent business names, website text and reply text. Google's free Gemini plan may use it to improve its products." }));
}

async function loadSettings() {
  const root = document.getElementById("tab-settings");
  let settings;
  try { settings = await api("/api/settings"); } catch (error) { toast(error.message, true); return; }
  const inputs = [];
  const days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const allFields = [...FIELDS.slice(0, 4), aiFields(settings), ...FIELDS.slice(4)].filter(([title]) => (!title.startsWith("Unsubscribe link") || settings.unsubscribe !== undefined) && (!title.startsWith("Email replies") || settings.email_replies !== undefined));
  const aiResults = el("div");
  const aiTest = button("Test AI keys", () => testAiKeys(aiResults, aiTest));
  const groups = allFields.map(([title, fields]) => el("fieldset", {}, el("legend", { text: title }),
    fields.map(([path, label, type, options, labels]) => {
      const value = getPath(settings, path);
      let input;
      if (type === "checkbox") input = el("input", { type: "checkbox", checked: value });
      else if (type === "select") input = el("select", {}, options.map((o, i) => el("option", { value: o, selected: o === value ? true : null }, (labels && labels[i]) || o || "bundled Chromium")));
      else if (type === "days") {
        input = el("span", { class: "days" }, days.map((d, i) => el("label", {},
          el("input", { type: "checkbox", value: String(i), checked: (value || []).includes(i) }), d)));
      } else if (type === "password") input = el("input", { type: "password", placeholder: value || "not set", autocomplete: "off" });
      else input = el("input", { type: type === "number" ? "number" : "text", value: value ?? "" });
      inputs.push([path, type, input, value !== undefined]);
      return el("label", { class: "field" }, el("span", { text: label }), input);
    }),
    title.startsWith("Email replies") ? emailRepliesBlock() :
    title.startsWith("AI that") ? [
      el("p", { class: "muted", text: "Lead details are sent to whichever AI service writes a draft. Several services take turns and back each other up; save your keys first, then test them." }),
      el("div", { class: "toolbar" }, aiTest), aiResults]
      : title.startsWith("Unsubscribe link") ? unsubBlock((settings.unsubscribe || {}).url, () => {
        const box = inputs.find((i) => i[0] === "unsubscribe.url");
        return box ? box[2].value : "";
      }) : null));
  const save = button("Save settings", async () => {
    const patch = {};
    for (const [path, type, input, known] of inputs) {
      let value;
      // a tick box this server did not send (the page is newer than the running app): leave its default alone
      if (type === "checkbox" && !known && !input.checked) continue;
      if (type === "checkbox") value = input.checked;
      else if (type === "days") value = [...input.querySelectorAll("input:checked")].map((c) => Number(c.value));
      else if (type === "number") value = Number(input.value);
      else value = input.value;
      if (type === "password" && !value) continue;
      setPath(patch, path, value);
    }
    if (await act(api("/api/settings", patch), "Settings saved")) loadSettings();  // a failed save keeps what was typed
  }, "primary");
  put(root, el("p", { class: "muted", text: "Email mailboxes are set up on the Send tab (Mailboxes)." }), securityBox(), ...groups,
    el("div", { class: "toolbar" }, save),
    el("p", { class: "muted", text: "Settings and secrets are stored on this laptop only (%LOCALAPPDATA%\\Reachout\\settings.json)." }));
}

// ------------------------------------------------------------------------------------------------ dashboard tab
// Page-only: it reads /api/status (every 5 s), state.leads (at most every 20 s), /api/mailboxes (20 s) and /api/followups (60 s).
// It is redrawn only when the numbers it shows change (state.dash.sig), so hover tilt and animations are never disturbed.
const DAY_MS = 86400000;
const DONE_STAGES = ["skipped", "opted_out", "not_interested", "interested"];
const REPLIED_STAGES = ["replied", "interested", "not_interested", "opted_out"];
const WEEK_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

async function refreshDashboardData(force) {
  const d = state.dash, now = Date.now();
  if (force || now - d.leadsAt > 20000) {
    const seg = state.segment;
    const data = await api(segUrl("/api/leads"));
    if (seg !== state.segment) return;
    state.leads = data.leads;
    state.counts = data.counts;
    d.leadsAt = Date.now();
    pruneStoredFilters();
  }
  if (force || now - d.mbAt > 20000) {
    d.mbAt = now;
    try { d.mb = await api("/api/mailboxes"); } catch (error) { /* keep the older numbers */ }
  }
  if (force || now - d.fuAt > 60000) {
    d.fuAt = now;
    try { d.fu = await api(segUrl("/api/followups")); } catch (error) { /* keep the older numbers */ }
  }
  renderDashboard();
}

function dashAct(promise, okText) {
  state.dash.leadsAt = 0; state.dash.mbAt = 0; state.dash.fuAt = 0;
  return act(promise, okText);
}

function openLeads(values) {
  showOnly(values);
  showTab("leads");
  refreshAll(true);
}

function dashModel() {
  const s = state.status, leads = state.leads, d = state.dash, now = Date.now();
  const msgs = leads.flatMap((l) => (l.messages || []).map((m) => [l, m]));
  const at = (m) => { const t = Date.parse(m.sent_at); return isNaN(t) ? null : t; };
  const wentOut = (m) => m.status === "sent" || m.status === "bounced";
  const waiting = {};
  for (const ch of ["whatsapp", "email"]) {
    const approved = msgs.filter(([, m]) => m.channel === ch && m.status === "approved");
    waiting[ch] = { first: approved.filter(([, m]) => m.kind === "first").length, follow: approved.filter(([, m]) => m.kind !== "first").length };
  }
  const lane = (ch) => ({
    on: Boolean(s.channels[ch]), paused: s.sender.paused[ch] || "", today: s.today[ch], cap: s.caps[ch],
    next: s.sender.next_due[ch] ? when(s.sender.next_due[ch]) : "-", waiting: waiting[ch],
  });
  const mbList = d.mb ? d.mb.mailboxes : null;
  const live = mbList ? mbList.filter((mb) => mb.enabled && mb.role === "outreach" && !mb.paused_reason) : [];
  const mbCap = live.reduce((n, mb) => n + ((mb.stats || {}).outreach_cap || 0), 0);
  const email = { ...lane("email"),
    boxes: (mbList || []).map((mb) => ({ id: mb.id, label: mb.label || mb.from_email, role: ROLE[mb.role] || mb.role,
      state: mbStateChip(mb).textContent, kind: mb.paused_reason ? "bad" : mb.role === "warmup_partner" ? "good" : "",
      today: mb.role === "outreach" ? `${(mb.stats || {}).outreach_today ?? 0} / ${(mb.stats || {}).outreach_cap ?? 0}` : "" })),
    noOutreach: Boolean(mbList) && !live.length, capNote: live.length && mbCap > 0 && s.caps.email < mbCap ? [s.caps.email, mbCap] : null,
    last3: msgs.filter(([, m]) => m.channel === "email" && wentOut(m) && at(m) && now - at(m) <= 3 * DAY_MS).length };
  const wa = { ...lane("whatsapp"),
    accounts: (s.wa_accounts || []).map((a) => ({ id: a.id, label: a.label, state: waStateChip(a).textContent,
      kind: a.paused_reason ? "bad" : a.wa === "ready" ? "good" : a.wa ? "warn" : "", sent: a.sent_today, max: a.daily_max })),
    old: s.wa_accounts ? "" : String(s.sender.wa || ""),
    noNumber: Array.isArray(s.wa_accounts) && !s.wa_accounts.some((a) => a.enabled),
    replies: s.replies ? { running: Boolean(s.replies.running), locked: Date.now() < repliesLockUntil } : null };
  // needs you
  // first-message drafts per channel (what To do lists) + leads with a follow-up draft (the same rule as the "Follow-ups to approve" pill)
  const drafts = { firstWhatsapp: 0, firstEmail: 0, follow: 0 };
  for (const [, m] of msgs) {
    if (m.status === "draft" && m.kind === "first") drafts[m.channel === "email" ? "firstEmail" : "firstWhatsapp"] += 1;
  }
  const followTest = FILTERS.find((f) => f[0] === "followups")[2];
  drafts.follow = leads.filter((l) => followTest(l.stage, l)).length;
  const weekAgo = now - 7 * DAY_MS;
  const needs = {
    drafts, followups: d.fu ? d.fu.due.length : 0, replies: s.new_replies,
    autos: leads.filter((l) => l.reply_guess === "auto_reply" && l.stage !== "replied").length,
    manual: leads.filter((l) => l.stage === "check_manually").length,
    ready: leads.filter((l) => l.stage === "ready").map((l) => l.id),
    bounced: new Set(msgs.filter(([, m]) => m.channel === "email" && m.status === "bounced" && at(m) && at(m) >= weekAgo).map(([l]) => l.id)).size,
  };
  // how leads are split
  const open = leads.filter((l) => !DONE_STAGES.includes(l.stage));
  const usableEmail = (l) => Boolean(l.email && !l.email_blocked && l.email_status !== "bounced");
  const split = { wa: 0, email: 0, both: 0, none: 0, days: (s.followup_days || {}).whatsapp || null };
  for (const l of open) {
    const c = leadChannel(l);
    if (c === "whatsapp") { split.wa += 1; if (usableEmail(l)) split.both += 1; } else if (c === "email") split.email += 1; else split.none += 1;
  }
  // last 7 days
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const days = [];
  for (let i = 6; i >= 0; i--) {
    const t = new Date(today); t.setDate(t.getDate() - i);
    days.push({ key: t.toDateString(), label: WEEK_DAYS[(t.getDay() + 6) % 7], wa: 0, email: 0 });
  }
  const byKey = new Map(days.map((x) => [x.key, x]));
  for (const [, m] of msgs) {
    if (!wentOut(m) || !at(m)) continue;
    const day = byKey.get(new Date(at(m)).toDateString());
    if (day) day[m.channel === "email" ? "email" : "wa"] += 1;
  }
  const funnel = { whatsapp: { contacted: 0, replied: 0, interested: 0 }, email: { contacted: 0, replied: 0, interested: 0 } };
  const startDay = new Date(today); startDay.setDate(startDay.getDate() - 6);
  for (const l of leads) {
    const first = (l.messages || []).filter((m) => m.kind === "first" && wentOut(m) && at(m) && at(m) >= startDay.getTime())
      .sort((a, b) => at(a) - at(b))[0];
    if (!first) continue;
    const f = funnel[first.channel === "email" ? "email" : "whatsapp"];
    f.contacted += 1;
    if (REPLIED_STAGES.includes(l.stage) || l.reply_at) f.replied += 1;
    if (l.stage === "interested") f.interested += 1;
  }
  return {
    top: { on: s.sending_enabled, window: `Window: ${s.window.days.map((x) => WEEK_DAYS[x]).join(", ")} ${s.window.start}-${s.window.end} IST · now ${s.in_window ? "inside" : "outside"} the window` },
    wa, email, needs, split, days, funnel, seg: state.segment,
  };
}

// the fill is a direct child span; --p is a plain number (the CSS multiplies it by 1%)
function meterNode(pct, cls) {
  const bar = el("span");
  bar.style.setProperty("--p", String(Math.round(pct)));
  return el("div", { class: `meter ${cls || ""}`.trim(), role: "img", "aria-label": `${Math.round(pct)} percent` }, bar);
}

function dashStat(label, big, extra, meterPct) {
  return el("div", { class: "stat" }, el("span", { class: "stat-label", text: label }), el("span", { class: "big", text: big }),
    extra ? el("span", { class: "muted", text: extra }) : null,
    meterPct === undefined ? null : meterNode(meterPct));
}

function laneChip(l) {
  if (!l.on) return chip("off in Settings");
  if (l.paused) return chip(`paused: ${l.paused}`, "bad");
  return chip("running", "good");
}

function dashLane(ch, l, body) {
  const noNumber = Boolean(l.noNumber);  // WhatsApp with no enabled number: "0 / 0" would be misleading, so no count and no meter
  const pct = l.cap > 0 ? Math.min(100, (l.today / l.cap) * 100) : 0;
  return el("section", { class: `lane lane-${ch === "whatsapp" ? "wa" : "email"} tilt` },
    // per-lane buttons: Pause (pause_<channel>, in memory, this lane only) or, while that lane is paused for any reason, Resume (resume_<channel>)
    el("div", { class: "lane-head" }, el("h3", { text: ch === "whatsapp" ? "WhatsApp" : "Email" }), laneChip(l),
      l.paused ? button("Resume", () => dashAct(api("/api/sender", { action: `resume_${ch}` }), "Resumed"))
        : l.on ? button("Pause", () => dashAct(api("/api/sender", { action: `pause_${ch}` }),
          ch === "whatsapp" ? "WhatsApp paused" : "Email paused")) : null),
    el("div", { class: "lane-stats" },
      noNumber ? dashStat("Sent today", "-") : dashStat("Sent today", `${l.today} / ${l.cap}`, null, pct),
      dashStat("Waiting", String(l.waiting.first + l.waiting.follow), `first ${l.waiting.first} · follow-ups ${l.waiting.follow}`),
      dashStat("Next send", l.next)),
    body);
}

function dashNeeds(n) {
  const row = (count, label, hint, ...buttons) => el("div", { class: `need-row${count ? "" : " zero"}` },
    el("span", { class: "need-n", text: String(count) }),
    el("div", { class: "need-text" }, el("strong", { text: label }), el("span", { class: "muted", text: hint })),
    count ? el("div", { class: "actions" }, buttons) : null);
  const d = n.drafts;
  const draftBtn = (ch, count) => (count ? button(`${ch === "email" ? "Email" : "WhatsApp"} (${count})`,
    () => openLeads({ filter: "todo", channel: ch })) : null);
  const followBtn = d.follow ? button(`Follow-ups (${d.follow})`, () => openLeads({ filter: "followups", channel: "" })) : null;
  return el("section", { class: "needs card" },
    el("span", { class: "eyebrow", text: "Needs you" }),
    row(d.firstWhatsapp + d.firstEmail + d.follow, "Drafts to approve",
      `first messages: WhatsApp ${d.firstWhatsapp} · Email ${d.firstEmail} · follow-ups ${d.follow}`,
      draftBtn("whatsapp", d.firstWhatsapp), draftBtn("email", d.firstEmail), followBtn),
    row(n.followups, "Follow-ups due", "the one follow-up per lead",
      button("Draft all due follow-ups", () => dashAct(api("/api/followups/draft_all", {}), (x) =>
        `${x.drafted} follow-up(s) drafted (${x.by.whatsapp} WhatsApp, ${x.by.email} email) - approve them under Leads > Follow-ups to approve` +
        (x.skipped && x.skipped.length ? ` · ${x.skipped.length} skipped` : "")), "primary")),
    row(n.replies, "New replies", "answer them, then press what they said",
      button("Open", () => openLeads({ filter: "new_replies" }))),
    row(n.autos, "Auto-replies", "automatic answers: check them",
      button("Open", () => openLeads({ filter: "auto_replies" }))),
    row(n.manual, "Check manually", "see the chat or Sent folder (opens To do)",
      button("Open", () => openLeads({ filter: "todo" }))),
    row(n.ready.length, "Ready to draft", "leads with no message yet",
      button("Review", () => openLeads({ filter: "todo" })),
      button("Draft all ready", () => dashAct(api("/api/draft", { lead_ids: n.ready, only_ready: true }),
        (r) => `${r.queued} lead(s) queued for drafting`), "primary")),
    row(n.bounced, "Emails bounced this week", "check them in Zoho Mail",
      button("Open", () => openLeads({ filter: "all", hasEmail: "bounced" }))));
}

function dashSplit(sp) {
  const item = (n, title, hint) => el("div", { class: "split-item" }, el("span", { class: "big", text: String(n) }),
    el("strong", { text: title }), hint ? el("span", { class: "muted", text: hint }) : null);
  const after = sp.days ? `${sp.days} days` : "a few days";
  return el("section", { class: "split card" },
    el("span", { class: "eyebrow", text: "How leads are split" }),
    item(sp.wa, "WhatsApp first", ""),
    item(sp.email, "Email only — no WhatsApp", ""),
    item(sp.both, `Both: WhatsApp first, then one email follow-up after ${after}`, "(also counted in WhatsApp first)"),
    item(sp.none, "Can't reach", "no usable phone or email"),
    el("p", { class: "muted", text: "Every lead gets one first message on its best channel. A reply on either channel stops the other." }));
}

function dashWeek(m) {
  const peak = Math.max(1, ...m.days.flatMap((x) => [x.wa, x.email]));  // both series share one scale, starting at 0
  const total = (k) => m.days.reduce((n, x) => n + x[k], 0);
  const bars = el("div", { class: "bars", role: "group", "aria-label": "Messages sent per day, last 7 days" },
    m.days.map((x) => {
      const part = (cls, n, name) => {
        const b = el("div", { class: `bar ${cls}`, title: `${x.label}: ${n} ${name}` });
        b.style.setProperty("--h", String(Math.round((n / peak) * 100)));
        return b;
      };
      return el("div", { class: "bar-day", title: `${x.label}: ${x.wa} WhatsApp, ${x.email} email`,
        "aria-label": `${x.label}: ${x.wa} WhatsApp, ${x.email} email` },
      part("wa", x.wa, "WhatsApp"), part("email", x.email, "email"), el("span", { class: "day", text: x.label }));
    }));
  const funnelBlock = (name, cls, f) => {
    const cell = (label, n) => {
      const pct = f.contacted ? Math.round((n / f.contacted) * 100) : 0;
      return el("div", { class: "funnel-row" }, el("span", { text: label }), meterNode(pct, cls), el("span", { text: `${n} (${pct}%)` }));
    };
    return el("div", { class: "funnel" }, el("strong", { text: name }),
      cell("Contacted", f.contacted), cell("Replied", f.replied), cell("Interested", f.interested));
  };
  return el("section", { class: "week card" },
    el("span", { class: "eyebrow", text: "Last 7 days" }), bars,
    el("div", { class: "legend" },
      el("span", {}, el("i", { class: "wa" }), `WhatsApp sent: ${total("wa")}`),
      el("span", {}, el("i", { class: "email" }), `Email sent: ${total("email")}`)),
    funnelBlock("WhatsApp", "wa", m.funnel.whatsapp), funnelBlock("Email", "email", m.funnel.email),
    el("p", { class: "muted", text: "Percentages are of the leads first contacted in the last 7 days on that channel." }));
}

function renderDashboard() {
  const root = document.getElementById("tab-dashboard");
  const s = state.status;
  if (!root || !s) return;
  const m = dashModel();
  const sig = JSON.stringify(m);
  if (sig === state.dash.sig && !root.querySelector(".skeleton, .skel")) return;  // nothing changed: leave the page (and any hover) alone
  state.dash.sig = sig;
  const w = m.wa, e = m.email;
  const waRows = el("div", { class: "lane-list" },
    w.old ? el("div", {}, el("strong", { text: "WhatsApp window" }), chip(w.old, w.old === "ready" ? "good" : "warn"))
      : w.accounts.map((a) => el("div", {}, el("strong", { text: a.label }), chip(a.state, a.kind), el("span", { text: `${a.sent} / ${a.max}` }))));
  const check = w.replies ? button("Check replies now", async () => {
    repliesLockUntil = Date.now() + 15000;
    const result = await dashAct(api("/api/replies/check", {}), "Checking replies - the result shows here in a minute or two");
    if (!result) repliesLockUntil = 0;
  }, "primary") : null;
  if (check) check.disabled = w.replies.running || w.replies.locked;
  const waNotes = w.noNumber
    ? [el("p", { class: "lane-note warn", text: "No WhatsApp number yet: add one on the Send tab (WhatsApp numbers › Add WhatsApp number)." })] : [];
  const emailRows = el("div", { class: "lane-list" }, e.boxes.map((b) => el("div", {},
    el("strong", { text: b.label }), chip(b.role), chip(b.state, b.kind), el("span", { text: b.today ? `${b.today} today` : "-" }))));
  const emailNotes = [
    e.noOutreach ? el("p", { class: "lane-note warn", text: "Email is off: no Outreach mailbox yet. Switch a warmed-up mailbox: Send tab › Mailboxes › Edit › What it is for: Outreach." }) : null,
    e.capNote ? el("p", { class: "lane-note warn", text: `Limited by Email per day = ${e.capNote[0]}; your mailboxes allow ${e.capNote[1]} today.` }) : null,
    el("p", { class: "lane-note" }, `Emails sent in the last 3 days: ${e.last3}. Check Zoho Mail for replies and bounces, then press the buttons on the lead. `,
      el("a", { href: "https://mail.zoho.in", target: "_blank", rel: "noopener noreferrer", text: "Open Zoho Mail" })),
  ];
  const sw = el("button", { type: "button", class: `dash-switch${m.top.on ? " on" : ""}`, "aria-pressed": m.top.on ? "true" : "false",
    onclick: () => (m.top.on ? dashAct(api("/api/sender", { action: "pause" }), "Sending paused")
      : dashAct(api("/api/sender", { action: "start" }), "Sending started (inside the send window)")) }, m.top.on ? "Sending ON" : "Sending paused");
  const wrap = el("div", { class: "dash" },
    segSwitch(),
    el("div", { class: "dash-top" }, sw, el("span", { class: "muted", text: m.top.window })),
    el("div", { class: "lanes" }, dashLane("whatsapp", w, [waRows, check, ...waNotes]), dashLane("email", e, [emailRows, ...emailNotes])),
    el("div", { class: "dash-grid" }, dashNeeds(m.needs), dashSplit(m.split)), dashWeek(m));
  if (state.dash.fx) {  // reveal animation only on the first draw and after a tab switch, never on the 5-second redraw
    wrap.querySelectorAll(".lane, .card").forEach((n) => n.classList.add("is-new"));
    state.dash.fx = false;
  }
  put(root, wrap);
}

// 3D hover tilt for .tilt cards: only with a real mouse and no reduced-motion setting. One delegated listener, so redraws need no re-binding.
(() => {
  const root = document.getElementById("tab-dashboard");
  if (!root) return;
  const allowed = () => window.matchMedia("(hover: hover) and (pointer: fine)").matches && !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  root.addEventListener("pointermove", (e) => {
    const card = e.target.closest && e.target.closest(".tilt");
    if (!card || !allowed()) return;
    const r = card.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const max = Math.min(7, Math.max(2, 2400 / r.width));
    card.style.setProperty("--ry", `${(((e.clientX - r.left) / r.width) - 0.5) * 2 * max}deg`);
    card.style.setProperty("--rx", `${-(((e.clientY - r.top) / r.height) - 0.5) * 2 * max}deg`);
    card.classList.add("tilting");
  });
  root.addEventListener("pointerleave", (e) => {
    if (!(e.target.classList && e.target.classList.contains("tilt"))) return;
    e.target.style.setProperty("--rx", "0deg");
    e.target.style.setProperty("--ry", "0deg");
    e.target.classList.remove("tilting");
  }, true);
})();

// ------------------------------------------------------------------------------------------------ start
loadLeadPrefs();
refreshAll(true);
setInterval(() => refreshAll(false), 5000);


// ------------------------------------------------------------------------------------------------ warm-up list
// warmBox is built once; only the tables inside it are redrawn, so typing in the boxes is never interrupted.
const warmUi = {
  offset: 0, search: "", timer: null, busy: false,
  text: el("textarea", { rows: "4", placeholder: "name@gmail.com, friend@outlook.com (one per line, or separated by commas)", "aria-label": "Warm-up addresses to add" }),
  result: el("div"),
  find: el("input", { type: "search", placeholder: "Search the list", "aria-label": "Search the warm-up list" }),
  table: el("div"),
  pager: el("div", { class: "toolbar" }),
  today: el("div"),
  manual: el("input", { type: "checkbox", id: "warmManual" }),
};
const warmBox = el("div", { class: "warmup" },
  el("h3", { text: "Warm-up list" }),
  el("p", { class: "note", text: "Open these mails, click Not spam if they are in spam, open them, and reply to about 1 in 3. Use addresses you own or people who agreed." }),
  el("label", { class: "row", for: "warmManual" }, warmUi.manual, " Send warm-up mails (manual mode)"),
  el("p", { class: "muted", text: "Turn this off to go back to the slow daily ramp only. Mail between your own mailboxes stays inside Zoho and helps less: put a few Gmail or Outlook addresses on the list." }),
  el("div", { class: "toolbar" }, warmUi.nowBtn = button("Send a warm-up mail now", () => warmNow())),
  el("p", { class: "muted", text: "One click sends one warm-up mail from each mailbox, to your warm-up list or your other mailboxes. It counts towards today's warm-up limit." }),
  warmUi.text,
  el("div", { class: "toolbar" }, warmUi.addBtn = button("Add addresses", () => addWarm(), "primary")),
  warmUi.result,
  warmUi.find,
  warmUi.table, warmUi.pager,
  el("h3", { text: "Warm-up mails today" }),
  warmUi.today);
warmUi.manual.addEventListener("change", async () => {
  const on = warmUi.manual.checked;
  try { await api("/api/settings", { warmup: { manual: on } }); toast(on ? "Warm-up mails are on" : "Warm-up mails are off (daily ramp only)"); }
  catch (error) { warmUi.manual.checked = !on; toast(error.message, true); }
});
warmUi.find.addEventListener("input", () => {
  clearTimeout(warmUi.timer);
  warmUi.timer = setTimeout(() => { warmUi.search = warmUi.find.value.trim(); warmUi.offset = 0; loadWarm(true); }, 300);
});

async function addWarm() {
  const text = warmUi.text.value;
  if (!text.trim()) { toast("Paste at least one email address", true); return; }
  if (warmUi.adding) return;
  warmUi.adding = true;
  const btn = warmUi.addBtn, label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Adding..."; }
  try {
    const r = await api("/api/warmup_list", { text });
    if (warmUi.text.value === text) warmUi.text.value = "";
    put(warmUi.result,
      el("p", { class: r.added ? "note" : "note warn", text: `${r.added} added, ${r.refused.length} not added.` }),
      r.refused.length ? el("ul", {}, r.refused.slice(0, 200).map((x) => el("li", { text: `${x.email}: ${x.reason}` }))) : null,
      r.refused.length > 200 ? el("p", { class: "muted", text: `...and ${r.refused.length - 200} more.` }) : null);
    loadWarm(true);
  } catch (error) { toast(error.message, true); }
  finally { warmUi.adding = false; if (btn) { btn.disabled = false; btn.textContent = label; } }
}

async function warmAction(row, action, okText) {
  try { await api(`/api/warmup_list/${row.id}/${action}`, {}); toast(okText); loadWarm(true); }
  catch (error) { toast(error.message, true); }
}

async function warmNow() {
  warmUi.nowBtn.disabled = true;
  try {
    await api("/api/warmup_now", {});
    toast('Warm-up mails are going out - they appear under "Warm-up mails today" in a few seconds');
    loadWarm(true);
    setTimeout(() => loadWarm(true), 6000);
    // the button stays off until the mails are out: a double click must not send two rounds
    setTimeout(() => { warmUi.nowBtn.disabled = false; loadWarm(true); }, 15000);
  } catch (error) { warmUi.nowBtn.disabled = false; toast(error.message, true); }
}

async function loadWarm(force) {
  if (warmUi.busy || state.tab !== "send") return;
  if (!force && window.getSelection && String(window.getSelection()).length > 0) return;
  warmUi.busy = true;
  try {
    const qs = `search=${encodeURIComponent(warmUi.search)}&offset=${warmUi.offset}`;
    const [list, today] = await Promise.all([api(`/api/warmup_list?${qs}`), api("/api/warmup_today")]);
    if (list.rows.length === 0 && warmUi.offset > 0) { warmUi.offset = Math.max(0, warmUi.offset - list.page); return; }
    if (document.activeElement !== warmUi.manual) warmUi.manual.checked = Boolean(list.manual);
    put(warmUi.table,
      list.rows.length ? el("table", { class: "grid" },
        el("tr", {}, ["Address", "Name", "Warm-up on", "Sent in last 7 days", ""].map((h) => el("th", { text: h }))),
        list.rows.map((r) => el("tr", {},
          el("td", { text: r.email }), el("td", { text: r.name || "" }),
          el("td", {}, r.enabled ? button("On", () => warmAction(r, "disable", "Turned off"), "") : button("Off", () => warmAction(r, "enable", "Turned on"), "")),
          el("td", { text: String(r.sent_7d) }),
          el("td", { class: "actions" }, button("Remove", () => {
            if (confirm(`Remove ${r.email} from the warm-up list?`)) warmAction(r, "delete", "Removed");
          }, "bad")))))
        : el("p", { class: "note", text: list.total ? "No match." : "The list is empty. Paste addresses above." }));
    const from = list.total ? list.offset + 1 : 0, to = list.offset + list.rows.length;
    put(warmUi.pager,
      el("span", { class: "muted", text: `${from}-${to} of ${list.total}` }),
      list.offset > 0 ? button("Previous", () => { warmUi.offset = Math.max(0, warmUi.offset - list.page); loadWarm(true); }) : null,
      to < list.total ? button("Next", () => { warmUi.offset += list.page; loadWarm(true); }) : null);
    put(warmUi.today,
      today.rows.length ? el("table", { class: "grid" },
        el("tr", {}, ["Time", "From", "To", "Subject"].map((h) => el("th", { text: h }))),
        today.rows.map((r) => el("tr", {}, el("td", { text: r.time }), el("td", { text: r.from }), el("td", { text: r.to }), el("td", { text: r.subject }))))
        : el("p", { class: "note", text: "No warm-up mail has gone out today." }));
  } catch (error) { /* the next poll tries again */ }
  finally { warmUi.busy = false; }
}


// ------------------------------------------------------------------------------------------------ hiring brands tab
const JOB_STATUS = {
  new: "Not checked yet", recruiter: "Recruiter (skipped)", agency: "Agency or IT firm", off_topic: "Off-topic job", website_needed: "Needs a website address",
  no_website: "No website found", site_down: "Website not working", no_email: "No email found",
  ready: "Ready", imported: "Imported", skipped: "Skipped by you", not_brand: "Not a brand",
};
const JOB_ORDER = ["ready", "website_needed", "no_email", "site_down", "no_website", "recruiter", "agency", "off_topic", "not_brand", "skipped", "new", "imported"];
const JOB_SRC = { guess: "guessed from name", maps: "Google Maps", user: "you typed it" };
const ECOM_SUBS = [["overview", "Overview"], ["jobs", "Hiring brands"], ["amazon", "Amazon sellers"]];
const ECOM_SUB_KEY = "reachout.ecom.sub.v1";
const ECOM_FILTERS_KEY = "reachout.ecom.filters.v1";
const ecomUi = { sub: "overview", data: null, overview: null, busy: false, timer: null, path: "", pathTouched: false, skipText: null,
  f: null, sel: new Set(), nodes: null, overviewBusy: false };
function jobsVisible() { return state.tab === "jobs" && ecomUi.sub === "jobs"; }
const jobsUi = { data: null, filter: "", timer: null, busy: false, typed: {}, settings: null, lastBatch: "", showAside: false,
  f: null, sel: new Set(), score: null, scoreOpen: false, nodes: null };
const JOB_FILTERS_KEY = "reachout.jobs.filters.v1";
const JOB_NO_GMAIL = "__none__";  // the Gmail drop-down value for alert rows whose Gmail was not recorded (found_gmail = "")
const JOB_POSTED = [["", "Any"], ["7", "7 d"], ["14", "14 d"], ["30", "30 d"]];

function jobFiltersDefault() { return { q: "", group: "", source: "", gmail: "", country: "", posted: "", seen2: false }; }

// a stored value is used only when it is one the page knows
function loadJobFilters() {
  const f = jobFiltersDefault();
  try {
    const d = JSON.parse(localStorage.getItem(JOB_FILTERS_KEY) || "null");
    if (d && typeof d === "object") {
      if (typeof d.q === "string" && d.q.length <= 200) f.q = d.q;
      if (["api", "email"].includes(d.group)) f.group = d.group;
      if (JOB_SOURCE_KEYS.includes(d.source) && (!f.group || JOB_GROUPS[f.group].includes(d.source))) f.source = d.source;
      if (f.group === "email" && typeof d.gmail === "string" && d.gmail.length <= 200) f.gmail = d.gmail;
      if (["IN", "US"].includes(d.country)) f.country = d.country;
      if (["7", "14", "30"].includes(d.posted)) f.posted = d.posted;
      if (d.seen2 === true) f.seen2 = true;
    }
  } catch (error) { /* damaged or blocked storage: start with no filters */ }
  return f;
}

function saveJobFilters() {
  try { localStorage.setItem(JOB_FILTERS_KEY, JSON.stringify(jobsUi.f)); } catch (error) { /* page works without it */ }
}

function jobSrcKey(c) { return c.source_key || (c.found_via === "alerts" ? "alert_other" : c.found_via) || ""; }
function jobSrcGroup(c) { return c.source_group || (JOB_GROUPS.email.includes(jobSrcKey(c)) ? "email" : "api"); }

// posted date, else the day it was found; null when neither can be read
function jobWhen(c) {
  for (const raw of [c.posted, c.created_at]) {
    const t = raw ? Date.parse(raw) : NaN;
    if (!isNaN(t)) return t;
  }
  return null;
}

// does this candidate pass the filter bar? `skip` leaves one dimension out so a chip can show what it WOULD give:
// "group" skips the group and source chips, "source" only the source chips, otherwise the named dimension.
function jobPasses(c, skip) {
  const f = jobsUi.f;
  const key = jobSrcKey(c);
  if (skip !== "group" && f.group && jobSrcGroup(c) !== f.group) return false;
  if (skip !== "group" && skip !== "source" && f.source && key !== f.source) return false;
  // the Gmail drop-down only exists under "Email alerts": a remembered Gmail never hides rows anywhere else
  if (skip !== "gmail" && skip !== "group" && f.gmail && f.group === "email" && !(jobSrcGroup(c) === "email" && (c.found_gmail || "") === (f.gmail === JOB_NO_GMAIL ? "" : f.gmail))) return false;
  if (skip !== "country" && f.country && c.country !== f.country) return false;
  if (skip !== "posted" && f.posted) {
    const t = jobWhen(c);
    if (t === null || Date.now() - t > Number(f.posted) * 86400000) return false;  // unreadable dates only show under "Any"
  }
  if (skip !== "seen2" && f.seen2 && !((c.seen_by || 0) >= 2)) return false;
  const q = f.q.trim().toLowerCase();
  if (skip !== "q" && q && ![c.company, c.job_title, c.location, c.email].some((x) => x && String(x).toLowerCase().includes(q))) return false;
  return true;
}

// the rows of the current status list (the server already applied the status chip; off-topic and not-a-brand stay hidden under "All")
function jobBase() {
  const d = jobsUi.data || {};
  return (d.candidates || []).filter((c) => jobsUi.filter || !["off_topic", "not_brand"].includes(c.status));
}

function jobSourceText(c) {
  const key = jobSrcKey(c);
  if (!key) return "";
  if (jobSrcGroup(c) === "email") {
    const local = String(c.found_gmail || "").split("@")[0];
    return (key === "alert_other" ? "Other alert" : `${JOB_SOURCE_LABEL[key] || key} alert`) + (local ? ` \u00b7 ${local}` : "");
  }
  return `${JOB_SOURCE_LABEL[key] || key}` + (c.country ? ` \u00b7 ${c.country}` : "");
}

function jobsTyping() {
  const root = document.getElementById("ecom-jobs");
  const a = document.activeElement;
  if (a && root.contains(a) && ["TEXTAREA", "INPUT", "SELECT"].includes(a.tagName) && a.type !== "checkbox") return true;
  return Object.values(jobsUi.typed).some((t) => t && t.trim());
}

async function loadJobs(quiet) {
  const root = document.getElementById("ecom-jobs");
  if (jobsUi.busy) return;
  jobsUi.busy = true;
  clearTimeout(jobsUi.timer);
  try {
    let data;
    try { data = await api("/api/jobs" + (jobsUi.filter ? `?status=${encodeURIComponent(jobsUi.filter)}` : "")); }
    catch (error) {
      if (jobsVisible()) put(root, el("p", { class: "note", text: error.message.includes("unknown endpoint") ? "Restart Reachout to load the E-commerce tab." : error.message }));
      return;
    }
    if (!jobsUi.settings) { try { jobsUi.settings = (await api("/api/settings")).jobs || {}; } catch (e) { jobsUi.settings = {}; } }
    jobsUi.data = data;
    if (jobsUi.scoreOpen) loadJobScore();  // only while the box is open
    if (jobsVisible() && !(quiet && jobsTyping())) renderJobs();
  } finally {
    jobsUi.busy = false;
    if (jobsVisible() && jobsUi.data && jobsUi.data.running && jobsUi.data.running.running) {
      jobsUi.timer = setTimeout(() => loadJobs(true), 3000);
    }
  }
}

function jobsSettingsBox(st) {
  const has = (list, v) => (list || []).includes(v);
  const al = st.alerts || {};
  const appId = el("input", { type: "text", value: st.adzuna_app_id || "", autocomplete: "off", "aria-label": "Adzuna app id" });
  const appKey = el("input", { type: "password", placeholder: st.adzuna_app_key || "not set", autocomplete: "off", "aria-label": "Adzuna app key" });
  const joobleKey = el("input", { type: "password", placeholder: st.jooble_key || "not set", autocomplete: "off", "aria-label": "Jooble key" });
  const joobleCap = el("input", { type: "number", min: "0", max: "1000", value: st.jooble_daily_cap ?? 90 });
  const cjKey = el("input", { type: "password", placeholder: st.careerjet_key || "not set", autocomplete: "off", "aria-label": "Careerjet key" });
  const cjCap = el("input", { type: "number", min: "0", max: "2000", value: st.careerjet_daily_cap ?? 200 });
  const alOn = el("input", { type: "checkbox", checked: Boolean(al.on) });
  const alUser = el("input", { type: "text", value: al.imap_user || "", autocomplete: "off", "aria-label": "Gmail address for job alerts" });
  const alPass = el("input", { type: "password", placeholder: al.app_password || "not set", autocomplete: "off", "aria-label": "Gmail app password" });
  const extras = [];
  for (let n = 2; n <= 10; n += 1) {
    const slot = st["alerts_" + n] || {};
    extras.push({
      n,
      on: el("input", { type: "checkbox", checked: Boolean(slot.on), "aria-label": "Read Gmail " + n }),
      user: el("input", { type: "text", value: slot.imap_user || "", placeholder: "Gmail address", autocomplete: "off", "aria-label": "Gmail address " + n }),
      pass: el("input", { type: "password", placeholder: slot.app_password || "app password (not set)", autocomplete: "off", "aria-label": "Gmail app password " + n }),
      filled: Boolean(slot.imap_user || slot.on || slot.app_password),
    });
  }
  const alFolder = el("input", { type: "text", value: al.folder || "INBOX", "aria-label": "Alert folder" });
  const alDays = el("input", { type: "number", min: "1", max: "60", value: al.days ?? 7 });
  const alSenders = el("textarea", { rows: "6", "aria-label": "Alert senders, one per line" });
  alSenders.value = (al.senders || []).join("\n");
  const inTick = el("input", { type: "checkbox", checked: has(st.countries, "IN") });
  const usTick = el("input", { type: "checkbox", checked: has(st.countries, "US") });
  const words = el("input", { type: "text", value: (st.keywords || []).join(", "), "aria-label": "Job words" });
  const days = el("input", { type: "number", min: "1", max: "60", value: st.days ?? 14 });
  const pages = el("input", { type: "number", min: "1", max: "5", value: st.pages ?? 2 });
  const maps = el("input", { type: "checkbox", checked: st.maps_fallback !== false });
  const cap = el("input", { type: "number", min: "0", max: "500", value: st.maps_daily_cap ?? 40 });
  const dir = el("input", { type: "text", value: st.mapsscraper_dir || "", "aria-label": "MapsScraper folder" });
  const row = (label, node) => el("label", { class: "field" }, el("span", { text: label }), node);
  const save = button("Save these settings", async () => {
    const countries = [inTick.checked ? "IN" : null, usTick.checked ? "US" : null].filter(Boolean);
    const alerts = { on: alOn.checked, imap_user: alUser.value.trim(), folder: alFolder.value.trim() || "INBOX", days: Number(alDays.value),
      senders: alSenders.value.split("\n").map((x) => x.trim()).filter(Boolean) };
    if (alPass.value.trim()) alerts.app_password = alPass.value.trim();
    const jobs = { adzuna_app_id: appId.value.trim(), countries, keywords: words.value.split(",").map((w) => w.trim()).filter(Boolean),
      days: Number(days.value), pages: Number(pages.value), maps_fallback: maps.checked, maps_daily_cap: Number(cap.value), mapsscraper_dir: dir.value.trim(),
      jooble_daily_cap: Number(joobleCap.value), careerjet_daily_cap: Number(cjCap.value), alerts };
    for (const x of extras) {
      const slot = { on: x.on.checked, imap_user: x.user.value.trim() };
      if (x.pass.value.trim()) slot.app_password = x.pass.value.trim();
      jobs["alerts_" + x.n] = slot;
    }
    if (appKey.value.trim()) jobs.adzuna_app_key = appKey.value.trim();
    if (joobleKey.value.trim()) jobs.jooble_key = joobleKey.value.trim();
    if (cjKey.value.trim()) jobs.careerjet_key = cjKey.value.trim();
    try {
      jobsUi.settings = (await api("/api/settings", { jobs })).jobs || {};
      toast("Saved");
      loadJobs();
    } catch (error) { toast(error.message, true); }
  }, "primary");
  const extraRows = extras.map((x) => el("div", { class: "field" },
    el("span", { text: "Gmail " + x.n }), el("span", { class: "days" }, x.on, " ", x.user, " ", x.pass)));
  let shown = Math.min(extras.length, 1 + Math.max(0, ...extras.filter((x) => x.filled).map((x) => x.n - 1)));  // rows showing: filled ones + one empty
  const moreBtn = button("Add another Gmail", () => {
    shown += 1;
    extraRows[shown - 1].hidden = false;
    if (shown >= extras.length) moreBtn.hidden = true;
  });
  extraRows.forEach((r, i) => { r.hidden = i >= shown; });
  moreBtn.hidden = shown >= extras.length;
  const anySite = st.adzuna_app_key || st.jooble_key || st.careerjet_key || al.on;
  return el("details", { open: !anySite },
    el("summary", { text: "Search settings" }),
    el("h4", { text: "Job sites" }),
    el("p", { class: "muted", text: "Use any of them: Adzuna (free at developer.adzuna.com), Jooble, Careerjet. Every key you add is searched." }),
    row("Adzuna app id", appId), row("Adzuna app key", appKey),
    row("Jooble key", joobleKey), row("Jooble calls per day (at most)", joobleCap),
    row("Careerjet API key", cjKey), row("Careerjet calls per day (at most)", cjCap),
    el("p", { class: "muted", text: "Careerjet: use the API key from your Careerjet partner account (API section), not the partner link code." }),
    el("h4", { text: "Job alerts (Gmail)" }),
    el("p", { class: "muted", text: "Create job alerts on LinkedIn, Indeed and Naukri for words like Shopify, ecommerce manager, marketplace manager, amazon seller, sent to this Gmail. In that Gmail: turn on 2-Step Verification, create an App password (Google Account > Security > App passwords), and turn on IMAP (Gmail Settings > Forwarding and POP/IMAP). Reachout only reads these alert emails; it never marks, moves or deletes anything." }),
    row("Read job alerts from this Gmail", alOn), row("Gmail address", alUser), row("App password", alPass),
    row("Folder", alFolder), row("Look back (days)", alDays), row("Alert senders, one per line", alSenders),
    el("h4", { text: "Extra Gmails (optional)" }),
    el("p", { class: "muted", text: "Each Gmail needs its own app password and IMAP turned on. Email replies are read from the first Gmail only. Up to 10 Gmails in total; they all use the folder, days and senders above." }),
    ...extraRows, moreBtn,
    el("h4", { text: "What to look for" }),
    row("Countries", el("span", { class: "days" }, el("label", {}, inTick, " India"), el("label", {}, usTick, " USA"))),
    row("Job words, comma-separated", words), row("Openings from the last (days)", days), row("Pages per word (about 50 openings each)", pages),
    row("Look up missing websites on Google Maps", maps), row("Maps look-ups per day (at most)", cap), row("MapsScraper folder", dir),
    el("div", { class: "toolbar" }, save));
}

async function loadJobScore() {
  try { jobsUi.score = (await api("/api/jobs/scorecard")).rows || []; }
  catch (error) { jobsUi.score = jobsUi.score || []; }
  const body = document.getElementById("jobs-score-body");
  if (body) put(body, scoreRows());
}

function scoreRows() {
  const byKey = Object.fromEntries((jobsUi.score || []).map((r) => [r.key, r]));
  return JOB_SOURCE_KEYS.map((k) => {
    const r = byKey[k] || {};
    return el("tr", {}, el("td", { text: JOB_SOURCE_LABEL[k] }),
      ["found", "email_found", "imported", "sent", "replied"].map((f) => el("td", { text: String(r[f] || 0) })));
  });
}

function scoreBox() {
  return el("details", { class: "scorecard", open: jobsUi.scoreOpen ? true : null,
    ontoggle: (e) => { if (e.target.open !== jobsUi.scoreOpen) { jobsUi.scoreOpen = e.target.open; if (e.target.open) loadJobScore(); } } },
    el("summary", { text: "Source scorecard" }),
    el("table", { class: "grid" },
      el("tr", {}, ["Source", "Found", "Email found", "Imported", "Sent", "Replied"].map((h) => el("th", { text: h }))),
      el("tbody", { id: "jobs-score-body" }, scoreRows())));
}

async function jobsAct(path, body, okText) {
  try { await api(path, body || {}); if (okText) toast(okText); jobsUi.typed = {}; loadJobs(); }
  catch (error) { toast(error.message, true); }
}

async function jobNotBrand(c) {
  try {
    const r = await api(`/api/jobs/${c.id}/not_brand`, {});
    if (!r.changed) { toast(r.message || "Nothing changed", true); loadJobs(); return; }  // e.g. imported meanwhile: no Undo to offer
    const undo = button("Undo", async () => {
      try { const u = await api(`/api/jobs/${c.id}/not_brand_undo`, {}); toast(u.changed ? "Put back" : (u.message || "Nothing changed"), !u.changed); loadJobs(); }
      catch (error) { toast(error.message, true); }
    });
    toast(`${c.company || "This company"} marked as not a brand.`, false, undo);
    loadJobs();
  } catch (error) { toast(error.message, true); }
}

// shown rows only: rows that disappeared from the screen lose their tick
function jobShown() {
  const rows = jobBase().filter((c) => jobPasses(c));
  const ids = new Set(rows.map((c) => c.id));
  for (const id of [...jobsUi.sel]) if (!ids.has(id)) jobsUi.sel.delete(id);
  return rows.map((c, i) => [c, i]).sort((a, b) => ((b[0].seen_by || 0) >= 2) - ((a[0].seen_by || 0) >= 2) || a[1] - b[1]).map((x) => x[0]);
}

function jobBulkBar(bar, shown) {
  const chosen = shown.filter((c) => jobsUi.sel.has(c.id));
  const run = (action, label, note) => {
    const ids = shown.filter((c) => jobsUi.sel.has(c.id)).map((c) => c.id);  // recomputed at click time
    if (!ids.length) { toast("Tick some companies first", true); return; }
    if (!confirm(`${label} for ${ids.length} ${ids.length === 1 ? "company" : "companies"} on screen? ${note}`)) return;
    api("/api/jobs/bulk", { ids, action }).then((r) => {
      toast(r.message || `${r.changed ?? ids.length} changed`);
      jobsUi.sel.clear();
      loadJobs();
    }).catch((error) => toast(error.message, true));
  };
  const sized = (text, onclick) => { const b = button(`${text} (${chosen.length})`, onclick); if (!chosen.length) b.disabled = true; return b; };
  bar.classList.toggle("has-picks", chosen.length > 0);
  put(bar,
    button(`Select all shown (${shown.length})`, () => { shown.forEach((c) => jobsUi.sel.add(c.id)); syncJobPicks(); }),
    chosen.length ? button("Clear selection", () => { jobsUi.sel.clear(); syncJobPicks(); }) : null,
    el("span", { class: "muted", text: `${chosen.length} selected` }),
    sized("Set aside selected", () => run("set_aside", "Set aside", "You can bring them back one by one.")),
    sized("Find email for selected", () => run("find_email", "Look for an email", "It checks their websites and can use today's Maps look-ups.")),
    sized("Not a brand", () => run("not_brand", "Mark as not a brand", "They are skipped in future searches (Undo is shown for single rows only).")));
}

// tick or untick in place (a full redraw would drop what is typed in the website boxes)
function syncJobPicks() {
  document.querySelectorAll("#tab-jobs input.jobpick").forEach((box) => { box.checked = jobsUi.sel.has(Number(box.dataset.id)); });
  const n = jobsUi.nodes;
  if (n) jobBulkBar(n.bar, jobShown());
}

// the filter chips, the bulk bar and the table: redrawn alone, so the search box keeps its focus and the settings box stays open.
// Counts are over the current status list (the status chip above), with every OTHER filter applied.
function drawJobsView() {
  const n = jobsUi.nodes;
  const d = jobsUi.data;
  if (!n || !d) return;
  const f = jobsUi.f;
  const base = jobBase();
  const count = (skip, test) => base.filter((c) => jobPasses(c, skip) && test(c)).length;
  const chipBtn = (text, on, onclick) => el("button", { type: "button", class: on ? "active" : "", "aria-pressed": on ? "true" : "false", onclick }, text);
  const set = (patch) => { Object.assign(jobsUi.f, patch); saveJobFilters(); drawJobsView(); };
  const rowsOf = (label, ...kids) => el("div", { class: "filters" }, el("span", { class: "muted", text: label }), kids.flat());
  const groupRow = rowsOf("Found by: ",
    chipBtn(`All (${count("group", () => true)})`, !f.group, () => set({ group: "", source: "", gmail: "" })),
    chipBtn(`API jobs (${count("group", (c) => jobSrcGroup(c) === "api")})`, f.group === "api", () => set({ group: "api", source: "", gmail: "" })),
    chipBtn(`Email alerts (${count("group", (c) => jobSrcGroup(c) === "email")})`, f.group === "email", () => set({ group: "email", source: "", gmail: "" })));
  let subRow = null;
  if (f.group) {
    subRow = el("div", { class: "filters" }, el("span", { class: "muted", text: `${f.group === "api" ? "API job sites" : "Alert platforms"}: ` }),
      chipBtn(`Any (${count("source", () => true)})`, !f.source, () => set({ source: "" })),
      JOB_GROUPS[f.group].map((k) => chipBtn(`${JOB_SOURCE_LABEL[k]} (${count("source", (c) => jobSrcKey(c) === k)})`, f.source === k, () => set({ source: k }))));
    const gm = d.gmails || {};
    const addrs = Object.keys(gm);
    if (f.group === "email" && addrs.length > 1) {
      const opts = [["", `Any Gmail (${count("gmail", () => true)})`]];
      addrs.forEach((a) => { const v = a === "" ? JOB_NO_GMAIL : a;
        opts.push([v, `${a === "" ? "Not recorded" : a} (${count("gmail", (c) => (c.found_gmail || "") === a && jobSrcGroup(c) === "email")})`]); });
      if (f.gmail && !opts.some(([v]) => v === f.gmail)) opts.push([f.gmail, f.gmail]);
      const sel = el("select", { "aria-label": "Gmail", "data-jkey": "gmail", onchange: (e) => set({ gmail: e.target.value }) },
        opts.map(([v, t]) => el("option", { value: v, selected: f.gmail === v ? true : null }, t)));
      subRow.append(sel);
    }
  }
  const countryRow = rowsOf("Country: ",
    chipBtn(`Any (${count("country", () => true)})`, !f.country, () => set({ country: "" })),
    chipBtn(`India (${count("country", (c) => c.country === "IN")})`, f.country === "IN", () => set({ country: "IN" })),
    chipBtn(`USA (${count("country", (c) => c.country === "US")})`, f.country === "US", () => set({ country: "US" })),
    el("span", { class: "muted", text: " Posted: " }),
    JOB_POSTED.map(([v, t]) => chipBtn(`${t} (${count("posted", (c) => !v || (jobWhen(c) !== null && Date.now() - jobWhen(c) <= Number(v) * 86400000))})`, f.posted === v, () => set({ posted: v }))),
    chipBtn(`Seen by 2+ (${count("seen2", (c) => (c.seen_by || 0) >= 2)})`, f.seen2, () => set({ seen2: !f.seen2 })));
  put(n.chips, groupRow, subRow, countryRow);

  const shown = jobShown();
  jobBulkBar(n.bar, shown);
  put(n.list, shown.length ? el("table", { class: "grid" },
    el("tr", {}, ["", "Company", "Country", "Job", "Website", "Email", "Status"].map((h) => el("th", { text: h }))), shown.map(jobRow))
    : el("p", { class: "empty", text: base.length ? "No companies match these filters." : "No companies here yet. Press Find hiring brands." }));
}

function jobRow(c) {
  let typedBox = null;
  if (["website_needed", "site_down", "no_email", "no_website"].includes(c.status)) {
    const box = el("input", { type: "text", placeholder: "company website, for example acme.com", "aria-label": `Website for ${c.company}`, value: jobsUi.typed[c.id] || "" });
    box.addEventListener("input", () => { jobsUi.typed[c.id] = box.value; });
    typedBox = el("div", { class: "actions" }, box, button("Save", () => {
      if (!box.value.trim()) { toast("Type the website address first", true); return; }
      jobsAct(`/api/jobs/${c.id}/website`, { url: box.value.trim() }, "Saved - press Check the new ones again");
    }));
  }
  const canRestore = ["recruiter", "agency", "off_topic", "skipped"].includes(c.status);
  const seen = c.seen_by || 0;
  const seenLabels = (c.seen_list || []).map((k) => JOB_SOURCE_LABEL[k] || k);
  const srcText = jobSourceText(c);
  return el("tr", {},
    el("td", {}, el("input", { type: "checkbox", class: "jobpick", "data-id": c.id, "aria-label": `Select ${c.company}`, checked: jobsUi.sel.has(c.id),
      onchange: (e) => { if (e.target.checked) jobsUi.sel.add(c.id); else jobsUi.sel.delete(c.id); syncJobPicks(); } })),
    el("td", {}, el("strong", { text: c.company || "" }), " ", srcText ? chip(srcText) : null,
      seen >= 2 ? el("span", { class: "chip seen", title: `Seen by: ${seenLabels.join(", ")}`, text: `Seen by ${seen}` }) : null,
      c.maps_name && c.maps_name !== c.company ? el("div", { class: "muted small", text: `Maps: ${c.maps_name}` }) : null),
    el("td", { text: c.country || "" }),
    el("td", {}, /^https?:\/\//.test(c.job_url || "") ? el("a", { href: c.job_url, target: "_blank", rel: "noopener noreferrer", text: c.job_title || "(opening)" }) : (c.job_title || ""),
      c.location ? el("div", { class: "muted small", text: c.location }) : null),
    el("td", {}, c.website ? el("span", { text: c.website }) : el("span", { class: "muted", text: "-" }), " ", c.website_source ? chip(JOB_SRC[c.website_source] || c.website_source) : null),
    el("td", { text: c.email || "" }),
    el("td", {}, chip(JOB_STATUS[c.status] || c.status, c.status === "ready" ? "good" : (["site_down", "no_email", "website_needed"].includes(c.status) ? "warn" : "")),
      c.reason ? el("div", { class: "muted small", text: c.reason }) : null, typedBox,
      el("div", { class: "actions" },
        canRestore ? button("Bring back", () => jobsAct(`/api/jobs/${c.id}/restore`)) : null,
        !["skipped", "imported", "not_brand"].includes(c.status) ? button("Skip", () => jobsAct(`/api/jobs/${c.id}/skip`)) : null,
        !["not_brand", "imported"].includes(c.status) ? button("Not a brand", () => jobNotBrand(c)) : null)));
}

function renderJobs() {
  const d = jobsUi.data;
  const root = document.getElementById("ecom-jobs");
  if (!d) return;
  const run = d.running || {};
  const counts = d.counts || {};
  const jobAct = jobsAct;
  const src = d.sources || {};
  const find = button(run.running ? "Searching..." : "Find hiring brands", () => jobAct("/api/jobs/search", {}, "Search started - it can take a few minutes"), "primary");
  find.disabled = Boolean(run.running);
  const readAlerts = button("Read job alerts", () => jobAct("/api/jobs/alerts", {}, "Reading the alert emails - it can take a minute"));
  readAlerts.disabled = Boolean(run.running);
  const stop = button("Stop", () => jobAct("/api/jobs/stop", {}, "Stopping..."));
  stop.disabled = !run.running;
  const recheck = button("Check the new ones again", () => jobAct("/api/jobs/process", {}, "Checking started"));
  recheck.disabled = Boolean(run.running);
  const ready = counts.ready || 0;
  const imp = button(`Import ready ones (${ready})`, async () => {
    try {
      const r = await api("/api/jobs/import", {});
      toast(`Imported ${r.imported ?? r.new ?? 0} leads. Nothing is drafted or sent: review them in Leads.`);
      jobsUi.lastBatch = r.batch || "";
      jobsUi.typed = {};
      loadJobs();
    } catch (error) { toast(error.message, true); }
  }, "good");
  imp.disabled = !ready || Boolean(run.running);
  const chips = [el("button", { type: "button", class: !jobsUi.filter ? "active" : "", onclick: () => { jobsUi.filter = ""; loadJobs(); } }, "All")];
  for (const key of JOB_ORDER) {
    if (!counts[key]) continue;
    chips.push(el("button", { type: "button", class: jobsUi.filter === key ? "active" : "", onclick: () => { jobsUi.filter = key; loadJobs(); } }, `${JOB_STATUS[key]} (${counts[key]})`));
  }
  // a remembered Gmail that no longer exists must not hide everything
  if (jobsUi.f.gmail && jobsUi.f.gmail !== JOB_NO_GMAIL && d.gmails && !(jobsUi.f.gmail in d.gmails)) { jobsUi.f.gmail = ""; saveJobFilters(); }
  const searchBox = el("input", { type: "search", class: "search", placeholder: "Search company, job, place, email", "aria-label": "Search hiring brands", value: jobsUi.f.q,
    oninput: (e) => { jobsUi.f.q = e.target.value; saveJobFilters(); drawJobsView(); },
    onkeydown: (e) => { if (e.key === "Escape" && jobsUi.f.q) { e.target.value = ""; jobsUi.f.q = ""; saveJobFilters(); drawJobsView(); } } });
  jobsUi.nodes = { chips: el("div", { class: "jobs-chips" }), bar: el("div", { class: "bulkbar" }), list: el("div", { class: "jobs-list" }) };
  const aside = d.set_aside || { count: 0, items: [] };
  const WHY = { agency: "Agency", recruiter: "Recruiter", off_topic: "Not e-commerce work" };
  const asideBox = aside.count > 0 ? el("div", { class: "note" },
    el("p", { text: `${aside.count} imported leads look like agencies, recruiters or off-topic jobs. They were imported before these filters existed.` }),
    el("div", { class: "toolbar" },
      button(jobsUi.showAside ? "Hide the list" : "Show the list", () => { jobsUi.showAside = !jobsUi.showAside; renderJobs(); }),
      button("Set them aside", async () => {
        if (!confirm(`Set aside ${aside.count} leads? Their drafts (and any approved messages) will not be sent. You can undo any of them under Leads > Skipped > Un-skip.`)) return;
        try {
          const r = await api("/api/jobs/set_aside", { lead_ids: aside.items.map((i) => i.lead_id) });
          toast(`Set aside ${r.skipped} leads`);
          loadJobs();
        } catch (error) { toast(error.message, true); }
      }, "primary")),
    jobsUi.showAside ? el("table", { class: "grid" },
      el("tr", {}, ["Company", "Job", "Why"].map((h) => el("th", { text: h }))),
      aside.items.map((i) => el("tr", {}, el("td", { text: i.name }), el("td", { text: i.job_title || "" }), el("td", { text: WHY[i.why] || i.why })))) : null) : null;
  const batchLink = jobsUi.lastBatch ? el("p", { class: "note" }, "Imported as ", el("strong", { text: jobsUi.lastBatch }), ". ",
    el("button", { type: "button", class: "linkbtn", onclick: () => { showOnly({ batch: jobsUi.lastBatch, filter: "all" }); showTab("leads"); refreshAll(true); } }, "Open these leads")) : null;
  put(root,
    scoreBox(),
    asideBox,
    el("p", { text: "Finds brands and firms in India and the USA that are hiring for e-commerce or Shopify roles, checks their website and email, and lets you offer YAE Digital as an outsourced team instead of a hire. Email only, never WhatsApp. You approve every draft." }),
    (src.adzuna && src.adzuna.configured) || (src.jooble && src.jooble.configured) || (src.careerjet && src.careerjet.configured) || (src.alerts && src.alerts.configured)
      ? null : el("p", { class: "note warn", text: "Add at least one job-site key (Adzuna, Jooble or Careerjet) or set up job alerts in Search settings first." }),
    jobsSettingsBox(jobsUi.settings || {}),
    el("div", { class: "toolbar" }, find, readAlerts, stop, recheck, imp),
    el("p", { class: "muted", text: `Jooble calls today: ${(src.jooble || {}).calls_today ?? 0} of ${(src.jooble || {}).cap ?? 90} \u00b7 Careerjet: ${(src.careerjet || {}).calls_today ?? 0} of ${(src.careerjet || {}).cap ?? 200} \u00b7 ` + (d.maps_on ? `Maps look-ups today: ${d.maps_used_today} of ${d.maps_cap}` : "Maps look-ups are off") }),
    run.running ? el("p", { class: "note", text: run.text || "Working..." }) : null,
    run.error ? el("p", { class: "note bad", text: run.error }) : null,
    !run.running && run.last ? el("p", { class: "note", text: run.last }) : null,
    batchLink,
    el("div", { class: "filters" }, chips),
    el("div", { class: "searchrow" }, el("span", { class: "searchbox" }, el("span", { class: "search-ico", "aria-hidden": "true" }), searchBox)),
    jobsUi.nodes.chips, jobsUi.nodes.bar, jobsUi.nodes.list);
  drawJobsView();
}
jobsUi.f = loadJobFilters();

// ------------------------------------------------------------------------------------------------ e-commerce tab
// The tab keeps the old id "jobs" (tab-jobs, data-tab="jobs"); inside it: Overview | Hiring brands (the old screen, in #ecom-jobs)
// | Amazon sellers. The chosen sub-tab and the Amazon filters are remembered in localStorage.
const ECOM_FINDINGS = { few_images: "Few photos", low_rating: "Low rating", few_reviews: "Few reviews", short_title: "Short title",
  fbm: "Seller-shipped (no Prime)", falling_sales: "Sales falling" };
const ECOM_BAND = { good: "Good fit", too_small: "Too small", too_big: "Too big" };
const ECOM_STATUS = { new: "New", website_needed: "Website needed", no_contact: "No contact found", ready: "Ready", imported: "Imported",
  not_fit: "Not a fit", skipped: "On skip list" };
const ECOM_STATUS_ORDER = ["ready", "new", "website_needed", "no_contact", "imported", "not_fit", "skipped"];
const ECOM_CONTACT = [["", "Any"], ["found", "Contact found"], ["email", "Email"], ["phone", "Phone"], ["none", "None"]];
const OVERVIEW_SOURCES = [["jobs", "Hiring brands"], ["amazon", "Amazon sellers"]];

// Amazon sub-tab extras: open detail rows, their loaded data, typed form values (kept across redraws), panels, upload result
Object.assign(ecomUi, { open: new Set(), detail: {}, edit: new Set(), form: {}, panel: "", add: {}, upFile: null, upResult: null, upBusy: false, progHidden: "" });
const ECOM_SRC = { guess: "guessed from name", maps: "Google Maps", site: "brand's website", manual: "typed by you", user: "typed by you" };
const ECOM_FOUND_VIA = ["LinkedIn", "Instagram", "Facebook", "Website", "Amazon", "Call", "Other"];
const ECOM_OUTCOME = { ready: ["Ready", "good"], phone_only: ["Phone only", "good"], website_needed: ["Website needed", "warn"], no_contact: ["No contact", ""], error: ["Problem", "bad"] };
const ECOM_MAX_UPLOAD = 4.5 * 1024 * 1024;

function ecomFiltersDefault() { return { q: "", band: "", min: "", contact: "", status: "" }; }

// a stored value is used only when it is one the page knows
function loadEcomFilters() {
  const f = ecomFiltersDefault();
  try {
    const d = JSON.parse(localStorage.getItem(ECOM_FILTERS_KEY) || "null");
    if (d && typeof d === "object") {
      if (typeof d.q === "string" && d.q.length <= 200) f.q = d.q;
      if (Object.keys(ECOM_BAND).includes(d.band)) f.band = d.band;
      if (typeof d.min === "string" && /^\d{1,3}$/.test(d.min)) f.min = d.min;
      if (ECOM_CONTACT.some((x) => x[0] === d.contact)) f.contact = d.contact;
      if (Object.keys(ECOM_STATUS).includes(d.status)) f.status = d.status;
    }
  } catch (error) { /* damaged or blocked storage: start with no filters */ }
  return f;
}
function saveEcomFilters() {
  try { localStorage.setItem(ECOM_FILTERS_KEY, JSON.stringify(ecomUi.f)); } catch (error) { /* page works without it */ }
}
function loadEcomSub() {
  try {
    const v = localStorage.getItem(ECOM_SUB_KEY);
    if (ECOM_SUBS.some((x) => x[0] === v)) return v;
  } catch (error) { /* blocked storage */ }
  return "overview";
}
ecomUi.f = loadEcomFilters();
ecomUi.sub = loadEcomSub();

function loadEcom() {
  drawEcomBar();
  for (const [key] of ECOM_SUBS) document.getElementById(`ecom-${key}`).hidden = key !== ecomUi.sub;
  if (ecomUi.sub === "jobs") loadJobs();
  else if (ecomUi.sub === "amazon") loadEcomAmazon();
  else loadEcomOverview();
}

function setEcomSub(key) {
  if (ecomUi.sub === key) return;
  ecomUi.sub = key;
  try { localStorage.setItem(ECOM_SUB_KEY, key); } catch (error) { /* page works without it */ }
  clearTimeout(ecomUi.timer);
  clearTimeout(jobsUi.timer);
  loadEcom();
}

function drawEcomBar() {
  put(document.getElementById("ecom-bar"), el("div", { class: "stagebar ecom-subs", role: "group", "aria-label": "E-commerce sources" },
    ECOM_SUBS.map(([key, label]) => el("button", { type: "button", class: `stagepill${ecomUi.sub === key ? " active" : ""}`, "data-sub": key,
      "aria-pressed": ecomUi.sub === key ? "true" : "false", onclick: () => setEcomSub(key) }, label))));
}

// ---- Overview
async function loadEcomOverview() {
  const root = document.getElementById("ecom-overview");
  if (ecomUi.overviewBusy) return;
  ecomUi.overviewBusy = true;
  try {
    let data;
    try { data = await api("/api/ecom/overview"); }
    catch (error) {
      if (state.tab === "jobs" && ecomUi.sub === "overview") put(root, el("p", { class: "note", text: error.message.includes("unknown endpoint") ? "Restart Reachout to load the E-commerce tab." : error.message }));
      return;
    }
    ecomUi.overview = data;
    if (state.tab === "jobs" && ecomUi.sub === "overview") renderEcomOverview();
  } finally { ecomUi.overviewBusy = false; }
}

function ecomSourceName(key) { return (OVERVIEW_SOURCES.find((x) => x[0] === key) || [])[1] || JOB_SOURCE_LABEL[key] || (key === "amazon" ? "Amazon sellers" : key); }

function renderEcomOverview() {
  const d = ecomUi.overview || {};
  const root = document.getElementById("ecom-overview");
  const src = Object.fromEntries((d.sources || []).map((r) => [r.key, r]));
  const num = (r, k) => Number((r && r[k]) || 0);
  const contact = (r) => num(r, "contact_found") || num(r, "email_found");
  const card = ([key, title]) => {
    const r = src[key] || {};
    const steps = [["Found", num(r, "found")], ["Contact found", contact(r)], ["Imported", num(r, "imported")], ["Sent", num(r, "sent")], ["Replied", num(r, "replied")]];
    const top = Math.max(1, ...steps.map((x) => x[1]));
    return el("div", { class: "card ecom-card" }, el("h3", { text: title }),
      steps.map(([label, n]) => el("div", { class: "funnel-row" }, el("span", { text: label }),
        el("progress", { max: String(top), value: String(n), "aria-label": `${title}: ${label}` }), el("strong", { text: String(n) }))),
      el("div", { class: "actions" }, button(key === "jobs" ? "Open Hiring brands" : "Open Amazon sellers", () => setEcomSub(key === "jobs" ? "jobs" : "amazon"))));
  };
  const rows = d.scorecard || [];
  put(root,
    el("p", { class: "muted", text: "Where e-commerce leads come from and how far they get. Approving, sending and follow-ups stay in Leads, Send and Follow-ups (use the E-commerce switch there)." }),
    el("div", { class: "ecom-cards" }, OVERVIEW_SOURCES.map(card)),
    el("h4", { text: "Scorecard" }),
    el("table", { class: "grid ecom-score" },
      el("tr", {}, ["Source", "Found", "Contact found", "Imported", "Sent", "Replied"].map((h) => el("th", { text: h }))),
      el("tbody", {}, rows.length ? rows.map((r) => el("tr", {}, el("td", { text: ecomSourceName(r.key) }),
        [num(r, "found"), contact(r), num(r, "imported"), num(r, "sent"), num(r, "replied")].map((n) => el("td", { text: String(n) }))))
        : el("tr", {}, el("td", { colspan: "6", class: "muted", text: "No sources yet." })))));
}

// ---- Amazon sellers
function ecomAmazonVisible() { return state.tab === "jobs" && ecomUi.sub === "amazon"; }

function ecomTyping() {
  const root = document.getElementById("ecom-amazon");
  const a = document.activeElement;
  if (a && root.contains(a) && ["TEXTAREA", "INPUT", "SELECT"].includes(a.tagName) && a.type !== "checkbox") return true;
  return ecomUi.skipText !== null || ecomUi.pathTouched;
}

async function loadEcomAmazon(quiet) {
  const root = document.getElementById("ecom-amazon");
  if (ecomUi.busy) return;
  ecomUi.busy = true;
  clearTimeout(ecomUi.timer);
  try {
    let data;
    try { data = await api("/api/ecom"); }
    catch (error) {
      if (ecomAmazonVisible()) put(root, el("p", { class: "note", text: error.message.includes("unknown endpoint") ? "Restart Reachout to load the E-commerce tab." : error.message }));
      return;
    }
    const wasRunning = Boolean(ecomUi.data && ecomUi.data.running && ecomUi.data.running.running);
    const isRunning = Boolean(data.running && data.running.running);
    ecomUi.data = data;
    if (!ecomUi.pathTouched) ecomUi.path = data.latest_file || ecomUi.path;
    if (ecomAmazonVisible()) {
      if (quiet && ecomUi.nodes && wasRunning === isRunning) drawEcomView();  // a progress tick: redraw the live parts only
      else if (!(quiet && ecomTyping())) renderEcomAmazon();
      else if (ecomUi.nodes) drawEcomView();  // typing in a box: refresh the table only
    }
    if (wasRunning && !isRunning) for (const id of ecomUi.open) ecomFetchDetail(id, true);  // a run just ended: open details may have changed
  } finally {
    ecomUi.busy = false;
    const run = ecomUi.data && ecomUi.data.running;
    if (ecomAmazonVisible() && run && run.running) ecomUi.timer = setTimeout(() => loadEcomAmazon(true), 2000);
  }
}

function ecomBase() { return (ecomUi.data && ecomUi.data.candidates) || []; }
function ecomHasContact(c) { return Boolean(c.email || c.phone); }

// does this candidate pass the filter bar? `skip` leaves one dimension out so a chip can show what it WOULD give
function ecomPasses(c, skip) {
  const f = ecomUi.f;
  if (skip !== "band" && f.band && c.fit_band !== f.band) return false;
  if (skip !== "min" && f.min !== "" && !(Number(c.score) >= Number(f.min))) return false;
  if (skip !== "contact" && f.contact) {
    if (f.contact === "found" && !ecomHasContact(c)) return false;
    if (f.contact === "email" && !c.email) return false;
    if (f.contact === "phone" && !c.phone) return false;
    if (f.contact === "none" && ecomHasContact(c)) return false;
  }
  if (skip !== "status" && f.status && c.status !== f.status) return false;
  const q = f.q.trim().toLowerCase();
  if (skip !== "q" && q && ![c.brand, c.sample_title, c.website, c.email, c.phone, c.maps_name].some((x) => x && String(x).toLowerCase().includes(q))) return false;
  return true;
}

function ecomShown() {
  const rows = ecomBase().filter((c) => ecomPasses(c));
  const ids = new Set(rows.map((c) => c.id));
  for (const id of [...ecomUi.sel]) if (!ids.has(id)) ecomUi.sel.delete(id);  // rows that left the screen lose their tick
  return rows;
}

function findingChip(fd) {
  const label = ECOM_FINDINGS[fd.code] || String(fd.code || "").replace(/_/g, " ");
  const v = fd.value;
  return chip(v !== undefined && v !== null && v !== "" ? `${label}: ${v}` : label, "warn");
}

function syncEcomPicks() {
  document.querySelectorAll("#ecom-amazon input.ecompick").forEach((box) => { box.checked = ecomUi.sel.has(Number(box.dataset.id)); });
  if (ecomUi.nodes) ecomBulkBar(ecomUi.nodes.bar, ecomShown());
}

async function ecomAct(path, body, okText) {
  try { const r = await api(path, body || {}); if (okText) toast(typeof okText === "function" ? okText(r) : okText); loadEcomAmazon(); return r; }
  catch (error) { toast(error.message, true); return null; }
}

async function ecomNotFit(c) {
  try {
    const r = await api(`/api/ecom/${c.id}/not_fit`, {});
    if (r.changed === 0 || r.ok === false) { toast(r.message || "Nothing changed", true); loadEcomAmazon(); return; }
    const undo = button("Undo", async () => {
      try { const u = await api(`/api/ecom/${c.id}/not_fit_undo`, {}); toast(u.changed === 0 ? (u.message || "Nothing changed") : "Put back", u.changed === 0); loadEcomAmazon(); }
      catch (error) { toast(error.message, true); }
    });
    toast(`${c.brand || "This brand"} marked as not a fit.`, false, undo);
    loadEcomAmazon();
  } catch (error) { toast(error.message, true); }
}

// acts only on ticked rows that are on screen (recomputed at click time). Import ready with nothing ticked uses the ready rows on screen.
function ecomBulkBar(bar, shown) {
  const chosen = shown.filter((c) => ecomUi.sel.has(c.id));
  const run = (action, label, note, useReady) => {
    let rows = shown.filter((c) => ecomUi.sel.has(c.id));
    if (!rows.length && useReady) rows = shown.filter((c) => c.status === "ready");
    const ids = rows.map((c) => c.id);
    if (!ids.length) { toast(useReady ? "No ready brands on screen" : "Tick some brands first", true); return; }
    if (!confirm(`${label} for ${ids.length} ${ids.length === 1 ? "brand" : "brands"} on screen? ${note}`)) return;
    api("/api/ecom/bulk", { ids, action }).then((r) => {
      toast(r.message || `${r.changed ?? ids.length} changed`);
      ecomUi.sel.clear();
      loadEcomAmazon();
    }).catch((error) => toast(error.message, true));
  };
  const busy = Boolean(ecomUi.data && ecomUi.data.running && ecomUi.data.running.running);
  const mode = ((ecomUi.data && ecomUi.data.progress) || {}).mode;
  const sized = (text, onclick, always, lock) => { const b = button(chosen.length || always ? `${text}${chosen.length ? ` (${chosen.length})` : ""}` : text, onclick); if ((!chosen.length && !always) || (lock && busy)) b.disabled = true; return b; };
  bar.classList.toggle("has-picks", chosen.length > 0);
  put(bar,
    button(`Select all shown (${shown.length})`, () => { shown.forEach((c) => ecomUi.sel.add(c.id)); syncEcomPicks(); }),
    chosen.length ? button("Clear selection", () => { ecomUi.sel.clear(); syncEcomPicks(); }) : null,
    el("span", { class: "muted", text: `${chosen.length} selected` }),
    busy && mode === "ecom_contacts" ? (() => { const b = button("Finding...", () => {}); b.disabled = true; return b; })()
      : sized("Find contacts", () => run("find_contacts", "Look for a website, email and phone", "It can use today's Maps look-ups."), false, true),
    sized("Not a fit", () => run("not_fit", "Mark as not a fit", "They stay out of the list; you can bring them back one by one."), false, true),
    sized("Export", () => ecomExport(), true),
    sized("Import ready", () => run("import", "Import", "Nothing is drafted or sent: review them in Leads.", true), true, true));
}

function ecomRow(c) {
  const band = c.fit_band;
  const open = ecomUi.open.has(c.id);
  const contact = [];
  if (c.website) contact.push(el("div", { class: "small" }, c.website, " ", c.website_source ? chip(ECOM_SRC[c.website_source] || c.website_source) : null));
  if (c.email) contact.push(el("div", { class: "small" }, c.email, c.email_source === "manual" ? [" ", chip(ECOM_SRC.manual)] : null));
  if (c.phone) contact.push(el("div", { class: "small" }, c.phone, c.phone_source === "manual" ? [" ", chip(ECOM_SRC.manual)] : null));
  if (!contact.length) contact.push(el("span", { class: "muted", text: "-" }));
  const toggle = el("button", { type: "button", class: "ecom-toggle", "aria-expanded": open ? "true" : "false",
    "aria-label": `${open ? "Hide" : "Show"} details for ${c.brand || "this brand"}`, onclick: (e) => { e.stopPropagation(); ecomToggle(c.id); } }, open ? "Hide details" : "Details");
  const tr = el("tr", { class: `ecom-brandrow${open ? " is-open" : ""}`, onclick: (e) => { if (!e.target.closest("input,button,a,select,textarea,label")) ecomToggle(c.id); } },
    el("td", {}, el("input", { type: "checkbox", class: "ecompick", "data-id": c.id, "aria-label": `Select ${c.brand}`, checked: ecomUi.sel.has(c.id),
      onchange: (e) => { if (e.target.checked) ecomUi.sel.add(c.id); else ecomUi.sel.delete(c.id); syncEcomPicks(); } })),
    el("td", {}, el("strong", { text: c.brand || "" }),
      /^https?:\/\//.test(c.product_url || "") ? el("div", { class: "small" }, el("a", { href: c.product_url, target: "_blank", rel: "noopener noreferrer", text: c.sample_asin ? `Sample product (${c.sample_asin})` : "Sample product" })) : null,
      c.country ? el("div", { class: "muted small", text: c.country }) : null,
      c.added_by === "manual" ? el("div", {}, chip("Added by hand")) : null,
      el("div", {}, toggle)),
    el("td", { class: "num", text: String(c.score ?? "") }),
    el("td", {}, chip(ECOM_BAND[band] || band || "", band === "good" ? "good" : "")),
    el("td", {}, (c.findings || []).map(findingChip)),
    el("td", {}, contact),
    el("td", {}, chip(ECOM_STATUS[c.status] || c.status, c.status === "ready" ? "good" : (["website_needed", "no_contact"].includes(c.status) ? "warn" : "")),
      c.reason ? el("div", { class: "muted small", text: c.reason }) : null,
      !["not_fit", "imported", "skipped"].includes(c.status) ? el("div", { class: "actions" }, button("Not a fit", () => ecomNotFit(c))) : null));
  return open ? [tr, ecomDetailRow(c)] : [tr];
}

// the chips, the bulk bar and the table: redrawn alone, so the search box keeps its focus
function drawEcomView(force) {
  const n = ecomUi.nodes;
  const d = ecomUi.data;
  if (!n || !d) return;
  drawEcomStatus();
  drawEcomProgress();
  // someone is typing in an open detail row: leave the table alone so the box keeps its focus
  const a = document.activeElement;
  if (!force && a && a.closest && a.closest("#ecom-amazon .ecom-detail") && ["INPUT", "TEXTAREA", "SELECT"].includes(a.tagName)) { ecomBulkBar(n.bar, ecomShown()); return; }
  const f = ecomUi.f;
  const base = ecomBase();
  const count = (skip, test) => base.filter((c) => ecomPasses(c, skip) && test(c)).length;
  const chipBtn = (text, on, onclick) => el("button", { type: "button", class: on ? "active" : "", "aria-pressed": on ? "true" : "false", onclick }, text);
  const set = (patch) => { Object.assign(ecomUi.f, patch); saveEcomFilters(); drawEcomView(); };
  const rowsOf = (label, ...kids) => el("div", { class: "filters" }, el("span", { class: "muted", text: label }), kids.flat());
  const hasStatus = (k) => base.some((c) => c.status === k) || f.status === k;
  put(n.chips,
    rowsOf("Fit: ", chipBtn(`Any (${count("band", () => true)})`, !f.band, () => set({ band: "" })),
      Object.entries(ECOM_BAND).map(([k, t]) => chipBtn(`${t} (${count("band", (c) => c.fit_band === k)})`, f.band === k, () => set({ band: k })))),
    rowsOf("Contact: ", ECOM_CONTACT.map(([k, t]) => chipBtn(`${t} (${count("contact", (c) => (k === "" ? true : k === "found" ? ecomHasContact(c) : k === "none" ? !ecomHasContact(c) : Boolean(c[k])))})`, f.contact === k, () => set({ contact: k })))),
    rowsOf("Status: ", chipBtn(`Any (${count("status", () => true)})`, !f.status, () => set({ status: "" })),
      ECOM_STATUS_ORDER.filter(hasStatus).map((k) => chipBtn(`${ECOM_STATUS[k]} (${count("status", (c) => c.status === k)})`, f.status === k, () => set({ status: k })))));
  const shown = ecomShown();
  ecomBulkBar(n.bar, shown);
  put(n.list, shown.length ? el("div", { class: "ecom-wrap" }, el("table", { class: "grid ecom-table" },
    el("tr", {}, ["", "Brand", "Score", "Fit", "Problems found", "Website / email / phone", "Status"].map((h) => el("th", { text: h }))), shown.flatMap(ecomRow)))
    : el("p", { class: "empty", text: base.length ? "No brands match these filters." : "No brands here yet. Score a file first, or add a brand by hand." }));
}

function renderEcomAmazon() {
  const d = ecomUi.data;
  const root = document.getElementById("ecom-amazon");
  if (!d) return;
  const run = d.running || {};
  const pathBox = el("input", { type: "text", class: "grow", placeholder: "Path of the Helium 10 Black Box export (.xlsx or .csv)", "aria-label": "Amazon seller file", value: ecomUi.path,
    oninput: (e) => { ecomUi.path = e.target.value; ecomUi.pathTouched = true; } });
  const score = button(run.running ? "Scoring..." : "Score this file", async () => {
    const path = pathBox.value.trim();
    if (!path) { toast("Type or paste the file path first", true); return; }
    ecomUi.pathTouched = false;
    ecomUi.path = path;
    const r = await ecomAct("/api/ecom/run", { path }, "Scoring started - it can take a minute");
    if (r) ecomUi.sel.clear();
  }, "primary");
  score.disabled = Boolean(run.running);
  const searchBox = el("input", { type: "search", class: "search", placeholder: "Search brand, product, website, email, phone", "aria-label": "Search Amazon sellers", value: ecomUi.f.q,
    oninput: (e) => { ecomUi.f.q = e.target.value; saveEcomFilters(); drawEcomView(); },
    onkeydown: (e) => { if (e.key === "Escape" && ecomUi.f.q) { e.target.value = ""; ecomUi.f.q = ""; saveEcomFilters(); drawEcomView(); } } });
  const minBox = el("input", { type: "number", min: "0", max: "100", class: "ecom-min", placeholder: "0", "aria-label": "Minimum score", value: ecomUi.f.min,
    oninput: (e) => { const v = e.target.value.trim(); ecomUi.f.min = /^\d{1,3}$/.test(v) ? v : ""; saveEcomFilters(); drawEcomView(); } });
  ecomUi.nodes = { chips: el("div", { class: "jobs-chips" }), bar: el("div", { class: "bulkbar" }), list: el("div", { class: "jobs-list" }),
    status: el("div", { class: "ecom-status" }), progress: el("div", { class: "ecom-progress-slot" }) };
  const tools = ecomToolbar();
  const skipBox = el("textarea", { rows: "3", class: "grow", "aria-label": "Brands to skip", placeholder: "One brand per line, or separated by commas",
    oninput: (e) => { ecomUi.skipText = e.target.value; } });
  skipBox.value = ecomUi.skipText !== null ? ecomUi.skipText : (d.skip_list || []).join("\n");
  const saveSkip = button("Save skip list", async () => {
    const brands = skipBox.value.split(/[\n,]/).map((x) => x.trim()).filter(Boolean);
    const r = await ecomAct("/api/ecom/skip_list", { brands }, (x) => x.message || "Skip list saved");
    if (r) ecomUi.skipText = null;
  });
  put(root,
    el("p", { text: "Scores Amazon sellers from a Helium 10 Black Box export: few photos, low rating, short title and similar problems become the free listing audit you offer. Nothing runs until you press Score this file; you approve every draft." }),
    el("div", { class: "toolbar" }, pathBox, score),
    d.latest_file && ecomUi.path !== d.latest_file ? el("p", { class: "muted small" }, "Newest export in Downloads: ", el("span", { text: d.latest_file }), " ",
      button("Use it", () => { ecomUi.path = d.latest_file; ecomUi.pathTouched = false; renderEcomAmazon(); })) : null,
    tools.bar, tools.add, tools.upload,
    ecomUi.nodes.status, ecomUi.nodes.progress,
    el("details", { class: "scorecard" }, el("summary", { text: `Skip list (${(d.skip_list || []).length})` }),
      el("p", { class: "muted", text: "Brands you never want to contact (clients, rivals). They are marked as skipped when a file is scored." }),
      el("div", { class: "toolbar" }, skipBox), el("div", { class: "toolbar" }, saveSkip)),
    el("div", { class: "searchrow" }, el("span", { class: "searchbox" }, el("span", { class: "search-ico", "aria-hidden": "true" }), searchBox),
      el("label", { class: "sortlabel" }, el("span", { class: "muted", text: "Score at least " }), minBox)),
    ecomUi.nodes.chips, ecomUi.nodes.bar, ecomUi.nodes.list);
  drawEcomView();
}

// ---- Amazon sellers: status lines, progress box, brand detail, add / upload / export
function drawEcomStatus() {
  const d = ecomUi.data;
  const n = ecomUi.nodes;
  if (!d || !n || !n.status) return;
  const run = d.running || {};
  const total = Object.values(d.counts || {}).reduce((a, b) => a + (Number(b) || 0), 0);
  put(n.status,
    el("p", { class: "muted", text: (d.maps_on ? `Maps look-ups today: ${d.maps_used_today ?? 0} of ${d.maps_cap ?? 0}` : "Maps look-ups are off") + (total ? ` · ${total} brands scored` : "") }),
    run.running ? el("p", { class: "note", text: run.text || "Working..." }) : null,
    run.error ? el("p", { class: "note bad", text: run.error }) : null,
    !run.running && run.last ? el("p", { class: "note", text: run.last }) : null);
}

function ecomEta(sec) {
  if (sec === null || sec === undefined || !isFinite(sec)) return "";
  if (sec < 45) return "less than a minute left";
  const m = Math.round(sec / 60);
  if (m < 90) return `about ${m} min left`;
  return `about ${Math.floor(m / 60)} h ${m % 60} min left`;
}

function ecomImportIds(ids) {
  if (!ids.length) { toast("No ready brands to import", true); return; }
  if (!confirm(`Import ${ids.length} ready ${ids.length === 1 ? "brand" : "brands"}? Nothing is drafted or sent: review them in Leads.`)) return;
  api("/api/ecom/bulk", { ids, action: "import" }).then((r) => {
    toast(r.message || `${r.changed ?? ids.length} changed`);
    ecomUi.sel.clear();
    loadEcomAmazon();
  }).catch((error) => toast(error.message, true));
}

function drawEcomProgress() {
  const d = ecomUi.data;
  const n = ecomUi.nodes;
  if (!d || !n || !n.progress) return;
  const p = d.progress;
  const running = Boolean(d.running && d.running.running);
  if (!p || (!running && ecomUi.progHidden && ecomUi.progHidden === p.started_at)) { put(n.progress); return; }
  const done = Number(p.done) || 0;
  const total = Number(p.total) || 0;
  const pct = total ? Math.min(100, (done / total) * 100) : 0;
  const isContacts = p.mode !== "ecom_score";
  const title = running ? (isContacts ? "Finding contacts" : "Scoring the file") : (isContacts ? "Finished looking for contacts" : "Finished scoring");
  const t = p.tally || {};
  const tally = isContacts ? el("div", { class: "ecom-tally" },
    chip(`${t.ready || 0} ready`, "good"), chip(`${t.phone_only || 0} phone only`, "good"),
    chip(`${t.website_needed || 0} website needed`, "warn"), chip(`${t.no_contact || 0} no contact`)) : null;
  const stop = button(p.stopping ? "Stopping..." : "Stop", () => ecomAct("/api/jobs/stop", {}, "Stopping..."));
  stop.disabled = Boolean(p.stopping);
  const recent = (p.recent || []).slice(0, 30);
  const readyN = Number((d.counts || {}).ready ?? t.ready ?? 0);
  put(n.progress, el("div", { class: "card ecom-progress" },
    el("div", { class: "ecom-progress-head" }, el("h3", { text: title }),
      running ? stop : el("span", { class: "actions" },
        isContacts ? button(`Import ready (${readyN})`, () => ecomImportIds(ecomBase().filter((c) => c.status === "ready").map((c) => c.id)), "good") : null,
        button("Hide", () => { ecomUi.progHidden = p.started_at || ""; drawEcomProgress(); }))),
    meterNode(pct, "ecom-meter"),
    el("p", { class: "ecom-progress-line" },
      el("strong", { text: running && p.brand ? `Brand ${Math.min(done + 1, total)} of ${total} - ${p.brand}` : `${done} of ${total} done` }),
      running && ecomEta(p.eta_seconds) ? el("span", { class: "muted", text: ` · ${ecomEta(p.eta_seconds)}` }) : null),
    running && p.step ? el("p", { class: "muted ecom-step", text: p.step }) : null,
    tally,
    recent.length ? el("ul", { class: "ecom-recent", "aria-label": "Brands finished so far" }, recent.map((r) => {
      const o = ECOM_OUTCOME[r.outcome] || [r.outcome || "", ""];
      return el("li", {}, chip(o[0], o[1]), " ", el("strong", { text: r.brand || "" }), r.detail ? el("span", { class: "muted small", text: ` ${r.detail}` }) : null);
    })) : null));
}

function ecomToggle(id) {
  if (ecomUi.open.has(id)) { ecomUi.open.delete(id); drawEcomView(true); return; }
  ecomUi.open.add(id);
  drawEcomView(true);
  ecomFetchDetail(id);
}

async function ecomFetchDetail(id, keepOld) {
  const old = ecomUi.detail[id];
  if (!(keepOld && old && old.data)) ecomUi.detail[id] = { loading: true };
  if (!keepOld) drawEcomView(true);
  try { ecomUi.detail[id] = { data: await api(`/api/ecom/${id}`) }; }
  catch (error) { ecomUi.detail[id] = { error: error.message }; }
  if (ecomAmazonVisible()) drawEcomView(!keepOld);
}

function ecomNum(v) { return v === null || v === undefined || v === "" ? "-" : (typeof v === "number" ? v.toLocaleString() : String(v)); }

function ecomDetailRow(c) {
  const st = ecomUi.detail[c.id];
  const inner = el("div", { class: "ecom-detail-in" });
  if (!st || st.loading) put(inner, el("p", { class: "muted", text: "Loading..." }));
  else if (st.error) put(inner, el("p", { class: "note bad", text: st.error }), button("Try again", () => ecomFetchDetail(c.id)));
  else put(inner, el("div", { class: "ecom-dtop" }, ecomContactBlock(c, st.data), ecomReachoutBlock(st.data)), ecomProductsBlock(st.data), ecomLogBlock(st.data));
  return el("tr", { class: "ecom-detail" }, el("td", { colspan: "7" }, inner));
}

function ecomContactBlock(c, d) {
  const ct = d.contact || {};
  const line = (label, f) => el("div", { class: "ecom-kv" }, el("span", { class: "label", text: label }),
    f && f.value ? el("span", {}, f.value, " ", f.source_text ? chip(f.source_text) : null) : el("span", { class: "muted", text: "Not found yet" }));
  const plain = (label, v) => el("div", { class: "ecom-kv" }, el("span", { class: "label", text: label }), v ? el("span", { text: v }) : el("span", { class: "muted", text: "-" }));
  const box = el("div", { class: "ecom-block" }, el("h4", { text: "Contact" }),
    line("Website", ct.website), line("Email", ct.email), line("Phone / WhatsApp", ct.phone),
    plain("Contact person", ct.contact_name), plain("Found via", ct.found_via), plain("Note", ct.note));
  const editing = ecomUi.edit.has(c.id);
  const toggle = button(editing ? "Close" : "Edit contact", () => {
    if (editing) ecomUi.edit.delete(c.id);
    else {
      ecomUi.edit.add(c.id);
      ecomUi.form[c.id] = { email: (ct.email || {}).value || "", phone: (ct.phone || {}).value || "", website: (ct.website || {}).value || "",
        contact_name: ct.contact_name || "", found_via: ct.found_via || "", note: ct.note || "" };
    }
    drawEcomView(true);
  });
  toggle.setAttribute("aria-expanded", editing ? "true" : "false");
  box.append(el("div", { class: "actions" }, toggle));
  if (editing) box.append(ecomContactForm(c));
  return box;
}

function ecomField(label, key, store, opts) {
  const o = opts || {};
  const input = o.select
    ? el("select", { onchange: (e) => { store[key] = e.target.value; } }, [el("option", { value: "", text: "-" }), ...o.select.map((x) => el("option", { value: x, text: x }))])
    : el("input", { type: o.type || "text", placeholder: o.ph || "", oninput: (e) => { store[key] = e.target.value; }, step: o.type === "number" ? "any" : null });
  input.value = store[key] || "";
  return el("label", { class: "ecom-field" }, el("span", { text: label }), input);
}

function ecomContactForm(c) {
  const f = ecomUi.form[c.id] || (ecomUi.form[c.id] = {});
  const save = button("Save", async () => {
    save.disabled = true;
    try {
      const body = {};
      for (const k of ["email", "phone", "website", "contact_name", "found_via", "note"]) body[k] = (f[k] || "").trim();
      const r = await api(`/api/ecom/${c.id}/contact`, body);
      toast(r.message || "Saved");
      ecomUi.edit.delete(c.id);
      delete ecomUi.form[c.id];
      await ecomFetchDetail(c.id, true);
      loadEcomAmazon();
    } catch (error) { toast(error.message, true); save.disabled = false; }
  }, "primary");
  return el("div", { class: "ecom-form" },
    ecomField("Email", "email", f, { type: "email", ph: "name@brand.com" }),
    ecomField("Phone / WhatsApp", "phone", f, { ph: "+91 98765 43210" }),
    ecomField("Website", "website", f, { ph: "brand.com" }),
    ecomField("Contact person", "contact_name", f),
    ecomField("Found via", "found_via", f, { select: ECOM_FOUND_VIA }),
    ecomField("Note", "note", f),
    el("p", { class: "muted small", text: "A blank box clears that detail. An email or phone makes the brand ready to import." }),
    el("div", { class: "actions" }, save));
}

function ecomReachoutBlock(d) {
  const r = d.reachout || {};
  const lead = d.lead;
  const lm = lead && lead.last_message;
  return el("div", { class: "ecom-block" }, el("h4", { text: "Reachout" }),
    el("p", {}, el("strong", { text: r.method_text || "No contact yet" })),
    (r.reason_lines || []).length ? el("ul", { class: "ecom-reasons" }, r.reason_lines.map((t) => el("li", { text: t }))) : el("p", { class: "muted", text: "No problems listed." }),
    r.offer ? el("p", {}, el("span", { class: "label", text: "Offer: " }), r.offer) : null,
    lead ? el("p", {}, el("span", { class: "label", text: "In Leads: " }), chip(String(lead.stage || "").replace(/_/g, " ")),
      lm ? el("span", { class: "muted small", text: ` Last message: ${[lm.kind, lm.channel, lm.status].filter(Boolean).join(", ")}${lm.at ? ` (${when(lm.at)})` : ""}` }) : el("span", { class: "muted small", text: " No message yet" }))
      : el("p", { class: "muted", text: "Not imported into Leads yet." }));
}

function ecomProductsBlock(d) {
  const ps = d.products || [];
  const head = ["Product", "Revenue / month", "Price", "Rating", "Reviews", "Photos", "Shipping", "Sales, 90 days", "Problems"];
  const trend = (v) => (v === null || v === undefined || v === "" ? "-" : `${Number(v) > 0 ? "+" : ""}${v}%`);
  return el("div", { class: "ecom-block" }, el("h4", { text: `Products${ps.length ? ` (${ps.length})` : ""}` }),
    ps.length ? el("div", { class: "ecom-wrap" }, el("table", { class: "grid ecom-products" },
      el("tr", {}, head.map((h) => el("th", { text: h }))),
      ps.map((p) => el("tr", {},
        el("td", {}, /^https?:\/\//.test(p.url || "") ? el("a", { href: p.url, target: "_blank", rel: "noopener noreferrer", text: p.title || p.asin || "Product" }) : el("span", { text: p.title || p.asin || "Product" }),
          p.asin ? el("div", { class: "muted small", text: p.asin }) : null),
        el("td", { class: "num", text: ecomNum(p.revenue) }), el("td", { class: "num", text: ecomNum(p.price) }), el("td", { class: "num", text: ecomNum(p.rating) }),
        el("td", { class: "num", text: ecomNum(p.reviews) }), el("td", { class: "num", text: ecomNum(p.images) }), el("td", { text: p.fulfillment || "-" }),
        el("td", { class: "num", text: trend(p.trend) }), el("td", {}, (p.findings || []).map(findingChip))))))
      : el("p", { class: "muted", text: "No product list - score the Helium 10 file again to see all products." }));
}

function ecomLogBlock(d) {
  const log = d.log || [];
  return el("details", { class: "ecom-block ecom-log" }, el("summary", { text: `What was checked (${log.length})` }),
    log.length ? el("ul", { class: "ecom-loglist" }, log.map((l) => el("li", {}, el("span", { class: "muted small", text: `${when(l.at)} ` }), l.text)))
      : el("p", { class: "muted", text: "Nothing checked yet." }));
}

// ---- toolbar, add a brand, upload a sheet, export
async function ecomExport() {
  const shown = ecomShown();
  const ticked = shown.filter((c) => ecomUi.sel.has(c.id));
  const ids = (ticked.length ? ticked : shown).map((c) => c.id).slice(0, 2000);
  if (!ids.length) { toast("No brands to export", true); return; }
  try { const r = await api("/api/ecom/export", { ids }); toast(`Saved to ${r.path}`); }
  catch (error) { toast(error.message, true); }
}

async function ecomTemplate() {
  try { const r = await api("/api/ecom/template", {}); toast(`Saved to ${r.path}`); }
  catch (error) { toast(error.message, true); }
}

function ecomSetPanel(name) {
  ecomUi.panel = ecomUi.panel === name ? "" : name;
  const n = ecomUi.nodes;
  if (!n || !n.addPanel) return;
  n.addPanel.classList.toggle("open", ecomUi.panel === "add");
  n.upPanel.classList.toggle("open", ecomUi.panel === "upload");
  n.addBtn.setAttribute("aria-expanded", ecomUi.panel === "add" ? "true" : "false");
  n.upBtn.setAttribute("aria-expanded", ecomUi.panel === "upload" ? "true" : "false");
}

function ecomToolbar() {
  const n = ecomUi.nodes;
  n.addBtn = button("Add a brand", () => ecomSetPanel("add"));
  n.upBtn = button("Upload a filled sheet", () => ecomSetPanel("upload"));
  n.addBtn.setAttribute("aria-expanded", ecomUi.panel === "add" ? "true" : "false");
  n.upBtn.setAttribute("aria-expanded", ecomUi.panel === "upload" ? "true" : "false");
  n.addBtn.setAttribute("aria-controls", "ecom-add-panel");
  n.upBtn.setAttribute("aria-controls", "ecom-upload-panel");
  n.addPanel = el("div", { class: `filter-panel ecom-panel${ecomUi.panel === "add" ? " open" : ""}`, id: "ecom-add-panel" }, el("div", { class: "fp-inner" }, ecomAddForm()));
  n.upPanel = el("div", { class: `filter-panel ecom-panel${ecomUi.panel === "upload" ? " open" : ""}`, id: "ecom-upload-panel" }, el("div", { class: "fp-inner" }, ecomUploadForm()));
  const bar = el("div", { class: "toolbar ecom-tools" }, button("Export to Excel", () => ecomExport()), n.addBtn, n.upBtn, button("Get blank template", () => ecomTemplate()));
  return { bar, add: n.addPanel, upload: n.upPanel };
}

function ecomAddForm() {
  const f = ecomUi.add;
  const num = { type: "number" };
  const submit = button("Add this brand", async () => {
    const body = {};
    const numeric = ["images", "rating", "reviews", "trend", "monthly_revenue"];
    for (const [k, v] of Object.entries(f)) {
      const t = String(v || "").trim();
      if (!t) continue;
      if (numeric.includes(k)) {
        const x = Number(t);
        if (!isFinite(x)) { toast(`"${t}" is not a number`, true); return; }
        body[k] = x;
      } else body[k] = t;
    }
    if (!body.brand) { toast("Type the brand name first", true); return; }
    submit.disabled = true;
    try {
      const r = await api("/api/ecom/add", body);
      toast(r.message || "Brand added");
      ecomUi.add = {};
      ecomUi.panel = "";
      loadEcomAmazon();
    } catch (error) { toast(error.message, true); }
    submit.disabled = false;
  }, "primary");
  return el("div", { class: "ecom-addform" },
    el("h3", { text: "Add a brand by hand" }),
    el("p", { class: "muted", text: "The free-audit message needs at least one problem, for example fewer than 6 photos, a rating under 4, a short title, seller-shipped (FBM) or falling sales. Fill in what you know." }),
    el("div", { class: "ecom-form" },
      ecomField("Brand", "brand", f), ecomField("Amazon link", "amazon_url", f, { ph: "https://www.amazon.in/dp/..." }), ecomField("ASIN", "asin", f),
      ecomField("Product title", "title", f), ecomField("Photos", "images", f, num), ecomField("Rating", "rating", f, num),
      ecomField("Reviews", "reviews", f, num), ecomField("FBA or FBM", "fulfillment", f, { select: ["FBA", "FBM"] }),
      ecomField("Sales trend, 90 days (%)", "trend", f, { type: "number", ph: "-30" }), ecomField("Monthly revenue", "monthly_revenue", f, num),
      ecomField("Country", "country", f, { ph: "IN" })),
    el("h4", { text: "Contact, if you have it" }),
    el("div", { class: "ecom-form" },
      ecomField("Email", "email", f, { type: "email" }), ecomField("Phone / WhatsApp", "phone", f), ecomField("Website", "website", f),
      ecomField("Contact person", "contact_name", f), ecomField("Found via", "found_via", f, { select: ECOM_FOUND_VIA }), ecomField("Note", "note", f)),
    el("div", { class: "actions" }, submit, button("Close", () => ecomSetPanel("add"))));
}

function ecomReadB64(file) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onerror = () => reject(new Error("Could not read that file"));
    fr.onload = () => {
      const bytes = new Uint8Array(fr.result);
      const parts = [];
      for (let i = 0; i < bytes.length; i += 0x8000) parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000)));
      resolve(btoa(parts.join("")));
    };
    fr.readAsArrayBuffer(file);
  });
}

function ecomUploadForm() {
  const resultBox = el("div", { class: "ecom-upresult", "aria-live": "polite" });
  const draw = () => {
    const r = ecomUi.upResult;
    put(resultBox, r ? el("div", {},
      el("p", { class: "note", text: r.text || `${r.updated || 0} updated, ${r.added || 0} added` }),
      el("p", {}, chip(`${r.updated || 0} updated`, "good"), " ", chip(`${r.added || 0} added`, "good"), " ", chip(`${(r.refused || []).length} refused`, (r.refused || []).length ? "warn" : "")),
      (r.refused || []).length ? el("div", { class: "ecom-wrap" }, el("table", { class: "grid" },
        el("tr", {}, ["Row", "Brand", "Why it was refused"].map((h) => el("th", { text: h }))),
        r.refused.map((x) => el("tr", {}, el("td", { class: "num", text: String(x.row ?? "") }), el("td", { text: x.brand || "" }), el("td", { text: x.reason || "" }))))) : null) : null);
  };
  const name = el("span", { class: "muted small", text: ecomUi.upFile ? `Chosen: ${ecomUi.upFile.name}` : "" });
  const file = el("input", { type: "file", accept: ".xlsx,.csv", "aria-label": "Filled sheet (.xlsx or .csv)",
    onchange: (e) => {
      const f = e.target.files && e.target.files[0];
      if (f && f.size > ECOM_MAX_UPLOAD) { toast("That file is too big (over 4.5 MB). Split it into smaller sheets.", true); e.target.value = ""; ecomUi.upFile = null; name.textContent = ""; return; }
      ecomUi.upFile = f || null;
      name.textContent = f ? `Chosen: ${f.name}` : "";
    } });
  const send = button("Send the sheet", async () => {
    const f = ecomUi.upFile;
    if (!f) { toast("Choose a file first", true); return; }
    if (f.size > ECOM_MAX_UPLOAD) { toast("That file is too big (over 4.5 MB). Split it into smaller sheets.", true); return; }
    send.disabled = true;
    send.textContent = "Sending...";
    try {
      const r = await api("/api/ecom/upload", { name: f.name, data_b64: await ecomReadB64(f) });
      ecomUi.upResult = r;
      ecomUi.upFile = null;
      file.value = "";
      name.textContent = "";
      toast(r.text || `${r.updated || 0} updated, ${r.added || 0} added`);
      draw();
      loadEcomAmazon(true);
    } catch (error) { toast(error.message, true); }
    send.disabled = false;
    send.textContent = "Send the sheet";
  }, "primary");
  draw();
  return el("div", { class: "ecom-upform" },
    el("h3", { text: "Upload a filled sheet" }),
    el("p", { class: "muted", text: "Fill in the blank template (use Get blank template), then send it here. Brands already in the list get the new details; new brands are added. Rows that cannot be used are listed below with the reason." }),
    el("div", { class: "actions" }, file, send, name), resultBox);
}
