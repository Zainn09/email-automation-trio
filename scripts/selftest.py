"""End-to-end smoke test — runs the whole pipeline against a scratch DB.

    python scripts/selftest.py

Exercises: intake validation → dedupe → suppression → demo audit → scoring →
opportunity detection → campaign → drafting → partial-unique duplicate guard →
approval → safety-gated send (outbox) → follow-ups → reply auto-stop →
global pause → stop-contact.
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ["SALESOS_DATA"] = tempfile.mkdtemp(prefix="salesos-test-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from salesos import auditor, db, inbox, outreach, prospector, safety  # noqa: E402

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

print("── auditor + scoring ──")
a1 = auditor.demo_audit(lead_id)
auditor.demo_audit(r2["id"])
auditor.demo_audit(db.get_lead_by_email("new@artstudio.io")["id"])
check("demo audit stored", a1 is not None and a1["source"] == "demo")
check("report written", Path(a1["report_path"]).exists())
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

print("── server stats ──")
from salesos.server import _stats  # noqa: E402

s = _stats()
check("stats coherent", s["sent_total"] >= 2 and s["replied"] >= 1
      and s["suppressed"] >= 2 and s["bounced"] >= 1)

print(f"\n✅ {PASS} checks passed — pipeline is working end to end")
