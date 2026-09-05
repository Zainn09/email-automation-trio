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
╔════════════════ AGENCY COMMAND CENTER ════════════════╗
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
    s.add_argument("--sender", choices=["outbox", "smtp", "playwright"])
    s.set_defaults(fn=cmd_send)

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

    sub.add_parser("pause-all", help="GLOBAL kill switch").set_defaults(fn=cmd_pause_all)
    sub.add_parser("resume-all").set_defaults(fn=cmd_resume_all)
    sub.add_parser("stats", help="terminal command center").set_defaults(fn=cmd_stats)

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
