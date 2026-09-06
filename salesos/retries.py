"""Retry engine (Sprint 7 tail): failed sends don't die — they retry.

* enqueue() dedupes: one live job per message.
* Backoff: attempt n waits BACKOFF_MINUTES[n] (15 min, 1 h, 4 h).
* process_due() re-checks the FULL safety gate before every retry:
    - transient blocks (global pause, daily caps) → reschedule, no attempt burned
    - permanent blocks (suppression, DO_NOT_CONTACT, reply) → job DEAD, no retry
* Exhausted jobs mark the message FAILED permanently and log RETRY_EXHAUSTED.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import db, safety, senders

BACKOFF_MINUTES = [15, 60, 240]


def _iso_after(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def enqueue(message_id: int, mailbox: str = "", backend: str = "outbox",
            error: str = "", actor: str = "retry") -> dict:
    exists = db.one(
        "SELECT id FROM sender_jobs WHERE message_id=? AND status='PENDING'",
        (message_id,))
    if exists:
        return {"ok": True, "job_id": exists["id"], "already": True}
    max_attempts = int(db.get_setting("max_retry_attempts", "3") or 3)
    job_id = db.execute(
        """INSERT INTO sender_jobs(message_id, mailbox, backend, max_attempts,
                                   next_attempt_at, last_error, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (message_id, mailbox, backend, max_attempts,
         _iso_after(BACKOFF_MINUTES[0]), error[:300], db.now(), db.now()))
    db.log_event("RETRY_QUEUED", "message", message_id,
                 f"attempt 1 in {BACKOFF_MINUTES[0]}m · {error[:160]}", actor=actor)
    return {"ok": True, "job_id": job_id}


def reschedule(job_id: int, minutes: int, note: str = "") -> None:
    db.execute("UPDATE sender_jobs SET next_attempt_at=?, updated_at=? WHERE id=?",
               (_iso_after(minutes), db.now(), job_id))
    if note:
        db.log_event("RETRY_RESCHEDULED", "sender_job", job_id, note, actor="retry")


def mark_dead(job_id: int, reason: str, actor: str = "retry") -> None:
    db.execute("UPDATE sender_jobs SET status='DEAD', last_error=?, updated_at=? WHERE id=?",
               (reason[:300], db.now(), job_id))
    db.log_event("RETRY_DEAD", "sender_job", job_id, reason[:200], actor=actor)


def due_jobs(limit: int = 10):
    return db.query(
        "SELECT * FROM sender_jobs WHERE status='PENDING' AND next_attempt_at<=? "
        "ORDER BY id LIMIT ?", (db.now(), limit))


PERMANENT_MARKERS = ("suppression", "suppressed", "do_not_contact", "opted out",
                     "conversation", "replied")


def _is_permanent(reasons: list[str]) -> bool:
    joined = " ".join(reasons).lower()
    return any(m in joined for m in PERMANENT_MARKERS)


def process_due(limit: int = 10, actor: str = "retry") -> dict:
    from . import outreach  # lazy: outreach imports retries, not vice versa

    counts = {"processed": 0, "succeeded": 0, "rescheduled": 0, "dead": 0, "attempted": 0}
    default_from = db.get_setting("from_email", "")
    for job in due_jobs(limit):
        counts["processed"] += 1
        msg = db.one("SELECT * FROM messages WHERE id=?", (job["message_id"],))
        if not msg or msg["status"] == "SENT":
            db.execute("UPDATE sender_jobs SET status='DONE', updated_at=? WHERE id=?",
                       (db.now(), job["id"]))
            continue
        lead = db.get_lead(msg["lead_id"])
        campaign = db.get_campaign(msg["campaign_id"])
        ok, reasons = safety.can_send(lead, campaign) if lead and campaign else (False,
                                                                                 ["missing lead/campaign"])
        if not ok:
            if _is_permanent(reasons):
                mark_dead(job["id"], "; ".join(reasons), actor=actor)
                counts["dead"] += 1
            else:
                reschedule(job["id"], 60, "; ".join(reasons))
                counts["rescheduled"] += 1
            continue

        counts["attempted"] += 1
        backend = senders.get(job["backend"] or None)
        mailbox = db.one("SELECT * FROM mailboxes WHERE email=?", (job["mailbox"],)) \
            if job["mailbox"] else None
        result = backend.send({**dict(msg), "mail_from": job["mailbox"] or default_from},
                              lead, mailbox)
        now = db.now()
        if result.get("ok"):
            outreach._mark_sent(msg["id"], lead, job["mailbox"] or default_from,
                                result.get("ref", ""), result.get("via", backend.name)
                                + " (retry)", msg["kind"], actor)
            db.execute("UPDATE sender_jobs SET status='DONE', updated_at=? WHERE id=?",
                       (now, job["id"]))
            db.log_event("RETRY_SUCCEEDED", "message", msg["id"],
                         f"after {job['attempts'] + 1} attempt(s)", actor=actor)
            counts["succeeded"] += 1
            continue

        attempts = job["attempts"] + 1
        error = result.get("error", "unknown")[:300]
        if attempts >= job["max_attempts"]:
            db.execute("UPDATE sender_jobs SET attempts=? WHERE id=?", (attempts, job["id"]))
            mark_dead(job["id"], f"exhausted {attempts} attempts: {error}", actor=actor)
            db.execute("UPDATE messages SET status='FAILED', error=?, updated_at=? WHERE id=?",
                       (f"retry exhausted: {error}", now, msg["id"]))
            db.log_event("RETRY_EXHAUSTED", "message", msg["id"], error[:200], actor=actor)
            counts["dead"] += 1
        else:
            wait = BACKOFF_MINUTES[min(attempts, len(BACKOFF_MINUTES) - 1)]
            db.execute(
                "UPDATE sender_jobs SET attempts=?, next_attempt_at=?, last_error=?, "
                "updated_at=? WHERE id=?",
                (attempts, _iso_after(wait), error, db.now(), job["id"]))
            db.log_event("RETRY_FAILED", "message", msg["id"],
                         f"attempt {attempts}/{job['max_attempts']} → retry in {wait}m",
                         actor=actor)
            counts["rescheduled"] += 1
    if counts["processed"]:
        db.log_event("RETRY_SWEEP", detail=str(counts), actor=actor)
    return {"ok": True, **counts}


def pending_count() -> int:
    return db.one("SELECT COUNT(*) AS n FROM sender_jobs WHERE status='PENDING'")["n"]


def due_count() -> int:
    return db.one("SELECT COUNT(*) AS n FROM sender_jobs WHERE status='PENDING' "
                  "AND next_attempt_at<=?", (db.now(),))["n"]