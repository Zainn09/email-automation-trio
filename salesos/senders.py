"""Sender backends — the plan's Sprint 4: sender architecture.

The sales engine never talks to Gmail. It says SEND MESSAGE #8291 and the
selected backend handles the how:

    SenderBackend
        ├── OutboxBackend          (.eml files — manual send, zero risk)
        ├── SMTPBackend            (any SMTP account via env vars)
        └── PlaywrightGmailBackend (pw_gmail.py — browser driver, opt-in)

Interface (fail-closed): backends never raise to the caller; they return
{'ok': bool, ...} and the orchestrator records failures.

Mailbox selection: a mailbox is used only when it exists in the mailboxes
table with enabled=1 and status='ACTIVE' — the system never picks a
mailbox that hasn't been explicitly enabled.
"""

from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage
from pathlib import Path

from . import db

OUTBOX_DIR = db.DATA_DIR / "outbox"


class SenderBackend:
    name = "base"
    requires_playwright = False

    def check_login(self, mailbox=None) -> dict:
        return {"ok": True, "detail": "no login required"}

    def send(self, msg: dict, lead, mailbox=None) -> dict:
        raise NotImplementedError

    def create_draft(self, msg: dict, lead, mailbox=None) -> dict:
        # default: drafting == the outbox file
        return self.send(msg, lead, mailbox)

    def verify_sent(self, ref) -> dict:
        return {"ok": bool(ref), "ref": ref}

    def get_status(self) -> str:
        return "ready"


def _mime(msg, lead) -> EmailMessage:
    em = EmailMessage()
    em["To"] = lead["email"]
    em["From"] = msg.get("mail_from") or db.get_setting("from_email", "") or "you@example.com"
    em["Subject"] = msg["subject"]
    em.set_content(msg["body"])
    return em


class OutboxBackend(SenderBackend):
    """Manual/human-send mode: writes a ready-to-open .eml per message."""
    name = "outbox"

    def send(self, msg, lead, mailbox=None) -> dict:
        OUTBOX_DIR.mkdir(parents=True, exist_ok=True)
        path = OUTBOX_DIR / f"{msg['id']:05d}_{lead['email'].replace('@', '_at_')}.eml"
        path.write_bytes(bytes(_mime(msg, lead)))
        return {"ok": True, "ref": str(path), "via": "outbox"}


class SMTPBackend(SenderBackend):
    name = "smtp"

    def check_login(self, mailbox=None) -> dict:
        if os.environ.get("SMTP_USER") and os.environ.get("SMTP_PASS"):
            return {"ok": True}
        return {"ok": False, "error": "SMTP_USER/SMTP_PASS not set"}

    def send(self, msg, lead, mailbox=None) -> dict:
        login = self.check_login(mailbox)
        if not login["ok"]:
            return login
        host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
        port = int(os.environ.get("SMTP_PORT", "587"))
        em = _mime(msg, lead)
        em["From"] = os.environ["SMTP_USER"]
        try:
            with smtplib.SMTP(host, port, timeout=30) as s:
                s.starttls()
                s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASS"])
                s.send_message(em)
            return {"ok": True, "ref": f"smtp://{host}", "via": "smtp"}
        except Exception as exc:  # noqa: BLE001 — fail-closed: report, never raise
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _playwright_backend(send_enabled: bool):
    from .pw_gmail import PlaywrightGmailBackend
    return PlaywrightGmailBackend(send_enabled=send_enabled)


class _Lazy:
    """Resolve the optional Playwright driver only when actually selected."""

    def __init__(self, send_enabled: bool):
        self.send_enabled = send_enabled
        self.name = "playwright_send" if send_enabled else "playwright_draft"

    def __getattr__(self, item):
        return getattr(_playwright_backend(self.send_enabled), item)


BACKENDS = {
    "outbox": OutboxBackend,
    "smtp": SMTPBackend,
    "playwright_draft": lambda: _Lazy(False),   # compose → save Gmail draft → STOP
    "playwright_send": lambda: _Lazy(True),      # compose → human-approved send
    # 'playwright' alone = the safe draft mode (explicit is better)
    "playwright": lambda: _Lazy(False),
}


def get(mode: str | None = None) -> SenderBackend:
    name = mode or db.get_setting("sender_mode", "outbox")
    factory = BACKENDS.get(name)
    if not factory:
        raise RuntimeError(f"unknown sender backend: {name}")
    return factory() if callable(factory) else factory


def active_mailbox():
    """The one mailbox sending is currently routed through, if any."""
    return db.one(
        "SELECT * FROM mailboxes WHERE enabled=1 AND status='ACTIVE' ORDER BY id LIMIT 1")