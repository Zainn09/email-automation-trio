"""Controlled automation (Sprint 8) — an autopilot that assists, never replaces.

Per the plan, this engine may only exist on top of a sender stack that was
validated in the REAL world by a human (docs/REAL-WORLD-VALIDATION.md).
It is therefore double-gated and refuses everything until both are true:

  gate 1  settings.sender_validated = 1   — flipped only by 'mailbox validate
           done --confirm-arrived' (visible login + dry-run draft + one real
           send that ARRIVED, each recorded with evidence)
  gate 2  settings.automation_enabled = 1 — flipped only by an explicit human
           'automation enable' (which itself requires gate 1)

What a tick does — and never does:

  * refuses to run while GLOBAL PAUSE is on (the kill switch wins instantly;
    safety.can_send re-checks it per message anyway)
  * drafts due follow-ups — DRAFTS ONLY; a human still approves every message,
    automation never approves anything
  * sends from the APPROVED queue only, via outreach.send_pending(), so every
    send passes the FULL safety gate (suppression, reply, caps, status machine)
  * its own daily cap (automation_daily_cap, default 10 — deliberately tighter
    than the global cap) counted from the audit log, plus spacing between
    sends (automation_send_spacing_seconds, default 60)
  * fail-closed circuit breaker: a dead Gmail session ('not logged in') or a
    run where nothing succeeded disables automation on the spot and logs why;
    a human must investigate and re-enable

Every decision lands in the events table. Cron-friendly:

    python -m salesos.cli automation tick      # one pass
    python -m salesos.cli automation watch     # loop --interval seconds
"""

from __future__ import annotations

import time

from . import db, outreach, safety, validation

DEFAULT_DAILY_CAP = 10
DEFAULT_SPACING_SECONDS = 60
CIRCUIT_FAILURES = 3


# ------------------------------------------------------------------ gates

def is_enabled() -> bool:
    return db.get_setting("automation_enabled", "0") == "1"


def enable(actor: str = "human") -> dict:
    if not validation.is_sender_validated():
        db.log_event("AUTOMATION_ENABLE_REFUSED", "",
                     detail="sender not validated — complete the real-world "
                            "validation checklist first", actor=actor)
        return {"ok": False, "error":
                "sender not validated — run the checklist in "
                "docs/REAL-WORLD-VALIDATION.md, then 'mailbox validate done'"}
    db.set_setting("automation_enabled", "1")
    db.log_event("AUTOMATION_ENABLED", "",
                 detail=f"autopilot armed by {actor}: approved-queue only, "
                        f"daily cap {daily_cap()}, fail-closed", actor=actor)
    return {"ok": True, "automation_enabled": True}


def disable(actor: str = "human", reason: str = "") -> dict:
    db.set_setting("automation_enabled", "0")
    db.log_event("AUTOMATION_DISABLED", "", detail=reason or "disabled by human",
                 actor=actor)
    return {"ok": True, "automation_enabled": False}


def blockers() -> list[str]:
    """Why a tick would refuse right now (empty list = good to go)."""
    why = []
    if not validation.is_sender_validated():
        why.append("sender not validated (real-world validation checklist)")
    if not is_enabled():
        why.append("automation not enabled ('automation enable')")
    if safety.is_paused():
        why.append("GLOBAL PAUSE active (kill switch)")
    return why


# ------------------------------------------------------------------ caps

def daily_cap() -> int:
    return int(db.get_setting("automation_daily_cap", str(DEFAULT_DAILY_CAP))
               or DEFAULT_DAILY_CAP)


def spacing_seconds() -> float:
    try:
        return float(db.get_setting("automation_send_spacing_seconds",
                                    str(DEFAULT_SPACING_SECONDS)) or 0)
    except ValueError:
        return float(DEFAULT_SPACING_SECONDS)


def sent_by_automation_today() -> int:
    return db.one(
        "SELECT COUNT(*) AS n FROM events "
        "WHERE action='MESSAGE_SENT' AND actor='automation' AND ts LIKE ?",
        (db.today() + "%",))["n"]


def status() -> dict:
    sent = sent_by_automation_today()
    return {
        "sender_validated": validation.is_sender_validated(),
        "automation_enabled": is_enabled(),
        "global_pause": safety.is_paused(),
        "blockers": blockers(),
        "daily_cap": daily_cap(),
        "sent_by_automation_today": sent,
        "remaining_today": max(0, daily_cap() - sent),
        "spacing_seconds": spacing_seconds(),
        "validation": validation.status(),
    }


# ------------------------------------------------------------------ the tick

def tick(actor: str = "automation") -> dict:
    """One controlled pass. Fail-closed: any doubt → refuse or stop, never push."""
    why = blockers()
    if why:
        db.log_event("AUTOMATION_TICK_BLOCKED", "", detail="; ".join(why), actor=actor)
        return {"ok": False, "blocked_by": why}

    remaining = daily_cap() - sent_by_automation_today()
    if remaining <= 0:
        db.log_event("AUTOMATION_CAPPED", "",
                     detail=f"automation daily cap {daily_cap()} reached — "
                            "resumes tomorrow", actor=actor)
        return {"ok": True, "sent": 0, "capped": True,
                "remaining_today": 0, "followups_drafted": 0}

    # 1. due follow-ups → DRAFTS only, human approves later. Failures here
    #    are logged by draft_followups and never abort the send pass.
    fu = {"created": 0}
    try:
        fu = outreach.draft_followups()
    except Exception as exc:  # noqa: BLE001 — drafting must not kill sending
        db.log_event("AUTOMATION_FOLLOWUP_ERROR", "", detail=str(exc)[:300],
                     actor=actor)

    # 2. approved queue → full safety gate per message inside send_pending
    spacing = spacing_seconds()
    sent = failed = blocked = 0
    circuit = ""
    while sent < remaining:
        r = outreach.send_pending(limit=1, actor="automation")
        sent += r.get("sent", 0)
        failed += len(r.get("failed", []))
        blocked += len(r.get("blocked", []))
        for f in r.get("failed", []):
            if "not logged in" in f.get("error", ""):
                circuit = "gmail session lost — 'mailbox login' required"
                break
        if circuit or r.get("sent", 0) == 0:
            break
        if sent < remaining and spacing > 0:
            time.sleep(spacing)

    # 3. circuit breaker — automation turns itself OFF, human turns it back on
    if circuit:
        disable(actor=actor, reason=circuit)
    elif failed >= CIRCUIT_FAILURES and sent == 0:
        circuit = (f"{failed} consecutive send failures with zero successes — "
                   "automation disarmed pending investigation")
        disable(actor=actor, reason=circuit)

    if sent or failed or blocked:
        db.log_event("AUTOMATION_TICK", "",
                     detail=f"sent {sent} · blocked {blocked} · failed {failed}"
                            + (f" · DISARMED: {circuit}" if circuit else ""),
                     actor=actor)
    return {"ok": True, "sent": sent, "blocked": blocked, "failed": failed,
            "followups_drafted": fu.get("created", 0),
            "remaining_today": max(0, remaining - sent),
            "disarmed": bool(circuit), "disarm_reason": circuit or None}
