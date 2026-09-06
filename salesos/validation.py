"""Real-world sender validation — the human gate before Sprint 8 automation.

The plan is explicit: controlled automation may only be built on a sender
stack that has been validated against the REAL world — a visible login, a
dry-run draft you can see in Gmail, and one real send that actually arrives.
No amount of offline testing substitutes for that, so this module records
each step as a human performs it, fail-closed:

    step login  — mailbox login persisted (check_login says logged in)
    step draft  — a clearly-labelled validation draft exists in Gmail
    step send   — one real validation send arrived (human confirms arrival)
    done        — all three recorded + human affirmation → sender_validated=1

Until `done`, `is_sender_validated()` is False and the automation engine
(automation.py) refuses to run. Nothing else flips the flag — no code path
sets it besides a human running the checklist.
"""

from __future__ import annotations

import json

from . import db

STEPS = ("login", "draft", "send")
VAL_SUBJECT = "[TRIO OS] sender validation — safe to delete"
VAL_BODY = ("This is a one-time validation message from your TRIO OS sender.\n"
            "If you can read this in your inbox, real sending works.\n"
            "Safe to delete.")


def _record() -> dict:
    return json.loads(db.get_setting("sender_validation", "{}") or "{}")


def _save(state: dict) -> None:
    db.set_setting("sender_validation", json.dumps(state))


def status() -> dict:
    state = _record()
    return {
        "mailbox": state.get("mailbox", ""),
        "steps_done": sorted(s for s in STEPS if s in state.get("steps", {})),
        "steps_remaining": [s for s in STEPS if s not in state.get("steps", {})],
        "confirmed_arrival": bool(state.get("confirmed_arrival")),
        "sender_validated": is_sender_validated(),
        "validated_at": db.get_setting("sender_validated_at", ""),
    }


def is_sender_validated() -> bool:
    return db.get_setting("sender_validated", "0") == "1"


def step_login(mailbox_email: str, actor: str = "human") -> dict:
    """Confirm the persistent profile really holds a live Gmail session."""
    from .senders import get
    mailbox = db.one("SELECT * FROM mailboxes WHERE email=?",
                     (mailbox_email.strip().lower(),))
    result = get("playwright_draft").check_login(mailbox or {"email": mailbox_email})
    if not result.get("ok") or not result.get("logged_in"):
        db.log_event("SENDER_VALIDATION_STEP", "mailbox", mailbox_email,
                     f"login FAILED — {result.get('error') or result.get('detail')}",
                     actor=actor)
        return {"ok": False, "error": "login check failed — run 'mailbox login' first",
                "detail": result}
    state = _record()
    state["mailbox"] = mailbox_email.strip().lower()
    state.setdefault("steps", {})["login"] = db.now()
    _save(state)
    db.log_event("SENDER_VALIDATION_STEP", "mailbox", mailbox_email,
                 "login OK — session persists on the browser profile", actor=actor)
    return {"ok": True, "step": "login", "screenshot": result.get("screenshot")}


def step_draft(mailbox_email: str, to: str, actor: str = "human") -> dict:
    """Dry-run: compose a labelled validation message and STOP at a draft.
    The human must then see it in Gmail's Drafts folder."""
    from .senders import get
    mailbox = db.one("SELECT * FROM mailboxes WHERE email=?",
                     (mailbox_email.strip().lower(),))
    backend = get("playwright_draft")
    result = backend.send({"id": 0, "subject": VAL_SUBJECT, "body": VAL_BODY},
                          {"email": to.strip().lower()}, mailbox or {"email": mailbox_email})
    if not result.get("ok") or not result.get("draft"):
        db.log_event("SENDER_VALIDATION_STEP", "mailbox", mailbox_email,
                     f"draft FAILED — {result.get('error', '')}", actor=actor)
        return {"ok": False, "error": "draft step failed", "detail": result}
    state = _record()
    state["mailbox"] = mailbox_email.strip().lower()
    state.setdefault("steps", {})["draft"] = db.now()
    _save(state)
    db.log_event("SENDER_VALIDATION_STEP", "mailbox", mailbox_email,
                 f"draft saved in Gmail Drafts for {to} — human must verify it",
                 actor=actor)
    return {"ok": True, "step": "draft", "screenshot": result.get("screenshot"),
            "note": "open Gmail → Drafts and confirm the message is there"}


def step_send(mailbox_email: str, to: str, actor: str = "human") -> dict:
    """One real send, to an address the human controls."""
    from .senders import get
    mailbox = db.one("SELECT * FROM mailboxes WHERE email=?",
                     (mailbox_email.strip().lower(),))
    backend = get("playwright_send")
    result = backend.send({"id": 0, "subject": VAL_SUBJECT, "body": VAL_BODY},
                          {"email": to.strip().lower()}, mailbox or {"email": mailbox_email})
    if not result.get("ok"):
        db.log_event("SENDER_VALIDATION_STEP", "mailbox", mailbox_email,
                     f"send FAILED — {result.get('error', '')}", actor=actor)
        return {"ok": False, "error": "send step failed", "detail": result}
    state = _record()
    state["mailbox"] = mailbox_email.strip().lower()
    state.setdefault("steps", {})["send"] = db.now()
    _save(state)
    db.log_event("SENDER_VALIDATION_STEP", "mailbox", mailbox_email,
                 f"one real validation send to {to} — human must confirm arrival",
                 actor=actor)
    return {"ok": True, "step": "send", "screenshot": result.get("screenshot"),
            "note": f"check the inbox of {to} before running 'validate done'"}


def validate_done(mailbox_email: str, confirm_arrived: bool = False,
                  actor: str = "human") -> dict:
    """Flip sender_validated — only with all three steps + explicit arrival
    confirmation of the real send. This is the Sprint 8 gate."""
    email = mailbox_email.strip().lower()
    state = _record()
    missing = [s for s in STEPS if s not in state.get("steps", {})]
    if state.get("mailbox", "") != email:
        return {"ok": False, "error": f"no validation in progress for {email}"}
    if missing:
        return {"ok": False, "error": f"steps not yet recorded: {', '.join(missing)}"}
    if not confirm_arrived:
        return {"ok": False, "error":
                "the real send must have ARRIVED — re-run with --confirm-arrived "
                "after checking the inbox"}
    state["confirmed_arrival"] = True
    _save(state)
    db.set_setting("sender_validated", "1")
    db.set_setting("sender_validated_at", db.now())
    db.log_event("SENDER_VALIDATED", "mailbox", email,
                 "login + draft + one real send all verified by a human — "
                 "Sprint 8 automation gate is now unlockable", actor=actor)
    return {"ok": True, "sender_validated": True, "mailbox": email}


def invalidate(actor: str = "human", reason: str = "") -> dict:
    """Re-lock the gate (e.g. after switching mailbox or a security incident)."""
    db.set_setting("sender_validated", "0")
    db.set_setting("sender_validation", "{}")
    db.log_event("SENDER_VALIDATION_RESET", "", "", reason, actor=actor)
    return {"ok": True, "sender_validated": False}
