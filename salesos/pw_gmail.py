"""PlaywrightGmailBackend — browser-driven Gmail as ONE interchangeable sender.

Design rules from the plan (Sprints 5-7):

* Persistent Chrome profile per mailbox (data/browser_profiles/<mailbox>) —
  you log in once by hand; credentials never touch the code.
* Two opt-in modes per mailbox:
    playwright_draft — compose + let Gmail autosave a DRAFT, then STOP.
                       It physically cannot press Send.
    playwright_send  — compose + send, reached only for APPROVED messages
                       through the safety-gated queue (still kill-switchable).
* Fail-closed + auditable: returns structured results, saves a screenshot
  of every run to data/sender_logs/, never raises to the orchestrator.

Setup on a real machine:
    pip install playwright && playwright install chromium
    python -m salesos.cli mailbox login you@gmail.com   # one-time manual login
"""

from __future__ import annotations

from pathlib import Path

from . import db

PROFILES_DIR = db.DATA_DIR / "browser_profiles"
LOGS_DIR = db.DATA_DIR / "sender_logs"

COMPOSE_URL = "https://mail.google.com/mail/u/0/?view=cm&fs=1&tf=1"


class PlaywrightGmailBackend:
    name = "playwright"

    def __init__(self, send_enabled: bool = False):
        self.send_enabled = send_enabled

    # ------------------------------------------------------------- plumbing

    def _unavailable(self) -> dict:
        return {"ok": False, "error": "playwright not installed",
                "hint": "pip install playwright && playwright install chromium"}

    def _pw(self):
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
            return sync_playwright
        except ImportError:
            return None

    def _profile_dir(self, mailbox_email: str) -> Path:
        safe = (mailbox_email or "default").replace("@", "_at_").replace(".", "_")
        path = PROFILES_DIR / safe
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _shot(self, page, tag: str) -> str:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        path = LOGS_DIR / f"{db.now().replace(':', '')}_{tag}.png"
        try:
            page.screenshot(path=str(path), full_page=False)
        except Exception:
            return ""
        return str(path)

    def get_status(self) -> str:
        return "send-enabled" if self.send_enabled else "draft-only (cannot send)"

    # ------------------------------------------------------------- interface

    def check_login(self, mailbox=None) -> dict:
        pw = self._pw()
        if not pw:
            return self._unavailable()
        email = (mailbox or {}).get("email", "") if isinstance(mailbox, dict) else ""
        try:
            with pw() as p:
                browser = p.chromium.launch_persistent_context(
                    str(self._profile_dir(email)), headless=False)
                page = browser.pages[0] if browser.pages else browser.new_page()
                page.goto("https://mail.google.com/", timeout=30000)
                logged_in = "accounts.google.com" not in page.url
                shot = self._shot(page, "login-check")
                browser.close()
            return {"ok": True, "logged_in": logged_in, "screenshot": shot,
                    "detail": "Gmail session active" if logged_in
                              else "redirected to login — run 'mailbox login' first"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def interactive_login(self, mailbox_email: str) -> dict:
        """Open a visible browser on the persistent profile; user logs in by hand."""
        pw = self._pw()
        if not pw:
            return self._unavailable()
        try:
            with pw() as p:
                browser = p.chromium.launch_persistent_context(
                    str(self._profile_dir(mailbox_email)), headless=False)
                page = browser.pages[0] if browser.pages else browser.new_page()
                page.goto("https://accounts.google.com/", timeout=30000)
                db.log_event("PLAYWRIGHT_LOGIN_OPENED", "mailbox", mailbox_email,
                             "close the browser window when signed in", actor="human")
                page.wait_for_event("close", timeout=600_000)
                browser.close()
            return {"ok": True, "detail": "profile saved — future runs reuse this session"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def send(self, msg: dict, lead, mailbox=None) -> dict:
        """Fail-closed compose. draft mode saves; send mode sends via Ctrl+Enter."""
        pw = self._pw()
        if not pw:
            return self._unavailable()

        email = (mailbox or {}).get("email", msg.get("mail_from", ""))
        to = lead["email"]
        try:
            with pw() as p:
                browser = p.chromium.launch_persistent_context(
                    str(self._profile_dir(email)), headless=True)
                page = browser.pages[0] if browser.pages else browser.new_page()
                page.goto("https://mail.google.com/", timeout=30000)
                if "accounts.google.com" in page.url:
                    browser.close()
                    return {"ok": False, "error": "not logged in — run 'mailbox login' first"}

                from urllib.parse import quote
                page.goto(f"{COMPOSE_URL}&to={quote(to)}&su={quote(msg['subject'])}"
                          f"&body={quote(msg['body'])}", timeout=30000)
                page.wait_for_timeout(2500)  # let compose render + autosave
                compose_shot = self._shot(page, f"compose-{msg.get('id', 'x')}")

                if not self.send_enabled:
                    draft_url = page.url  # contains the Gmail draft id
                    browser.close()
                    db.log_event("PLAYWRIGHT_DRAFT_SAVED", "message", msg.get("id"),
                                 f"Gmail draft for {to} — review in the Drafts folder",
                                 actor="playwright")
                    return {"ok": True, "ref": draft_url or compose_shot, "via": "playwright_draft",
                            "draft": True, "screenshot": compose_shot}

                page.keyboard.press("Control+Enter")  # Gmail's send shortcut — selector-free
                page.wait_for_timeout(2500)
                sent_shot = self._shot(page, f"sent-{msg.get('id', 'x')}")
                browser.close()
            return {"ok": True, "ref": sent_shot, "via": "playwright_send",
                    "screenshot": sent_shot}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}