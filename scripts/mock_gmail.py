"""Mock Gmail — a local stand-in for browser-driven sender validation.

Why this exists: the Playwright sender path (Sprint 5-7) should be provable
end-to-end WITHOUT sending real mail or touching Google. This server mimics
the three Gmail behaviours the driver actually relies on:

1. `/` without a session cookie  → 302 to a URL containing `accounts.google.com`
   (that substring is how pw_gmail detects "not logged in" — same signal the
   real site gives).
2. Sign-in sets a cookie on the persistent Chrome profile — exactly like the
   real one-time `mailbox login` flow, minus credentials (there are none;
   the mock accepts any email, no password).
3. The compose URL (`?view=cm&fs=1&tf=1&to=…&su=…&body=…`) renders a compose
   window that (a) "autosaves" a draft — the URL hash gains `#draft-<id>` —
   and (b) sends on Ctrl+Enter — hash gains `#sent-<id>` and the message is
   recorded server-side, retrievable via `server.sent`.

Run standalone (point PW_BASE_URL at it):

    python scripts/mock_gmail.py            # serves on 127.0.0.1:8964

Or import:  srv, port = mock_gmail.start()  → srv.shutdown() when done.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

DEFAULT_PORT = 8964

_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<title>{title}</title><style>
body{{font-family:Arial,sans-serif;background:#f6f8fc;margin:0;padding:24px}}
.card{{background:#fff;border:1px solid #dadce0;border-radius:8px;max-width:640px;
margin:40px auto;padding:24px}}
h1{{font-size:18px;color:#202124}} label{{display:block;margin:12px 0 4px;
font-size:13px;color:#5f6368}}
input,textarea{{width:100%;padding:8px;border:1px solid #dadce0;border-radius:4px;
font-size:14px;box-sizing:border-box}}
button{{margin-top:16px;background:#1a73e8;color:#fff;border:0;border-radius:4px;
padding:10px 24px;font-size:14px;cursor:pointer}}
.sent{{color:#188038;font-weight:bold}}
</style></head><body>{body}</body></html>"""

_COMPOSE_JS = """
<script>
let draftId = null, sentId = null;
function autosave() {
  if (sentId || draftId) return;
  draftId = 'draft-' + Math.random().toString(36).slice(2, 10);
  document.getElementById('status').textContent = 'Draft saved';
  location.hash = draftId;
}
setTimeout(autosave, 1200);
document.addEventListener('keydown', function (e) {
  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
    e.preventDefault();
    if (sentId) return;
    const body = new URLSearchParams({to: document.getElementById('to').value,
                                      su: document.getElementById('su').value,
                                      body: document.getElementById('body').value});
    fetch('/api/record', {method: 'POST', body: body});
    sentId = 'sent-' + Math.random().toString(36).slice(2, 10);
    document.getElementById('status').className = 'sent';
    document.getElementById('status').textContent = 'Message sent';
    location.hash = sentId;
  }
});
</script>"""


class MockGmailHandler(BaseHTTPRequestHandler):
    server_version = "MockGmail/1.0"

    def log_message(self, fmt, *args):  # quiet unless debugging
        pass

    # ------------------------------------------------------------- helpers
    def _has_session(self) -> bool:
        return "SID=mock" in (self.headers.get("Cookie") or "")

    def _redirect(self, to: str) -> None:
        self.send_response(302)
        self.send_header("Location", to)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _html(self, title: str, body: str, status: int = 200) -> None:
        payload = _PAGE.format(title=title, body=body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    # ------------------------------------------------------------- GET
    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/sent":
            payload = json.dumps(self.server.sent).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if url.path == "/accounts.google.com/signin":
            self._html("Sign in", "<div class='card'><h1>Mock sign-in</h1>"
                       "<form method='POST' action='/accounts.google.com/signin'>"
                       "<label>Email</label><input name='email' value='tester@example.com'>"
                       "<button>Sign in</button></form></div>")
        elif not self._has_session():
            # Real Gmail bounces anonymous visitors to accounts.google.com.
            self._redirect("/accounts.google.com/signin?continue=%2F")
        elif url.path == "/" or url.path.startswith("/mail"):
            q = parse_qs(url.query)
            if q.get("view", [""])[0] == "cm":
                self._compose_page(q)
            else:
                self._html("Inbox", "<div class='card'><h1>Mock Gmail — Inbox</h1>"
                          "<p>You are signed in as " + self.headers.get("Cookie", "")
                          .split("MAILUSER=")[-1].split(";")[0] + "</p></div>")
        elif url.path == "/accounts.google.com/signin":
            self._html("Sign in", "<div class='card'><h1>Mock sign-in</h1>"
                       "<form method='POST' action='/accounts.google.com/signin'>"
                       "<label>Email</label><input name='email' value='tester@example.com'>"
                       "<button>Sign in</button></form></div>")
        else:
            self._html("Not found", "<div class='card'><h1>404</h1></div>", status=404)

    def _compose_page(self, q):
        to = q.get("to", [""])[0].replace("<", "&lt;").replace(">", "&gt;")
        su = q.get("su", [""])[0].replace("<", "&lt;").replace(">", "&gt;")
        body = q.get("body", [""])[0].replace("<", "&lt;").replace(">", "&gt;")
        self._html("Compose", f"""
<div class="card"><h1>New message</h1>
<label>To</label><input id="to" value="{to}">
<label>Subject</label><input id="su" value="{su}">
<label>Body</label><textarea id="body" rows="8">{body}</textarea>
<p id="status">Composing…</p>
<button onclick="autosave()">Save draft</button></div>{_COMPOSE_JS}""")

    # ------------------------------------------------------------- POST
    def do_POST(self):
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode())
        if url.path == "/accounts.google.com/signin":
            email = (form.get("email", [""])[0] or "anon").strip().lower()
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", f"SID=mock; MAILUSER={email}; Path=/; Max-Age=31536000")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif url.path == "/api/record":
            self.server.sent.append({
                "to": form.get("to", [""])[0],
                "subject": form.get("su", [""])[0],
                "body": form.get("body", [""])[0],
            })
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._html("Not found", "<div class='card'><h1>404</h1></div>", status=404)


def start(port: int = 0):
    """Start the mock on 127.0.0.1 in a daemon thread. Returns (server, port)."""
    srv = ThreadingHTTPServer(("127.0.0.1", port), MockGmailHandler)
    srv.sent = []          # type: ignore[attr-defined]
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


if __name__ == "__main__":
    import sys
    srv, port = start(int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PORT)
    print(f"Mock Gmail listening on http://127.0.0.1:{port} (Ctrl+C to stop)")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        srv.shutdown()
