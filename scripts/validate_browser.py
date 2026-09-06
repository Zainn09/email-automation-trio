"""Real-browser sender validation (Sprint 5-7 acceptance, offline variant).

Drives the ACTUAL PlaywrightGmailBackend with a real Chromium against a local
mock Gmail (scripts/mock_gmail.py), proving end-to-end:

  A. login detection fails closed on a fresh profile (redirect = "not logged in")
  B. a one-time sign-in persists in the mailbox's Chrome profile  (the design
     promise behind `mailbox login`: log in once, later runs reuse the session)
  C. check_login sees the persisted session
  D. playwright_draft composes and STOPS at a saved draft (never sends)
  E. playwright_send sends via Ctrl+Enter and the message arrives intact
  F. an unauthenticated profile can NEVER send (fail-closed)
  G. every step leaves an auditable screenshot in data/sender_logs/

Usage:

    python scripts/validate_browser.py

Skips (exit 0, clearly marked) when Playwright/Chromium are not installed.
Real-Gmail validation (visible login + one real send) is a separate,
human-only step — see docs/REAL-WORLD-VALIDATION.md.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

# Mock target + scratch data dir must be set BEFORE importing salesos.pw_gmail,
# which reads PW_* env at import time.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import mock_gmail  # noqa: E402

srv, port = mock_gmail.start()
# A caller-provided SALESOS_DATA is kept (evidence/artifacts); scratch dirs are removed.
_KEEP = bool(os.environ.get("SALESOS_DATA"))
os.environ["SALESOS_DATA"] = os.environ.get("SALESOS_DATA") or \
    tempfile.mkdtemp(prefix="salesos-valbrowser-")
os.environ["PW_BASE_URL"] = f"http://127.0.0.1:{port}"

from salesos import db  # noqa: E402
from salesos.pw_gmail import PlaywrightGmailBackend, PROFILES_DIR  # noqa: E402

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if cond:
        PASS += 1
    else:
        FAIL += 1


def browser_available() -> bool:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            if os.environ.get("PW_CHROMIUM_EXECUTABLE"):
                return Path(os.environ["PW_CHROMIUM_EXECUTABLE"]).exists()
            p.chromium.executable_path  # noqa: B018 — raises if not installed
        return True
    except Exception:
        return False


def png_stats(path: str) -> tuple[int, int, int]:
    """(width, height, distinct byte values in decompressed scanlines).

    Stdlib-only screenshot sanity: a rendered UI page has high byte variety;
    a blank/failed capture collapses to a handful of values.
    """
    import struct
    import zlib
    raw = Path(path).read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    w = h = 0
    idat = b""
    pos = 8
    while pos < len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos:pos + 8])
        chunk = raw[pos + 8:pos + 8 + length]
        if ctype == b"IHDR":
            w, h = struct.unpack(">II", chunk[:8])
        elif ctype == b"IDAT":
            idat += chunk
        pos += 12 + length
    scan = zlib.decompress(idat)
    return w, h, len(set(scan))


def rendered(path: str, min_w: int = 200, min_h: int = 100, min_variety: int = 16) -> bool:
    """A screenshot that actually shows a rendered page (not blank, not tiny)."""
    try:
        w, h, variety = png_stats(path)
    except Exception:
        return False
    return w >= min_w and h >= min_h and variety >= min_variety


def mock_signin_once(mailbox_email: str):
    """Imitates the human's one-time `mailbox login` against the mock:
    sign in inside a browser on the SAME persistent profile the backend uses."""
    from playwright.sync_api import sync_playwright
    backend = PlaywrightGmailBackend(send_enabled=False)
    with sync_playwright() as p:
        browser = backend._launch(p, mailbox_email, headless=True)
        page = browser.pages[0] if browser.pages else browser.new_page()
        page.goto(f"http://127.0.0.1:{port}/accounts.google.com/signin", timeout=30000)
        page.fill("input[name=email]", mailbox_email)
        page.click("button")
        page.wait_for_load_state("load")
        page.goto(f"http://127.0.0.1:{port}/", timeout=30000)
        url = page.url
        browser.close()
    return "accounts.google.com" not in url


try:
    if not browser_available():
        print("SKIPPED — playwright/chromium not installed "
              "(pip install playwright && playwright install chromium)")
        sys.exit(0)

    db.init_db()
    draft_only = PlaywrightGmailBackend(send_enabled=False)
    sender = PlaywrightGmailBackend(send_enabled=True)

    print("── A. fresh profile fails closed ──")
    r = draft_only.check_login({"email": "val-a@test.local"})
    check("check_login runs against a real browser", r.get("ok"))
    check("fresh profile detected as NOT logged in", r.get("logged_in") is False,
          str(r))
    check("login-check screenshot captured & rendered",
          bool(r.get("screenshot")) and rendered(r["screenshot"]),
          f"stats={png_stats(r['screenshot']) if r.get('screenshot') else None}")

    print("── B. one-time sign-in persists on the profile ──")
    check("mock sign-in lands on the inbox", mock_signin_once("val-a@test.local"))

    print("── C. persisted session is reused ──")
    r = draft_only.check_login({"email": "val-a@test.local"})
    check("check_login now sees the session", r.get("logged_in") is True, str(r))

    print("── D. draft mode composes and STOPS ──")
    lead = {"email": "owner@example.com"}
    msg = {"id": 4242, "subject": "Quick question about example.com",
           "body": "Hi — noticed your site loads slowly. Worth a look?"}
    r = draft_only.send(msg, lead, {"email": "val-a@test.local"})
    check("draft send ok", r.get("ok"), str(r))
    check("returns draft=True", r.get("draft") is True)
    check("draft URL carries the autosaved draft id", "draft-" in r.get("ref", ""))
    check("compose screenshot captured & rendered",
          bool(r.get("screenshot")) and rendered(r["screenshot"]),
          f"stats={png_stats(r['screenshot']) if r.get('screenshot') else None}")
    check("nothing reached the mailbox", len(srv.sent) == 0)

    print("── E. send mode (Ctrl+Enter) delivers intact ──")
    r = sender.send(msg, lead, {"email": "val-a@test.local"})
    check("send ok", r.get("ok"), str(r))
    check("sent screenshot captured & rendered",
          bool(r.get("screenshot")) and rendered(r["screenshot"]),
          f"stats={png_stats(r['screenshot']) if r.get('screenshot') else None}")
    check("exactly one message arrived", len(srv.sent) == 1)
    got = srv.sent[0] if srv.sent else {}
    check("recipient intact", got.get("to") == "owner@example.com", str(got))
    check("subject intact", got.get("subject") == msg["subject"])
    check("body intact", got.get("body") == msg["body"])

    print("── F. unauthenticated profile can NEVER send ──")
    r = sender.send(msg, lead, {"email": "stranger@test.local"})  # fresh profile
    check("send refused", not r.get("ok"))
    check("refusal names the login step", "not logged in" in r.get("error", ""))
    check("still only one message ever arrived", len(srv.sent) == 1)

    print("── G. audit trail ──")
    shots = list((db.DATA_DIR / "sender_logs").glob("*.png"))
    check("sender_logs holds the run screenshots", len(shots) >= 4)

    print(f"\n{'✅' if FAIL == 0 else '❌'} {PASS} passed, {FAIL} failed "
          "(real-browser sender validation against mock Gmail)")
    sys.exit(1 if FAIL else 0)
finally:
    srv.shutdown()
    if _KEEP:
        print(f"artifacts kept in {os.environ['SALESOS_DATA']}")
    else:
        shutil.rmtree(os.environ["SALESOS_DATA"], ignore_errors=True)
