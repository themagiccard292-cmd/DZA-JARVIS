"use strict";
/* JARVIS desktop UI. All dynamic text goes through textContent (never innerHTML): audit lines and task
   results can contain text that came from Alexa or Server Manager, so it must never be parsed as HTML. */

// ---------------------------------------------------------------- helpers
const $ = (id) => document.getElementById(id);
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k != null && k !== false) el.append(k.nodeType ? k : document.createTextNode(String(k)));
  return el;
}
const clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); return el; };
const taskBadge = (t) => t.status === "running" && t.action.startsWith("server.") ? badge("waiting for Server Manager", "pending") : badge(t.status);
const badge = (text, cls) => h("span", { class: `badge ${cls || text}` }, String(text).replaceAll("_", " "));
const fmtTime = (ts) => ts ? new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "—";
const ago = (ts) => { if (!ts) return "never"; const s = Math.max(0, Date.now() / 1000 - ts); return s < 90 ? `${Math.round(s)}s ago` : s < 5400 ? `${Math.round(s / 60)}m ago` : s < 172800 ? `${Math.round(s / 3600)}h ago` : `${Math.round(s / 86400)}d ago`; };
const bytes = (n) => n >= 2 ** 40 ? (n / 2 ** 40).toFixed(1) + " TB" : n >= 2 ** 30 ? (n / 2 ** 30).toFixed(1) + " GB" : n >= 2 ** 20 ? (n / 2 ** 20).toFixed(0) + " MB" : (n / 1024).toFixed(0) + " KB";
const rate = (n) => (n >= 2 ** 20 ? (n / 2 ** 20).toFixed(1) + " MB/s" : (n / 1024).toFixed(0) + " KB/s");
const maybeJson = (v) => { if (typeof v !== "string") return v; try { return JSON.parse(v); } catch { return v; } };
const short = (v, n = 90) => { const s = typeof v === "string" ? v : JSON.stringify(v); return s && s.length > n ? s.slice(0, n - 1) + "…" : s || ""; };
function toast(msg, kind) {
  const t = h("div", { class: `toast ${kind || ""}` }, msg);
  $("toasts").append(t);
  while ($("toasts").children.length > 4) $("toasts").firstChild.remove();
  setTimeout(() => t.remove(), kind === "bad" ? 7000 : 3500);
}
function table(cols, rows, empty) {
  if (!rows.length) return h("p", { class: "empty" }, empty || "Nothing yet.");
  return h("table", {}, h("thead", {}, h("tr", {}, cols.map((c) => h("th", {}, c.label)))),
    h("tbody", {}, rows.map((r) => h("tr", {}, cols.map((c) => h("td", { class: c.wrap ? "wrap" : "" }, c.cell(r)))))));
}

// ---------------------------------------------------------------- api
let TOKEN = null;
function loadToken() {
  const m = /[#&]token=([^&]+)/.exec(location.hash);
  if (m) { sessionStorage.setItem("jarvis-token", decodeURIComponent(m[1])); history.replaceState(null, "", location.pathname); }
  TOKEN = sessionStorage.getItem("jarvis-token");
}
async function api(path, method = "GET", body) {
  const r = await fetch(path, {
    method, headers: { Authorization: `Bearer ${TOKEN}`, ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (r.status === 401) { showLogin("That token was not accepted."); throw new Error("unauthorised"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : `HTTP ${r.status}`);
  return data;
}
const act = (fn, ok) => async (...a) => { try { const r = await fn(...a); if (ok) toast(typeof ok === "function" ? ok(r) : ok, "ok"); return r; } catch (e) { if (e.message !== "unauthorised") toast(e.message, "bad"); } };

// ---------------------------------------------------------------- state
const S = { state: null, stats: null, view: "console", actions: [], conn: false };

function showLogin(err) {
  $("app").hidden = true; $("login").hidden = false; $("login-err").textContent = err || "";
  sessionStorage.removeItem("jarvis-token");
}
$("login-form").addEventListener("submit", (e) => { e.preventDefault(); TOKEN = $("login-token").value.trim(); sessionStorage.setItem("jarvis-token", TOKEN); boot(); });

// ---------------------------------------------------------------- top bar, banners
function chip(label, cls, title) { return h("span", { class: `chip ${cls}`, title: title || "" }, h("i"), label); }
function renderChrome() {
  const s = S.state; if (!s) return;
  $("ver").textContent = `v${s.version}`;
  const chips = clear($("chips"));
  chips.append(chip("Rules brain", "ok", "Built-in command parser (offline)"));
  chips.append(s.brain.codex ? chip("ChatGPT via Codex", "ok", s.brain.codex_detail) : chip("ChatGPT not signed in", "warn", s.brain.codex_detail));
  chips.append(s.voice.stt_available ? chip("Hearing", "ok", s.voice.stt) : chip("No speech recognizer", "warn", s.voice.stt));
  const b = s.bridge.state;
  chips.append(chip(b === "online" ? "Server Manager online" : b === "offline" ? "Server Manager offline" : "Server Manager not linked", b === "online" ? "ok" : b === "offline" ? "bad" : "warn", s.bridge.detail));
  chips.append(s.alexa.skill_configured ? chip("Alexa configured", "ok") : chip("Alexa not set up", "warn", "Add your skill ID in Settings"));
  const e = s.estop.engaged;
  const btn = $("estop"); btn.classList.toggle("engaged", e); btn.textContent = e ? "STOPPED" : "Emergency stop"; btn.disabled = e;
  $("estop-banner").hidden = !e; $("estop-reason").textContent = e && s.estop.reason ? `Reason: ${s.estop.reason}.` : "";
  const nt = (s.tasks.pending || 0) + (s.tasks.running || 0) + (s.tasks.awaiting_approval || 0);
  $("n-tasks").textContent = nt || "";
  $("n-bridge").textContent = "";
  renderApprovals();
  renderActive();
  renderVoiceHint();
}
function renderApprovals() {
  const box = clear($("approvals")); const list = S.state ? S.state.approvals : [];
  box.hidden = !list.length;
  for (const a of list) {
    const left = Math.max(0, Math.round(a.expires - Date.now() / 1000));
    box.append(h("div", { class: "appr" },
      h("div", { class: "what" }, h("strong", {}, `Task #${a.task} needs your approval: `), a.summary || a.action,
        h("div", { class: "hint" }, `${a.action} ${short(a.params, 140)} · asked by ${a.origin} · ${a.risk} · expires in ${left}s`)),
      a.code ? h("div", { title: "Say this code to JARVIS on Alexa to approve by voice" }, h("div", { class: "hint" }, "Spoken code"), h("div", { class: "code" }, a.code)) : null,
      h("div", { class: "acts" },
        h("button", { class: "btn primary", onclick: act(() => api(`/api/tasks/${a.task}/approve`, "POST"), `Approved #${a.task}`) }, "Approve"),
        h("button", { class: "btn danger", onclick: act(() => api(`/api/tasks/${a.task}/deny`, "POST"), `Denied #${a.task}`) }, "Deny")),
      a.desktop_only ? h("span", { class: "hint" }, "Destructive: only approvable here.") : null));
  }
}
$("estop").addEventListener("click", act(() => api("/api/estop", "POST"), "Emergency stop engaged"));
$("estop-reset").addEventListener("click", act(() => api("/api/estop/reset", "POST"), "Emergency stop reset"));

// ---------------------------------------------------------------- navigation
function show(view) {
  S.view = view;
  document.querySelectorAll(".rail button").forEach((b) => b.classList.toggle("on", b.dataset.view === view));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("on", v.id === `v-${view}`));
  refreshView();
}
$("rail").addEventListener("click", (e) => { const b = e.target.closest("button[data-view]"); if (b) show(b.dataset.view); });
let refreshTimer = null;
function refreshSoon() { clearTimeout(refreshTimer); refreshTimer = setTimeout(refreshView, 250); }
const VIEWS = { tasks: loadTasks, computers: loadComputers, servers: loadServers, automations: loadAutomations, logs: loadLogs, settings: loadSettings, console: loadActive };
function refreshView() { const f = VIEWS[S.view]; if (f) f().catch((e) => e.message !== "unauthorised" && toast(e.message, "bad")); }

// ---------------------------------------------------------------- console
function addMsg(who, text, meta) {
  const log = $("convo");
  const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 40;
  log.append(h("div", { class: `msg ${who}` }, text, meta ? h("small", {}, meta) : null));
  if (stick) log.scrollTop = log.scrollHeight;
}
async function loadConversation() {
  const turns = await api("/api/conversation?limit=40");
  clear($("convo"));
  if (!turns.length) addMsg("sys", "Ask JARVIS to check the system, open an app, or send a request to Server Manager.");
  for (const t of turns) addMsg(t.role === "user" ? "you" : "jarvis", t.text, `${t.channel} · ${fmtTime(t.ts)}`);
  $("convo").scrollTop = $("convo").scrollHeight;
}
$("compose").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("cmd").value.trim(); if (!text) return;
  $("cmd").value = "";
  addMsg("you", text, "desktop");
  try {
    const r = await api("/api/command", "POST", { text });
    const nums = r.tasks.map((t) => `#${t.num} ${t.status.replaceAll("_", " ")}`).join(", ");
    addMsg("jarvis", r.reply, [r.source === "codex" ? "ChatGPT plan" : "", nums].filter(Boolean).join(" · ") || null);
  } catch (err) { if (err.message !== "unauthorised") addMsg("sys", `Couldn't send that: ${err.message}`); }
});
// shows the core's real answer (e.g. "already running, use the emergency stop") instead of assuming it worked
const cancelTask = (num) => act(async () => { const r = await api(`/api/tasks/${num}/cancel`, "POST"); toast(r.message, /^Cancelled/.test(r.message) ? "ok" : ""); refreshSoon(); });
async function loadActive() {
  S.activeTasks = await api("/api/tasks?status=pending,running,awaiting_approval&limit=12");
  renderActive();
}
function renderActive() {
  const box = clear($("active")); const list = S.activeTasks || [];
  if (!list.length) return box.append(h("p", { class: "empty" }, "Nothing running."));
  for (const t of list) box.append(h("div", { class: "item" }, h("span", {}, `#${t.num}`), h("span", { class: "t", title: t.summary }, t.action), taskBadge(t),
    h("button", { class: "btn small", onclick: cancelTask(t.num) }, "Cancel")));
}
function renderStats() {
  const s = S.stats; if (!s) return;
  const box = $("stats");
  const row = (label, pct, text) => h("div", { class: "stat" }, h("span", {}, label), h("span", { class: "bar" }, h("i", { class: pct > 90 ? "crit" : pct > 75 ? "hot" : "", style: `width:${Math.min(100, pct)}%` })), h("span", {}, text));
  clear(box);
  box.append(row("CPU", s.cpu.percent, `${s.cpu.percent.toFixed(0)}%`));
  box.append(row("Memory", s.ram.percent, `${s.ram.percent.toFixed(0)}%`));
  const d = s.disks[0]; if (d) box.append(row("Disk", d.percent, `${d.percent.toFixed(0)}%`));
  box.append(h("div", { class: "stat net" }, h("span", {}, "Network"), h("span", {}, `↓ ${rate(s.net.down_bps)}   ↑ ${rate(s.net.up_bps)}`)));
  if (s.battery) box.append(row("Battery", 100 - s.battery.percent, `${Math.round(s.battery.percent)}%${s.battery.plugged ? " ⚡" : ""}`));
  box.append(h("p", { class: "hint" }, `${s.host} · up ${(s.uptime_s / 3600).toFixed(1)} h${s.temps ? "" : " · " + s.temps_note}`));
}

// ---------------------------------------------------------------- tasks view
async function loadTasks() {
  const f = $("task-filter").value;
  const rows = await api(`/api/tasks?limit=150${f ? "&status=" + f : ""}`);
  clear($("task-table")).append(table([
    { label: "#", cell: (t) => t.num }, { label: "Action", cell: (t) => t.action }, { label: "From", cell: (t) => t.origin },
    { label: "Risk", cell: (t) => badge(t.risk || "safe", t.risk || "safe") }, { label: "Status", cell: (t) => taskBadge(t) },
    { label: "What", wrap: true, cell: (t) => short(t.error || t.detail || t.summary, 110) }, { label: "When", cell: (t) => ago(t.created) },
    { label: "", cell: (t) => h("span", { class: "row" },
      h("button", { class: "btn small", onclick: () => taskDetail(t.num) }, "Details"),
      ["pending", "running", "awaiting_approval"].includes(t.status) ? h("button", { class: "btn small danger", onclick: cancelTask(t.num) }, "Cancel") : null) },
  ], rows, "No tasks match."));
}
$("task-filter").addEventListener("change", refreshView);
async function taskDetail(num) {
  const t = await api(`/api/tasks/${num}`);
  const dlg = h("dialog", {}, h("h2", {}, `Task #${t.num}: ${t.action}`),
    h("dl", { class: "kv" }, h("dt", {}, "Status"), h("dd", {}, badge(t.status)), h("dt", {}, "Requested by"), h("dd", {}, t.origin),
      h("dt", {}, "Risk"), h("dd", {}, t.risk), h("dt", {}, "Parameters"), h("dd", {}, short(maybeJson(t.params), 300)), h("dt", {}, "Outcome"), h("dd", {}, t.error || t.detail || t.summary || "")),
    h("h3", {}, "Result"), h("pre", { class: "code" }, JSON.stringify(maybeJson(t.result), null, 2) || "none"),
    h("h3", {}, "Audit trail"), h("div", { class: "mono-list" }, (t.audit || []).map(auditLine)),
    h("div", { class: "row", style: "margin-top:12px" }, h("button", { class: "btn", onclick: () => { dlg.close(); dlg.remove(); } }, "Close")));
  document.body.append(dlg); dlg.showModal(); dlg.addEventListener("close", () => dlg.remove());
}
async function loadActionCatalog() {
  S.actions = await api("/api/actions");
  for (const id of ["tf-action", "af-action"]) {
    const sel = clear($(id));
    S.actions.filter((a) => !a.name.startsWith("server.")).forEach((a) => sel.append(h("option", { value: a.name }, a.name)));
  }
  updateTaskHelp();
}
function updateTaskHelp() {
  const a = S.actions.find((x) => x.name === $("tf-action").value); if (!a) return;
  const ps = Object.entries(a.params).map(([k, p]) => `${k}${p.required ? "*" : ""}: ${p.choices ? p.choices.join("|") : p.type}`).join(", ");
  $("tf-help").textContent = `${a.description}${ps ? " — parameters: " + ps : ""}`;
}
$("tf-action").addEventListener("change", updateTaskHelp);
$("task-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  let params; try { params = JSON.parse($("tf-params").value || "{}"); } catch { return toast("Parameters must be valid JSON.", "bad"); }
  const r = await act(() => api("/api/tasks", "POST", { action: $("tf-action").value, params }))();
  if (r) { toast(r.outcome === "awaiting_approval" ? `Task #${r.task.num} is waiting for your approval.` : `Task #${r.task.num}: ${r.outcome}. ${r.message || ""}`, r.outcome === "denied" ? "bad" : "ok"); refreshSoon(); }
});

// ---------------------------------------------------------------- computers view
async function loadComputers() {
  const [stats, devs, key] = await Promise.all([api("/api/stats"), api("/api/devices"), api("/api/ssh/pubkey")]);
  const d = clear($("local-detail"));
  d.append(h("dl", { class: "kv" }, h("dt", {}, "Name"), h("dd", {}, stats.host), h("dt", {}, "System"), h("dd", {}, stats.os),
    h("dt", {}, "CPU"), h("dd", {}, `${stats.cpu.percent}% of ${stats.cpu.cores} cores · load ${stats.cpu.load.map((x) => x.toFixed(2)).join(" ")}`),
    h("dt", {}, "Memory"), h("dd", {}, `${stats.ram.percent}% of ${bytes(stats.ram.total)}`),
    h("dt", {}, "Temperature"), h("dd", {}, stats.temps ? JSON.stringify(stats.temps) : stats.temps_note),
    h("dt", {}, "Battery"), h("dd", {}, stats.battery ? `${Math.round(stats.battery.percent)}%${stats.battery.plugged ? ", charging" : ""}` : "no battery")));
  d.append(table([{ label: "Drive", cell: (x) => x.mount }, { label: "Used", cell: (x) => `${x.percent}% of ${bytes(x.total)}` }], stats.disks.filter((x) => x.total > 2 ** 30), "No drives."));
  d.append(h("h3", {}, "Busiest programs"));
  d.append(table([{ label: "Program", cell: (p) => p.name }, { label: "CPU", cell: (p) => p.cpu_percent.toFixed(1) + "%" }, { label: "Memory", cell: (p) => p.memory_percent.toFixed(1) + "%" }], stats.top));
  $("pubkey").textContent = key.public_key;
  clear($("devices")).append(table([
    { label: "Name", cell: (x) => x.name }, { label: "Address", cell: (x) => `${x.user}@${x.host}:${x.port}` },
    { label: "Trust", cell: (x) => x.authorized ? badge("authorized", "ok") : badge("not trusted yet", "warn") },
    { label: "Mode", cell: (x) => x.production ? badge("production: read-only", "warn") : "normal" },
    { label: "Last status", wrap: true, cell: (x) => x.last_seen ? `${ago(x.last_seen)}: ${short(x.last_status, 60)}` : "never reached" },
    { label: "", cell: (x) => h("span", { class: "row" },
      x.authorized ? h("button", { class: "btn small", onclick: act(async () => { const r = await api("/api/tasks", "POST", { action: "remote.status", params: { device: x.name } }); toast(`Checking ${x.name} (task #${r.task.num})`, "ok"); }) }, "Check")
        : h("button", { class: "btn small primary", onclick: () => fetchKey(x) }, "Fetch fingerprint"),
      x.authorized ? h("button", { class: "btn small", onclick: act(async () => { await api(`/api/devices/${x.name}/revoke`, "POST"); loadComputers(); }, "Trust revoked") }, "Revoke") : null,
      h("button", { class: "btn small danger", onclick: act(async () => { if (confirm(`Remove ${x.name}?`)) { await api(`/api/devices/${x.name}`, "DELETE"); loadComputers(); } }) }, "Remove")) },
  ], devs, "No remote computers yet. Add one below."));
}
async function fetchKey(dev) {
  toast(`Contacting ${dev.host}…`);
  let r; try { r = await api(`/api/devices/${dev.name}/fetch-key`, "POST"); } catch (e) { return toast(e.message, "bad"); }
  const dlg = h("dialog", {}, h("h2", {}, `Trust ${dev.name}?`),
    h("p", {}, `${dev.host} presented this fingerprint. Compare it with what that machine shows (ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub). Only continue if they match exactly.`),
    h("pre", { class: "code" }, r.fingerprint),
    h("div", { class: "row" },
      h("button", { class: "btn primary", onclick: act(async () => { await api(`/api/devices/${dev.name}/authorize`, "POST", { host_key: r.host_key, fingerprint: r.fingerprint }); dlg.close(); loadComputers(); }, "Computer trusted") }, "They match, trust it"),
      h("button", { class: "btn", onclick: () => dlg.close() }, "Cancel")));
  document.body.append(dlg); dlg.showModal(); dlg.addEventListener("close", () => dlg.remove());
}
$("device-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = await act(() => api("/api/devices", "POST", { name: $("df-name").value, host: $("df-host").value, user: $("df-user").value, port: +$("df-port").value || 22, production: $("df-prod").checked }), "Added. Now fetch its fingerprint.")();
  if (r) { e.target.reset(); $("df-port").value = 22; loadComputers(); }
});

// ---------------------------------------------------------------- Server Manager view
async function loadServers() {
  const b = await api("/api/bridge");
  const av = b.availability;
  const box = clear($("sm-status"));
  box.append(h("div", { class: "row" }, h("h2", {}, "Server Manager"), badge(av.state), h("span", { class: "hint" }, av.detail)));
  if (av.state === "unknown") box.append(h("p", { class: "hint" }, "Nothing has ever checked in as Server Manager, so JARVIS does not assume it exists. Create a token below and give it to Server Manager, or use the manual hand-off."));
  for (const a of av.agents || []) box.append(h("div", { class: "item" }, h("span", { class: "t" }, a.name), badge(a.state), h("span", {}, `last check-in ${ago(a.last_heartbeat)}`)));
  if (b.locks.length) box.append(h("p", { class: "hint" }, `Locked resources: ${b.locks.map((l) => `${l.resource} (held by request ${String(l.holder).slice(0, 8)})`).join(", ")}`));
  const sel = $("sm-action");
  if (!sel.options.length) Object.entries(b.actions).forEach(([k, v]) => sel.append(h("option", { value: k }, `${k} — ${v.desc}`)));
  $("sm-custom-wrap").hidden = sel.value !== "server.custom";
  clear($("sm-requests")).append(table([
    { label: "#", cell: (r) => r.num }, { label: "Request", cell: (r) => r.action }, { label: "Status", cell: (r) => badge(r.status) },
    { label: "Verified", cell: (r) => r.verified == null ? "—" : r.verified ? badge("verified", "ok") : badge("not verified", "warn") },
    { label: "Report", wrap: true, cell: (r) => short(r.error || r.evidence || r.summary, 110) }, { label: "Asked", cell: (r) => ago(r.created) },
    { label: "", cell: (r) => ["pending", "claimed"].includes(r.status) ? h("button", { class: "btn small danger", onclick: act(async () => { await api(`/api/bridge/requests/${r.num}/cancel`, "POST"); refreshSoon(); }, "Cancelled") }, "Cancel") : null },
  ], b.requests, "No requests yet."));
  clear($("sm-facts")).append(table([{ label: "Key", cell: (f) => f.key }, { label: "Value", wrap: true, cell: (f) => short(f.value, 100) }, { label: "From", cell: (f) => f.source }], b.facts, "No facts shared yet."));
  clear($("tokens")).append(table([{ label: "Name", cell: (t) => t.name }, { label: "Scopes", cell: (t) => t.scopes }, { label: "Last used", cell: (t) => ago(t.last_used) },
    { label: "", cell: (t) => h("button", { class: "btn small danger", onclick: act(async () => { await api(`/api/tokens/${t.id}`, "DELETE"); loadServers(); }, "Token revoked") }, "Revoke") }], b.tokens, "No Server Manager tokens."));
  clear($("sm-activity")).append(...b.activity.map((a) => h("div", { class: "ln" }, h("time", {}, fmtTime(a.ts)), h("span", {}, `${a.actor}: ${a.event}${a.num ? " #" + a.num : ""} ${a.detail || ""}`))));
}
$("sm-action").addEventListener("change", () => { $("sm-custom-wrap").hidden = $("sm-action").value !== "server.custom"; });
$("sm-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const key = $("sm-action").value, action = key.startsWith("server.") ? key : `server.${key}`;   // registry names are server.<key>
  const params = key === "server.custom" ? { request: $("sm-custom").value } : {};
  const r = await act(() => api("/api/bridge/requests", "POST", { action, params }))();
  if (r) { toast(r.outcome === "awaiting_approval" ? "Waiting for your approval above." : `Request #${r.task.num}: ${r.outcome}. ${r.message || ""}`, "ok"); refreshSoon(); }
});
$("fact-form").addEventListener("submit", async (e) => { e.preventDefault(); if (await act(() => api(`/api/bridge/facts/${encodeURIComponent($("ff-key").value)}`, "PUT", { value: $("ff-val").value }), "Fact saved")()) { e.target.reset(); loadServers(); } });
$("ho-export").addEventListener("click", act(async () => { const r = await api("/api/bridge/handoff/export", "POST"); $("ho-text").value = r.packet; }, "Packet ready to copy"));
$("ho-import").addEventListener("click", act(async () => { const r = await api("/api/bridge/handoff/import", "POST", { text: $("ho-text").value }); $("ho-text").value = ""; refreshSoon(); return r; }, (r) => `Imported ${r.applied.length} result(s)`));
$("token-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = await act(() => api("/api/tokens", "POST", { name: $("tk-name").value, scopes: [$("tk-scope").value] }))();
  if (r) { const p = $("token-once"); p.hidden = false; p.textContent = `${r.token}\n\nShown once. Copy it into Server Manager's configuration now.`; e.target.reset(); loadServers(); }
});

// ---------------------------------------------------------------- automations
async function loadAutomations() {
  const rows = await api("/api/automations");
  clear($("auto-table")).append(table([
    { label: "Name", cell: (a) => a.name }, { label: "When", cell: (a) => a.schedule }, { label: "Action", wrap: true, cell: (a) => `${a.action} ${short(maybeJson(a.params), 50)}` },
    { label: "Next", cell: (a) => a.enabled && a.next_run ? fmtTime(a.next_run) : "—" }, { label: "Last", cell: (a) => a.last_run ? `${ago(a.last_run)}: ${a.last_outcome || ""}` : "never" },
    { label: "On", cell: (a) => h("input", { type: "checkbox", checked: !!a.enabled, onchange: act((ev) => api(`/api/automations/${a.id}`, "PATCH", { enabled: ev.target.checked }).then(loadAutomations)) }) },
    { label: "", cell: (a) => h("span", { class: "row" }, h("button", { class: "btn small", onclick: act(async () => { await api(`/api/automations/${a.id}/run`, "POST"); loadAutomations(); }, "Started") }, "Run now"),
      h("button", { class: "btn small danger", onclick: act(async () => { await api(`/api/automations/${a.id}`, "DELETE"); loadAutomations(); }, "Deleted") }, "Delete")) },
  ], rows, "No automations yet."));
}
$("auto-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  let params; try { params = JSON.parse($("af-params").value || "{}"); } catch { return toast("Parameters must be valid JSON.", "bad"); }
  if (await act(() => api("/api/automations", "POST", { name: $("af-name").value, schedule: $("af-when").value, action: $("af-action").value, params, preapproved: $("af-pre").checked }), "Automation created")()) { e.target.reset(); $("af-params").value = "{}"; loadAutomations(); }
});

// ---------------------------------------------------------------- logs
const auditLine = (a) => h("div", { class: "ln" }, h("time", {}, fmtTime(a.ts)), badge(a.outcome, a.outcome === "ok" || a.outcome === "completed" ? "ok" : a.outcome),
  h("span", {}, `${a.principal} · ${a.action}${a.risk ? " · " + a.risk : ""} ${a.detail || ""}`));
async function loadLogs() {
  const [rows, vh] = await Promise.all([api("/api/audit?n=200"), api("/api/voice/history")]);
  clear($("audit")).append(...rows.map(auditLine));
  clear($("voice-history")).append(...(vh.length ? vh.map((v) => h("div", { class: "ln" }, h("time", {}, fmtTime(v.ts)), h("span", {}, `${v.source}: “${v.transcript}”${v.task_num ? " → task #" + v.task_num : ""}${v.handled ? "" : " (not run)"}`))) : [h("p", { class: "empty" }, "No voice commands yet.")]));
}
$("verify-audit").addEventListener("click", act(async () => { const r = await api("/api/audit/verify"); $("verify-out").textContent = r.ok ? `Intact: ${r.entries} entries chain correctly.` : `TAMPERING DETECTED at entry ${r.first_bad_id}.`; if (!r.ok) toast("Audit log has been altered", "bad"); }));

// ---------------------------------------------------------------- settings
function capRow(name, state, detail) { return h("div", { class: "cap" }, h("b", {}, name), badge(state.label, state.cls), h("span", {}, detail)); }
const WORKS = { label: "working", cls: "ok" }, WAITING = (l = "needs setup") => ({ label: l, cls: "warn" });
async function loadSettings() {
  await api("/api/brain/refresh", "POST").catch(() => {});          // re-ask the Codex CLI whether it is signed in
  const [st, set, prefs, users] = await Promise.all([api("/api/state"), api("/api/settings"), api("/api/prefs"), api("/api/alexa/users")]);
  S.state = st; renderChrome();
  const v = st.voice, caps = clear($("caps"));
  const authDev = (await api("/api/devices")).filter((d) => d.authorized).length;
  caps.append(capRow("Commands and computer control", WORKS, "Built-in command understanding: apps, files, shell, screenshots, system status, software. Sensitive actions ask first."));
  caps.append(capRow("ChatGPT understanding", st.brain.codex ? WORKS : WAITING("not signed in"), st.brain.codex ? "Codex is signed in; it plans, JARVIS decides what is allowed." : `${st.brain.codex_detail}. Everything else still works without it.`));
  caps.append(capRow("Speech recognition", v.stt_available ? WORKS : WAITING("not installed"), v.stt));
  caps.append(capRow("Spoken replies", v.tts_available ? WORKS : WAITING("not installed"), v.tts));
  caps.append(capRow("Wake word “Hey JARVIS”", v.wake_word_enabled ? (v.stt_available ? WORKS : WAITING("needs speech engine")) : { label: "off", cls: "unknown" }, v.wake_word_enabled ? "Enabled; listens only while the microphone switch on the Console is on." : "Off by default. Turn it on below, then switch listening on in the Console."));
  const b = st.bridge.state;
  caps.append(capRow("Server Manager link", b === "online" ? WORKS : { label: b === "offline" ? "offline" : "not linked", cls: b === "offline" ? "bad" : "warn" }, st.bridge.detail));
  caps.append(capRow("Remote Ubuntu computers", authDev ? WORKS : WAITING("none trusted"), `${authDev} trusted computer(s). Add one under Computers.`));
  caps.append(capRow("Alexa skill", st.alexa.skill_configured ? WORKS : WAITING("not set up"), st.alexa.skill_configured ? "Skill ID configured. Requests are accepted only with a valid Amazon signature and an approved Alexa account." : "Follow docs/ALEXA-SETUP.md, then paste the skill ID below."));
  caps.append(capRow("Emergency stop", WORKS, "Cancels running tasks and blocks new ones until you reset it here."));
  const al = clear($("alexa-status")); const tun = await api("/api/tunnel").catch(() => null);
  al.append(h("dl", { class: "kv" }, h("dt", {}, "Invocation"), h("dd", {}, `“Alexa, open ${st.alexa.invocation}”`),
    h("dt", {}, "Endpoint path"), h("dd", {}, "/alexa"), h("dt", {}, "Public port"), h("dd", {}, String(st.alexa.public_port)),
    h("dt", {}, "Tailscale"), h("dd", {}, !tun ? "unknown" : !tun.installed ? tun.hint : tun.alexa_endpoint ? `${tun.alexa_endpoint} (enable with: ${tun.enable})` : "installed, not logged in")));
  clear($("alexa-users")).append(table([{ label: "Account", cell: (u) => "…" + u.user_id.slice(-8) }, { label: "Status", cell: (u) => badge(u.status) }, { label: "Last seen", cell: (u) => ago(u.last_seen) },
    { label: "", cell: (u) => h("span", { class: "row" },
      u.status !== "approved" ? h("button", { class: "btn small primary", onclick: act(async () => { await api("/api/alexa/users/decide", "POST", { user_id: u.user_id, status: "approved" }); loadSettings(); }, "Approved") }, "Approve") : null,
      u.status !== "blocked" ? h("button", { class: "btn small danger", onclick: act(async () => { await api("/api/alexa/users/decide", "POST", { user_id: u.user_id, status: "blocked" }); loadSettings(); }, "Blocked") }, "Block") : null) }], users, "No Alexa account has spoken to JARVIS yet."));
  const f = clear($("settings-form"));
  for (const [k, val] of Object.entries(set)) {
    const label = k.replaceAll("_", " ");
    if (typeof val === "boolean") f.append(h("label", { class: "switch" }, h("input", { type: "checkbox", "data-k": k, checked: val }), label));
    else if (typeof val === "number") f.append(h("label", { class: "hint" }, label, h("input", { type: "number", "data-k": k, value: val })));
    else if (typeof val === "string") f.append(h("label", { class: "hint" }, label, h("input", { "data-k": k, value: val })));
    else f.append(h("label", { class: "hint" }, `${label} ${Array.isArray(val) ? "(one per line)" : "(JSON)"}`, h("textarea", { "data-k": k, "data-t": Array.isArray(val) ? "list" : "json", rows: Array.isArray(val) ? 3 : 4 }, Array.isArray(val) ? val.join("\n") : JSON.stringify(val, null, 1))));
  }
  f.append(h("div", { class: "row" }, h("button", { class: "btn primary", type: "submit" }, "Save settings")));
  clear($("prefs")).append(table([{ label: "Name", cell: (p) => p[0] }, { label: "Value", wrap: true, cell: (p) => short(p[1], 120) }], Object.entries(prefs), "JARVIS hasn't been asked to remember anything yet."));
}
$("settings-form").addEventListener("submit", async (e) => {
  e.preventDefault(); const body = {};
  for (const el of e.target.querySelectorAll("[data-k]")) {
    const k = el.dataset.k;
    if (el.type === "checkbox") body[k] = el.checked;
    else if (el.type === "number") body[k] = +el.value;
    else if (el.dataset.t === "list") body[k] = el.value.split("\n").map((s) => s.trim()).filter(Boolean);
    else if (el.dataset.t === "json") { try { body[k] = JSON.parse(el.value); } catch { return toast(`${k} is not valid JSON`, "bad"); } }
    else body[k] = el.value;
  }
  if (await act(() => api("/api/settings", "PUT", body), "Settings saved")()) loadSettings();
});
$("pref-form").addEventListener("submit", async (e) => { e.preventDefault(); if (await act(() => api(`/api/prefs/${encodeURIComponent($("pf-key").value)}`, "PUT", { value: $("pf-val").value }), "Remembered")()) { e.target.reset(); loadSettings(); } });

// ---------------------------------------------------------------- live events
let ws = null, wsDelay = 500;
function connectEvents() {
  ws = new WebSocket(`ws://${location.host}/ws/events`);
  ws.onopen = () => ws.send(JSON.stringify({ type: "auth", token: TOKEN }));
  ws.onmessage = (m) => { const ev = JSON.parse(m.data); wsDelay = 500; onEvent(ev); };
  ws.onclose = (e) => { S.conn = false; $("conn").textContent = e.code === 4401 ? "not signed in" : "reconnecting…"; if (e.code === 4401) return showLogin("That token was not accepted."); setTimeout(connectEvents, wsDelay = Math.min(wsDelay * 2, 8000)); };
}
function onEvent(ev) {
  switch (ev.type) {
    case "hello": S.state = ev.data; S.conn = true; $("conn").textContent = "connected"; renderChrome(); loadActive(); break;
    case "state": S.state = ev.data; renderChrome(); break;
    case "stats": S.stats = ev.data; renderStats(); break;
    case "task": loadActive(); refreshSoon(); break;
    case "approval": case "automation": case "bridge": case "alexa_user": refreshSoon(); break;
    case "estop": refreshSoon(); if (ev.data && ev.data.engaged) toast("Emergency stop engaged", "bad"); break;
    case "voice_state": setVoiceState(ev.data.state); break;
    case "wake": toast("Listening…"); break;
    case "voice_error": toast(ev.data.message, "bad"); break;
    case "voice_reply": addMsg("you", ev.data.heard, "voice"); addMsg("jarvis", ev.data.text, "voice"); break;
  }
}
setInterval(() => { if (S.state && S.state.approvals.length) renderApprovals(); }, 1000);
setInterval(() => { if (S.view === "servers" && !document.hidden) refreshView(); }, 5000);

// ---------------------------------------------------------------- voice: orb + browser microphone
const orb = { state: "idle", level: 0, t: 0, bars: 96 };
function setVoiceState(s) { orb.state = s; $("orb-state").textContent = S.state && S.state.estop.engaged ? "stopped" : s; $("orb-sub").textContent = { listening: "I'm listening", thinking: "working it out", speaking: "speaking", idle: mic && $("mic-live").checked ? "say “Hey JARVIS”" : "" }[s] || ""; }
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
function drawOrb(ts) {
  const c = $("orb"), g = c.getContext("2d"), W = c.width, cx = W / 2, R = W * 0.3;
  const dt = Math.min(0.05, (ts - (orb.last || ts)) / 1000); orb.last = ts; orb.t += dt;
  orb.shown = (orb.shown || 0) + ((orb.level || 0) - (orb.shown || 0)) * 0.25;
  const stopped = S.state && S.state.estop.engaged;
  const col = stopped ? "255,77,94" : orb.state === "thinking" ? "242,176,76" : "76,155,255";
  g.clearRect(0, 0, W, W);
  const grad = g.createRadialGradient(cx, cx, R * 0.2, cx, cx, R * 1.6); grad.addColorStop(0, `rgba(${col},${orb.state === "idle" ? 0.07 : 0.16})`); grad.addColorStop(1, `rgba(${col},0)`);
  g.fillStyle = grad; g.fillRect(0, 0, W, W);
  g.lineCap = "round"; g.lineWidth = 4;
  for (let i = 0; i < orb.bars; i++) {
    const a = (i / orb.bars) * Math.PI * 2 - Math.PI / 2; let amp;
    if (stopped) amp = 0.04;
    else if (orb.state === "listening") amp = 0.06 + orb.shown * (0.5 + 0.5 * Math.sin(i * 1.7 + orb.t * 9)) * 1.1;
    else if (orb.state === "speaking") amp = 0.1 + 0.22 * Math.abs(Math.sin(orb.t * 5 + i * 0.35) * Math.sin(orb.t * 2.1 + i * 0.11));
    else if (orb.state === "thinking") { const d = ((i / orb.bars) - (orb.t * 0.8 % 1) + 1) % 1; amp = 0.05 + (d < 0.25 ? (0.25 - d) * 1.4 : 0); }
    else amp = 0.035 + 0.02 * Math.sin(orb.t * 1.2 + i * 0.25);
    const r1 = R, r2 = R + Math.max(0.02, amp) * W * 0.34;
    g.strokeStyle = `rgba(${col},${0.35 + Math.min(0.6, amp * 1.8)})`;
    g.beginPath(); g.moveTo(cx + Math.cos(a) * r1, cx + Math.sin(a) * r1); g.lineTo(cx + Math.cos(a) * r2, cx + Math.sin(a) * r2); g.stroke();
  }
  g.strokeStyle = `rgba(${col},.5)`; g.lineWidth = 1.5; g.beginPath(); g.arc(cx, cx, R - 10, 0, Math.PI * 2); g.stroke();
  if (REDUCED) setTimeout(() => requestAnimationFrame(drawOrb), 500); else requestAnimationFrame(drawOrb);
}

let vws = null, vready = null, mic = null;
function voiceSocket() {
  if (vws && vws.readyState <= 1) return vready;
  vws = new WebSocket(`ws://${location.host}/ws/voice`);
  vws.binaryType = "arraybuffer";
  vready = new Promise((res, rej) => {
    vws.onopen = () => vws.send(JSON.stringify({ type: "auth", token: TOKEN }));
    vws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.type === "ready") res(vws); };
    vws.onerror = () => rej(new Error("voice connection failed"));
    vws.onclose = () => { vws = null; if (mic) stopMic(); rej(new Error("voice connection closed")); };
  });
  return vready;
}
const WORKLET = `class P extends AudioWorkletProcessor{process(i){const c=i[0][0];if(c)this.port.postMessage(c.slice());return true}}registerProcessor('pcm',P)`;
async function startMic() {
  if (mic) return mic;
  if (!navigator.mediaDevices) throw new Error("This window can't reach the microphone.");
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
  const ctx = new AudioContext({ latencyHint: "interactive" });
  await ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([WORKLET], { type: "text/javascript" })));
  const src = ctx.createMediaStreamSource(stream), node = new AudioWorkletNode(ctx, "pcm");
  src.connect(node);
  const ratio = ctx.sampleRate / 16000; let pos = 0, carry = new Float32Array(0), out = [];
  node.port.onmessage = (m) => {
    const inp = new Float32Array(carry.length + m.data.length); inp.set(carry); inp.set(m.data, carry.length);
    let sum = 0; for (const v of m.data) sum += v * v; orb.level = Math.min(1, Math.sqrt(sum / m.data.length) * 6);
    while (pos + 1 < inp.length) { const i = Math.floor(pos), f = pos - i; out.push(Math.max(-1, Math.min(1, inp[i] * (1 - f) + inp[i + 1] * f)) * 32767); pos += ratio; }
    carry = inp.slice(Math.floor(pos)); pos -= Math.floor(pos);
    if (out.length >= 640 && vws && vws.readyState === 1) { vws.send(Int16Array.from(out).buffer); out = []; } else if (out.length > 16000) out = [];
  };
  mic = { stream, ctx, node };
  return mic;
}
function stopMic() { if (!mic) return; mic.node.disconnect(); mic.stream.getTracks().forEach((t) => t.stop()); mic.ctx.close(); mic = null; orb.level = 0; }
function renderVoiceHint() {
  const v = S.state && S.state.voice; if (!v) return;
  const ok = v.stt_available;
  $("ptt").disabled = !ok; $("mic-live").disabled = !ok || !v.wake_word_enabled;
  $("voice-hint").textContent = !ok ? `Speech recognition isn't installed (${v.stt}). Typing still works. See docs/INSTALL.md.` :
    !v.wake_word_enabled ? "Hold the button, or hold Space, and speak. Turn on the wake word in Settings to listen for “Hey JARVIS”." :
    "Hold the button or Space to talk, or switch listening on and say “Hey JARVIS”. Replies are spoken on this computer.";
  if (!v.tts_available) $("voice-hint").textContent += " Spoken replies are unavailable: " + v.tts;
}
let pttActive = false;
async function pttDown() {
  if (pttActive || $("ptt").disabled) return; pttActive = true; $("ptt").classList.add("live");
  try { const ws = await voiceSocket(); await startMic(); ws.send(JSON.stringify({ type: "ptt_start" })); setVoiceState("listening"); }
  catch (e) { pttActive = false; $("ptt").classList.remove("live"); toast(e.name === "NotAllowedError" ? "Microphone permission was refused. Allow it for this window and try again." : e.message, "bad"); }
}
async function pttUp() {
  if (!pttActive) return; pttActive = false; $("ptt").classList.remove("live");
  await new Promise((r) => setTimeout(r, 300));
  if (vws && vws.readyState === 1) vws.send(JSON.stringify({ type: "ptt_stop" }));
  if (!$("mic-live").checked) stopMic();
}
const ptt = $("ptt");
ptt.addEventListener("pointerdown", (e) => { ptt.setPointerCapture(e.pointerId); pttDown(); });
ptt.addEventListener("pointerup", pttUp); ptt.addEventListener("pointercancel", pttUp);
document.addEventListener("keydown", (e) => { if (e.code === "Space" && !e.repeat && S.view === "console" && !/INPUT|TEXTAREA|SELECT|BUTTON/.test(document.activeElement.tagName)) { e.preventDefault(); pttDown(); } });
document.addEventListener("keyup", (e) => { if (e.code === "Space") pttUp(); });
$("mic-live").addEventListener("change", async (e) => {
  if (!e.target.checked) { if (!pttActive) stopMic(); setVoiceState(orb.state); return; }
  try { await voiceSocket(); await startMic(); setVoiceState(orb.state); toast("Listening for “Hey JARVIS”", "ok"); } catch (err) { e.target.checked = false; toast(err.name === "NotAllowedError" ? "Microphone permission was refused." : err.message, "bad"); }
});
$("interrupt").addEventListener("click", act(() => api("/api/voice/interrupt", "POST")));

// ---------------------------------------------------------------- boot
async function boot() {
  loadToken();
  if (!TOKEN) return showLogin();
  try { S.state = await api("/api/state"); } catch (e) { if (e.message !== "unauthorised") { showLogin(e.message); } return; }
  $("login").hidden = true; $("app").hidden = false;
  renderChrome(); setVoiceState("idle");
  await Promise.all([loadConversation(), loadActionCatalog(), loadActive()]).catch(() => {});
  if (!boot.done) { boot.done = true; requestAnimationFrame(drawOrb); }
  if (ws) { ws.onclose = null; ws.close(); }
  connectEvents();
}
boot();
