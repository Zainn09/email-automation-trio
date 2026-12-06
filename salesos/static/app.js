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
  try { localStorage.setItem("trio-theme", dark ? "light" : "dark"); } catch (e) { }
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
    ["Retries due", s.retries_due || 0, s.retries_due ? "warn" : ""],
    ["MRR", "$" + (s.mrr || 0).toLocaleString(), "good"],
    ["Care reviews", s.care_reviews_due || 0, s.care_reviews_due ? "warn" : ""],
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
  if (!csv) return toast("Choose or paste a CSV first — or press “See the CSV format”", true);
  const r = await post("/api/import", { csv });
  $("#import-result").textContent = r.ok
    ? ` +${r.added} added · ${r.dupes} dupes · ${r.invalid} invalid · ${r.suppressed} suppressed`
    : (r.error || "import failed") + (r.error && r.error.includes("email column") ? " — press “See the CSV format”" : "");
  if (!r.ok) toast(r.error || "import failed", true);
  refresh();
}

/* ---------- CSV file import + format help ---------- */
const CSV_TEMPLATE =
`email,name,company,website,phone,industry,country,source,notes
owner@theshop.com,Jane,The Shop,theshop.com,+15550100,retail,US,google-maps,
hello@fernandofitness.es,Fernando,Fernando Fitness,fernandofitness.es,,fitness,ES,instagram,met at expo`;

function toggleCsvFormat() {
  $("#csv-format").classList.toggle("hidden");
}

function downloadCsvTemplate() {
  const blob = new Blob(["\ufeff" + CSV_TEMPLATE], { type: "text/csv;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "trio-leads-template.csv";
  document.body.appendChild(a); a.click(); a.remove();
  URL.revokeObjectURL(a.href);
  toast("Template downloaded — open it in Excel / Sheets, fill, save as CSV");
}

function looksLikeCsv(text) {
  const header = (text.split(/\r?\n/, 1)[0] || "").toLowerCase();
  return /[,@;]/.test(header) && /(mail|^|,)email(,|$)/.test(header);
}

$("#csv-file").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  e.target.value = "";                       // allow re-choosing the same file
  if (!f) return;
  if (f.size > 5 * 1024 * 1024)
    return toast("File too large (max 5 MB) — split the list into batches", true);
  if (/\.(xlsx|xls|json)$/i.test(f.name))
    return toast("That's not a CSV — in Excel/Sheets use “Save as → CSV” first", true);
  let text;
  try { text = await f.text(); }
  catch { return toast("Could not read the file", true); }
  text = text.replace(/^\ufeff/, "");         // Excel adds a BOM
  if (!looksLikeCsv(text)) {
    $("#csv-file-info").textContent = "";
    toast(`“${f.name}” has no email column — press “📋 See the CSV format”`, true);
    showCsvFormat();
    return;
  }
  $("#csv-box").value = text;
  const rows = text.trim() ? text.trim().split(/\r?\n/).length - 1 : 0;
  $("#csv-file-info").textContent =
    `📄 ${f.name} · ${(f.size / 1024).toFixed(1)} kB · ${rows.toLocaleString()} data row${rows === 1 ? "" : "s"} loaded — press “Import CSV”`;
  toast(`Loaded ${f.name} — review below, then press “Import CSV”`);
});

function showCsvFormat() { $("#csv-format").classList.remove("hidden"); }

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

/* ---------- sales ---------- */
const ST_COLOR = {
  QUOTATION_DRAFT: "", PENDING_APPROVAL: "CONTACTED", SENT: "PROSPECT",
  VIEWED: "PROSPECT", NEGOTIATION: "CONTACTED", ACCEPTED: "REPLIED",
  CONTRACT_PENDING: "PROSPECT", CONTRACT_SIGNED: "REPLIED",
  INVOICE_PENDING: "CONTACTED", INVOICE_SENT: "PROSPECT",
  PAYMENT_PENDING: "CONTACTED", PAID: "REPLIED", PROJECT_READY: "CLIENT",
  DECLINED: "LOST", EXPIRED: "LOST", CANCELLED: "DO_NOT_CONTACT",
  DRAFT: "", APPROVED: "CONTACTED", SIGNED: "REPLIED", VOID: "DO_NOT_CONTACT",
  READY: "CLIENT", ACTIVE: "PROSPECT", DONE: "REPLIED", ON_HOLD: "CONTACTED",
};
const st = (s) => `<span class="status ${ST_COLOR[s] || ""}">${s.replaceAll("_", " ")}</span>`;
const money = (v) => "$" + Number(v || 0).toLocaleString(undefined, { maximumFractionDigits: 0 });

async function loadSales() {
  const [pipe, services, leads] = await Promise.all([
    api("/api/pipeline"), api("/api/services"), api("/api/leads")]);
  const groups = [
    ["Open pipeline", money(pipe.open_pipeline), "accent"],
    ["Drafts", pipe.by_status.QUOTATION_DRAFT || 0, ""],
    ["Awaiting approval", pipe.by_status.PENDING_APPROVAL || 0, "warn"],
    ["Out with client", (pipe.by_status.SENT || 0) + (pipe.by_status.VIEWED || 0) + (pipe.by_status.NEGOTIATION || 0), ""],
    ["Accepted", pipe.by_status.ACCEPTED || 0, "good"],
    ["Won (paid)", (pipe.by_status.PAID || 0) + (pipe.by_status.PROJECT_READY || 0), "good"],
  ];
  $("#pipeline-cards").innerHTML = groups.map(([l, n, c]) =>
    `<div class="card ${c}"><div class="num">${n}</div><div class="lbl">${l}</div></div>`).join("");
  $("#sales-count").textContent = pipe.by_status.PENDING_APPROVAL || "";

  $("#quote-service").innerHTML = services.map((s) =>
    `<option value="${esc(s.name)}">${esc(s.name)} — ${money(s.base_price)} base · ${money(s.min_price)}–${money(s.max_price)}</option>`).join("");
  const salesLeads = leads.filter((l) => !["DO_NOT_CONTACT", "LOST"].includes(l.status));
  $("#quote-lead").innerHTML = salesLeads.map((l) =>
    `<option value="${l.id}">${esc(l.company || l.email)} (${l.status})</option>`).join("")
    || `<option value="">— add a lead first —</option>`;

  loadQuotes(); loadContracts(); loadInvoices(); loadProjects(); loadServicesTable(services);
  loadCarePlans();
}

async function loadCarePlans() {
  const el = document.getElementById("careplans-list");
  if (!el) return;
  const rows = await api("/api/care-plans");
  el.innerHTML = rows.map((cp) => {
    const due = cp.status === "ACTIVE" && cp.next_review_at <= new Date().toISOString().replace(/\.\d+Z$/, "Z");
    let actions = "";
    if (cp.status === "DRAFT")
      actions = `<button class="primary iconbtn" onclick="post('/api/care-plan/${cp.id}/activate').then((r)=>{toast(r.ok?'Care plan active':r.error,!r.ok);loadSales();loadStats();})">activate</button>
                 <button class="iconbtn" onclick="post('/api/care-plan/${cp.id}/cancel').then(loadSales)">drop</button>`;
    if (cp.status === "ACTIVE")
      actions = `<button class="iconbtn" onclick="post('/api/care-plan/${cp.id}/review',{note:'monthly check-in'}).then((r)=>{toast(r.ok?'Review logged — next in 30 days':r.error,!r.ok);loadSales();loadStats();})">review done</button>
                 <button class="iconbtn" onclick="post('/api/care-plan/${cp.id}/pause').then(loadSales)">pause</button>`;
    if (cp.status === "PAUSED")
      actions = `<button class="iconbtn" onclick="post('/api/care-plan/${cp.id}/activate').then(loadSales)">resume</button>`;
    return `<div class="sale-row"><div class="sale-main">
      <b>${esc(cp.name)}</b> ${st(cp.status)} ${due ? `<span class="status CONTACTED">review due</span>` : ""}<br>
      <span class="muted">${esc(cp.company || cp.email)} · ${esc(cp.project || "")} · ${money(cp.monthly_price)}/mo</span>
      ${cp.doc_path ? `<br><a href="/docs/${esc(cp.doc_path.split("/").pop()).replace(".md", ".html")}" target="_blank" class="muted">view offer ↗</a>` : ""}</div>
      <div class="sale-actions">${actions}</div></div>`;
  }).join("") || `<p class="muted">No care plans yet — finishing a project logs a suggestion; offer one from the terminal or API.</p>`;
}

function quoteAnswers() {
  const fd = new FormData($("#quote-form"));
  return {
    pages: +fd.get("pages") || 1, sections: +fd.get("sections") || 0,
    custom_functionality: +fd.get("custom_functionality") || 0,
    custom_functionality_list: (fd.get("custom_functionality_list") || "").split("|").filter(Boolean),
    integrations: +fd.get("integrations") || 0,
    integration_names: (fd.get("integration_names") || "").split("|").filter(Boolean),
    animations: !!fd.get("animations"), custom_theme: !!fd.get("custom_theme"),
    shopify_plus: !!fd.get("shopify_plus"), migration: !!fd.get("migration"),
    urgent: !!fd.get("urgent"), revision_rounds: +fd.get("revision_rounds") || 2,
  };
}

async function previewPrice() {
  const fd = new FormData($("#quote-form"));
  const r = await post("/api/quote/preview",
    { service: fd.get("service"), answers: quoteAnswers(), add_ons: +fd.get("add_ons") || 0 });
  if (!r.ok) return toast(r.error, true);
  $("#price-preview").innerHTML = `
    <div class="breakdown">
      <div class="br"><span>Base (${esc(r.service)})</span><b>${money(r.base_price)}</b></div>
      <div class="br"><span>Scope ×${r.scope_mult} ${r.scope_notes.length ? `<i class="muted">${esc(r.scope_notes[0])}</i>` : ""}</span><b></b></div>
      <div class="br"><span>Complexity: ${r.complexity} (${r.complexity_points} pts)</span><b>×${r.complexity_mult}</b></div>
      <div class="br muted"><span>${r.complexity_reasons.join(" · ")}</span></div>
      ${r.urgency_mult > 1 ? `<div class="br"><span>Rush delivery</span><b>×${r.urgency_mult}</b></div>` : ""}
      ${r.add_ons ? `<div class="br"><span>Add-ons</span><b>${money(r.add_ons)}</b></div>` : ""}
      <div class="br total"><span>Suggested ${r.clamped ? `(${r.clamped})` : ""}</span><b>${money(r.suggested)}</b></div>
      <div class="br muted"><span>guardrails ${money(r.min_allowed)}–${money(r.max_allowed)} · ~${r.est_hours}h</span></div>
    </div>`;
}

$("#quote-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  if (!fd.get("lead_id")) return toast("Add a lead first", true);
  const r = await post("/api/quote/create", {
    lead_id: +fd.get("lead_id"), service: fd.get("service"),
    answers: quoteAnswers(), add_ons: +fd.get("add_ons") || 0
  });
  toast(r.ok ? `Quotation ${r.number} drafted — review it below` : r.error, !r.ok);
  loadSales();
});

async function loadQuotes() {
  const rows = await api("/api/quotes");
  $("#quotes-list").innerHTML = rows.map((q) => {
    const price = q.final_price ?? q.suggested;
    let actions = "";
    if (q.status === "QUOTATION_DRAFT")
      actions = `<button class="primary iconbtn" onclick="quoteAct(${q.id},'submit')">submit for approval</button>`;
    else if (q.status === "PENDING_APPROVAL")
      actions = q.approved_at
        ? `<b style="color:var(--good)">approved ✓</b> <button class="primary iconbtn" onclick="quoteAct(${q.id},'sent')">mark sent</button>`
        : `<button class="primary iconbtn" onclick="quoteAct(${q.id},'approve')">approve ${money(q.suggested)}</button>
           <button class="iconbtn" onclick="const p=prompt('Final price?', '${q.suggested}'); if(p) post('/api/quote/${q.id}/approve',{final_price:+p}).then(()=>loadSales())">edit…</button>`;
    else if (q.status === "SENT" || q.status === "VIEWED" || q.status === "NEGOTIATION")
      actions = `<button class="primary iconbtn" onclick="quoteAct(${q.id},'accept')">✓ accepted</button>
        <button class="iconbtn" onclick="quoteAct(${q.id},'negotiate')">negotiate</button>
        ${q.status === "SENT" ? `<button class="iconbtn" onclick="quoteAct(${q.id},'viewed')">viewed</button>` : ""}
        <button class="danger iconbtn" onclick="quoteAct(${q.id},'decline')">declined</button>
        <button class="iconbtn" onclick="quoteAct(${q.id},'expire')">expire</button>`;
    else if (["DECLINED", "EXPIRED", "CANCELLED", "PROJECT_READY"].includes(q.status))
      actions = "";
    else actions = `<span class="muted">see contracts/invoices below →</span>`;
    const docUrl = q.doc_path ? `/docs/${q.doc_path.split(/[\\/]/).pop()}` : "#";
    return `<div class="sale-row">
      <div class="sale-main">
        <b>${esc(q.number)}</b> ${st(q.status)}<br>
        <span class="muted">${esc(q.company || q.email)} · ${esc(q.project_name || "")}</span>
      </div>
      <div class="sale-right">
        <b>${money(price)}</b> <span class="muted">${esc(q.service_name)}</span><br>
        <span class="muted">${q.complexity} · ×${q.scope_mult}</span>
      </div>
      <div class="sale-actions">
        <a class="iconbtn" href="${docUrl}" target="_blank">doc ↗</a> ${actions}
      </div></div>`;
  }).join("") || `<p class="muted">No quotations yet — build one on the left.</p>`;
}

async function quoteAct(id, action, body = {}) {
  const r = await post(`/api/quote/${id}/${action}`, body);
  toast(r.ok ? `${action} ✓` + (r.contract ? ` — contract ${r.contract.number} drafted` : "")
    : (r.error || "failed"), !r.ok);
  loadSales(); loadStats();
}

async function loadContracts() {
  const rows = await api("/api/contracts");
  $("#contracts-list").innerHTML = rows.map((c) => {
    const docUrl = c.doc_path ? `/docs/${c.doc_path.split(/[\\/]/).pop()}` : "#";
    const actions = c.status === "DRAFT"
      ? `<button class="iconbtn" onclick="post('/api/contract/${c.id}/send').then(loadSales)">mark sent</button>
         <button class="primary iconbtn" onclick="post('/api/contract/${c.id}/sign').then(r=>{toast(r.ok?'Signed — deposit invoice drafted':r.error,!r.ok);loadSales();})">sign ✓</button>`
      : c.status === "SENT"
        ? `<button class="primary iconbtn" onclick="post('/api/contract/${c.id}/sign').then(r=>{toast(r.ok?'Signed — deposit invoice drafted':r.error,!r.ok);loadSales();})">sign ✓</button>`
        : "";
    return `<div class="sale-row"><div class="sale-main">
      <b>${esc(c.number)}</b> ${st(c.status)}<br>
      <span class="muted">${esc(c.company || c.email)} · ${esc(c.project_name)}</span></div>
      <div class="sale-actions"><a class="iconbtn" href="${docUrl}" target="_blank">doc ↗</a> ${actions}</div></div>`;
  }).join("") || `<p class="muted">Contracts appear automatically when a quotation is accepted.</p>`;
}

async function loadInvoices() {
  const rows = await api("/api/invoices");
  $("#invoices-list").innerHTML = rows.map((i) => {
    const docUrl = i.doc_path ? `/docs/${i.doc_path.split(/[\\/]/).pop()}` : "#";
    let actions = "";
    if (i.status === "DRAFT")
      actions = `<button class="primary iconbtn" onclick="post('/api/invoice/${i.id}/approve').then(loadSales)">approve</button>`;
    else if (i.status === "APPROVED")
      actions = `<button class="primary iconbtn" onclick="post('/api/invoice/${i.id}/sent').then(loadSales)">mark sent</button>`;
    else if (i.status === "SENT")
      actions = `<button class="primary iconbtn" onclick="const a=prompt('Amount received?', '${i.amount_due}'); if(a) post('/api/invoice/${i.id}/paid',{amount:+a,method:'manual'}).then(r=>{toast(r.ok?(r.partial?'Partial payment logged':'Paid — project created!'):r.error,!r.ok);loadSales();loadStats();})">💵 record payment</button>`;
    const paid = (i.payments || []).map((p) => `${money(p.amount)} ${p.received_at.slice(0, 10)}`).join(", ");
    return `<div class="sale-row"><div class="sale-main">
      <b>${esc(i.number)}</b> <span class="muted">${i.kind}</span> ${st(i.status)}<br>
      <span class="muted">${esc(i.company || i.email)} · ${esc(i.project_name)}</span>
      ${paid ? `<br><span class="muted" style="color:var(--good)">received: ${paid}</span>` : ""}</div>
      <div class="sale-right"><b>${money(i.amount_total)}</b>${i.amount_due < i.amount_total ? `<br><span class="muted">due ${money(i.amount_due)}</span>` : ""}</div>
      <div class="sale-actions"><a class="iconbtn" href="${docUrl}" target="_blank">doc ↗</a> ${actions}</div></div>`;
  }).join("") || `<p class="muted">Invoices appear after a contract is signed.</p>`;
}

async function loadProjects() {
  const rows = await api("/api/projects");
  $("#projects-list").innerHTML = rows.map((p) => {
    const ob = p.onboarding || { required_total: 0, required_done: 0, complete: true };
    const obTag = ob.required_total
      ? `<span class="status ${ob.complete ? "REPLIED" : "CONTACTED"}" title="Onboarding checklist">${ob.required_done}/${ob.required_total} onboarded</span>`
      : "";
    return `<div class="sale-row"><div class="sale-main">
      <b>${esc(p.name)}</b> ${st(p.status)} ${obTag}<br><span class="muted">${esc(p.company || p.email)}</span>
      <div class="checks" id="onb-${p.id}" style="display:none"></div></div>
      <div class="sale-actions">
        ${ob.required_total ? `<button class="iconbtn" onclick="toggleOnboarding(${p.id})">checklist</button>` : ""}
        ${p.status === "READY" ? `<button class="iconbtn" onclick="projectStart(${p.id})">start</button>` : ""}
        ${p.status === "ACTIVE" ? `<button class="primary iconbtn" onclick="post('/api/project/${p.id}/done').then(loadSales)">mark done</button>` : ""}
      </div></div>`;
  }).join("") || `<p class="muted">Projects are created automatically when payment lands.</p>`;
}

async function projectStart(id) {
  const r = await post(`/api/project/${id}/active`);
  if (r.ok) { toast("Project started — kickoff! 🚀"); return loadSales(); }
  if (r.blocked_by_onboarding && confirm(r.error + "\n\nForce-start anyway? (logged as an override)")) {
    const r2 = await post(`/api/project/${id}/active`, { force: true });
    toast(r2.ok ? "Started (override logged)" : r2.error, !r2.ok);
    return loadSales();
  }
  toast(r.error, true);
}

async function toggleOnboarding(pid) {
  const box = document.getElementById(`onb-${pid}`);
  if (box.style.display === "none") {
    const d = await api(`/api/project/${pid}/onboarding`);
    box.innerHTML = d.items.map((i) =>
      `<label style="display:flex;gap:8px;align-items:center;margin:4px 0">
        <input type="checkbox" ${i.status === "DONE" ? "checked" : ""}
          ${i.status === "NA" ? "disabled" : ""}
          onchange="post('/api/onboarding-item/${i.id}/'+(this.checked?'complete':'reopen')).then((r)=>{toast(r.ok?'Checklist updated':r.error,!r.ok);toggleOnboardingOff(${pid});toggleOnboarding(${pid});loadSales();})">
        <span style="${i.status !== "PENDING" ? "opacity:.55" : ""}">${esc(i.label)}
        ${i.required ? "" : ' <span class="muted">(optional)</span>'}</span></label>`).join("");
    box.style.display = "block";
  } else { box.style.display = "none"; }
}
function toggleOnboardingOff(pid) { document.getElementById(`onb-${pid}`).style.display = "none"; }

async function loadServicesTable(services) {
  $("#services-table tbody").innerHTML = services.map((s) =>
    `<tr><td><b>${esc(s.name)}</b></td><td>${money(s.base_price)}</td>
     <td class="muted">${money(s.min_price)}</td><td class="muted">${money(s.max_price)}</td>
     <td class="muted">${esc(s.unit)}</td><td class="muted">${s.est_hours}h</td>
     <td><button class="iconbtn" onclick="const b=prompt('Base price for ${esc(s.name)}?', '${s.base_price}'); if(b) post('/api/service/${s.id}',{base_price:+b}).then(()=>{toast('Price updated');loadSales();})">edit</button></td></tr>`).join("");
}

/* ---------- safety ---------- */
async function loadSafety() {
  const sup = await api("/api/suppression");
  $("#suppression-list").innerHTML = sup.map((s) =>
    `<div class="event"><span>🚫</span><span>${esc(s.email)}</span>
     <span class="muted">${esc(s.reason)} · ${s.created_at.slice(0, 10)}</span></div>`).join("")
    || `<p class="muted" style="margin-top:10px">Empty — good. This only grows when someone asks out.</p>`;
  const dom = await api("/api/suppression-domains");
  $("#domain-suppression-list").innerHTML = dom.length
    ? `<h2 style="margin-top:14px">🏢 Suppressed companies</h2>` + dom.map((d) =>
      `<div class="event"><span>🏢</span><span>${esc(d.domain)}</span>
       <span class="muted">${esc(d.reason)} · ${d.created_at.slice(0, 10)}</span></div>`).join("")
    : "";
  const mbs = await api("/api/mailboxes");
  $("#mailboxes-list").innerHTML = mbs.map((m) =>
    `<div class="event" style="align-items:center">
       <span>✉️</span><span>${esc(m.email)}</span>
       <span class="muted">${esc(m.backend)}${m.enabled ? "" : " · DISABLED"} · ${m.sent_today}/${m.daily_cap} today · ${m.status}</span>
       <button class="iconbtn" onclick="mailboxToggle('${esc(m.email)}','${m.status === "ACTIVE" ? "PAUSED" : "ACTIVE"}')">
         ${m.status === "ACTIVE" ? "pause" : "resume"}</button></div>`).join("")
    || `<p class="muted" style="margin-top:10px">No mailboxes registered — sending uses the default identity in Settings.</p>`;
}
async function mailboxToggle(email, action) {
  await post("/api/mailboxes", { email, action });
  loadSafety();
}
$("#suppress-domain-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const domain = new FormData(e.target).get("domain");
  if (!confirm(`Suppress the ENTIRE company ${domain} forever? All its people, all campaigns.`)) return;
  const r = await post("/api/suppress-domain", { domain });
  toast(`${domain} suppressed — ${r.leads_suppressed || 0} existing lead(s) blocked`);
  e.target.reset();
  loadSafety(); loadStats();
});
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
async function noop() { }

/* ---------- boot ---------- */
function refresh(tab) {
  const t = tab || $$("nav button.active")[0]?.dataset.tab || "command";
  loadStats();
  if (t === "leads") loadLeads();
  if (t === "queue") loadQueue();
  if (t === "campaigns") loadCampaigns();
  if (t === "sales") loadSales();
  if (t === "safety") loadSafety();
  if (t === "settings") loadSettings();
}
loadStats();
loadLeads();
setInterval(() => { const t = $$("nav button.active")[0]?.dataset.tab; if (t === "command") loadStats(); }, 8000);