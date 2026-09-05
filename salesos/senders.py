"""Send backends — the "hands" are pluggable, the brain is not.

outbox (default, Phase 1): writes a ready-to-send .eml file per message.
    You open it, sanity-check, press send in your real mail app. Zero risk
    of runaway automation, works with zero configuration.

smtp: sends via any SMTP account (e.g. Gmail + app password) configured by
    env vars. The safety engine still gates every message.

playwright: placeholder for the browser-driver approach (Gmail UI via
    Playwright). Implemented as an explicit 'not configured' error until
    you opt in — see docs/roadmap in README.
"""

from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage
from pathlib import Path

from . import db

OUTBOX_DIR = db.DATA_DIR / "outbox"


def _mime(msg, lead) -> EmailMessage:
    em = EmailMessage()
    em["To"] = lead["email"]
    em["From"] = msg["mail_from"] or db.get_setting("from_email", "") or "you@example.com"
    em["Subject"] = msg["subject"]
    em.set_content(msg["body"])
    return em


def send_outbox(msg, lead) -> str:
    OUTBOX_DIR.mkdir(parents=True, exist_ok=True)
    em = _mime(msg, lead)
    path = OUTBOX_DIR / f"{msg['id']:05d}_{lead['email'].replace('@', '_at_')}.eml"
    path.write_bytes(bytes(em))
    return str(path)


def send_smtp(msg, lead) -> str:
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER", "")
    password = os.environ.get("SMTP_PASS", "")
    if not user or not password:
        raise RuntimeError("SMTP_USER/SMTP_PASS not set")
    em = _mime(msg, lead)
    em["From"] = user
    with smtplib.SMTP(host, port, timeout=30) as s:
        s.starttls()
        s.login(user, password)
        s.send_message(em)
    return f"smtp://{host}"


def send_playwright(msg, lead) -> str:
    raise RuntimeError(
        "Playwright sender not configured. This is deliberate: browser-driven "
        "sending is Phase 7 (see README roadmap). Use 'outbox' or 'smtp'."
    )


SENDERS = {
    "outbox": send_outbox,
    "smtp": send_smtp,
    "playwright": send_playwright,
}


def get(mode: str | None = None):
    return SENDERS[mode or db.get_setting("sender_mode", "outbox")]
