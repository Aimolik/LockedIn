// LockedIn front end: plain JS, no build step.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const safeUrl = (u) => (/^https?:\/\//i.test(u || "") ? u : "#");

async function api(path, opts = {}) {
  const headers = { "X-LockedIn": "1" }; // the server refuses changes without it (blocks cross-site requests)
  if (opts.body && !(opts.body instanceof FormData)) headers["Content-Type"] = "application/json";
  const res = await fetch(path, { ...opts, headers, credentials: "same-origin" });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  return res.json();
}

function toast(msg, ms = 2200) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), ms);
}

async function copy(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { return false; }
}

const state = { view: "today", day: null, status: null, batch: null, focus: 0, sources: {},
  resumeId: Number(localStorage.getItem("resumeId")) || null };

// ------------------------------------------------------------------ navigation
function show(view, day = null) {
  state.view = view;
  state.day = view === "today" ? day : null;
  $$(".tab").forEach((b) => b.classList.toggle("active", b.dataset.view === (view === "today" && day ? "history" : view)));
  $$(".view").forEach((v) => v.classList.add("hidden"));
  $(`#view-${view}`).classList.remove("hidden");
  if (view === "today") loadBatch();
  if (view === "history") loadHistory();
  if (view === "resumes") loadResumes();
  if (view === "settings") loadSettings();
}
$$(".tab").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));

// ------------------------------------------------------------------ status / runs
async function refreshStatus() {
  const s = await api("/api/status");
  state.status = s;
  state.sources = s.sources;
  const pill = $("#ai-pill");
  pill.textContent = !s.ai.available ? "Keyword scoring" : s.ai.provider === "ollama" ? "Local AI on" : "Claude on";
  pill.classList.toggle("on", s.ai.available);
  pill.title = s.ai.available ? `Scoring with ${s.ai.model || s.ai.provider_label}` : s.ai.reason || "";
  renderRunStatus(s);
  return s;
}

let polling = null;
function renderRunStatus(s) {
  const box = $("#run-status");
  const btn = $("#run-btn");
  const p = s.progress;
  if (p.running) {
    box.className = "run-status";
    box.textContent = `Working: ${p.stage}${p.detail ? " · " + p.detail : ""}…`;
    btn.disabled = true;
    btn.textContent = "Finding jobs…";
    if (!polling) polling = setInterval(async () => {
      const s2 = await refreshStatus();
      if (!s2.progress.running) {
        clearInterval(polling); polling = null;
        showResult(s2.progress.last);
        if (state.view === "today") loadBatch();
      }
    }, 1500);
  } else {
    btn.disabled = false;
    // Admins can always pull another batch; otherwise the batch size is a daily cap.
    const full = !s.admin && s.delivered_today >= s.daily_limit;
    btn.disabled = full;
    btn.textContent = full ? "Today's batch is full" : s.delivered_today > 0 ? "Find more jobs" : "Find jobs now";
    btn.title = s.admin ? `Adds another ${s.daily_limit} postings` : "";
  }
}

function showResult(r) {
  if (!r) return;
  const box = $("#run-status");
  box.className = "run-status" + (r.ok ? " ok" : "");
  let html = esc(r.message);
  if (r.ai) html += `<div class="sources-line">AI: ${esc(r.ai)}</div>`;
  if (r.sources) {
    const parts = Object.entries(r.sources).map(([k, v]) =>
      `${esc(state.sources[k]?.name || k)} ${v.ok ? v.count : "failed"}${v.error ? " ⚠" : ""}`);
    const errs = Object.entries(r.sources).filter(([, v]) => v.error).map(([k, v]) => `${esc(state.sources[k]?.name || k)}: ${esc(v.error)}`);
    html += `<div class="sources-line">Fetched: ${parts.join(" · ")}</div>`;
    if (errs.length) html += `<div class="sources-line">${errs.join("<br>")}</div>`;
  }
  box.innerHTML = html;
}

$("#run-btn").addEventListener("click", async () => {
  try {
    await api("/api/run", { method: "POST" });
    await refreshStatus();
  } catch (e) { toast(e.message); }
});

// ------------------------------------------------------------------ today / batch
function scoreClass(n) { return n >= 75 ? "good" : n >= 55 ? "mid" : "low"; }

function ago(iso) {
  if (!iso) return "";
  const d = (Date.now() - new Date(iso).getTime()) / 86400000;
  if (d < 1 / 24) return "just now";
  if (d < 1) return `${Math.round(d * 24)}h ago`;
  return `${Math.round(d)}d ago`;
}

async function loadBatch() {
  const day = state.day;
  const [batch, s] = await Promise.all([api(`/api/batch${day ? `?day=${day}` : ""}`), refreshStatus()]);
  state.batch = batch;
  const all = batch.groups.flatMap((g) => g.jobs);
  const applied = all.filter((j) => j.status === "applied").length;
  const isToday = !day || day === s.today;
  $("#day-title").textContent = isToday ? "Today" : new Date(day + "T12:00").toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
  $("#run-btn").classList.toggle("hidden", !isToday);
  const total = all.length;
  $("#progress-bar").style.width = total ? `${(100 * applied) / total}%` : "0";
  let txt = `${applied} of ${total} applied`;
  if (isToday) {
    if (!s.admin) txt += ` · ${total} of ${s.daily_limit} daily postings delivered`;
    if (s.next_run) txt += ` · next automatic run ${new Date(s.next_run).toLocaleString(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" })}`;
  }
  $("#progress-text").textContent = txt;
  renderGroups();
}

function renderGroups() {
  const hide = $("#hide-done").checked;
  const wrap = $("#groups");
  const groups = state.batch.groups;
  if (!groups.length) {
    const noResumes = state.status && state.status.active_resumes === 0;
    wrap.innerHTML = `<div class="empty card">${noResumes
      ? `<h2>Start by uploading a resume</h2><p>Add one or more versions on the <a href="#" data-go="resumes">Resumes</a> page, then press <b>Find jobs now</b>.</p>`
      : state.day ? `<h2>Nothing delivered that day</h2>`
      : `<h2>No postings yet today</h2><p>Press <b>Find jobs now</b>, or wait for the automatic daily run.</p>`}</div>`;
    $$("[data-go]", wrap).forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); show(a.dataset.go); }));
    return;
  }
  // One resume at a time, picked from a dropdown in the group heading.
  if (!groups.some((g) => g.resume_id === state.resumeId)) state.resumeId = groups[0].resume_id;
  const g = groups.find((x) => x.resume_id === state.resumeId);
  const left = (x) => x.jobs.filter((j) => !["applied", "skipped"].includes(j.status)).length;
  const jobs = g.jobs.filter((j) => !hide || !["applied", "skipped"].includes(j.status));
  wrap.innerHTML = `<section class="group" data-resume="${g.resume_id}">
    <div class="group-head">
      <div class="resume-picker">
        <select id="resume-select" aria-label="Resume">
          ${groups.map((x) => `<option value="${x.resume_id}"${x.resume_id === g.resume_id ? " selected" : ""}>${esc(x.label)}  (${left(x)} left)</option>`).join("")}
        </select>
      </div>
      <span class="spacer"></span>
      <button class="ghost" data-copy="${esc(g.path)}" title="${esc(g.path)}">Copy file path</button>
      <a class="ghost" href="/api/resumes/${g.resume_id}/file"><button class="ghost" type="button">Download</button></a>
    </div>
    ${jobs.length ? jobs.map((j) => jobCard(j, g)).join("") : `<p class="muted small">All done for this resume.</p>`}
  </section>`;
  $("#resume-select").addEventListener("change", (e) => { pickResume(Number(e.target.value)); e.target.blur(); });
  wireCards();
  focusCard(Math.min(state.focus, $$(".job").length - 1));
}

function jobCard(j, g) {
  const via = state.sources[j.source]?.name || j.source;
  const statusTag = j.status !== "new" ? `<div class="status-tag ${j.status}">${{ applied: "✓ Applied", skipped: "Skipped", opened: "Opened" }[j.status]}</div>` : "";
  return `<article class="job card ${j.status}" data-id="${j.id}" data-path="${esc(g.path)}" data-apply="${esc(safeUrl(j.apply_url))}">
    <div class="score ${scoreClass(j.score)}" title="${{ ai: "Scored by Claude", local: "Scored by the AI on this Mac" }[j.method] || "Pre-score: keywords, titles and requirements"}">${j.score}%</div>
    <div>
      <h3><a href="${esc(safeUrl(j.url))}" target="_blank" rel="noopener">${esc(j.title)}</a></h3>
      <div class="meta">${esc(j.company)}${j.location ? " · " + esc(j.location) : ""} · posted ${ago(j.posted_at)} ·
        via <a href="${esc(safeUrl(j.url))}" target="_blank" rel="noopener">${esc(via)}</a>${["ai", "local"].includes(j.method) ? " · AI read" : ""}</div>
      ${j.source === "adzuna" ? `<a class="adzuna-badge" href="https://www.adzuna.com" target="_blank" rel="noopener">Jobs by <b>Adzuna</b></a>` : ""}
      ${(j.flags || []).length ? `<div class="reqs">${j.flags.map((f) => `<span class="req ${esc(f.kind)}">${esc(f.text)}</span>`).join("")}</div>` : ""}
      <p class="why">${esc(j.summary)}</p>
      <div class="chips">${j.matched.map((m) => `<span class="chip">${esc(m)}</span>`).join("")}${j.missing.map((m) => `<span class="chip miss" title="Not shown on your resume">${esc(m)}</span>`).join("")}</div>
    </div>
    <div class="actions">
      ${statusTag}
      <button class="primary" data-act="apply">Apply ↗</button>
      ${j.status === "applied" ? `<button data-act="new">Undo</button>` : `<button data-act="applied">Mark applied</button>`}
      ${j.status === "skipped" ? `<button class="ghost" data-act="new">Unskip</button>` : `<button class="ghost" data-act="skipped">Skip</button>`}
      <button class="ghost" data-act="details">Details</button>
    </div>
  </article>`;
}

function wireCards() {
  $$("[data-copy]").forEach((b) => b.addEventListener("click", async () => {
    toast((await copy(b.dataset.copy)) ? "Resume file path copied" : b.dataset.copy, 3000);
  }));
  $$(".job").forEach((card, i) => {
    card.addEventListener("click", (e) => {
      focusCard(i);
      const act = e.target.closest("[data-act]")?.dataset.act;
      if (act) doAction(card, act);
    });
  });
}

function findJob(id) {
  for (const g of state.batch.groups) for (const j of g.jobs) if (j.id === id) return j;
}

async function setStatus(card, status) {
  const id = Number(card.dataset.id);
  await api(`/api/matches/${id}`, { method: "PATCH", body: JSON.stringify({ status }) });
  findJob(id).status = status;
}

async function doAction(card, act) {
  try {
    if (act === "apply") {
      window.open(card.dataset.apply, "_blank", "noopener");
      const copied = await copy(card.dataset.path);
      toast(copied ? "Opened. Resume path copied: ⌘⇧G in the upload dialog, paste, Return." : "Opened the application.", 3500);
      if (findJob(Number(card.dataset.id)).status === "new") await setStatus(card, "opened");
      rerenderKeepingFocus();
    } else if (act === "details") {
      let d = $(".details", card);
      if (d) { d.remove(); return; }
      const { description } = await api(`/api/jobs/${card.dataset.id}`);
      d = document.createElement("div");
      d.className = "details";
      d.textContent = description || "No description provided.";
      card.appendChild(d);
    } else {
      await setStatus(card, act);
      if (act === "applied") toast("Marked applied");
      rerenderKeepingFocus(act === "applied" || act === "skipped");
      if (act === "applied") refreshProgress();
    }
  } catch (e) { toast(e.message); }
}

function refreshProgress() {
  const all = state.batch.groups.flatMap((g) => g.jobs);
  const applied = all.filter((j) => j.status === "applied").length;
  $("#progress-bar").style.width = all.length ? `${(100 * applied) / all.length}%` : "0";
  $("#progress-text").textContent = $("#progress-text").textContent.replace(/^\d+ of \d+ applied/, `${applied} of ${all.length} applied`);
}

function rerenderKeepingFocus(advanced = false) {
  const hide = $("#hide-done").checked;
  const keep = advanced && hide ? state.focus : state.focus; // the next card slides into the same slot
  renderGroups();
  focusCard(Math.min(keep, $$(".job").length - 1));
}

function focusCard(i) {
  const cards = $$(".job");
  if (!cards.length) return;
  i = Math.max(0, Math.min(i, cards.length - 1));
  state.focus = i;
  cards.forEach((c, k) => c.classList.toggle("focused", k === i));
}

function pickResume(id) {
  state.resumeId = id;
  localStorage.setItem("resumeId", id);
  state.focus = 0;
  renderGroups();
  window.scrollTo({ top: 0 });
}

$("#hide-done").addEventListener("change", () => renderGroups());

document.addEventListener("keydown", (e) => {
  if (state.view !== "today" || e.metaKey || e.ctrlKey || e.altKey) return;
  if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return;
  // 1-9 switch resume
  const groups = state.batch?.groups || [];
  if (/^[1-9]$/.test(e.key) && groups[Number(e.key) - 1]) { pickResume(groups[Number(e.key) - 1].resume_id); e.preventDefault(); return; }
  const cards = $$(".job");
  if (!cards.length) return;
  const card = cards[state.focus];
  const map = { a: "apply", d: "applied", s: "skipped", u: "new", o: "details" };
  if (e.key === "j" || e.key === "ArrowDown") { focusCard(state.focus + 1); cards[state.focus]?.scrollIntoView({ block: "nearest" }); e.preventDefault(); }
  else if (e.key === "k" || e.key === "ArrowUp") { focusCard(state.focus - 1); cards[state.focus]?.scrollIntoView({ block: "nearest" }); e.preventDefault(); }
  else if (map[e.key] && card) { doAction(card, map[e.key]); e.preventDefault(); }
});

// ------------------------------------------------------------------ history
async function loadHistory() {
  const days = await api("/api/dates");
  const el = $("#history-list");
  if (!days.length) { el.innerHTML = `<div class="empty card"><h2>No batches yet</h2></div>`; return; }
  el.innerHTML = days.map((d) => `<div class="day card" data-day="${d.batch_date}">
    <strong>${new Date(d.batch_date + "T12:00").toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric" })}</strong>
    <span class="muted">${d.total} postings · ${d.applied || 0} applied · ${d.skipped || 0} skipped</span></div>`).join("");
  $$(".day", el).forEach((d) => d.addEventListener("click", () => show("today", d.dataset.day)));
}

// ------------------------------------------------------------------ resumes
const list = (s) => s.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);

async function loadResumes() {
  const rs = await api("/api/resumes");
  const el = $("#resume-list");
  if (!rs.length) { el.innerHTML = `<div class="empty card"><h2>No resumes yet</h2><p>Upload your first version above.</p></div>`; return; }
  el.innerHTML = rs.map((r) => `<div class="resume card ${r.active ? "" : "inactive"}" data-id="${r.id}">
    <div class="resume-head">
      <input class="label" value="${esc(r.label)}" aria-label="Resume name">
      <label class="check small"><input type="checkbox" class="active" ${r.active ? "checked" : ""}> Active</label>
    </div>
    <div class="path">${esc(r.path)}</div>
    <div class="facts muted small">${r.facts.years != null ? `About ${r.facts.years} years of experience (from the dates on this resume)` : "No work dates found"}${r.facts.degree ? ` · ${esc({ "high school": "High school", associate: "Associate", bachelor: "Bachelor's", master: "Master's", phd: "PhD" }[r.facts.degree])}${r.facts.degree_in_progress ? " (in progress)" : ""}` : ""}</div>
    <label class="field">Target job titles (used as searches on the job boards)</label>
    <textarea class="titles" rows="2">${esc(r.target_titles.join(", "))}</textarea>
    <label class="field">Keywords (most important first)</label>
    <textarea class="keywords" rows="3">${esc(r.keywords.join(", "))}</textarea>
    <div class="foot">
      <button class="primary save">Save</button>
      <button class="reprofile" title="Re-read the resume and suggest titles and keywords again">Re-extract</button>
      <a href="/api/resumes/${r.id}/file"><button type="button">Download</button></a>
      <span class="muted small">${r.matches} matched · ${r.applied || 0} applied · from ${esc(r.filename)}</span>
      <span class="spacer"></span>
      <button class="ghost danger delete">Delete</button>
    </div>
  </div>`).join("");

  $$(".resume", el).forEach((card) => {
    const id = card.dataset.id;
    const patch = (body) => api(`/api/resumes/${id}`, { method: "PATCH", body: JSON.stringify(body) });
    $(".save", card).addEventListener("click", async () => {
      await patch({ label: $(".label", card).value, target_titles: list($(".titles", card).value), keywords: list($(".keywords", card).value) });
      toast("Saved");
    });
    $(".active", card).addEventListener("change", async (e) => { await patch({ active: e.target.checked }); loadResumes(); });
    $(".reprofile", card).addEventListener("click", async (e) => {
      e.target.disabled = true; e.target.textContent = "Reading…";
      try {
        const r = await api(`/api/resumes/${id}/reprofile`, { method: "POST" });
        toast(r.profiled_with === "ai" ? "Updated with Claude's suggestions" : "Updated from keyword matching");
        loadResumes();
      } catch (err) { toast(err.message); e.target.disabled = false; e.target.textContent = "Re-extract"; }
    });
    $(".delete", card).addEventListener("click", async () => {
      if (!confirm("Delete this resume and every posting matched to it? To keep the history, untick Active instead.")) return;
      await api(`/api/resumes/${id}`, { method: "DELETE" });
      loadResumes();
    });
  });
}

const fileInput = $("#file-input");
const drop = $("#drop");
fileInput.addEventListener("change", () => {
  const f = fileInput.files[0];
  $("#file-name").textContent = f ? f.name : "";
  if (f && !$("#label-input").value) $("#label-input").value = f.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ");
});
["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (e) => {
  if (e.dataTransfer.files.length) { fileInput.files = e.dataTransfer.files; fileInput.dispatchEvent(new Event("change")); }
});
$("#upload-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = fileInput.files[0];
  if (!f) return toast("Choose a file first");
  const fd = new FormData();
  fd.append("file", f);
  fd.append("label", $("#label-input").value);
  const btn = $("#upload-btn");
  btn.disabled = true; btn.textContent = "Reading resume…";
  try {
    const r = await api("/api/resumes", { method: "POST", body: fd });
    toast(`Uploaded "${r.label}" · ${r.keywords.length} keywords, ${r.target_titles.length} titles${r.profiled_with === "ai" ? " (via Claude)" : ""}`, 3500);
    e.target.reset(); $("#file-name").textContent = "";
    loadResumes();
  } catch (err) { toast(err.message, 4000); }
  btn.disabled = false; btn.textContent = "Upload";
});

// ------------------------------------------------------------------ settings
async function loadSettings() {
  const [s, st] = await Promise.all([api("/api/settings"), refreshStatus()]);
  const form = $("#settings-form");
  for (const el of form.elements) {
    if (!el.name || !(el.name in s)) continue;
    if (el.type === "checkbox") el.checked = !!s[el.name];
    else el.value = el.name === "max_postings" && !s[el.name] ? "" : s[el.name];
  }
  updatePreview();
  if (st.company_count) $("#company-count").textContent = st.company_count;
  $("#source-toggles").innerHTML = Object.entries(s.sources).map(([k, on]) =>
    `<label class="check"><input type="checkbox" data-source="${k}" ${on ? "checked" : ""}> ${esc(st.sources[k]?.name || k)}</label>`).join("");
  await loadAI(s);
  loadKeys();
}

// ------------------------------------------------------------------ AI provider
const PROVIDER_NAMES = { ollama: "Ollama on this Mac (free, private)", anthropic: "Anthropic Claude (your API key)", off: "Off (keywords and meaning only)" };
let aiInfo = null;
let pullTimer = null;

async function loadAI(s) {
  aiInfo = await api("/api/ai");
  const prov = $("#ai-provider");
  prov.innerHTML = aiInfo.providers.map((p) => `<option value="${esc(p.id)}">${esc(PROVIDER_NAMES[p.id] || p.name)}</option>`).join("");
  prov.value = s.ai_provider;
  const o = aiInfo.ollama;
  const have = new Set(o.models.map((m) => m.name));
  const opts = o.models.map((m) => ({ name: m.name, label: `${m.name} · ${m.size_gb} GB` }));
  for (const r of o.recommended) if (!have.has(r.name)) opts.push({ name: r.name, label: `${r.name} · ${r.size} · not downloaded` });
  if (s.ollama_model && !opts.some((x) => x.name === s.ollama_model)) opts.push({ name: s.ollama_model, label: `${s.ollama_model} · not downloaded` });
  $("#ollama-model").innerHTML = opts.map((x) => `<option value="${esc(x.name)}">${esc(x.label)}</option>`).join("");
  $("#ollama-model").value = s.ollama_model;
  renderAI();
  if (o.pull?.active && !pullTimer) watchPull();
}

function renderAI() {
  if (!aiInfo) return;
  const prov = $("#ai-provider").value;
  const model = $("#ollama-model").value;
  const o = aiInfo.ollama;
  const pull = o.pull || {};
  const installed = o.models.some((m) => m.name === model);
  $("#ollama-box").classList.toggle("hidden", prov !== "ollama");
  $("#keys-card").classList.toggle("hidden", prov !== "anthropic");
  const btn = $("#ollama-action");
  let help = "", action = "";
  if (!o.installed) help = "Ollama isn't installed. Get it free from ollama.com, then come back here.";
  else if (!o.running) { help = "Ollama isn't running. LockedIn starts it when a batch runs."; action = "start"; }
  else if (pull.active) help = `Downloading ${pull.model}: ${pull.total ? Math.round((100 * pull.completed) / pull.total) + "%" : pull.status}…`;
  else if (pull.status === "error") { help = `Download failed: ${pull.error}`; action = "pull"; }
  else if (!installed) { help = `${model} isn't downloaded yet.`; action = "pull"; }
  else help = "Runs on this Mac: free, and your resume never leaves your computer.";
  $("#ollama-help").textContent = help;
  btn.classList.toggle("hidden", !action);
  btn.dataset.action = action;
  btn.textContent = action === "start" ? "Start Ollama" : `Download ${model}`;
  $("#pull-progress").classList.toggle("hidden", !pull.active);
  $("#pull-bar").style.width = pull.total ? `${(100 * pull.completed) / pull.total}%` : "0";
  const st = aiInfo.status;
  $("#ai-help").textContent = prov !== aiInfo.status.provider
    ? "Save settings to switch."
    : st.available ? `${st.provider_label}${st.model ? ` (${st.model})` : ""} reads the whole posting for the best matches and writes each score's explanation.`
    : `${st.reason || "AI unavailable."} Until then, scores come from keywords, titles and requirements.`;
}

function watchPull() {
  clearInterval(pullTimer);
  pullTimer = setInterval(async () => {
    aiInfo = await api("/api/ai");
    renderAI();
    if (!aiInfo.ollama.pull?.active) {
      clearInterval(pullTimer); pullTimer = null;
      if (aiInfo.ollama.pull?.status === "done") { toast("Model downloaded ✓"); loadSettings(); }
    }
  }, 1000);
}

$("#ai-provider").addEventListener("change", renderAI);
$("#ollama-model").addEventListener("change", renderAI);
$("#ollama-action").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    if (btn.dataset.action === "start") { btn.textContent = "Starting…"; await api("/api/ai/ollama/start", { method: "POST" }); loadSettings(); }
    else { await api("/api/ai/ollama/pull", { method: "POST", body: JSON.stringify({ model: $("#ollama-model").value }) }); watchPull(); }
  } catch (err) { toast(err.message, 5000); }
  btn.disabled = false;
});

// ------------------------------------------------------------------ your own API key
async function loadKeys() {
  const all = await api("/api/keys");
  renderAdzuna(all);
  const k = { ...all, providers: all.providers.filter((p) => p.kind === "ai") };
  const form = $("#key-form");
  const sel = form.elements.provider;
  if (!sel.options.length) sel.innerHTML = k.providers.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("");
  const p = k.providers.find((x) => x.id === sel.value) || k.providers[0];
  form.elements.key.placeholder = p.hint;
  $("#key-get").href = safeUrl(p.get_key_url);
  const saved = k.keys[sel.value];
  $("#key-status").innerHTML = saved
    ? `<div class="key-saved"><span class="dot"></span><div><b>${esc(saved.name)} key saved</b> <code>••••${esc(saved.last4)}</code>
         <div class="muted small">Saved ${esc(when(saved.saved_at))}${saved.verified_at ? ` · last checked ${esc(when(saved.verified_at))}` : ""}</div></div>
         <span class="spacer"></span><button type="button" class="ghost" data-key="check">Check again</button><button type="button" class="ghost danger" data-key="forget">Remove</button></div>`
    : `<p class="muted small">No key saved yet.</p>`;
  form.elements.save.textContent = saved ? "Replace key" : "Save key";
  for (const el of form.elements) el.disabled = !k.allowed;
  $("#key-locked").classList.toggle("hidden", k.allowed);
  $$("[data-key]").forEach((b) => b.addEventListener("click", () => keyAction(b.dataset.key, sel.value, b)));
}

function when(sqlTime) {
  // SQLite gives UTC as "YYYY-MM-DD HH:MM:SS"
  return new Date(sqlTime.replace(" ", "T") + "Z").toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

async function keyAction(action, provider, btn) {
  if (action === "forget" && !confirm("Remove your saved API key? Claude scoring stops until you add one again.")) return;
  btn.disabled = true;
  try {
    if (action === "check") { await api(`/api/keys/${encodeURIComponent(provider)}/check`, { method: "POST" }); toast("Key works ✓"); }
    else { await api(`/api/keys/${encodeURIComponent(provider)}`, { method: "DELETE" }); toast("Key removed"); }
  } catch (e) { toast(e.message, 5000); }
  await refreshStatus();
  loadSettings();
}

$("#key-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  const input = form.elements.key;
  const key = input.value.trim();
  input.value = ""; // never leave the key sitting in the page
  if (!key) return;
  const btn = form.elements.save;
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = "Checking with Anthropic…";
  $("#key-error").textContent = "";
  try {
    await api(`/api/keys/${encodeURIComponent(form.elements.provider.value)}`, { method: "PUT", body: JSON.stringify({ key }) });
    toast("Key saved and working ✓");
    await refreshStatus();
    loadSettings();
  } catch (err) {
    $("#key-error").textContent = err.message;
  } finally { btn.disabled = false; btn.textContent = label; }
});
$("#key-form").elements.provider.addEventListener("change", loadKeys);

// ------------------------------------------------------------------ Adzuna keys
function renderAdzuna(k) {
  const saved = k.keys.adzuna;
  $("#adzuna-status").innerHTML = saved
    ? `<div class="key-saved"><span class="dot"></span><div><b>Adzuna keys saved</b> <code>••••${esc(saved.last4)}</code>
         <div class="muted small">Saved ${esc(when(saved.saved_at))}${saved.verified_at ? ` · last checked ${esc(when(saved.verified_at))}` : ""}</div></div>
         <span class="spacer"></span><button type="button" class="ghost" data-adzuna="check">Check again</button><button type="button" class="ghost danger" data-adzuna="forget">Remove</button></div>`
    : `<p class="muted small">No keys saved yet.</p>`;
  const form = $("#adzuna-form");
  form.elements.save.textContent = saved ? "Replace keys" : "Save keys";
  for (const el of form.elements) el.disabled = !k.allowed;
  $("#adzuna-locked").classList.toggle("hidden", k.allowed);
  $$("[data-adzuna]").forEach((b) => b.addEventListener("click", async () => {
    if (b.dataset.adzuna === "forget" && !confirm("Remove your Adzuna keys? Adzuna postings stop until you add them again.")) return;
    b.disabled = true;
    try {
      if (b.dataset.adzuna === "check") { await api("/api/keys/adzuna/check", { method: "POST" }); toast("Keys work ✓"); }
      else { await api("/api/keys/adzuna", { method: "DELETE" }); toast("Keys removed"); }
    } catch (e) { toast(e.message, 5000); }
    loadKeys();
  }));
}
$("#adzuna-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  const key = `${form.elements.app_id.value.trim()}:${form.elements.app_key.value.trim()}`;
  form.elements.app_id.value = ""; form.elements.app_key.value = "";
  const btn = form.elements.save;
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = "Checking with Adzuna…";
  $("#adzuna-error").textContent = "";
  try {
    await api("/api/keys/adzuna", { method: "PUT", body: JSON.stringify({ key }) });
    toast("Adzuna keys saved and working ✓");
    loadKeys();
  } catch (err) {
    $("#adzuna-error").textContent = err.message;
  } finally { btn.disabled = false; btn.textContent = label; }
});

function settingsBody() {
  const body = { sources: {} };
  for (const el of $("#settings-form").elements) {
    if (el.dataset.source) body.sources[el.dataset.source] = el.checked;
    else if (el.name) body[el.name] = el.type === "checkbox" ? el.checked : el.type === "number" ? Number(el.value) : el.value;
  }
  return body;
}

$("#settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/settings", { method: "PUT", body: JSON.stringify(settingsBody()) });
    $("#settings-saved").textContent = "Saved ✓";
    setTimeout(() => ($("#settings-saved").textContent = ""), 2000);
  } catch (err) { toast(err.message); }
});

// Live count of what the next batch would go through, before you save.
const fmt = (n) => n.toLocaleString();
const fmtMinutes = (m) => (m < 60 ? `~${m} min` : `~${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ""}`);
let previewTimer = null, previewSeq = 0;

function updatePreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(async () => {
    const seq = ++previewSeq;
    try {
      const p = await api("/api/preview", { method: "POST", body: JSON.stringify(settingsBody()) });
      if (seq !== previewSeq) return; // a newer edit already asked
      const plus = p.at_least ? "+" : "";
      const goes = p.considered < p.pool
        ? `the newest <b>${fmt(p.considered)}</b> of ${fmt(p.pool)}${plus}`
        : `<b>${fmt(p.pool)}${plus}</b>`;
      let html = `Next batch goes through ${goes} postings`;
      if (p.ai && p.ai_reads) html += ` → ${esc(p.ai)} reads about <b>${fmt(p.ai_reads)}</b> (${fmtMinutes(p.ai_minutes)}; at most ${fmt(p.ai_cap)}, ${fmtMinutes(p.ai_cap_minutes)})`;
      else if (p.ai) html += ` → already read by ${esc(p.ai)}, no wait`;
      html += ` → you get <b>${fmt(Math.min(p.batch, p.considered))}</b> scoring ${p.min_score}%+.`;
      if (p.at_least) html += `<br><span class="muted">Your last fetch only looked back ${p.fetched_days} days; the next one will find more.</span>`;
      $("#batch-preview").innerHTML = html;
    } catch { $("#batch-preview").textContent = ""; }
  }, 300);
}

$("#settings-form").addEventListener("input", (e) => {
  if (!e.target.closest("#adzuna-card")) updatePreview();
});

// ------------------------------------------------------------------ boot
show("today");
// Notice scheduled runs too, not only ones started with the button.
setInterval(() => { if (!polling) refreshStatus().catch(() => {}); }, 30000);
