"""salesos CLI — one entry point for the whole pipeline.

    python -m salesos.cli <command> ...

Run `--help` on any subcommand for details. A typical first session:

    python -m salesos.cli demo-seed          # sample data
    python -m salesos.cli serve              # open the dashboard
    python -m salesos.cli add-lead --email owner@shop.com --company "Shop" --website shop.com
    python -m salesos.cli audit              # audit all unaudited leads
    python -m salesos.cli campaign create "Website Audit" --cap 15
    python -m salesos.cli draft "Website Audit" --limit 5
    python -m salesos.cli queue              # review drafts
    python -m salesos.cli approve --all
    python -m salesos.cli send --limit 5     # writes .eml files to data/outbox
    python -m salesos.cli replies mark owner@shop.com
"""

from __future__ import annotations

import argparse
import json
import sys

from . import auditor, db, inbox, outreach, prospector, safety, server
from .scoring import rescore_all


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def cmd_demo_seed(_):
    db.init_db()
    from .demo import seed
    _print(seed())


def cmd_add_lead(a):
    db.init_db()
    _print(prospector.add_lead(a.email, a.contact_name or "", a.company or "",
                               a.website or "", a.phone or "", a.source or "cli",
                               a.country or "", a.industry or "", a.notes or ""))


def cmd_import(a):
    db.init_db()
    _print(prospector.import_csv_file(a.path, source=a.source))


def cmd_leads(a):
    db.init_db()
    sql = ("SELECT l.id, l.email, l.company, l.website, l.status, l.score, l.opportunity, "
           "l.follow_up_count, c.name AS campaign FROM leads l "
           "LEFT JOIN campaigns c ON c.id=l.campaign_id")
    args = ()
    if a.status:
        sql += " WHERE l.status=?"
        args = (a.status.upper(),)
    sql += " ORDER BY l.score DESC LIMIT ?"
    args += (a.limit,)
    rows = db.dict_rows(db.query(sql, args))
    if a.json:
        return _print(rows)
    fmt = "{:<4} {:<32} {:<24} {:<14} {:>5}  {:<14} {}"
    print(fmt.format("id", "email", "company", "status", "score", "opportunity", "campaign"))
    for r in rows:
        print(fmt.format(r["id"], r["email"][:31], (r["company"] or "")[:23],
                         r["status"], r["score"], r["opportunity"] or "-",
                         r["campaign"] or "-"))


def cmd_audit(a):
    db.init_db()
    if a.lead:
        row = auditor.audit_lead(a.lead, actor="cli")
        _print({"ok": bool(row), "overall": row["overall"] if row else None,
                "report": row["report_path"] if row else None})
    else:
        _print({"audited": auditor.audit_all(only_missing=not a.all, limit=a.limit)})


def cmd_rescore(_):
    db.init_db()
    _print({"rescored": rescore_all()})


def cmd_campaign(a):
    db.init_db()
    if a.action == "create":
        _print({"id": outreach.create_campaign(a.name, a.cap, a.description or "")})
    elif a.action == "list":
        _print(db.dict_rows(db.query("SELECT * FROM campaigns")))
    else:
        status = {"pause": "PAUSED", "resume": "ACTIVE", "stop": "STOPPED"}[a.action]
        _print({"ok": safety.set_campaign_status(a.name, status, actor="cli")})


def cmd_draft(a):
    db.init_db()
    _print(outreach.draft_initial(a.campaign, limit=a.limit, min_score=a.min_score))


def cmd_followups(a):
    db.init_db()
    _print(outreach.draft_followups(limit=a.limit))


def cmd_queue(a):
    db.init_db()
    rows = db.dict_rows(db.query(
        """SELECT m.id, l.email, l.score, c.name AS campaign, m.kind, m.subject
           FROM messages m JOIN leads l ON l.id=m.lead_id
           JOIN campaigns c ON c.id=m.campaign_id
           WHERE m.status=? ORDER BY l.score DESC LIMIT ?""",
        (a.status.upper(), a.limit)))
    if a.json:
        return _print(rows)
    for r in rows:
        print(f"#{r['id']:<4} [{r['kind']:<11}] score {r['score']:<3} {r['email']:<30} {r['subject']}")


def cmd_show_message(a):
    db.init_db()
    msg = db.one("""SELECT m.*, l.email FROM messages m JOIN leads l ON l.id=m.lead_id
                    WHERE m.id=?""", (a.id,))
    if not msg:
        return print("not found")
    print(f"To: {msg['email']}\nSubject: {msg['subject']}\n---\n{msg['body']}")


def cmd_approve(a):
    db.init_db()
    if a.all:
        n = 0
        for r in db.query("SELECT id FROM messages WHERE status='DRAFT'"):
            if outreach.approve(r["id"], actor="cli").get("ok"):
                n += 1
        _print({"approved": n})
    else:
        _print(outreach.approve(a.id, actor="cli"))


def cmd_cancel(a):
    db.init_db()
    _print(outreach.cancel(a.id, actor="cli"))


def cmd_send(a):
    db.init_db()
    _print(outreach.send_pending(limit=a.limit, campaign_ref=a.campaign,
                                 sender_mode=a.sender, actor="cli"))


def cmd_replies(a):
    db.init_db()
    if a.action == "mark":
        _print(inbox.mark(a.email, note=a.note or "", actor="cli"))
    else:
        _print(inbox.scan_imap())


def cmd_status(a):
    db.init_db()
    lead = db.get_lead_by_email(a.email)
    if not lead:
        return _print({"ok": False, "error": "unknown lead"})
    db.execute("UPDATE leads SET status=?, updated_at=? WHERE id=?",
               (a.status.upper(), db.now(), lead["id"]))
    db.log_event("STATUS_CHANGE", "lead", lead["id"],
                 f"{lead['status']} → {a.status.upper()}", actor="cli")
    _print({"ok": True})


def cmd_stop_contact(a):
    db.init_db()
    _print(safety.stop_contact(a.email, reason=a.reason, actor="cli"))


def cmd_bounce(a):
    db.init_db()
    _print(safety.mark_bounce(a.email, note=a.note or "", actor="cli"))


def cmd_retry(a):
    db.init_db()
    from . import retries
    if a.action == "list":
        return _print(db.dict_rows(db.query(
            """SELECT j.id, j.message_id, j.backend, j.attempts, j.max_attempts,
                      j.status, j.next_attempt_at, j.last_error, l.email
               FROM sender_jobs j JOIN messages m ON m.id=j.message_id
               JOIN leads l ON l.id=m.lead_id ORDER BY j.id DESC LIMIT 50""")))
    _print(retries.process_due(limit=a.limit, actor="cli"))


def cmd_automation(a):
    from . import automation
    db.init_db()
    if a.action == "status":
        return _print(automation.status())
    if a.action == "enable":
        return _print(automation.enable(actor="cli"))
    if a.action == "disable":
        return _print(automation.disable(actor="cli"))
    if a.action == "tick":
        r = automation.tick(actor="cli")
        if not r.get("ok"):
            print("REFUSED — gates closed:", file=sys.stderr)
            for b in r.get("blocked_by", []):
                print(f"  · {b}", file=sys.stderr)
        return _print(r)
    if a.action == "watch":
        import time as _time
        print("controlled autopilot — Ctrl+C stops. Every tick re-checks "
              "all gates; the pause-all kill switch wins instantly.")
        deadline = _time.time() + a.max_hours * 3600
        n = 0
        try:
            while _time.time() < deadline:
                r = automation.tick(actor="cli-watch")
                n += 1
                print(f"[{_time.strftime('%H:%M:%S')}] tick {n}: "
                      f"sent {r.get('sent', 0)} · blocked {r.get('blocked', 0)} "
                      f"· failed {r.get('failed', 0)}"
                      + (f" · DISARMED: {r['disarm_reason']}" if r.get("disarmed") else "")
                      + ("" if r.get("ok", True) else f" · REFUSED: {r.get('blocked_by')}"))
                if r.get("disarmed"):
                    print("circuit breaker tripped — automation is OFF. "
                          "Investigate, then 'automation enable'.")
                    return _print(r)
                if _time.time() + a.interval > deadline:
                    break
                _time.sleep(a.interval)
        except KeyboardInterrupt:
            print("\nstopped by human — automation state is unchanged "
                  "(see 'automation status').")


def cmd_mailbox(a):
    db.init_db()
    if a.action == "list":
        return _print(db.dict_rows(db.query("SELECT * FROM mailboxes ORDER BY id")))
    if not a.email:
        return print("email required", file=sys.stderr) or sys.exit(2)
    email = a.email.strip().lower()
    if a.action == "add":
        db.execute(
            """INSERT INTO mailboxes(email, backend, daily_cap, enabled, created_at)
               VALUES (?,?,?,?,?)
               ON CONFLICT(email) DO UPDATE SET backend=excluded.backend,
               daily_cap=excluded.daily_cap""",
            (email, a.backend, a.cap, 1, db.now()))
        db.log_event("MAILBOX_ADDED", "mailbox", email, f"backend={a.backend}", actor="cli")
        return _print({"ok": True, "email": email, "backend": a.backend})
    if a.action in ("enable", "disable"):
        db.execute("UPDATE mailboxes SET enabled=? WHERE email=?",
                   (1 if a.action == "enable" else 0, email))
        db.log_event(f"MAILBOX_{a.action.upper()}D", "mailbox", email, actor="cli")
        return _print({"ok": True})
    if a.action == "login":
        from .pw_gmail import PlaywrightGmailBackend
        return _print(PlaywrightGmailBackend().interactive_login(email))
    if a.action == "validate":
        from . import validation
        # argparse maps positionals left→right, so `mailbox validate login you@x`
        # arrives as email="login", vstep="you@x". Disambiguate by known steps.
        steps = {"status", "login", "draft", "send", "done", "reset"}
        step = a.vstep if a.vstep in steps else (
            a.email if a.email in steps else "status")
        mbox = None
        if a.email and a.email not in steps:
            mbox = a.email
        elif a.vstep and a.vstep not in steps:
            mbox = a.vstep
        if step == "status":
            return _print(validation.status())
        if step == "login":
            if not mbox:
                return print("email required", file=sys.stderr) or sys.exit(2)
            return _print(validation.step_login(mbox, actor="cli"))
        if step == "draft":
            if not mbox or not a.to:
                return print("email and --to required (--to = an address you control)",
                             file=sys.stderr) or sys.exit(2)
            return _print(validation.step_draft(mbox, a.to, actor="cli"))
        if step == "send":
            if not mbox or not a.to:
                return print("email and --to required (--to = an address you control)",
                             file=sys.stderr) or sys.exit(2)
            return _print(validation.step_send(mbox, a.to, actor="cli"))
        if step == "done":
            if not mbox:
                return print("email required", file=sys.stderr) or sys.exit(2)
            return _print(validation.validate_done(mbox, a.confirm_arrived, actor="cli"))
        if step == "reset":
            return _print(validation.invalidate(actor="cli"))


def cmd_pause_all(_):
    db.init_db()
    safety.pause_all(actor="cli")
    print("GLOBAL PAUSE active — nothing will send.")


def cmd_resume_all(_):
    db.init_db()
    safety.resume_all(actor="cli")
    print("Resumed.")


def cmd_stats(_):
    db.init_db()
    from .server import _stats
    s = _stats()
    print(f"""
╔═════════════════ TRIO OS · COMMAND CENTER ════════════╗
  Leads             {s['leads']:<5}  Prospects      {s['prospects']:<5}
  Audited           {s['audited']:<5}  Drafts ready   {s['drafts']:<5}
  Approved          {s['approved']:<5}  Sent total     {s['sent_total']:<5}
  Sent today        {s['sent_today']:<3}/{s['daily_cap']:<4}  Replies        {s['replied']:<5}
  Calls booked      {s['calls']:<5}  Clients        {s['clients']:<5}
  Global pause      {'ON ⛔' if s['paused'] else 'off'}
╚═══════════════════════════════════════════════════════╝""")


def cmd_export(a):
    db.init_db()
    print(outreach.export_approved(a.path))


# ------------------------------------------------------------------ sales

def cmd_services(a):
    db.init_db()
    from . import pricing
    if a.action == "seed":
        return _print({"seeded": pricing.seed_catalog()})
    if a.action == "set":
        svc = pricing.get_service(a.name)
        if not svc:
            return _print({"ok": False, "error": "unknown service"})
        for field, val in (("base_price", a.base), ("min_price", a.min),
                           ("max_price", a.max), ("est_hours", a.hours)):
            if val is not None:
                db.execute(f"UPDATE services SET {field}=? WHERE id=?", (val, svc["id"]))
        db.log_event("SERVICE_UPDATED", "service", svc["id"], a.name, actor="cli")
        return _print({"ok": True})
    _print(db.dict_rows(db.query(
        "SELECT id, name, base_price, min_price, max_price, unit, est_hours, active "
        "FROM services ORDER BY name")))


def cmd_quote(a):
    db.init_db()
    from . import billing, pricing, quotations
    pricing.seed_catalog()  # idempotent
    if a.action == "new":
        answers = {
            "pages": a.pages, "sections": a.sections,
            "custom_functionality": a.custom_functionality,
            "custom_functionality_list": (a.custom_functionality_list or "").split("|")
                if a.custom_functionality_list else [],
            "integrations": a.integrations,
            "integration_names": (a.integration_names or "").split("|")
                if a.integration_names else [],
            "animations": a.animations, "custom_theme": a.custom_theme,
            "shopify_plus": a.shopify_plus, "migration": a.migration,
            "urgent": a.urgent, "revision_rounds": a.revision_rounds,
            "responsive": not a.no_responsive,
        }
        result = quotations.create_draft(a.lead, a.service, answers, add_ons=a.add_ons,
                                         project_name=a.project or "", actor="cli")
        return _print(result)
    if a.action == "list":
        return _print(db.dict_rows(db.query(
            """SELECT q.id, q.number, q.status, q.suggested, q.final_price, q.project_name,
                      l.email, l.company FROM quotations q JOIN leads l ON l.id=q.lead_id
               ORDER BY q.id DESC LIMIT 50""")))
    if a.action == "show":
        b = quotations.breakdown(a.ref)
        return print(open(b["quote"]["doc_path"].replace(".html", ".md")).read()) if b else print("not found")
    if a.action == "preview":
        return _print(pricing.suggest(a.service, json.loads(a.answers or "{}"), a.add_ons))
    actions = {"submit": quotations.submit, "viewed": quotations.mark_viewed,
               "sent": quotations.mark_sent, "accept": quotations.accept,
               "decline": quotations.decline, "negotiate": quotations.negotiate,
               "expire": quotations.expire, "cancel": quotations.cancel}
    if a.action == "approve":
        return _print(quotations.approve(a.ref, final_price=a.price, actor="cli"))
    if a.action in actions:
        return _print(actions[a.action](a.ref, actor="cli"))
    print(f"unknown quote action {a.action}", file=sys.stderr)
    sys.exit(2)


def cmd_contract(a):
    db.init_db()
    from . import billing
    if a.action == "list":
        return _print(db.dict_rows(db.query(
            """SELECT c.id, c.number, c.status, c.signed_at, q.project_name, l.email
               FROM contracts c JOIN quotations q ON q.id=c.quotation_id
               JOIN leads l ON l.id=c.lead_id ORDER BY c.id DESC""")))
    if a.action == "send":
        return _print(billing.contract_send(a.ref, actor="cli"))
    if a.action == "sign":
        return _print(billing.contract_sign(a.ref, actor="cli"))
    if a.action == "show":
        c = billing.get_contract(a.ref)
        return print(open(c["doc_path"].replace(".html", ".md")).read()) if c else print("not found")


def cmd_invoice(a):
    db.init_db()
    from . import billing
    if a.action == "list":
        return _print(db.dict_rows(db.query(
            """SELECT i.id, i.number, i.kind, i.status, i.amount_total, i.amount_due,
                      q.project_name, l.email FROM invoices i
               JOIN quotations q ON q.id=i.quotation_id JOIN leads l ON l.id=i.lead_id
               ORDER BY i.id DESC""")))
    actions = {"approve": billing.invoice_approve, "sent": billing.invoice_send,
               "expect": billing.invoice_expect_payment}
    if a.action in actions:
        return _print(actions[a.action](a.ref, actor="cli"))
    if a.action == "paid":
        return _print(billing.record_payment(a.ref, amount=a.amount,
                                             method=a.method or "", actor="cli"))
    if a.action == "final":
        return _print(billing.create_invoice(int(a.ref), kind="FINAL", actor="cli"))
    if a.action == "show":
        inv = billing.get_invoice(a.ref)
        return print(open(inv["doc_path"].replace(".html", ".md")).read()) if inv else print("not found")


def cmd_project(a):
    db.init_db()
    from . import billing, onboarding
    if a.action == "list":
        rows = db.dict_rows(db.query(
            """SELECT p.id, p.status, p.name, l.email, l.company FROM projects p
               JOIN leads l ON l.id=p.lead_id ORDER BY p.id DESC"""))
        for r in rows:
            r["onboarding"] = onboarding.progress(r["id"])
        return _print(rows)
    status = {"start": "ACTIVE", "done": "DONE", "hold": "ON_HOLD"}[a.action]
    return _print(billing.set_project_status(a.id, status, force=a.force, actor="cli"))


def cmd_careplan(a):
    db.init_db()
    from . import retention
    if a.action == "list":
        return _print(retention.list_all())
    if a.action == "due":
        return _print(retention.due_reviews())
    if a.action == "offer":
        return _print(retention.offer(a.ref, tier=a.tier or "light",
                                      monthly_price=a.price, actor="cli"))
    if a.action == "review":
        return _print(retention.complete_review(a.ref, note=a.note or "", actor="cli"))
    fn = {"activate": retention.activate, "pause": retention.pause,
          "cancel": retention.cancel}[a.action]
    return _print(fn(a.ref, actor="cli"))


def cmd_onboarding(a):
    db.init_db()
    from . import onboarding
    if a.action == "list":
        return _print({"items": onboarding.get_checklist(a.project),
                       "progress": onboarding.progress(a.project)})
    if a.action == "packet":
        out = onboarding.write_packet(a.project)
        return _print({"ok": bool(out), "path": out}) if out \
            else _print({"ok": False, "error": "project not found"})
    fn = {"done": onboarding.complete, "na": onboarding.mark_na,
          "reopen": onboarding.reopen}[a.action]
    return _print(fn(a.item, note=a.note or "", actor="cli"))


def cmd_deals(a):
    db.init_db()
    rows = db.dict_rows(db.query(
        """SELECT q.number, q.status, q.final_price, q.suggested, q.project_name, l.email,
                  l.company FROM quotations q JOIN leads l ON l.id=q.lead_id
           ORDER BY q.id DESC"""))
    if not rows:
        return print("No deals yet. Create one: quote new --lead <email> --service \"…\"")
    fmt = "{:<14} {:<18} {:>9}  {:<32} {}"
    print(fmt.format("number", "status", "price", "project", "client"))
    total_open = 0.0
    for r in rows:
        price = r["final_price"] or r["suggested"]
        if r["status"] not in ("DECLINED", "EXPIRED", "CANCELLED"):
            total_open += float(price)
        print(fmt.format(r["number"], r["status"], f"${price:,.0f}",
                         (r["project_name"] or "")[:31], r["company"] or r["email"]))
    print(f"\nOpen pipeline: ${total_open:,.0f}")


def cmd_serve(a):
    server.run(port=a.port)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="salesos", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("demo-seed", help="load sample data (clearly labelled demo)")

    s = sub.add_parser("add-lead", help="add a single prospect")
    s.add_argument("--email", required=True)
    s.add_argument("--contact-name")
    s.add_argument("--company")
    s.add_argument("--website")
    s.add_argument("--phone")
    s.add_argument("--source")
    s.add_argument("--country")
    s.add_argument("--industry")
    s.add_argument("--notes")
    s.set_defaults(fn=cmd_add_lead)

    s = sub.add_parser("import", help="import a CSV of leads")
    s.add_argument("path")
    s.add_argument("--source", default="csv")
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("leads", help="list leads")
    s.add_argument("--status")
    s.add_argument("--limit", type=int, default=30)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_leads)

    s = sub.add_parser("audit", help="audit websites")
    s.add_argument("--lead", type=int, help="audit a single lead id")
    s.add_argument("--all", action="store_true", help="re-audit even if audited")
    s.add_argument("--limit", type=int, default=25)
    s.set_defaults(fn=cmd_audit)

    sub.add_parser("rescore", help="recompute all lead scores").set_defaults(fn=cmd_rescore)

    s = sub.add_parser("campaign", help="manage campaigns")
    s.add_argument("action", choices=["create", "list", "pause", "resume", "stop"])
    s.add_argument("name", nargs="?")
    s.add_argument("--cap", type=int, default=25)
    s.add_argument("--description")
    s.set_defaults(fn=cmd_campaign)

    s = sub.add_parser("draft", help="create outreach drafts for a campaign")
    s.add_argument("campaign")
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--min-score", type=int, default=0)
    s.set_defaults(fn=cmd_draft)

    s = sub.add_parser("followups", help="draft due follow-ups")
    s.add_argument("--limit", type=int, default=25)
    s.set_defaults(fn=cmd_followups)

    s = sub.add_parser("queue", help="show the message queue")
    s.add_argument("--status", default="DRAFT")
    s.add_argument("--limit", type=int, default=30)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_queue)

    s = sub.add_parser("show", help="print a message")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_show_message)

    s = sub.add_parser("approve", help="approve drafts")
    s.add_argument("--id", type=int)
    s.add_argument("--all", action="store_true")
    s.set_defaults(fn=cmd_approve)

    s = sub.add_parser("cancel", help="cancel a draft")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_cancel)

    s = sub.add_parser("send", help="send approved messages (safety-gated)")
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--campaign")
    s.add_argument("--sender",
                   choices=["outbox", "smtp", "playwright_draft", "playwright_send"])
    s.set_defaults(fn=cmd_send)

    s = sub.add_parser("mailbox", help="register/enable/login/validate a sending mailbox")
    s.add_argument("action", choices=["add", "list", "login", "enable", "disable",
                                      "validate"])
    s.add_argument("email", nargs="?")
    s.add_argument("--backend", default="outbox",
                   choices=["outbox", "smtp", "playwright_draft", "playwright_send"])
    s.add_argument("--cap", type=int, default=20)
    s.add_argument("vstep", nargs="?",
                   help="validate step: status/login/draft/send/done/reset")
    s.add_argument("--to", help="validation recipient — an address you control")
    s.add_argument("--confirm-arrived", action="store_true",
                   help="affirm the real validation send ARRIVED (required by 'validate done')")
    s.set_defaults(fn=cmd_mailbox)

    s = sub.add_parser("replies", help="reply handling")
    s.add_argument("action", choices=["mark", "scan"])
    s.add_argument("email", nargs="?")
    s.add_argument("--note")
    s.set_defaults(fn=cmd_replies)

    s = sub.add_parser("status", help="set a lead's pipeline status")
    s.add_argument("email")
    s.add_argument("status", choices=[x.lower() for x in db.LEAD_STATUSES])
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("stop-contact", help="permanently suppress an email")
    s.add_argument("email")
    s.add_argument("--reason", default="opt-out")
    s.set_defaults(fn=cmd_stop_contact)

    s = sub.add_parser("bounce", help="register a hard bounce (auto-suppresses)")
    s.add_argument("action", choices=["mark"])
    s.add_argument("email", nargs="?")
    s.add_argument("--note", help="e.g. the mailer-daemon error code")
    s.set_defaults(fn=cmd_bounce)

    s = sub.add_parser("retry", help="retry queue: list / process due jobs")
    s.add_argument("action", choices=["list", "process"])
    s.add_argument("--limit", type=int, default=10)
    s.set_defaults(fn=cmd_retry)

    s = sub.add_parser("automation", help="controlled autopilot (Sprint 8)")
    s.add_argument("action", choices=["status", "enable", "disable", "tick", "watch"])
    s.add_argument("--interval", type=float, default=300,
                   help="seconds between watch ticks (default 300)")
    s.add_argument("--max-hours", type=float, default=8,
                   help="watch stops after this many hours (default 8)")
    s.set_defaults(fn=cmd_automation)

    sub.add_parser("pause-all", help="GLOBAL kill switch").set_defaults(fn=cmd_pause_all)
    sub.add_parser("resume-all").set_defaults(fn=cmd_resume_all)
    sub.add_parser("stats", help="terminal command center").set_defaults(fn=cmd_stats)

    s = sub.add_parser("services", help="service catalog (price list)")
    s.add_argument("action", choices=["list", "seed", "set"], nargs="?", default="list")
    s.add_argument("name", nargs="?")
    s.add_argument("--base", type=float)
    s.add_argument("--min", type=float)
    s.add_argument("--max", type=float)
    s.add_argument("--hours", type=float)
    s.set_defaults(fn=cmd_services)

    s = sub.add_parser("quote", help="quotations: new/submit/approve/send/accept…")
    s.add_argument("action",
                   choices=["new", "list", "show", "preview", "submit", "approve", "sent",
                            "viewed", "accept", "decline", "negotiate", "expire", "cancel"])
    s.add_argument("ref", nargs="?", help="quote id or number (e.g. 1 or Q-2026-0001)")
    s.add_argument("--lead", help="lead id or email (for 'new')")
    s.add_argument("--service", help="service name (for 'new'/'preview')")
    s.add_argument("--project")
    s.add_argument("--pages", type=int, default=1)
    s.add_argument("--sections", type=int, default=6)
    s.add_argument("--custom-functionality", type=int, default=0)
    s.add_argument("--custom-functionality-list", help="pipe-separated, e.g. 'filters|bundle builder'")
    s.add_argument("--integrations", type=int, default=0)
    s.add_argument("--integration-names", help="pipe-separated, e.g. 'Klaviyo|Yotpo'")
    s.add_argument("--animations", action="store_true")
    s.add_argument("--custom-theme", action="store_true")
    s.add_argument("--shopify-plus", action="store_true")
    s.add_argument("--migration", action="store_true")
    s.add_argument("--urgent", action="store_true")
    s.add_argument("--no-responsive", action="store_true")
    s.add_argument("--revision-rounds", type=int, default=2)
    s.add_argument("--add-ons", type=float, default=0)
    s.add_argument("--price", type=float, help="final price for approve")
    s.add_argument("--answers", help="JSON scope answers for preview")
    s.set_defaults(fn=cmd_quote)

    s = sub.add_parser("contract", help="contracts: list/show/send/sign")
    s.add_argument("action", choices=["list", "show", "send", "sign"])
    s.add_argument("ref", nargs="?")
    s.set_defaults(fn=cmd_contract)

    s = sub.add_parser("invoice", help="invoices: list/show/approve/sent/expect/paid/final")
    s.add_argument("action", choices=["list", "show", "approve", "sent", "expect", "paid", "final"])
    s.add_argument("ref", nargs="?")
    s.add_argument("--amount", type=float)
    s.add_argument("--method")
    s.set_defaults(fn=cmd_invoice)

    sub.add_parser("deals", help="sales pipeline overview").set_defaults(fn=cmd_deals)

    s = sub.add_parser("project", help="projects: list/start/done/hold (start needs onboarding)")
    s.add_argument("action", choices=["list", "start", "done", "hold"])
    s.add_argument("id", type=int, nargs="?", default=0)
    s.add_argument("--force", action="store_true",
                   help="start despite incomplete onboarding (logged override)")
    s.set_defaults(fn=cmd_project)

    s = sub.add_parser("onboarding", help="client onboarding checklist & packet")
    s.add_argument("action", choices=["list", "done", "na", "reopen", "packet"])
    s.add_argument("project", type=int, nargs="?", default=0,
                   help="project id (for list/packet)")
    s.add_argument("item", type=int, nargs="?", default=0,
                   help="onboarding item id (for done/na/reopen)")
    s.add_argument("--note")
    s.set_defaults(fn=cmd_onboarding)

    s = sub.add_parser("careplan", help="retention care plans: offer/activate/review…")
    s.add_argument("action", choices=["list", "due", "offer", "activate",
                                      "pause", "cancel", "review"])
    s.add_argument("ref", nargs="?", default=0,
                   help="project id (offer) or care-plan id (others)")
    s.add_argument("--tier", choices=["light", "pro", "full"])
    s.add_argument("--price", type=float, help="override the tier's monthly price")
    s.add_argument("--note")
    s.set_defaults(fn=cmd_careplan)

    s = sub.add_parser("export", help="export the outreach queue to CSV")
    s.add_argument("--path", default="outreach_queue.csv")
    s.set_defaults(fn=cmd_export)

    s = sub.add_parser("serve", help="run the web dashboard")
    s.add_argument("--port", type=int, default=None)
    s.set_defaults(fn=cmd_serve)

    return p


def main(argv=None) -> None:
    args = build_parser().parse_args(argv)
    if not hasattr(args, "fn"):
        # demo-seed / pause-all etc. set no defaults? they do — safety net:
        dispatch = {"demo-seed": cmd_demo_seed, "rescore": cmd_rescore,
                    "pause-all": cmd_pause_all, "resume-all": cmd_resume_all,
                    "stats": cmd_stats}
        fn = dispatch.get(args.cmd)
        if fn:
            return fn(args)
        print("unknown command", file=sys.stderr)
        sys.exit(2)
    if args.cmd == "campaign" and args.action in {"create", "pause", "resume", "stop"} and not args.name:
        print("campaign name required", file=sys.stderr)
        sys.exit(2)
    if args.cmd == "replies" and args.action == "mark" and not args.email:
        print("email required for 'replies mark'", file=sys.stderr)
        sys.exit(2)
    if args.cmd == "bounce" and not args.email:
        print("email required for 'bounce mark'", file=sys.stderr)
        sys.exit(2)
    if args.cmd == "approve" and not (args.all or args.id):
        print("pass --id N or --all", file=sys.stderr)
        sys.exit(2)
    args.fn(args)


if __name__ == "__main__":
    main()