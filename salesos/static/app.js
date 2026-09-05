/* TRIO OS {Sonu · Manu · Seeba} dashboard — talks to the stdlib API, all relative URLs. */

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

/* ---------- theme (dark default; choice persists) ---------- */
const themeBtn = $("#theme-toggle");
function paintThemeBtn() {
  const dark = document.documentElement.dataset.theme !== "light";
  themeBtn.textContent = dark ? "☀️" : "🌙";
  themeBtn.title = dark ? "Switch to light mode" : "Switch to dark mode";
}
themeBtn.addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme !== "light";
  document.documentElement.dataset.theme = dark ? "light" : "dark";
  try { localStorage.setItem("trio-theme", dark ? "light" : "dark"); } catch (e) {}
  paintThemeBtn();
});
paintThemeBtn();

async function api(path, opts = {}) {
  if (opts.body && typeof opts.body !== "string") {
    opts.body = JSON.stringify(opts.body);
    opts.headers = { "Content-Type": "application/json" };
  }
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  return data;
}
const post = (path, body = {}) => api(path, { method: "POST", body });

function toast(msg, isErr = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (isErr ? " err" : "");
  clearTimeout(t._tm);
  t._tm = setTimeout(() => t.classList.add("hidden"), 4200);
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* ---------- tabs ---------- */
$$("nav button").forEach((b) => b.addEventListener("click", () => {
  $$("nav button").forEach((x) => x.classList.remove("active"));
  $$("main .tab").forEach((x) => x.classList.remove("active"));
  b.classList.add("active");
  $("#tab-" + b.dataset.tab).classList.add("active");
  refresh(b.dataset.tab);
}));

/* ---------- command ---------- */
async function loadStats() {
  const s = await api("/api/stats");
  const cards = [
    ["Prospects", s.prospects, ""], ["Audited", s.audited, ""],
    ["Drafts ready", s.drafts, "accent"], ["Approved", s.approved, "accent"],
    ["Sent total", s.sent_total, ""], ["Replies", s.replied, "good"],
    ["Calls booked", s.calls, "good"], ["Clients", s.clients, "good"],
    ["Suppressed", s.suppressed, "warn"], ["Bounced", s.bounced, "warn"],
  ];
  $("#stat-cards").innerHTML = cards.map(([l, n, c]) =>
    `<div class="card ${c}"><div class="num">${n}</div><div class="lbl">${l}</div></div>`).join("");
  $("#sent-today").textContent = `sent today ${s.sent_today}/${s.daily_cap}`;
  $("#queue-count").textContent = s.drafts || "";
  const kill = $("#kill");
  kill.classList.toggle("paused", s.paused);
  kill.textContent = s.paused ? "▶ RESUME" : "⛔ PAUSE ALL";
  $("#paused-banner").classList.toggle("hidden", !s.paused);
  $("#events").innerHTML = s.recent.map((e) =>
    `<div class="event"><time>${e.ts.slice(5, 16).replace("T", " ")}</time>
     <span class="act">${esc(e.action)}</span>
     <span>${esc((e.entity ? e.entity + " " + e.entity_id : "") + " " + (e.detail || ""))}</span></div>`
  ).join("") || `<p class="muted">No activity yet.</p>`;
}

$("#kill").addEventListener("click", async () => {
  const s = await api("/api/stats");
  await post("/api/kill", { paused: !s.paused });
  toast(!s.paused ? "⛔ GLOBAL PAUSE — every send is now blocked" : "▶ Resumed — safety gates still apply");
  loadStats();
});

async function seedDemo() {
  const r = await post("/api/demo-seed");
  toast(`Demo data loaded: ${r.leads} leads, ${r.drafts} drafts ready for review`);
  refresh("command");
}

async function draftFollowups() {
  const r = await post("/api/followups");
  toast(`Follow-ups drafted: ${r.created}`);
  loadStats();
}

async function sendApproved() {
  const limit = parseInt(prompt("Send how many approved messages?", "5") || "0", 10);
  if (!limit) return;
  const r = await post("/api/send", { limit });
  let msg = `Sent: ${r.sent}.`;
  if (r.blocked?.length) msg += ` Blocked: ${r.blocked.length} (safety engine).`;
  if (r.failed?.length) msg += ` Failed: ${r.failed.length}.`;
  toast(msg, !!(r.failed?.length));
  if (r.blocked?.length) console.log("blocked:", r.blocked);
  loadStats();
}

async function scanReplies() {
  const r = await post("/api/replies/scan");
  toast(r.ok ? `Replies auto-marked: ${r.marked.length ? r.marked.join(", ") : "none"}`
             : `IMAP not configured — mark replies manually in the Safety tab`, !r.ok);
  loadStats();
}

$("#add-lead-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target));
  const r = await post("/api/leads", body);
  if (r.ok) { toast(`Lead #${r.id} added`); e.target.reset(); refresh(); }
  else toast("Not added: " + r.error, true);
});

async function importCsv() {
  const csv = $("#csv-box").value.trim();
  if (!csv) return toast("Paste CSV first", true);
  const r = await post("/api/import", { csv });
  $("#import-result").textContent = r.ok
    ? ` +${r.added} added · ${r.dupes} dupes · ${r.invalid} invalid · ${r.suppressed} suppressed`
    : r.error;
  refresh();
}

/* ---------- leads ---------- */
async function loadLeads() {
  const q = $("#lead-search").value.trim();
  const status = $("#lead-status").value;
  const rows = await api(`/api/leads?q=${encodeURIComponent(q)}&status=${status}`);
  const tb = $("#leads-table tbody");
  tb.innerHTML = rows.map((l) => {
    const sc = l.score >= 70 ? "hi" : l.score >= 45 ? "md" : "lo";
    const auditBtn = l.audit_id
      ? `<a class="iconbtn" href="lead-report/${l.id}" target="_blank" style="color:var(--accent)">report ↗</a>`
      : `<button class="iconbtn" onclick="runAudit(${l.id}, this)">audit</button>`;
    return `<tr>
      <td><span class="score-pill score-${sc}">${l.score}</span></td>
      <td><b>${esc(l.company || "—")}</b><br><span class="muted">${esc(l.email)}</span></td>
      <td class="muted">${esc(l.website || "—")}</td>
      <td><span class="status ${l.status}">${l.status}</span></td>
      <td>${esc(l.opportunity || "—")}</td>
      <td>${l.audit_id ? "✓" : "—"}</td>
      <td class="muted">${esc(l.campaign_name || "—")}</td>
      <td class="muted">${l.follow_up_count}</td>
      <td style="white-space:nowrap">
        ${auditBtn}
        <button class="iconbtn" onclick="openLead(${l.id})">view</button>
      </td></tr>`;
  }).join("") || `<tr><td colspan="9" class="muted" style="padding:20px">No leads yet — add some on the Command tab or load the demo.</td></tr>`;
}

async function runAudit(id, btn) {
  btn.disabled = true; btn.textContent = "…";
  const r = await post(`/api/lead/${id}/audit`);
  if (r.ok) toast(`Audit done — overall ${r.audit.overall}/100 (${r.audit.source})`);
  else toast(r.error || "audit failed", true);
  loadLeads();
}

async function openLead(id) {
  const l = await api(`/api/lead/${id}`);
  const d = $("#lead-detail");
  const audit = l.audits?.[0];
  const scores = audit ? JSON.parse(audit.scores || "{}") : null;
  d.innerHTML = `
    <button class="close" onclick="$('#lead-detail').classList.add('hidden')">✕ close</button>
    <h3>${esc(l.company || l.email)}</h3>
    <div class="chips">
      <span class="chip">${esc(l.email)}</span>
      <span class="chip">${esc(l.website || "no website")}</span>
      <span class="chip">status: ${l.status}</span>
      <span class="chip">score: ${l.score}</span>
      <span class="chip">fit: ${esc(l.opportunity || "?")}</span>
    </div>
    <p class="muted">${esc(l.service_fit || "")}</p>
    ${scores ? `<h3>Latest audit (${audit.source}) — ${scores.overall}/100</h3>
    <div class="mini-bars">${["performance", "mobile", "seo", "ux", "best_practices"].map((k) =>
      `<div class="mini-bar"><span>${k.replace("_", " ")}</span>
       <span class="track"><span class="fill" style="width:${scores[k]}%"></span></span>
       <b>${scores[k]}</b></div>`).join("")}</div>
    <a class="iconbtn" href="lead-report/${l.id}" target="_blank" style="color:var(--accent)">open 1-page report ↗</a>` : ""}
    <h3 style="margin-top:18px">Messages</h3>
    ${(l.messages || []).map((m) =>
      `<div class="event"><span class="act">${m.kind}</span><span>${m.status}</span>
       <span class="muted">${esc(m.subject)}</span></div>`).join("") || `<p class="muted">none yet</p>`}
    <h3 style="margin-top:18px">Actions</h3>
    <div class="actions">
      <button onclick="post('/api/replies/mark',{email:'${esc(l.email)}'}).then(()=>{toast('Marked as replied — automation stopped');openLead(${l.id});loadStats();})">📬 They replied — stop automation</button>
      <button class="danger" onclick="if(confirm('Suppress ${esc(l.email)} forever?'))post('/api/suppression',{email:'${esc(l.email)}'}).then(()=>{toast('Suppressed forever');$('#lead-detail').classList.add('hidden');refresh();})">🚫 Suppress forever</button>
    </div>`;
  d.classList.remove("hidden");
}

/* ---------- queue ---------- */
async function loadQueue() {
  const status = $("#queue-status").value;
  const rows = await api(`/api/messages?status=${status}`);
  const list = $("#queue-list");
  list.innerHTML = rows.map((m) => `
    <div class="qcard">
      <div class="qhead">
        <span class="kind">${m.kind}</span>
        <span class="to">${esc(m.email)}</span>
        <span class="muted">${esc(m.company || m.website || "")}</span>
        <span class="camp">${esc(m.campaign_name)} · score ${m.score}</span>
      </div>
      <input class="qsub" id="sub-${m.id}" value="${esc(m.subject)}" ${status !== "DRAFT" ? "disabled" : ""}>
      <textarea class="qbody" id="body-${m.id}" ${status !== "DRAFT" ? "disabled" : ""}>${esc(m.body)}</textarea>
      <div class="qfoot">
        ${status === "DRAFT" ? `
          <button class="ghost" onclick="saveDraft(${m.id})">💾 Save edits</button>
          <button class="primary" onclick="approveMsg(${m.id})">✓ Approve</button>
          <button class="danger" onclick="cancelMsg(${m.id})">✕ Cancel</button>` : ""}
        ${status === "APPROVED" ? `<button class="primary" onclick="sendApproved()">🚀 Send now</button>` : ""}
        ${m.error ? `<span style="color:var(--bad)">${esc(m.error)}</span>` : ""}
        <span class="provider">by ${esc(m.provider || "?")} · ${m.sent_at ? "sent " + m.sent_at.slice(0, 10) : "created " + (m.created_at || "").slice(0, 10)}</span>
      </div>
    </div>`).join("") || `<div class="panel muted">Nothing here. ${status === "DRAFT" ? "Pick a campaign above and hit “Draft outreach”." : ""}</div>`;

  const camps = await api("/api/campaigns");
  $("#draft-campaign").innerHTML =
    camps.map((c) => `<option value="${c.id}">${esc(c.name)} (${c.status})</option>`).join("")
    || `<option value="">— create a campaign first —</option>`;
}

async function createDrafts() {
  const camp = $("#draft-campaign").value;
  if (!camp) return toast("Create a campaign first", true);
  const limit = parseInt($("#draft-limit").value || "5", 10);
  const r = await post("/api/drafts", { campaign: camp, limit });
  toast(`Drafts created: ${r.created}${r.skipped?.length ? ` · skipped ${r.skipped.length} (safety)` : ""}`);
  loadQueue(); loadStats();
}

async function saveDraft(id) {
  const r = await post(`/api/messages/${id}/edit`,
    { subject: $(`#sub-${id}`).value, body: $(`#body-${id}`).value });
  toast(r.ok ? "Draft saved" : r.error, !r.ok);
}
async function approveMsg(id) {
  const r = await post(`/api/messages/${id}/approve`);
  toast(r.ok ? "Approved — send from the Command tab when ready" : "Blocked: " + r.error, !r.ok);
  loadQueue(); loadStats();
}
async function cancelMsg(id) {
  await post(`/api/messages/${id}/cancel`);
  toast("Draft canceled");
  loadQueue(); loadStats();
}

/* ---------- campaigns ---------- */
async function loadCampaigns() {
  const rows = await api("/api/campaigns");
  $("#campaigns-list").innerHTML = rows.map((c) => `
    <div class="panel">
      <h2>${esc(c.name)} <span class="status ${c.status === "ACTIVE" ? "REPLIED" : "LOST"}">${c.status}</span></h2>
      <p class="muted">${esc(c.description || "")}</p>
      <p>Sent today: <b>${c.sent_today}/${c.daily_cap}</b> ·
         drafts ${c.messages.DRAFT || 0} · approved ${c.messages.APPROVED || 0} · sent ${c.messages.SENT || 0}</p>
      <div class="actions" style="grid-template-columns:1fr 1fr 1fr;display:grid">
        <button onclick="campAction(${c.id},'pause')">⏸ Pause</button>
        <button onclick="campAction(${c.id},'resume')">▶ Resume</button>
        <button class="danger" onclick="campAction(${c.id},'stop')">⏹ Stop</button>
      </div>
    </div>`).join("") || `<p class="muted">No campaigns yet.</p>`;
}
async function campAction(id, action) {
  await post(`/api/campaigns/${id}/${action}`);
  toast(`Campaign ${action}d`);
  loadCampaigns(); loadStats();
}
$("#campaign-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target));
  await post("/api/campaigns", body);
  toast("Campaign created");
  e.target.reset();
  loadCampaigns();
});

/* ---------- safety ---------- */
async function loadSafety() {
  const sup = await api("/api/suppression");
  $("#suppression-list").innerHTML = sup.map((s) =>
    `<div class="event"><span>🚫</span><span>${esc(s.email)}</span>
     <span class="muted">${esc(s.reason)} · ${s.created_at.slice(0, 10)}</span></div>`).join("")
    || `<p class="muted" style="margin-top:10px">Empty — good. This only grows when someone asks out.</p>`;
  const mbs = await api("/api/mailboxes");
  $("#mailboxes-list").innerHTML = mbs.map((m) =>
    `<div class="event" style="align-items:center">
       <span>✉️</span><span>${esc(m.email)}</span>
       <span class="muted">${m.sent_today}/${m.daily_cap} today · ${m.status}</span>
       <button class="iconbtn" onclick="mailboxToggle('${esc(m.email)}','${m.status === "ACTIVE" ? "PAUSED" : "ACTIVE"}')">
         ${m.status === "ACTIVE" ? "pause" : "resume"}</button></div>`).join("")
    || `<p class="muted" style="margin-top:10px">No mailboxes registered — sending uses the default identity in Settings.</p>`;
}
async function mailboxToggle(email, action) {
  await post("/api/mailboxes", { email, action });
  loadSafety();
}
$("#suppress-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target));
  if (!confirm(`Suppress ${body.email} FOREVER? This blocks every campaign, past and future.`)) return;
  await post("/api/suppression", body);
  toast(`${body.email} suppressed forever`);
  e.target.reset();
  loadSafety(); loadStats();
});
$("#mailbox-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  await post("/api/mailboxes", Object.fromEntries(new FormData(e.target)));
  toast("Mailbox saved");
  e.target.reset();
  loadSafety();
});
$("#reply-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = new FormData(e.target).get("email");
  const r = await post("/api/replies/mark", { email });
  toast(r.ok ? `Automation stopped for ${email} — your conversation now` : r.error, !r.ok);
  e.target.reset();
  loadStats();
});
$("#bounce-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target));
  await post("/api/bounces/mark", body);
  toast(`${body.email} marked as bounced — suppressed forever`);
  e.target.reset();
  loadSafety(); loadStats();
});

/* ---------- settings ---------- */
const SETTING_LABELS = {
  from_name: "Your name (sign-off)", from_email: "From email",
  agency_name: "Agency name", agency_site: "Agency website", booking_link: "Booking link",
  default_daily_cap: "Global daily send cap", follow_up_delay_days: "Follow-up delay (days)",
  max_follow_ups: "Max follow-ups per lead", sender_mode: "Sender backend (outbox|smtp)",
  copy_mode: "Copy mode (template|openai|handoff)",
};
async function loadSettings() {
  const s = await api("/api/settings");
  $("#settings-form").innerHTML = Object.keys(SETTING_LABELS).map((k) =>
    `<label>${SETTING_LABELS[k]}</label><input name="${k}" value="${esc(s[k] ?? "")}">`).join("");
}
async function saveSettings() {
  const body = Object.fromEntries(new FormData($("#settings-form")));
  await post("/api/settings", body);
  $("#settings-saved").textContent = " saved ✓";
  setTimeout(() => ($("#settings-saved").textContent = ""), 2500);
}

/* ---------- report route helper (pretty 1-pager) ---------- */
// The auditor writes HTML files under data/reports; expose latest per lead.
async function noop() {}

/* ---------- boot ---------- */
function refresh(tab) {
  const t = tab || $$("nav button.active")[0]?.dataset.tab || "command";
  loadStats();
  if (t === "leads") loadLeads();
  if (t === "queue") loadQueue();
  if (t === "campaigns") loadCampaigns();
  if (t === "safety") loadSafety();
  if (t === "settings") loadSettings();
}
loadStats();
loadLeads();
setInterval(() => { const t = $$("nav button.active")[0]?.dataset.tab; if (t === "command") loadStats(); }, 8000);
