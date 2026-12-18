"use strict";
/* Sidekick website: projects (each its own chat, memory and database), a Telegram-style
   chat with the Sidekick bot, and a live view of the messages the four agents pass. */

const $ = (id) => document.getElementById(id);
const store = {
  get: (k, d) => { try { return JSON.parse(localStorage.getItem("sk_" + k)) ?? d; } catch { return d; } },
  set: (k, v) => localStorage.setItem("sk_" + k, JSON.stringify(v)),
};
if (!store.get("user_id")) store.set("user_id", 100000 + Math.floor(Math.random() * 899999999));
const USER_ID = store.get("user_id");
const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || "";

const state = { config: {}, projects: [], active: null, project: null, busy: false, lastRun: null, status: null };

/* ---------------- API ---------------- */
async function api(method, path, body) {
  const headers = { "Content-Type": "application/json" };
  const code = store.get("code", "");
  if (code) headers["x-access-code"] = code;
  const res = await fetch("/api/" + path, { method, headers, body: body ? JSON.stringify(body) : undefined });
  let data = {};
  try { data = await res.json(); } catch { data = { error: `The server answered ${res.status}.` }; }
  if (res.status === 401 && data.need_code) {
    const entered = await askCode(!!code);
    if (entered) { store.set("code", entered); return api(method, path, body); }
  }
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

let codeWaiters = null;
function askCode(wrong) {
  // one in-page form for every request that is waiting for the code
  if (codeWaiters) return new Promise((r) => codeWaiters.push(r));
  codeWaiters = [];
  return new Promise((resolve) => {
    codeWaiters.push(resolve);
    const d = $("codeDialog"), f = $("codeForm");
    f.reset();
    $("codeError").textContent = wrong ? "That code was not accepted. Try again." : "";
    f.onsubmit = (ev) => {
      ev.preventDefault();
      const v = f.code.value.trim();
      if (!v) return;
      d.close();
      const ws = codeWaiters; codeWaiters = null;
      ws.forEach((w) => w(v));
    };
    d.showModal();
    setTimeout(() => f.code.focus(), 50);
  });
}

/* ---------------- text helpers ---------------- */
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
function richText(s) {
  // escape first, then turn https links into links and file paths into code
  let h = esc(s);
  h = h.replace(/https:\/\/[^\s<]+[^\s<.,;:)!?]/g, (u) => `<a href="${u}" target="_blank" rel="noopener noreferrer">${u}</a>`);
  h = h.replace(/(^|[\s(])((?:[\w.-]+\/)*[\w.-]+\.(?:py|md|ya?ml|txt|ini|cfg|toml|json))(?=$|[\s),.;:!?])/g,
    (m, pre, path) => `${pre}<code>${path}</code>`);
  return h;
}
const time = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const dayLabel = (ts) => new Date(ts * 1000).toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" });
const colorFor = (s) => { let h = 0; for (const c of s) h = (h * 31 + c.charCodeAt(0)) % 360; return `hsl(${h} 55% 50%)`; };

/* ---------------- projects ---------------- */
async function loadProjects() {
  const ids = store.get("projects", []);
  if (!ids.length) { state.projects = []; renderProjects(); return; }
  const data = await api("GET", "projects?ids=" + ids.join(","));
  state.projects = data.projects;
  store.set("projects", state.projects.map((p) => p.id));   // forget deleted ones
  renderProjects();
}

function renderProjects() {
  const ul = $("projects");
  ul.innerHTML = "";
  if (!state.projects.length) {
    ul.innerHTML = `<li class="muted" style="cursor:default;display:block">No projects yet.</li>`;
  }
  for (const p of state.projects) {
    const li = document.createElement("li");
    li.className = p.id === state.active ? "active" : "";
    const unmet = (p._unmet ?? null);
    li.innerHTML = `<div class="p-avatar" style="background:${colorFor(p.repo)}">${esc(p.name[0] || "?").toUpperCase()}</div>
      <div style="min-width:0"><div class="p-name">${esc(p.name)}</div>
      <div class="p-sub">${esc(repoSummary(p))} · ${p.mode === "assisted" ? "assisted" : "warn-only"}</div></div>
      ${unmet === null ? "" : `<span class="p-badge ${unmet ? "" : "ok"}">${unmet ? unmet : "✓"}</span>`}`;
    li.onclick = () => openProject(p.id);
    ul.appendChild(li);
  }
}

async function openProject(id) {
  if (state.busy) return;
  state.active = id;
  store.set("active", id);
  history.replaceState(null, "", "?p=" + id);
  $("flow").classList.remove("open");
  document.querySelector(".sidebar").classList.remove("open");
  renderProjects();
  $("messages").innerHTML = "";
  setBusy(true, "Loading the chat…");
  try {
    const data = await api("GET", "projects/" + id);
    if (state.active !== id) return;
    state.project = data.project;
    renderHead();
    setBusy(false);
    renderMessages(data.messages);
    renderStatus(data.status);
    renderRuns(data.runs);
    if (data.runs.length) showRun(data.runs[0], false);
    else resetDiagram();
    $("text").focus();
    await act("open");                        // fresh look at the repo; reminders when due
  } catch (e) {
    setBusy(false);
    showError(e.message);
  }
}

function renderHead() {
  const p = state.project;
  const bot = state.config.telegram_bot ? "@" + state.config.telegram_bot : "Sidekick bot";
  $("headTitle").textContent = `${p.name}`;
  const parts = [`${bot} · ${repoList(p).join(", ")}${p.base ? " @ " + p.base : ""}`, p.mode === "assisted" ? "assisted" : "warn-only"];
  if (p.telegram_chat) parts.push(state.config.telegram ? "mirrored to Telegram" : "Telegram not set up on the server");
  $("headSub").textContent = parts.join(" · ");
  for (const id of ["statusBtn", "settingsBtn", "text", "send"]) $(id).disabled = false;
  renderChips();
}

function renderChips() {
  const p = state.project;
  const unmet = (state.status?.requirements || []).filter((r) => r.status !== "met");
  const chips = ["what's missing?", "/status", "what should I do next?"];
  const where = (r) => (r.repo ? ` in ${shortName(r.repo)}` : "");
  if (unmet[0]) chips.push(`is ${unmet[0].id} done${where(unmet[0])}?`);
  if (p?.mode === "assisted") {
    const draftable = unmet.find((r) => r.missing_files?.length);
    if (draftable) chips.push(`can you write ${draftable.id}${where(draftable)}?`);
  }
  $("chips").innerHTML = "";
  for (const c of chips) {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = c;
    b.onclick = () => send(c);
    $("chips").appendChild(b);
  }
}

/* ---------------- chat ---------------- */
let lastDay = null;
function renderMessages(list) {
  lastDay = null;
  $("messages").innerHTML = "";
  if (!list.length) {
    const d = document.createElement("div");
    d.className = "day new-chat"; d.textContent = "New chat. Sidekick is checking the repository…";
    $("messages").appendChild(d);
  }
  list.forEach(addMessage);
}

function addMessage(m) {
  const box = $("messages");
  box.querySelector(".new-chat")?.remove();
  const day = dayLabel(m.ts);
  if (day !== lastDay) {
    lastDay = day;
    const d = document.createElement("div"); d.className = "day"; d.textContent = day; box.appendChild(d);
  }
  const div = document.createElement("div");
  div.className = "msg " + (m.role === "user" ? "user" : "bot");
  const who = m.role === "user" ? m.author : (String(m.author || "").startsWith("Sidekick") ? m.author : "Sidekick");
  div.innerHTML = `<div class="who">${esc(who)}</div><div class="body">${richText(m.body)}</div>`;
  if (m.buttons?.length) {
    const btns = document.createElement("div"); btns.className = "btns";
    for (const [label, data] of m.buttons) {
      const b = document.createElement("button"); b.textContent = label;
      b.dataset.proposal = String(data).split(":")[1] || "";
      b.onclick = async () => { btns.querySelectorAll("button").forEach((x) => (x.disabled = true)); await act("decide", { data }); };
      btns.appendChild(b);
    }
    div.appendChild(btns);
  }
  const meta = document.createElement("div"); meta.className = "meta";
  if (m.run) {
    const a = document.createElement("a"); a.textContent = "show workflow";
    a.onclick = () => showRunById(m.run);
    meta.appendChild(a);
  }
  const t = document.createElement("span"); t.textContent = time(m.ts); meta.appendChild(t);
  div.appendChild(meta);
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

function showError(text) {
  const d = document.createElement("div"); d.className = "error-msg"; d.textContent = text;
  $("messages").appendChild(d); $("messages").scrollTop = 1e9;
}

function setBusy(on, label = "Sidekick is thinking") {
  state.busy = on;
  $("send").disabled = on || !state.project;
  $("statusBtn").disabled = on || !state.project;
  document.querySelector(".typing")?.remove();
  if (on) {
    const d = document.createElement("div"); d.className = "typing";
    d.innerHTML = `<span></span><span></span><span></span> ${esc(label)}`;
    $("messages").appendChild(d); $("messages").scrollTop = 1e9;
  }
}

async function send(text) {
  text = text.trim();
  if (!text || state.busy || !state.project) return;
  $("text").value = "";
  await act("say", { text });
}

async function act(kind, extra = {}) {
  const id = state.active;
  const name = $("userName").value.trim() || "You";
  if (kind === "say") addMessage({ role: "user", author: name, body: extra.text, ts: Date.now() / 1000, buttons: [] });
  const label = { open: "Monitor is checking the repository", status: "Monitor is checking the repository",
    decide: "Helper and Verifier are working (this can take a minute)", say: "Sidekick is thinking" }[kind];
  setBusy(true, label);
  try {
    const data = await api("POST", `projects/${id}/run`, { kind, user_id: USER_ID, name, tz: TZ, ...extra });
    if (state.active !== id) return;
    setBusy(false);
    for (const m of data.messages) if (m.role !== "user") addMessage(m);
    renderStatus(data.status);
    if (data.run.trace.length) { showRun(data.run, true); prependRun(data.run); }
    if (data.run.errors.length) showError("Agent error: " + data.run.errors.join("; "));
    if (data.telegram_error) showError("Could not mirror to Telegram (" + data.telegram_error + ").");
  } catch (e) {
    setBusy(false);
    showError(e.message);
  }
}

const repoList = (p) => (p?.repo || "").split(",").filter(Boolean);
const shortName = (full) => full.split("/")[1] || full;
function repoSummary(p) {
  const r = repoList(p);
  return r.length > 1 ? `${r.length} repos: ${r.map(shortName).join(", ")}` : r[0] || "";
}

/* ---------------- status panel ---------------- */
function renderStatus(s) {
  state.status = s;
  const reqs = s.requirements || [];
  const unmet = reqs.filter((r) => r.status !== "met").length;
  const p = state.projects.find((x) => x.id === state.active);
  if (p && reqs.length) { p._unmet = unmet; renderProjects(); }
  $("reqSummary").textContent = reqs.length ? `${reqs.length - unmet} of ${reqs.length} met` : "";
  const box = $("reqs");
  box.innerHTML = reqs.length ? "" : `<div class="muted">No check yet.</div>`;
  let lastRepo = null;
  for (const r of reqs) {
    if (r.repo && r.repo !== lastRepo) {
      lastRepo = r.repo;
      const mine = reqs.filter((x) => x.repo === r.repo);
      const h = document.createElement("div"); h.className = "repo-head";
      h.innerHTML = `<span>${esc(r.repo)}</span><span class="muted">${mine.filter((x) => x.status === "met").length} of ${mine.length} met</span>`;
      box.appendChild(h);
    }
    const d = document.createElement("div"); d.className = "req";
    d.innerHTML = `<div class="req-top"><span class="req-id">${esc(r.id)}</span>
      <span class="req-title">${esc(r.title || "")}</span><span class="pill ${esc(r.status)}">${esc(r.status)}</span></div>
      <div class="req-ev">Owner: ${esc(r.owner)}${r.evidence?.length ? " · " + richText(r.evidence.join("; ")) : ""}</div>`;
    box.appendChild(d);
  }
  for (const w of s.warnings || []) {
    const d = document.createElement("div"); d.className = "muted"; d.textContent = "Note: " + w; box.appendChild(d);
  }
  const open = new Set((s.pending || []).map((c) => c.id));
  document.querySelectorAll(".msg .btns button").forEach((b) => {
    if (b.dataset.proposal && !open.has(b.dataset.proposal)) { b.disabled = true; b.title = "Already decided"; }
  });
  for (const c of s.pending || []) {
    const d = document.createElement("div"); d.className = "muted";
    d.textContent = `Open proposal ${c.id} for ${c.requirement}${c.repo ? " in " + c.repo : ""}: ${c.files.join(", ")}`; box.appendChild(d);
  }
  if (state.project) renderChips();
}

/* ---------------- workflow diagram ---------------- */
const NODES = {
  you:           { x: 50,  y: 150, label: "You",           sub: "website / Telegram" },
  communication: { x: 175, y: 150, label: "Communication", sub: "talks to people", agent: true },
  monitor:       { x: 175, y: 45,  label: "Monitor",       sub: "checks the repo", agent: true },
  helper:        { x: 175, y: 255, label: "Helper",        sub: "drafts with Groq", agent: true },
  verifier:      { x: 330, y: 255, label: "Verifier",      sub: "static + red/green", agent: true },
  github:        { x: 330, y: 45,  label: "GitHub repos",  sub: "files + CI" },
  groq:          { x: 330, y: 150, label: "Groq model",    sub: "words + drafts" },
};
const EDGES = [["you", "communication"], ["you", "monitor"], ["communication", "monitor"], ["communication", "helper"],
  ["helper", "verifier"], ["monitor", "github", true], ["communication", "groq", true], ["helper", "groq", true],
  ["verifier", "github", true]];
const SAYS = {
  Tick: "check the repository now", GapReport: "here is the status of every requirement",
  UserText: "a message from a person", HumanDecision: "the requester confirmed or rejected",
  ProposalRequest: "please propose a draft", ConfirmedContract: "draft exactly these files",
  DraftReady: "check this draft", Verdict: "the check result", Published: "published on a new branch",
  Failed: "could not finish", Notice: "something went wrong",
};
const NAMES = { you: "You", communication: "Communication", monitor: "Monitor", helper: "Helper", verifier: "Verifier" };

function resetDiagram() {
  const svg = $("diagram");
  const on = new Set(state.status?.agents?.length ? state.status.agents
    : ["monitor", "communication", ...(state.project?.mode === "assisted" ? ["helper", "verifier"] : [])]);
  let h = "";
  for (const [a, b, ext] of EDGES) {
    const A = NODES[a], B = NODES[b];
    h += `<line class="edge${ext ? " ext" : ""}" id="e-${a}-${b}" x1="${A.x}" y1="${A.y}" x2="${B.x}" y2="${B.y}"/>`;
  }
  for (const [k, n] of Object.entries(NODES)) {
    const off = n.agent && !on.has(k) ? " off" : "";
    h += `<g class="node${n.agent ? " agent" : ""}${off}" id="n-${k}">
      <rect x="${n.x - 52}" y="${n.y - 22}" width="104" height="44"/>
      <text x="${n.x}" y="${n.y - 2}">${n.label}${off ? " (off)" : ""}</text>
      <text class="sub" x="${n.x}" y="${n.y + 12}">${n.sub}</text></g>`;
  }
  h += `<circle class="dot" id="dot" r="6" cx="-20" cy="-20"/><text class="tag" id="tag" x="-50" y="-50"></text>`;
  svg.innerHTML = h;
}

let playToken = 0;
async function showRun(run, animate) {
  state.lastRun = run;
  $("replayBtn").disabled = !run?.trace?.length;
  resetDiagram();
  const steps = $("steps");
  steps.innerHTML = "";
  if (!run) return;
  const items = run.trace.map((t, i) => {
    const li = document.createElement("li");
    li.innerHTML = (t.repo ? `<span class="tag">${esc(shortName(t.repo))}</span> ` : "") + `<b>${NAMES[t.from] || t.from} → ${NAMES[t.to] || t.to}</b>: ${esc(t.type)} <span class="muted">(${SAYS[t.type] || ""})</span>`;
    steps.appendChild(li);
    return li;
  });
  const extra = (run.events || []).filter((e) => !["message"].includes(e.event)).slice(0, 12);
  const when = run.ts ? ` at ${time(run.ts)}` : "";
  $("caption").textContent = `Run "${run.kind}"${when}: ${run.trace.length} agent messages` +
    (run.seconds ? ` in ${run.seconds}s` : "") + (extra.length ? ` · logged: ${extra.map((e) => e.event).join(", ")}` : "");
  if (!animate) { items.forEach((li) => li.classList.add("done")); return; }
  const token = ++playToken;
  for (let i = 0; i < run.trace.length; i++) {
    if (token !== playToken) return;
    const t = run.trace[i];
    items.forEach((li, j) => (li.className = j < i ? "done" : j === i ? "now" : ""));
    $("caption").textContent = `${NAMES[t.from] || t.from} → ${NAMES[t.to] || t.to}: ${t.type}. ${SAYS[t.type] || ""}`;
    await fly(t.from, t.to, t.type, token);
  }
  if (token === playToken) items.forEach((li) => (li.className = "done"));
}

function fly(from, to, type, token) {
  return new Promise((done) => {
    const A = NODES[from] || NODES.you, B = NODES[to] || NODES.communication;
    document.querySelectorAll("#diagram .hot").forEach((n) => n.classList.remove("hot"));
    $("n-" + from)?.classList.add("hot");
    const edge = $(`e-${from}-${to}`) || $(`e-${to}-${from}`);
    edge?.classList.add("hot");
    const dot = $("dot"), tag = $("tag");
    tag.textContent = type;
    const start = performance.now(), dur = 750;
    const frame = (now) => {
      if (token !== playToken) return done();
      const k = Math.min(1, (now - start) / dur), e = k < .5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
      const x = A.x + (B.x - A.x) * e, y = A.y + (B.y - A.y) * e;
      dot.setAttribute("cx", x); dot.setAttribute("cy", y);
      tag.setAttribute("x", x); tag.setAttribute("y", y - 10);
      if (k < 1) requestAnimationFrame(frame);
      else {
        $("n-" + to)?.classList.add("hot");
        setTimeout(() => { edge?.classList.remove("hot"); $("n-" + from)?.classList.remove("hot"); done(); }, 220);
      }
    };
    requestAnimationFrame(frame);
  });
}

let runs = [];
function renderRuns(list) {
  runs = list || [];
  const ul = $("runs"); ul.innerHTML = runs.length ? "" : `<li class="muted">Nothing yet.</li>`;
  for (const r of runs) {
    const li = document.createElement("li");
    li.innerHTML = `<span>${esc(r.kind)} · ${r.trace.length} messages</span><span class="muted">${r.ts ? time(r.ts) : "now"}</span>`;
    li.onclick = () => { $("flow").classList.add("open"); showRun(r, true); };
    ul.appendChild(li);
  }
}
function prependRun(run) { renderRuns([{ ...run, ts: Date.now() / 1000 }, ...runs].slice(0, 15)); }
function showRunById(id) {
  const r = runs.find((x) => x.id === id);
  $("flow").classList.add("open");
  if (r) showRun(r, true); else $("caption").textContent = "That run is older than the list keeps.";
}

/* ---------------- dialog: create / edit ---------------- */
function openDialog(edit) {
  const f = $("projectForm");
  f.reset();
  $("formError").textContent = "";
  $("dialogTitle").textContent = edit ? "Project settings" : "New project";
  $("saveProject").textContent = edit ? "Save" : "Create";
  $("deleteProject").hidden = !edit;
  if (edit) {
    const p = state.project;
    f.repo.value = repoList(p).join("\n"); f.name.value = p.name; f.base.value = p.base || "";
    f.telegram_chat.value = p.telegram_chat || "";
    f.querySelector(`input[name=mode][value=${p.mode}]`).checked = true;
  }
  f.dataset.edit = edit ? "1" : "";
  $("projectDialog").showModal();
}

$("projectForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  const body = { name: f.name.value, base: f.base.value, telegram_chat: f.telegram_chat.value,
    mode: f.querySelector("input[name=mode]:checked").value };
  $("saveProject").disabled = true;
  try {
    if (f.dataset.edit) {
      const reposChanged = f.repo.value.split(/[\s,;]+/).filter(Boolean).join(",") !== state.project.repo;
      const { project } = await api("PATCH", "projects/" + state.active, { ...body, repo: f.repo.value });
      state.project = project;
      const i = state.projects.findIndex((p) => p.id === project.id);
      state.projects[i] = { ...state.projects[i], ...project };
      $("projectDialog").close(); renderProjects(); renderHead(); resetDiagram();
      if (reposChanged) { state.active = null; openProject(project.id); }   // reload: new repo memory
    } else {
      const { project } = await api("POST", "projects", { ...body, repo: f.repo.value, user_id: USER_ID });
      store.set("projects", [project.id, ...store.get("projects", [])]);
      state.projects.unshift(project);
      $("projectDialog").close();
      openProject(project.id);
    }
  } catch (e) {
    $("formError").textContent = e.message;
  } finally {
    $("saveProject").disabled = false;
  }
});

$("deleteProject").onclick = async () => {
  const p = state.project;
  if (!confirm(`Delete the project "${p.name}"? Its chat, memory and database are removed. The GitHub repository is not touched.`)) return;
  try {
    await api("DELETE", "projects/" + p.id);
    store.set("projects", store.get("projects", []).filter((x) => x !== p.id));
    $("projectDialog").close();
    location.href = location.pathname;
  } catch (e) { $("formError").textContent = e.message; }
};

/* ---------------- wiring ---------------- */
$("newProject").onclick = () => openDialog(false);
$("newProject2").onclick = () => openDialog(false);
$("settingsBtn").onclick = () => openDialog(true);
$("cancelDialog").onclick = () => $("projectDialog").close();
$("statusBtn").onclick = () => act("status");
$("replayBtn").onclick = () => state.lastRun && showRun(state.lastRun, true);
$("flowBtn").onclick = () => $("flow").classList.toggle("open");
$("menuBtn").onclick = () => document.querySelector(".sidebar").classList.toggle("open");
$("composer").addEventListener("submit", (ev) => { ev.preventDefault(); send($("text").value); });
$("userName").value = store.get("name", "");
$("userName").addEventListener("input", () => store.set("name", $("userName").value.trim()));

async function boot() {
  resetDiagram();
  try {
    state.config = await api("GET", "config");
    const c = state.config;
    $("serverInfo").innerHTML = [
      `Model: ${c.groq ? esc(c.model) + " on Groq" : '<span class="warn">no Groq key (warn-only replies)</span>'}`,
      `Storage: ${c.storage === "postgres" ? "Postgres, one schema per project" : "SQLite, one file per project"}` +
        (c.persistent ? "" : ' <span class="warn">(temporary)</span>'),
      `GitHub: ${c.github_token ? "token set" : "public repos only"}`,
      `Telegram: ${c.telegram_bot ? "@" + esc(c.telegram_bot) : c.telegram ? "token set" : "not set up"}`,
      `Reminders: every ${c.reminder_hours} h while unmet (when the chat is open)`,
    ].join("<br>");
  } catch (e) { $("serverInfo").textContent = e.message; }
  try { await loadProjects(); } catch (e) { showError(e.message); }
  const fromUrl = new URLSearchParams(location.search).get("p");
  if (fromUrl && !store.get("projects", []).includes(fromUrl)) {
    store.set("projects", [fromUrl, ...store.get("projects", [])]);   // a shared link adds the project
    try { await loadProjects(); } catch {}
  }
  const first = fromUrl || store.get("active") || state.projects[0]?.id;
  if (first && state.projects.some((p) => p.id === first)) openProject(first);
}
boot();
