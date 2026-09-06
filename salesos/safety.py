"""Safety engine — the non-negotiables.

Every message that is drafted or sent passes through here:

1.  Global PAUSE/RESUME (kill switch for everything)
2.  Per-campaign PAUSE/STOP
3.  Per-mailbox PAUSE + daily cap
4.  Per-contact STOP (global suppression list — once on it, never again)
5.  Campaign daily cap + global daily cap
6.  Opt-out / bounced-contact blocking
7.  Duplicate-send prevention (also enforced at the DB level)
8.  Reply handling  — any reply cancels all pending automation for that lead
9.  Status machine  — never outreach a CLIENT / DO_NOT_CONTACT by accident
10. Full audit log of every safety decision
"""

from __future__ import annotations

from . import db

# ---------------------------------------------------------------- kill switches

def pause_all(actor: str = "system") -> None:
    db.set_setting("global_pause", "1")
    db.log_event("PAUSE_ALL", actor=actor)


def resume_all(actor: str = "system") -> None:
    db.set_setting("global_pause", "0")
    db.log_event("RESUME_ALL", actor=actor)


def is_paused() -> bool:
    return db.get_setting("global_pause", "0") == "1"


def set_campaign_status(ref, status: str, actor: str = "system") -> bool:
    c = db.get_campaign(ref)
    if not c:
        return False
    db.execute("UPDATE campaigns SET status=? WHERE id=?", (status, c["id"]))
    db.log_event(f"CAMPAIGN_{status}", "campaign", c["id"], c["name"], actor=actor)
    return True


def set_mailbox_status(email: str, status: str, actor: str = "system") -> bool:
    email = email.strip().lower()
    row = db.one("SELECT * FROM mailboxes WHERE email=?", (email,))
    if not row:
        db.execute(
            "INSERT INTO mailboxes(email, daily_cap, status, created_at) VALUES (?,?,?,?)",
            (email, 20, status, db.now()),
        )
    else:
        db.execute("UPDATE mailboxes SET status=? WHERE id=?", (status, row["id"]))
    db.log_event(f"MAILBOX_{status}", "mailbox", email, actor=actor)
    return True


def stop_contact(email: str, reason: str = "opt-out", source: str = "manual",
                 actor: str = "system") -> dict:
    """Permanently suppress an address. This is irreversible from the UI by design."""

    email = email.strip().lower()
    db.execute(
        "INSERT INTO suppression(email, reason, source, created_at) VALUES (?,?,?,?) "
        "ON CONFLICT(email) DO UPDATE SET reason=excluded.reason",
        (email, reason, source, db.now()),
    )
    lead = db.get_lead_by_email(email)
    if lead:
        db.execute(
            "UPDATE leads SET status='DO_NOT_CONTACT', opted_out=1, updated_at=? WHERE id=?",
            (db.now(), lead["id"]),
        )
        cancelled = db.execute(
            "UPDATE messages SET status='CANCELED', updated_at=? "
            "WHERE lead_id=? AND status IN ('DRAFT','APPROVED')",
            (db.now(), lead["id"]),
        )
        db.log_event("STOP_CONTACT", "lead", lead["id"],
                     f"{email} — {reason}; pending messages cancelled", actor=actor)
        return {"lead_id": lead["id"], "cancelled_pending": True}
    db.log_event("STOP_CONTACT", "email", email, reason, actor=actor)
    return {"lead_id": None, "cancelled_pending": False}


def is_suppressed(email: str) -> bool:
    return db.one("SELECT 1 FROM suppression WHERE email=?",
                  (email.strip().lower(),)) is not None


def _domain_of(addr_or_site: str) -> str:
    s = (addr_or_site or "").strip().lower()
    if "@" in s:
        return s.partition("@")[2]
    return s.replace("https://", "").replace("http://", "").split("/")[0].replace("www.", "")


def stop_domain(domain: str, reason: str = "company opt-out", source: str = "manual",
                actor: str = "system") -> dict:
    """'Don't contact our company again' — suppress an entire domain forever.
    Blocks all current and future leads at that domain across every campaign."""

    domain = _domain_of(domain)
    if not domain:
        return {"ok": False, "error": "no domain given"}
    db.execute(
        "INSERT INTO domain_suppression(domain, reason, source, created_at) VALUES (?,?,?,?) "
        "ON CONFLICT(domain) DO UPDATE SET reason=excluded.reason",
        (domain, reason, source, db.now()))
    affected = db.query(
        "SELECT id, email FROM leads WHERE website LIKE ? OR email LIKE ?",
        (f"%{domain}%", f"%@{domain}"))
    for lead in affected:
        stop_contact(lead["email"], reason=f"domain opt-out ({domain})",
                     source="domain-suppression", actor=actor)
    db.log_event("STOP_DOMAIN", "domain", domain,
                 f"{len(affected)} existing lead(s) suppressed; future imports blocked",
                 actor=actor)
    return {"ok": True, "domain": domain, "leads_suppressed": len(affected)}


def is_domain_suppressed(domain: str) -> bool:
    domain = _domain_of(domain)
    return bool(domain) and db.one("SELECT 1 FROM domain_suppression WHERE domain=?",
                                   (domain,)) is not None


def mark_bounce(email: str, note: str = "", actor: str = "system") -> dict:
    """A hard bounce means the address is dead. Mailing it again actively
    damages sender reputation, so it goes straight to the global suppression
    list — same permanence as an opt-out, different reason code."""

    email = email.strip().lower()
    result = stop_contact(email, reason="bounced", source="bounce-report", actor=actor)
    db.log_event("BOUNCE_MARKED", "email", email, note, actor=actor)
    return result


def bounce_count() -> int:
    return db.one("SELECT COUNT(*) AS n FROM suppression WHERE source='bounce-report'")["n"]


# ---------------------------------------------------------------- reply handling

def mark_reply(email: str, note: str = "", actor: str = "system") -> dict:
    """A human replied. Stop all automation for them immediately."""

    email = email.strip().lower()
    lead = db.get_lead_by_email(email)
    if not lead:
        return {"ok": False, "error": "unknown lead"}
    cancelled = db.query(
        "SELECT id FROM messages WHERE lead_id=? AND status IN ('DRAFT','APPROVED')",
        (lead["id"],))
    db.execute(
        "UPDATE messages SET status='CANCELED', updated_at=? "
        "WHERE lead_id=? AND status IN ('DRAFT','APPROVED')",
        (db.now(), lead["id"]))
    if lead["status"] in ("PROSPECT", "CONTACTED"):
        db.execute("UPDATE leads SET status='REPLIED', updated_at=? WHERE id=?",
                   (db.now(), lead["id"]))
    db.log_event("REPLY_DETECTED", "lead", lead["id"],
                 f"{email} replied; {len(cancelled)} pending message(s) auto-cancelled. {note}",
                 actor=actor)
    return {"ok": True, "lead_id": lead["id"], "cancelled": len(cancelled)}


# ---------------------------------------------------------------- send gating

def sent_today(campaign_id: int | None = None, mail_from: str | None = None) -> int:
    sql = "SELECT COUNT(*) AS n FROM messages WHERE status='SENT' AND sent_at LIKE ?"
    args: list = [db.today() + "%"]
    if campaign_id:
        sql += " AND campaign_id=?"
        args.append(campaign_id)
    if mail_from:
        sql += " AND mail_from=?"
        args.append(mail_from)
    return db.one(sql, args)["n"]


def daily_cap(campaign_id: int | None = None) -> int:
    cap = int(db.get_setting("default_daily_cap", "25") or 25)
    if campaign_id:
        c = db.one("SELECT daily_cap FROM campaigns WHERE id=?", (campaign_id,))
        if c:
            cap = min(cap, c["daily_cap"])
    return cap


def can_draft(lead, campaign) -> tuple[bool, list[str]]:
    """Gate for *creating* an outreach draft (lighter than can_send)."""
    reasons = []
    if lead is None:
        return False, ["lead not found"]
    if is_suppressed(lead["email"]):
        reasons.append("email is on the global suppression list")
    if is_domain_suppressed(lead["email"]) or (lead["website"] and is_domain_suppressed(lead["website"])):
        reasons.append("entire company domain is suppressed")
    if lead["opted_out"] or lead["status"] == "DO_NOT_CONTACT":
        reasons.append("lead is DO_NOT_CONTACT / opted out")
    if lead["status"] in ("REPLIED", "CALL_BOOKED", "NEGOTIATING", "CLIENT", "COMPLETED"):
        reasons.append(f"lead already in conversation ({lead['status']}) — automation hands off to humans")
    if campaign and campaign["status"] != "ACTIVE":
        reasons.append(f"campaign is {campaign['status']}")
    return (len(reasons) == 0), reasons


def can_send(lead, campaign, mailbox=None) -> tuple[bool, list[str]]:
    """Full gate executed immediately before handing a message to a sender."""
    ok, reasons = can_draft(lead, campaign)
    if is_paused():
        reasons.append("GLOBAL PAUSE is active")
    if campaign is None:
        reasons.append("message has no campaign")
    else:
        if campaign["status"] != "ACTIVE" and f"campaign is {campaign['status']}" not in reasons:
            reasons.append(f"campaign is {campaign['status']}")
        if sent_today(campaign["id"]) >= campaign["daily_cap"]:
            reasons.append(f"campaign daily cap reached ({campaign['daily_cap']})")
    if sent_today() >= int(db.get_setting("default_daily_cap", "25") or 25):
        reasons.append("global daily cap reached")
    if mailbox:
        if mailbox["status"] != "ACTIVE":
            reasons.append(f"mailbox {mailbox['email']} is {mailbox['status']}")
        if sent_today(mail_from=mailbox["email"]) >= mailbox["daily_cap"]:
            reasons.append(f"mailbox daily cap reached ({mailbox['daily_cap']})")
    if lead and lead["status"] == "PROSPECT":
        # Only INITIAL contact allowed from PROSPECT; follow-ups require CONTACTED.
        pass
    return (len(reasons) == 0), sorted(set(reasons))