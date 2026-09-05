"""Reply detection — the moment a human answers, automation steps aside.

Two ways to register a reply:

* `replies mark <email>` (CLI) or the dashboard button — Phase 1 default,
  fully manual, zero config.
* `scan_imap()` — optional stdlib-IMAP poller. Set IMAP_HOST, IMAP_USER,
  IMAP_PASS and it auto-stops sequences for anyone who wrote back.

Both funnel into safety.mark_reply(), which cancels every pending draft
and flips the lead to REPLIED (human territory from there on).
"""

from __future__ import annotations

import os
import re
from email.header import decode_header
from email.utils import parseaddr

from . import db, safety

FROM_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def mark(email: str, note: str = "", actor: str = "human") -> dict:
    return safety.mark_reply(email, note=note, actor=actor)


def _decode(raw) -> str:
    parts = decode_header(raw or "")
    out = []
    for text, enc in parts:
        out.append(text.decode(enc or "utf-8", errors="replace") if isinstance(text, bytes) else text)
    return " ".join(out)


def scan_imap(limit: int = 100, actor: str = "inbox") -> dict:
    host = os.environ.get("IMAP_HOST", "")
    user = os.environ.get("IMAP_USER", "")
    password = os.environ.get("IMAP_PASS", "")
    if not (host and user and password):
        return {"ok": False, "error": "IMAP_HOST/IMAP_USER/IMAP_PASS not set — use manual marking"}

    import imaplib

    found, marked = 0, []
    try:
        with imaplib.IMAP4_SSL(host) as imap:
            imap.login(user, password)
            imap.select("INBOX")
            _, data = imap.search(None, "UNSEEN")
            ids = data[0].split()[-limit:]
            senders = set()
            for mid in ids:
                _, msg_data = imap.fetch(mid, "(BODY.PEEK[HEADER.FIELDS (FROM)])")
                for chunk in msg_data:
                    if isinstance(chunk, tuple):
                        header = _decode(parseaddr(chunk[1].decode(errors="replace"))[0]
                                         or chunk[1].decode(errors="replace"))
                        m = FROM_RE.search(header)
                        if m:
                            senders.add(m.group(0).lower())
            for addr in sorted(senders):
                lead = db.get_lead_by_email(addr)
                if lead and lead["status"] in ("PROSPECT", "CONTACTED"):
                    result = safety.mark_reply(addr, note="via IMAP scan", actor=actor)
                    if result.get("ok"):
                        marked.append(addr)
                        found += 1
        db.log_event("IMAP_SCAN", detail=f"{found} repl(ies) auto-marked: {', '.join(marked)}",
                     actor=actor)
        return {"ok": True, "marked": marked}
    except Exception as exc:  # noqa: BLE001
        db.log_event("IMAP_SCAN_FAILED", detail=str(exc)[:300], actor=actor)
        return {"ok": False, "error": str(exc)[:300]}
