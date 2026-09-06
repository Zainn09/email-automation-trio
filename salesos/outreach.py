"""Engine 3 — OUTREACH.

Draft queue, human approval, safe sending, follow-up scheduling.

Flow:
    score leads → draft INITIAL (DRAFT) → human approves (APPROVED) →
    send_pending re-checks the full safety gate → sender backend → SENT

Follow-ups are created only for CONTACTED leads with no reply after
`follow_up_delay_days`, capped at `max_follow_ups`. Any reply (or opt-out,
or STOP) cancels all pending automation via the safety engine.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from . import copywriter, db, safety, senders


def create_campaign(name: str, daily_cap: int = 25, description: str = "") -> int:
    db.execute(
        "INSERT INTO campaigns(name, description, daily_cap, created_at) VALUES (?,?,?,?)"
        " ON CONFLICT(name) DO UPDATE SET description=excluded.description",
        (name.strip(), description, daily_cap, db.now()),
    )
    row = db.one("SELECT id FROM campaigns WHERE name=?", (name.strip(),))
    db.log_event("CAMPAIGN_CREATED", "campaign", row["id"], name)
    return row["id"]


# ------------------------------------------------------------------ drafting

def _latest_audit(lead_id: int):
    return db.one("SELECT * FROM audits WHERE lead_id=? ORDER BY id DESC LIMIT 1", (lead_id,))


def draft_initial(campaign_ref, limit: int = 10, min_score: int = 0) -> dict:
    campaign = db.get_campaign(campaign_ref)
    if not campaign:
        return {"ok": False, "error": "campaign not found"}
    created, skipped = 0, []
    rows = db.query(
        "SELECT * FROM leads WHERE status='PROSPECT' AND audit_id IS NOT NULL "
        "AND score>=? ORDER BY score DESC LIMIT ?", (min_score, limit * 3))
    for lead in rows:
        if created >= limit:
            break
        ok, reasons = safety.can_draft(lead, campaign)
        if not ok:
            skipped.append({"email": lead["email"], "reasons": reasons})
            continue
        # Policy dedupe: any non-canceled INITIAL blocks a fresh one — a FAILED
        # message must be retried or explicitly canceled, never silently cloned.
        existing = db.one(
            "SELECT status FROM messages WHERE lead_id=? AND campaign_id=? AND kind='INITIAL' "
            "AND status<>'CANCELED'", (lead["id"], campaign["id"]))
        if existing:
            skipped.append({"email": lead["email"],
                            "reasons": [f"already has INITIAL ({existing['status']}) — "
                                        f"retry it or cancel before re-drafting"]})
            continue
        audit = _latest_audit(lead["id"])
        copy = copywriter.generate(lead, audit)
        now = db.now()
        try:
            db.execute(
                """INSERT INTO messages(lead_id, campaign_id, kind, subject, body, provider,
                                        created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (lead["id"], campaign["id"], "INITIAL", copy["subject"], copy["body"],
                 copy["provider"], now, now),
            )
            db.execute("UPDATE leads SET campaign_id=?, updated_at=? WHERE id=?",
                       (campaign["id"], now, lead["id"]))
            created += 1
        except sqlite3.IntegrityError:
            skipped.append({"email": lead["email"], "reasons": ["already has a live INITIAL message"]})
    db.log_event("DRAFTS_CREATED", "campaign", campaign["id"],
                 f"{created} initial drafts", actor="outreach")
    return {"ok": True, "created": created, "skipped": skipped}


def draft_followups(limit: int = 25) -> dict:
    delay = int(db.get_setting("follow_up_delay_days", "3") or 3)
    max_fu = int(db.get_setting("max_follow_ups", "2") or 2)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=delay)).strftime("%Y-%m-%dT%H:%M:%SZ")

    created, skipped = 0, []
    rows = db.query(
        "SELECT * FROM leads WHERE status='CONTACTED' AND last_contacted_at<=? "
        "AND follow_up_count<? AND opted_out=0 ORDER BY score DESC LIMIT ?",
        (cutoff, max_fu, limit * 2))
    for lead in rows:
        if created >= limit:
            break
        msg = db.one(
            "SELECT * FROM messages WHERE lead_id=? AND status='SENT' ORDER BY id DESC LIMIT 1",
            (lead["id"],))
        if not msg:
            continue
        campaign = db.get_campaign(msg["campaign_id"])
        ok, reasons = safety.can_draft(lead, campaign)
        if not ok:
            skipped.append({"email": lead["email"], "reasons": reasons})
            continue
        n = lead["follow_up_count"] + 1
        copy = copywriter.follow_up(lead, n)
        now = db.now()
        try:
            db.execute(
                """INSERT INTO messages(lead_id, campaign_id, kind, subject, body, provider,
                                        created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (lead["id"], campaign["id"], f"FOLLOW_UP_{n}", copy["subject"], copy["body"],
                 copy["provider"], now, now),
            )
            created += 1
        except sqlite3.IntegrityError:
            pass  # that follow-up already exists
    db.log_event("FOLLOWUPS_CREATED", detail=f"{created} follow-up drafts", actor="outreach")
    return {"ok": True, "created": created, "skipped": skipped}


# ------------------------------------------------------------------ approval

def approve(message_id: int, actor: str = "human") -> dict:
    msg = db.one("SELECT * FROM messages WHERE id=?", (message_id,))
    if not msg:
        return {"ok": False, "error": "message not found"}
    if msg["status"] != "DRAFT":
        return {"ok": False, "error": f"message is {msg['status']}, not DRAFT"}
    lead, campaign = db.get_lead(msg["lead_id"]), db.get_campaign(msg["campaign_id"])
    ok, reasons = safety.can_draft(lead, campaign)
    if not ok:
        return {"ok": False, "error": "; ".join(reasons)}
    db.execute("UPDATE messages SET status='APPROVED', approved_at=?, updated_at=? WHERE id=?",
               (db.now(), db.now(), message_id))
    db.log_event("MESSAGE_APPROVED", "message", message_id, actor=actor)
    return {"ok": True}


def cancel(message_id: int, actor: str = "human") -> dict:
    db.execute("UPDATE messages SET status='CANCELED', updated_at=? "
               "WHERE id=? AND status IN ('DRAFT','APPROVED')",
               (db.now(), message_id))
    db.log_event("MESSAGE_CANCELED", "message", message_id, actor=actor)
    return {"ok": True}


def edit_draft(message_id: int, subject: str, body: str, actor: str = "human") -> dict:
    msg = db.one("SELECT * FROM messages WHERE id=?", (message_id,))
    if not msg or msg["status"] != "DRAFT":
        return {"ok": False, "error": "only DRAFT messages can be edited"}
    db.execute("UPDATE messages SET subject=?, body=?, updated_at=? WHERE id=?",
               (subject, body, db.now(), message_id))
    db.log_event("MESSAGE_EDITED", "message", message_id, actor=actor)
    return {"ok": True}


# ------------------------------------------------------------------ sending

def _mark_sent(msg_id: int, lead, mail_from: str, ref: str, via: str,
               kind: str, actor: str) -> None:
    """Single place where a message becomes SENT — used by live sends and
    by the retry engine, so lead state can never drift between the two."""
    now = db.now()
    db.execute(
        "UPDATE messages SET status='SENT', sent_at=?, mail_from=?, draft_path=?, "
        "updated_at=?, error='' WHERE id=?",
        (now, mail_from, ref, now, msg_id))
    new_status = "CONTACTED" if lead["status"] == "PROSPECT" else lead["status"]
    fu_inc = 1 if kind.startswith("FOLLOW_UP") else 0
    db.execute(
        "UPDATE leads SET status=?, last_contacted_at=?, "
        "follow_up_count=follow_up_count+?, updated_at=? WHERE id=?",
        (new_status, now, fu_inc, now, lead["id"]))
    db.log_event("MESSAGE_SENT", "message", msg_id,
                 f"→ {lead['email']} ({kind}) via {via}", actor=actor)


def send_pending(limit: int = 10, campaign_ref=None, sender_mode: str | None = None,
                 actor: str = "human") -> dict:
    sql = "SELECT * FROM messages WHERE status='APPROVED'"
    args: list = []
    if campaign_ref:
        c = db.get_campaign(campaign_ref)
        if c:
            sql += " AND campaign_id=?"
            args.append(c["id"])
    sql += " ORDER BY id LIMIT ?"
    args.append(limit * 2)

    # Mailbox routing: an explicitly enabled+active mailbox wins and dictates
    # the backend; otherwise fall back to the sender_mode setting.
    mailbox = senders.active_mailbox()
    backend = senders.get(sender_mode or (mailbox["backend"] if mailbox else None))
    default_from = db.get_setting("from_email", "")

    sent, blocked, failed = 0, [], []
    for msg in db.query(sql, args):
        if sent >= limit:
            break
        lead, campaign = db.get_lead(msg["lead_id"]), db.get_campaign(msg["campaign_id"])
        mail_from = msg["mail_from"] or (mailbox["email"] if mailbox else default_from)
        ok, reasons = safety.can_send(lead, campaign, mailbox)
        if not ok:
            blocked.append({"id": msg["id"], "email": lead["email"] if lead else "?",
                            "reasons": reasons})
            continue
        try:
            result = backend.send({**dict(msg), "mail_from": mail_from}, lead, mailbox)
            if not result.get("ok"):
                raise RuntimeError(result.get("error", "sender returned ok=false"))
            _mark_sent(msg["id"], lead, mail_from, result.get("ref", ""),
                       result.get("via", backend.name), msg["kind"], actor)
            sent += 1
        except Exception as exc:  # noqa: BLE001
            db.execute("UPDATE messages SET status='FAILED', error=?, updated_at=? WHERE id=?",
                       (str(exc)[:400], db.now(), msg["id"]))
            if mailbox:
                db.execute("UPDATE mailboxes SET last_error=? WHERE id=?",
                           (str(exc)[:300], mailbox["id"]))
            db.log_event("SEND_FAILED", "message", msg["id"], str(exc)[:300], actor=actor)
            from . import retries  # lazy: retries imports outreach
            retries.enqueue(msg["id"], mailbox=mailbox["email"] if mailbox else "",
                            backend=backend.name, error=str(exc), actor=actor)
            failed.append({"id": msg["id"], "error": str(exc)[:200], "retry_queued": True})
    return {"ok": True, "sent": sent, "blocked": blocked, "failed": failed,
            "backend": backend.name}


def export_approved(path: str = "outreach_queue.csv") -> str:
    import csv
    rows = db.query(
        """SELECT m.id, l.email, l.contact_name, l.company, l.website, l.score,
                  c.name AS campaign, m.kind, m.subject, m.body
           FROM messages m JOIN leads l ON l.id=m.lead_id
           JOIN campaigns c ON c.id=m.campaign_id
           WHERE m.status IN ('DRAFT','APPROVED') ORDER BY l.score DESC""")
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "email", "contact_name", "company", "website", "score",
                    "campaign", "kind", "subject", "body"])
        for r in rows:
            w.writerow([r[k] for k in r.keys()])
    return path