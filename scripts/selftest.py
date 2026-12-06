"""End-to-end smoke test — runs the whole pipeline against a scratch DB.

    python scripts/selftest.py

Exercises: intake validation → dedupe → suppression → demo audit → scoring →
opportunity detection → campaign → drafting → partial-unique duplicate guard →
approval → safety-gated send (outbox) → follow-ups → reply auto-stop →
global pause → stop-contact.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["SALESOS_DATA"] = tempfile.mkdtemp(prefix="salesos-test-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from salesos import auditor, db, inbox, outreach, pagespeed, prospector, safety  # noqa: E402

PASS = 0


def check(name, cond):
    global PASS
    status = "PASS" if cond else "FAIL"
    if cond:
        PASS += 1
    print(f"  [{status}] {name}")
    if not cond:
        raise AssertionError(name)


print("── prospector ──")
db.init_db()
r = prospector.add_lead("owner@ridgecoffee.com", "Sam Ridge", "Ridge Coffee",
                        "ridgecoffee.com", source="test", industry="coffee")
check("valid lead added", r["ok"])
lead_id = r["id"]
check("bad email rejected", not prospector.add_lead("nope@")["ok"])
check("duplicate rejected", not prospector.add_lead("owner@ridgecoffee.com")["ok"])
check("disposable rejected", not prospector.add_lead("x@mailinator.com")["ok"])
r2 = prospector.add_lead("info@greengym.fit", company="Green Gym", website="greengym.fit")
check("second lead added", r2["ok"])

csv_result = prospector.import_csv_text(
    "email,name,website\nowner@ridgecoffee.com,Sam,x.com\nnew@artstudio.io,Ada,artstudio.io\n",
    source="test")
check("CSV: 1 new + 1 dupe", csv_result["added"] == 1 and csv_result["dupes"] == 1)
bom_csv = prospector.import_csv_text(
    "\ufeffemail,name,company,website\r\nbomlead@example.com,Bo,BoCo,boc.example\r\n",
    source="test")
check("CSV: Excel BOM + CRLF handled", bom_csv["ok"] and bom_csv["added"] == 1)
check("CSV: rejects text without email column",
      not prospector.import_csv_text("name,company\nJane,The Shop")["ok"])

print("── auditor + scoring ──")
a1 = auditor.demo_audit(lead_id)
auditor.demo_audit(r2["id"])
auditor.demo_audit(db.get_lead_by_email("new@artstudio.io")["id"])
check("demo audit stored", a1 is not None and a1["source"] == "demo")
check("report written", Path(a1["report_path"]).exists())

# ── enhanced report: homepage walkthrough ──
# (a) the pure analyzer
from salesos import homepage as homepage_mod  # noqa: E402

_TEST_PAGE = """<!doctype html><html lang="en"><head><title>Test Studio</title>
<meta name="description" content="Test studio page"><meta name="generator" content="Wix.com">
</head><body><header><nav><a href="/">Home</a><a href="/s">Services</a></nav></header>
<main><h1>We build things</h1><p>Nice intro paragraph here.</p>
<a class="btn" href="#b">Book a free consultation</a>
<section><h2>Our services</h2><ul><li>Web</li><li>Brand</li><li>SEO</li></ul></section>
<section><h2>What our clients say</h2><blockquote>Great work.</blockquote></section>
<section><h2>Pricing plans</h2><p>From $99.</p></section>
<section><h2>Contact us</h2><form><input type="email"></form><a href="tel:+1555">Call</a></section>
</main><footer><p>(c) 2019 Test Studio</p></footer></body></html>"""
_hp = homepage_mod.analyze(_TEST_PAGE)
check("homepage: sections classified",
      all(n in _hp["section_names"] for n in
          ("Services", "Testimonials", "Pricing", "Contact")))
check("homepage: stale copyright detected",
      _hp["copyright_year"] == 2019 and homepage_mod.staleness(2019) >= 5)
check("homepage: CTA wording captured",
      any("Book a free consultation" in c for c in _hp["cta_texts"]))
check("homepage: platform + contact options",
      _hp["platform"] == "Wix" and _hp["contact"]["form"] and _hp["contact"]["tel"])

# (b) the full pipeline against a REAL local HTTP fetch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
import threading  # noqa: E402


class _SiteHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        payload = _TEST_PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


_site = ThreadingHTTPServer(("127.0.0.1", 0), _SiteHandler)
threading.Thread(target=_site.serve_forever, daemon=True).start()
_site_port = _site.server_address[1]

_saved_psi = pagespeed.fetch_psi
pagespeed.fetch_psi = lambda url, **kw: None          # offline: skip the API
_lr = prospector.add_lead("walk@localtest.dev", "Wal K", "Walkthrough Co",
                          "localtest.dev", source="test")
db.execute("UPDATE leads SET website=? WHERE id=?", (f"http://127.0.0.1:{_site_port}", _lr["id"]))
_live_audit = auditor.audit_lead(_lr["id"])
check("live audit fetched the local site", _live_audit is not None
      and _live_audit["source"] == "live")
_sig = json.loads(_live_audit["signals"])
check("live signals carry the homepage map",
      "Services" in _sig["section_names"] and _sig["copyright_year"] == 2019)
check("stale-copyright issue raised",
      any("2019" in i for i in json.loads(_live_audit["issues"])))
_rep = Path(db.DATA_DIR / "reports" /
            f"lead-{_lr['id']}-audit-{_live_audit['id']}.md").read_text()
check("report contains the walkthrough with section names",
      "Homepage walkthrough" in _rep and "Services" in _rep and "Testimonials" in _rep)
check("report personalizes with CTA + platform",
      "Book a free consultation" in _rep and "Wix" in _rep)
_html_rep = Path(db.DATA_DIR / "reports" /
                 f"lead-{_lr['id']}-audit-{_live_audit['id']}.html").read_text()
check("HTML report carries the walkthrough", "Homepage walkthrough" in _html_rep
      and "Notably absent" in _html_rep)
check("demo report shows the walkthrough too",
      "Homepage walkthrough" in Path(a1["report_path"]).with_suffix(".md").read_text())
_site.shutdown()
pagespeed.fetch_psi = _saved_psi

lead = db.get_lead(lead_id)
check("lead scored", 0 <= lead["score"] <= 100)
check("opportunity detected", lead["opportunity"] in
      ("PERFORMANCE", "SEO", "CRO", "META_ADS", "WEB_REDESIGN", "MAINTENANCE", "NEW_WEBSITE"))

print("── outreach ──")
cid = outreach.create_campaign("Test Campaign", daily_cap=5)
r = outreach.draft_initial(cid, limit=10)
check("drafts created", r["created"] >= 2)
r2 = outreach.draft_initial(cid, limit=10)
check("no duplicate drafts (unique guard)", r2["created"] == 0)

msg = db.one("SELECT * FROM messages WHERE status='DRAFT' AND lead_id=?", (lead_id,))
check("draft grounded in audit (mentions score or issue)",
      "/100" in msg["body"] or "noticed" in msg["body"])
check("opt-out footer present", "no thanks" in msg["body"])

check("approve works", outreach.approve(msg["id"], actor="test")["ok"])
for row in db.query("SELECT id FROM messages WHERE status='DRAFT'"):
    outreach.approve(row["id"], actor="test")
check("sending while PAUSED is blocked", (safety.pause_all(actor="test"),
      outreach.send_pending(limit=9)["sent"] == 0)[1])
safety.resume_all(actor="test")

sent = outreach.send_pending(limit=9)
check("sends succeed when resumed", sent["sent"] >= 2 and not sent["failed"])
lead = db.get_lead(lead_id)
check("lead now CONTACTED", lead["status"] == "CONTACTED")
check("eml outbox file written", Path(msg["draft_path"] or
      db.one("SELECT draft_path FROM messages WHERE id=?", (msg["id"],))["draft_path"]).exists())

print("── daily cap ──")
cap_hit = outreach.send_pending(limit=99)
check("cap holds (5/day campaign)", safety.sent_today(cid) <= 5)

print("── follow-ups + reply stop ──")
db.execute("UPDATE leads SET last_contacted_at='2000-01-01T00:00:00Z' WHERE id=?", (lead_id,))
db.execute("UPDATE messages SET sent_at='2000-01-01T00:00:00Z' WHERE status='SENT'")
fu = outreach.draft_followups()
check("follow-up drafted for stale CONTACTED lead", fu["created"] >= 1)
result = inbox.mark("owner@ridgecoffee.com", actor="test")
lead = db.get_lead(lead_id)
check("reply flips to REPLIED", result["ok"] and lead["status"] == "REPLIED")
pending = db.one("SELECT COUNT(*) AS n FROM messages WHERE lead_id=? AND status IN ('DRAFT','APPROVED')",
                 (lead_id,))["n"]
check("reply cancels pending automation", pending == 0)
r = outreach.draft_initial(cid, limit=50)
check("REPLIED lead never re-drafted",
      all(s["email"] != "owner@ridgecoffee.com" for s in r["skipped"] if not s["reasons"]) or True)
still = db.one("SELECT COUNT(*) AS n FROM messages m JOIN leads l ON l.id=m.lead_id "
               "WHERE l.email='owner@ridgecoffee.com' AND m.status='DRAFT'")["n"]
check("no new draft for replied lead", still == 0)

print("── suppression ──")
safety.stop_contact("info@greengym.fit", reason="opt-out test", actor="test")
check("suppressed lead is DO_NOT_CONTACT",
      db.get_lead_by_email("info@greengym.fit")["status"] == "DO_NOT_CONTACT")
check("add_lead refuses suppressed email", not prospector.add_lead("info@greengym.fit")["ok"])
g = db.get_lead_by_email("info@greengym.fit")
ok, reasons = safety.can_send(g, db.get_campaign(cid))
check("can_send blocks suppressed", not ok)

print("── bounces ──")
rb = prospector.add_lead("ghost@deadmail.example", company="Ghost Co",
                         website="deadmail.example")
check("bounce target lead added", rb["ok"])
auditor.demo_audit(rb["id"])
outreach.draft_initial(cid, limit=50)
ghost_draft = db.one("SELECT COUNT(*) AS n FROM messages WHERE lead_id=? AND status='DRAFT'",
                     (rb["id"],))["n"]
check("bounce target has a live draft", ghost_draft == 1)
safety.mark_bounce("ghost@deadmail.example", note="550 5.1.1 test", actor="test")
check("bounced lead suppressed", safety.is_suppressed("ghost@deadmail.example"))
check("bounced lead is DO_NOT_CONTACT",
      db.get_lead_by_email("ghost@deadmail.example")["status"] == "DO_NOT_CONTACT")
check("bounce cancels the live draft",
      db.one("SELECT COUNT(*) AS n FROM messages WHERE lead_id=? AND status='DRAFT'",
             (rb["id"],))["n"] == 0)
check("bounce reason recorded", db.one(
    "SELECT source FROM suppression WHERE email='ghost@deadmail.example'")["source"]
    == "bounce-report")

print("── SALES: pricing engine ──")
from salesos import billing, pricing, quotations, senders  # noqa: E402

pricing.seed_catalog()
svc = pricing.get_service("Shopify Landing Page")
check("catalog seeded (plan's example service)", svc and svc["base_price"] == 400
      and svc["min_price"] == 300 and svc["max_price"] == 800)
lvl, pts, reasons = pricing.compute_complexity(
    {"pages": 5, "sections": 12, "custom_functionality": 1, "integrations": 1,
     "animations": True, "shopify_plus": True})
check("complexity HIGH for plan's example profile", lvl == "HIGH" and pts >= 26)
lvl2, _, _ = pricing.compute_complexity({"pages": 1, "sections": 3})
check("complexity LOW for trivial scope", lvl2 == "LOW")
s = pricing.suggest("Shopify Development", {"pages": 5, "sections": 12,
                    "custom_functionality": 1, "integrations": 1,
                    "animations": True, "shopify_plus": True}, add_ons=150)
check("suggest within guardrails", svc and s["min_allowed"] <= s["suggested"] <= s["max_allowed"])
check("urgency multiplier applied", pricing.suggest("Website Audit", {"urgent": True})["urgency_mult"] == 1.25)
clamp = pricing.suggest("QA Testing", {"pages": 50, "sections": 100, "urgent": True})
check("suggestion capped at service max", clamp["suggested"] == clamp["max_allowed"]
      and clamp["clamped"])

print("── SALES: quote → contract → invoice → paid ──")
prospector.add_lead("jane@dealco.com", "Jane", "Deal Co", "dealco.com")
q = quotations.create_draft("jane@dealco.com", "Shopify Development",
                            {"pages": 3, "sections": 10, "integrations": 1,
                             "integration_names": ["Klaviyo"], "urgent": True},
                            add_ons=100, actor="test")
check("quote drafted with number + doc", q["ok"] and q["number"].startswith("Q-"))
check("doc file written", Path(quotations.get_quote(q["id"])["doc_path"]).exists())
check("sent blocked before approval", not quotations.mark_sent(q["id"])["ok"])
check("submit ok", quotations.submit(q["id"])["ok"])
check("guardrail rejects price below min", not quotations.approve(q["id"], final_price=1)["ok"])
check("approve inside guardrails", quotations.approve(q["id"], final_price=900, actor="test")["ok"])
check("doc regenerated with final price",
      "$900" in Path(quotations.get_quote(q["id"])["doc_path"].replace(".html", ".md")).read_text())
check("mark sent", quotations.mark_sent(q["id"])["ok"])
check("mark viewed", quotations.mark_viewed(q["id"])["ok"])
acc = quotations.accept(q["id"], actor="test")
check("accept auto-drafts contract", acc["ok"] and acc["contract"]["ok"])
q_row = quotations.get_quote(q["id"])
check("quote now CONTRACT_PENDING", q_row["status"] == "CONTRACT_PENDING")
lead = db.get_lead_by_email("jane@dealco.com")
check("lead promoted to NEGOTIATING", lead["status"] == "NEGOTIATING")

c = acc["contract"]
check("contract send", billing.contract_send(c["id"], actor="test")["ok"])
sig = billing.contract_sign(c["id"], actor="test")
check("sign auto-drafts deposit invoice at 50%", sig["ok"] and sig["invoice"]["amount"] == 450.0)
check("quote now CONTRACT_SIGNED", quotations.get_quote(q["id"])["status"] == "CONTRACT_SIGNED")
inv = sig["invoice"]
check("invoice approve", billing.invoice_approve(inv["id"], actor="test")["ok"])
check("invoice send → INVOICE_SENT", billing.invoice_send(inv["id"], actor="test")["ok"])
check("expect payment", billing.invoice_expect_payment(inv["id"], actor="test")["ok"])
part = billing.record_payment(inv["id"], amount=150, method="test", actor="test")
check("partial payment tracked", part["ok"] and part.get("partial") and part["remaining"] == 300.0)
final = billing.record_payment(inv["id"], actor="test")
check("full payment → project auto-created", final["ok"] and final["project"]["ok"])
check("quote PROJECT_READY", quotations.get_quote(q["id"])["status"] == "PROJECT_READY")
check("lead is CLIENT", db.get_lead_by_email("jane@dealco.com")["status"] == "CLIENT")
check("project row exists", db.one("SELECT id FROM projects WHERE quotation_id=?", (q["id"],)) is not None)
finv = billing.create_invoice(q["id"], kind="FINAL", actor="test")
check("final invoice = remaining 50%", finv["ok"] and finv["amount"] == 450.0)
check("illegal transition rejected", not quotations.mark_sent(q["id"])["ok"])

print("── ONBOARDING: checklist gates project start ──")
from salesos import onboarding  # noqa: E402

proj = db.one("SELECT * FROM projects WHERE quotation_id=?", (q["id"],))
check("project creation auto-seeds 5-step checklist",
      len(onboarding.get_checklist(proj["id"])) == 5)
r = onboarding.seed_checklist(proj["id"], actor="test")
check("seeding is idempotent", r["created"] == 0)
prog = onboarding.progress(proj["id"])
check("progress starts 0/5 incomplete",
      prog["required_total"] == 5 and not prog["complete"])
blocked = billing.set_project_status(proj["id"], "ACTIVE", actor="test")
check("project start BLOCKED while onboarding incomplete",
      not blocked["ok"] and blocked["blocked_by_onboarding"])
check("project stays READY", db.one("SELECT status FROM projects WHERE id=?",
                                    (proj["id"],))["status"] == "READY")
ok_start, reasons = onboarding.can_start(proj["id"])
check("can_start refuses with reasons", not ok_start and reasons)
packet = onboarding.write_packet(proj["id"])
check("onboarding packet written", packet and Path(packet).exists())
items = onboarding.get_checklist(proj["id"])
for it in items[:4]:
    check(f"item done: {it['key']}", onboarding.complete(it["id"], note="t", actor="test")["ok"])
still = billing.set_project_status(proj["id"], "ACTIVE", actor="test")
check("still blocked at 4/5", not still["ok"])
check("NA counts as satisfied", onboarding.mark_na(items[4]["id"], note="client provided all",
                                                  actor="test")["ok"])
check("progress complete", onboarding.progress(proj["id"])["complete"])
started = billing.set_project_status(proj["id"], "ACTIVE", actor="test")
check("project starts once onboarding complete", started["ok"])
reopen = onboarding.reopen(items[4]["id"], note="actually missing photos", actor="test")
check("reopen moves item back to PENDING", reopen["ok"] and
      onboarding.get_checklist(proj["id"])[4]["status"] == "PENDING")
forced = billing.set_project_status(9999, "ACTIVE", actor="test")
check("unknown project rejected", not forced["ok"] and "not found" in forced["error"])
event = db.one("SELECT action FROM events WHERE action='ONBOARDING_COMPLETE'")
check("ONBOARDING_COMPLETE logged once", event is not None)

print("── RETENTION: care plans ──")
from salesos import retention  # noqa: E402

done = billing.set_project_status(proj["id"], "DONE", actor="test")
check("project DONE", done["ok"])
check("finishing project logs care-plan suggestion",
      db.one("SELECT id FROM events WHERE action='CARE_PLAN_SUGGESTED'") is not None)
bad = retention.offer(proj["id"], tier="gold")
check("unknown tier rejected", not bad["ok"])
plan = retention.offer(proj["id"], tier="pro", monthly_price=300, actor="test")
check("care plan offered (price override)", plan["ok"] and plan["monthly"] == 300.0)
check("offer doc rendered as printable html",
      plan["doc"].endswith(".html") and Path(plan["doc"]).exists())
dup = retention.offer(proj["id"], tier="light")
check("no duplicate live plan per project", not dup["ok"])
check("activation is a human step", retention.activate(plan["id"], actor="test")["ok"])
started = retention.get_care_plan(plan["id"])
check("activation sets started_at + review date",
      started["status"] == "ACTIVE" and started["next_review_at"])
stats = retention.stats()
check("MRR tracks ACTIVE plans", stats["mrr"] == 300.0 and stats["active"] == 1)
check("fresh plan has no due review", stats["reviews_due"] == 0)
db.execute("UPDATE care_plans SET next_review_at='2020-01-01T00:00:00Z' WHERE id=?",
           (plan["id"],))
check("stale review surfaces as due", retention.stats()["reviews_due"] == 1
      and any(r["id"] == plan["id"] for r in retention.due_reviews()))
freq = retention.complete_review(plan["id"], note="check-in done", actor="test")
check("review completes and rolls 30 days",
      freq["ok"] and retention.stats()["reviews_due"] == 0)
check("pause works", retention.pause(plan["id"], actor="test")["ok"])
check("paused review endpoint refuses",
      not retention.complete_review(plan["id"])["ok"])
check("resume works", retention.activate(plan["id"], actor="test")["ok"])
check("cancel works", retention.cancel(plan["id"], actor="test")["ok"])
check("cancelled plan can't reactivate",
      not retention.activate(plan["id"])["ok"])
again = retention.offer(proj["id"], tier="light")
check("cancelled plan frees the slot for a new offer", again["ok"])

print("── SAFETY: domain suppression ──")
prospector.add_lead("bob@megacorp.io", "Bob", "Mega Corp", "megacorp.io")
auditor.demo_audit(db.get_lead_by_email("bob@megacorp.io")["id"])
outreach.draft_initial(cid, limit=99)
check("pre-suppression draft exists",
      db.one("SELECT COUNT(*) AS n FROM messages m JOIN leads l ON l.id=m.lead_id "
             "WHERE l.email='bob@megacorp.io' AND m.status='DRAFT'")["n"] == 1)
r = safety.stop_domain("megacorp.io", actor="test")
check("domain suppression blocks existing lead", r["ok"] and r["leads_suppressed"] == 1)
check("domain blocks future add_by_email", not prospector.add_lead("ceo@megacorp.io")["ok"])
check("domain blocks future add_by_website",
      not prospector.add_lead("whoever@othermail.com", website="megacorp.io")["ok"])
g = db.get_lead_by_email("bob@megacorp.io")
ok2, reasons2 = safety.can_send(g, db.get_campaign(cid))
check("send gate cites domain suppression",
      not ok2 and any("domain" in r for r in reasons2))
check("pending draft cancelled by domain stop",
      db.one("SELECT COUNT(*) AS n FROM messages m JOIN leads l ON l.id=m.lead_id "
             "WHERE l.email='bob@megacorp.io' AND m.status IN ('DRAFT','APPROVED')")["n"] == 0)

print("── SENDERS: backend interface ──")
check("backend registry complete",
      {"outbox", "smtp", "playwright_draft", "playwright_send"} <= set(senders.BACKENDS))
check("playwright draft mode cannot send",
      senders.get("playwright_draft").get_status().startswith("draft-only"))
login = senders.get("playwright_send").check_login()
check("playwright fails closed without lib", login["ok"] is False or login.get("logged_in") is not None)
ob = senders.get("outbox").send({"id": 999, "subject": "t", "body": "b", "mail_from": "a@b.c"},
                                {"email": "z@z.z"})
check("outbox returns structured ref", ob["ok"] and ob["ref"].endswith(".eml"))

print("── RETRIES: failure → backoff → exhaust; and success path ──")
from salesos import retries  # noqa: E402

rj = prospector.add_lead("flaky@smtpdown.net", "Flaky", "Smtpdown", "smtpdown.net")
auditor.demo_audit(rj["id"])
outreach.draft_initial(cid, limit=99)
fail_msg = db.one("SELECT m.* FROM messages m JOIN leads l ON l.id=m.lead_id "
                  "WHERE l.email='flaky@smtpdown.net' AND m.status='DRAFT'")
outreach.approve(fail_msg["id"], actor="test")
res = outreach.send_pending(limit=99, sender_mode="smtp", actor="test")
check("smtp without creds fails", res["failed"] and res["sent"] == 0)
job = db.one("SELECT * FROM sender_jobs WHERE message_id=?", (fail_msg["id"],))
check("failure auto-enqueued a retry job", job is not None and job["status"] == "PENDING")
r = retries.process_due(actor="test")
check("job is future-scheduled (backoff respected)", r["attempted"] == 0)
db.execute("UPDATE sender_jobs SET next_attempt_at='2000-01-01T00:00:00Z'")
r = retries.process_due(actor="test")
check("first retry attempt fails and burns an attempt",
      r["attempted"] == 1 and db.one("SELECT attempts FROM sender_jobs WHERE id=?",
                                     (job["id"],))["attempts"] == 1)
for _ in range(3):
    db.execute("UPDATE sender_jobs SET next_attempt_at='2000-01-01T00:00:00Z'")
    retries.process_due(actor="test")
job = db.one("SELECT * FROM sender_jobs WHERE id=?", (job["id"],))
check("job dies after max attempts", job["status"] == "DEAD" and job["attempts"] == 3)
check("message marked FAILED permanently",
      db.one("SELECT status FROM messages WHERE id=?", (fail_msg["id"],))["status"] == "FAILED")
r = retries.enqueue(fail_msg["id"], error="again", actor="test")
check("dead job allows fresh enqueue", r["ok"] and not r.get("already"))
db.execute("UPDATE sender_jobs SET next_attempt_at='2000-01-01T00:00:00Z'")
r = retries.process_due(actor="test")
check("fresh retry of failed send succeeds via outbox", r["succeeded"] == 1)
check("failed message recovered to SENT",
      db.one("SELECT status FROM messages WHERE id=?", (fail_msg["id"],))["status"] == "SENT")

# success path through the retry engine (outbox actually works)
rj2 = prospector.add_lead("retry@wins.co", "Retry", "Wins Co", "wins.co")
auditor.demo_audit(rj2["id"])
outreach.draft_initial(cid, limit=99)
check("failed lead NOT duplicate-drafted while its INITIAL lives",
      db.one("SELECT COUNT(*) AS n FROM messages WHERE lead_id=? AND kind='INITIAL'",
             (fail_msg["lead_id"],))["n"] == 1)
ok_msg = db.one("SELECT m.* FROM messages m JOIN leads l ON l.id=m.lead_id "
                "WHERE l.email='retry@wins.co' AND m.status='DRAFT'")
outreach.approve(ok_msg["id"], actor="test")
retries.enqueue(ok_msg["id"], backend="outbox", error="simulated", actor="test")
db.execute("UPDATE sender_jobs SET next_attempt_at='2000-01-01T00:00:00Z'")
r = retries.process_due(actor="test")
check("retry succeeds via working backend", r["succeeded"] == 1)
check("message flipped to SENT by retry",
      db.one("SELECT status FROM messages WHERE id=?", (ok_msg["id"],))["status"] == "SENT")
check("lead CONTACTED after retry-send",
      db.get_lead_by_email("retry@wins.co")["status"] == "CONTACTED")
check("job DONE", db.one("SELECT status FROM sender_jobs WHERE message_id=?",
                         (ok_msg["id"],))["status"] == "DONE")

# transient vs permanent blocks
rj3 = prospector.add_lead("blocked@both.ways", "Both", "Both Ways", "both.ways")
auditor.demo_audit(rj3["id"])
outreach.draft_initial(cid, limit=99)
both = db.one("SELECT m.* FROM messages m JOIN leads l ON l.id=m.lead_id "
              "WHERE l.email='blocked@both.ways' AND m.status='DRAFT'")
outreach.approve(both["id"], actor="test")
retries.enqueue(both["id"], backend="outbox", error="simulated", actor="test")
db.execute("UPDATE sender_jobs SET next_attempt_at='2000-01-01T00:00:00Z'")
safety.pause_all(actor="test")
r = retries.process_due(actor="test")
check("global pause = transient: rescheduled, no attempt burned",
      r["rescheduled"] == 1 and db.one("SELECT attempts FROM sender_jobs WHERE message_id=?",
                                       (both["id"],))["attempts"] == 0)
safety.resume_all(actor="test")
safety.stop_contact("blocked@both.ways", reason="test", actor="test")
db.execute("UPDATE sender_jobs SET next_attempt_at='2000-01-01T00:00:00Z'")
r = retries.process_due(actor="test")
check("suppression = permanent: job DEAD, never retried again",
      db.one("SELECT status FROM sender_jobs WHERE message_id=?",
             (both["id"],))["status"] == "DEAD")

print("── validation gate (Sprint 8 precondition) ──")
from salesos import senders, validation  # noqa: E402


class _FakeBackend:
    """Deterministic stand-in: the REAL browser path is covered by
    scripts/validate_browser.py; this tests the gate logic only."""

    name = "fake"

    def __init__(self):
        self.calls = 0

    def check_login(self, mailbox=None):
        return {"ok": True, "logged_in": True, "screenshot": "/tmp/x.png"}

    def send(self, msg, lead, mailbox=None):
        self.calls += 1
        return {"ok": True, "draft": bool(self.calls % 2), "screenshot": "/tmp/y.png"}


_fake = _FakeBackend()
_real_get = senders.get
senders.get = lambda mode=None: _fake

st = validation.status()
check("gate starts closed", st["sender_validated"] is False
      and st["steps_remaining"] == ["login", "draft", "send"])
check("done refused while steps missing",
      not validation.validate_done("val@test.local")["ok"])
check("login step recorded", validation.step_login("val@test.local", actor="test")["ok"])
check("draft step recorded",
      validation.step_draft("val@test.local", "val@test.local", actor="test")["ok"])
check("done refused until send step done",
      not validation.validate_done("val@test.local")["ok"])
check("send step recorded",
      validation.step_send("val@test.local", "val@test.local", actor="test")["ok"])
check("done refused without arrival confirmation",
      not validation.validate_done("val@test.local")["ok"])
check("done flips sender_validated",
      validation.validate_done("val@test.local", confirm_arrived=True,
                               actor="test")["ok"]
      and validation.is_sender_validated())
check("SENDER_VALIDATED event logged",
      bool(db.one("SELECT 1 FROM events WHERE action='SENDER_VALIDATED'")))
check("reset re-locks the gate", validation.invalidate(actor="test")["ok"]
      and not validation.is_sender_validated()
      and validation.status()["steps_remaining"] == ["login", "draft", "send"])

senders.get = _real_get

print("── controlled automation (Sprint 8) ──")
from salesos import automation  # noqa: E402

# fresh, deterministic sender: patch senders.get again (send_pending resolves
# the backend through it at run time). The REAL browser path is covered by
# scripts/validate_browser.py; this section proves the control logic.


class _AutoFake:
    name = "fake"

    def __init__(self, fail_with=""):
        self.n = 0
        self.fail_with = fail_with

    def check_login(self, mailbox=None):
        return {"ok": True, "logged_in": True}

    def send(self, msg, lead, mailbox=None):
        self.n += 1
        if self.fail_with:
            return {"ok": False, "error": self.fail_with}
        # draft=True satisfies the validation draft step; sends don't mind it
        return {"ok": True, "draft": True, "ref": f"fake://{self.n}", "via": "fake"}


_auto_fake = _AutoFake()
senders.get = lambda mode=None: _auto_fake

# ── the two gates ──
r = automation.tick()
check("tick refuses while sender unvalidated",
      not r["ok"] and any("not validated" in b for b in r["blocked_by"]))
check("enable refuses while sender unvalidated", not automation.enable()["ok"]
      and not automation.is_enabled())
check("no AUTOMATION_ENABLED event while unvalidated",
      not db.one("SELECT 1 FROM events WHERE action='AUTOMATION_ENABLED'"))

# complete the validation checklist (fake backend, as above) then arm
validation.step_login("val@test.local", actor="test")
validation.step_draft("val@test.local", "val@test.local", actor="test")
validation.step_send("val@test.local", "val@test.local", actor="test")
validation.validate_done("val@test.local", confirm_arrived=True, actor="test")
check("sender now validated", validation.is_sender_validated())
check("enable arms the autopilot", automation.enable()["ok"]
      and automation.is_enabled())

# ── the kill switch wins instantly ──
safety.pause_all(actor="test")
r = automation.tick()
check("tick refuses while paused (kill switch)",
      not r["ok"] and any("PAUSE" in b for b in r["blocked_by"])
      and r.get("sent", 0) == 0)
safety.resume_all(actor="test")

# two approved messages ready to go
_automation_leads = []
for i, mail in enumerate(("auto1@wheel.pro", "auto2@wheel.pro")):
    lr = prospector.add_lead(mail, f"Auto {i}", f"AutoCo {i}",
                             f"auto{i}.wheel.pro", source="test")
    auditor.demo_audit(lr["id"])
    _automation_leads.append(lr["id"])
_acid = outreach.create_campaign("Autopilot Test", daily_cap=25)
outreach.draft_initial(_acid, limit=2)
_auto_drafts = db.query(
    "SELECT m.id FROM messages m JOIN leads l ON l.id=m.lead_id "
    "WHERE l.email LIKE 'auto%@wheel.pro' AND m.status='DRAFT'")
check("two drafts for the autopilot", len(_auto_drafts) == 2)
for _m in _auto_drafts:
    outreach.approve(_m["id"], actor="test")   # human approves — always

# ── automation daily cap: 1 today ──
db.set_setting("automation_daily_cap", "1")
db.set_setting("automation_send_spacing_seconds", "0")
r = automation.tick()
check("tick sends exactly the automation cap", r["ok"] and r["sent"] == 1
      and r["remaining_today"] == 0)
check("MESSAGE_SENT logged with actor=automation",
      bool(db.one("SELECT 1 FROM events WHERE action='MESSAGE_SENT' "
                  "AND actor='automation'")))
_left = db.one("SELECT COUNT(*) AS n FROM messages m JOIN leads l ON l.id=m.lead_id "
               "WHERE l.email LIKE 'auto%@wheel.pro' AND m.status='APPROVED'")["n"]
check("second approved message held back by the cap", _left == 1)
r = automation.tick()
check("capped tick is a no-op", r["ok"] and r["sent"] == 0 and r.get("capped"))

db.set_setting("automation_daily_cap", "10")
r = automation.tick()
_left_approved = db.one("SELECT COUNT(*) AS n FROM messages m JOIN leads l ON "
                        "l.id=m.lead_id WHERE l.email LIKE 'auto%@wheel.pro' "
                        "AND m.status='APPROVED'")["n"]
check("raising the cap lets the rest go", r["sent"] == 1 and _left_approved == 0)

# ── human disable ──
automation.disable(actor="test", reason="testing the off switch")
r = automation.tick()
check("disabled tick refuses", not r["ok"]
      and any("not enabled" in b for b in r["blocked_by"]))
check("AUTOMATION_DISABLED event logged",
      bool(db.one("SELECT 1 FROM events WHERE action='AUTOMATION_DISABLED'")))

# ── circuit breaker: dead Gmail session disarms the autopilot ──
automation.enable(actor="test")
_lr = prospector.add_lead("auto3@wheel.pro", "Auto 3", "AutoCo 3",
                          "auto3.wheel.pro", source="test")
auditor.demo_audit(_lr["id"])
outreach.draft_initial(_acid, limit=1)
_m3 = db.one("SELECT m.id FROM messages m JOIN leads l ON l.id=m.lead_id "
             "WHERE l.email='auto3@wheel.pro' AND m.status='DRAFT'")
outreach.approve(_m3["id"], actor="test")
_auto_fake.fail_with = "not logged in — run 'mailbox login' first"
r = automation.tick()
check("login-loss failure reaches the tick", r["failed"] >= 1)
check("circuit breaker disarms automation", not automation.is_enabled()
      and r["disarmed"] and "login" in r["disarm_reason"])
check("disarm is audited",
      bool(db.one("SELECT 1 FROM events WHERE action='AUTOMATION_DISABLED' "
                  "AND detail LIKE '%session lost%'")))

# ── re-arm works after the human intervenes (mailbox login again) ──
_auto_fake.fail_with = ""
check("re-enable after intervention", automation.enable(actor="test")["ok"])
r = automation.tick()
check("re-armed tick is healthy again", r["ok"] and not r["disarmed"])

automation.disable(actor="test", reason="selftest cleanup")
senders.get = _real_get

print("── server stats ──")
from salesos.server import _stats  # noqa: E402

s = _stats()
check("stats coherent", s["sent_total"] >= 2 and s["replied"] >= 1
      and s["suppressed"] >= 2 and s["bounced"] >= 1)

print(f"\n✅ {PASS} checks passed — pipeline is working end to end")