"""Agency Command Center — local web dashboard (stdlib only).

Run:  python -m salesos.cli serve --port 8000
or:   python -m salesos.server

Serves a JSON API under /api/* plus a single-page dashboard.
Designed for the sandbox preview: binds 0.0.0.0, all URLs relative.
"""

from __future__ import annotations

import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import auditor, db, inbox, outreach, prospector, safety
from . import billing, pricing, quotations
from .scoring import rescore_all

STATIC_DIR = Path(__file__).parent / "static"
REPORTS_DIR = db.DATA_DIR / "reports"


# ------------------------------------------------------------------ helpers

def _stats() -> dict:
    def n(sql, args=()):
        return db.one(sql, args)["n"]
    pipeline = db.one(
        "SELECT COUNT(*) AS n FROM leads WHERE status IN "
        "('REPLIED','CALL_BOOKED','NEGOTIATING','CLIENT','COMPLETED')")["n"]
    return {
        "paused": safety.is_paused(),
        "leads": n("SELECT COUNT(*) AS n FROM leads"),
        "prospects": n("SELECT COUNT(*) AS n FROM leads WHERE status='PROSPECT'"),
        "audited": n("SELECT COUNT(*) AS n FROM leads WHERE audit_id IS NOT NULL"),
        "drafts": n("SELECT COUNT(*) AS n FROM messages WHERE status='DRAFT'"),
        "approved": n("SELECT COUNT(*) AS n FROM messages WHERE status='APPROVED'"),
        "sent_total": n("SELECT COUNT(*) AS n FROM messages WHERE status='SENT'"),
        "sent_today": safety.sent_today(),
        "daily_cap": int(db.get_setting("default_daily_cap", "25") or 25),
        "replied": n("SELECT COUNT(*) AS n FROM leads WHERE status='REPLIED'"),
        "calls": n("SELECT COUNT(*) AS n FROM leads WHERE status='CALL_BOOKED'"),
        "clients": n("SELECT COUNT(*) AS n FROM leads WHERE status IN ('CLIENT','COMPLETED')"),
        "pipeline": pipeline,
        "suppressed": n("SELECT COUNT(*) AS n FROM suppression"),
        "bounced": safety.bounce_count(),
        "retries_pending": n("SELECT COUNT(*) AS n FROM sender_jobs WHERE status='PENDING'"),
        "retries_due": n("SELECT COUNT(*) AS n FROM sender_jobs WHERE status='PENDING' "
                         "AND next_attempt_at<=?", (db.now(),)),
        "retries_dead": n("SELECT COUNT(*) AS n FROM sender_jobs WHERE status='DEAD'"),
        "care_plans_active": n("SELECT COUNT(*) AS n FROM care_plans WHERE status='ACTIVE'"),
        "care_reviews_due": n("SELECT COUNT(*) AS n FROM care_plans WHERE status='ACTIVE' "
                              "AND next_review_at<=?", (db.now(),)),
        "mrr": round(float(db.one("SELECT COALESCE(SUM(monthly_price),0) AS n FROM "
                                  "care_plans WHERE status='ACTIVE'")["n"]), 2),
        "by_status": {r["status"]: r["n"] for r in db.query(
            "SELECT status, COUNT(*) AS n FROM leads GROUP BY status")},
        "recent": db.dict_rows(db.query(
            "SELECT ts, actor, action, entity, entity_id, detail FROM events "
            "ORDER BY id DESC LIMIT 12")),
    }


def _read_body(handler) -> dict:
    length = int(handler.headers.get("Content-Length") or 0)
    if not length:
        return {}
    raw = handler.rfile.read(length).decode("utf-8", errors="replace")
    ctype = handler.headers.get("Content-Type", "")
    if "json" in ctype:
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {}
    return {k: v[0] for k, v in parse_qs(raw).items()}


# ------------------------------------------------------------------ routes

def api_get(path: str, params: dict) -> tuple[int, object]:
    if path == "/api/stats":
        return 200, _stats()

    if path == "/api/leads":
        sql = ("SELECT l.*, c.name AS campaign_name FROM leads l "
               "LEFT JOIN campaigns c ON c.id=l.campaign_id")
        where, args = [], []
        if params.get("status"):
            where.append("l.status=?")
            args.append(params["status"][0])
        if params.get("q"):
            where.append("(l.email LIKE ? OR l.company LIKE ? OR l.website LIKE ?)")
            q = f"%{params['q'][0]}%"
            args += [q, q, q]
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY l.score DESC, l.id DESC LIMIT 500"
        return 200, db.dict_rows(db.query(sql, args))

    m = re.fullmatch(r"/api/lead/(\d+)", path)
    if m:
        lead = db.get_lead(int(m.group(1)))
        if not lead:
            return 404, {"error": "not found"}
        d = dict(lead)
        d["audits"] = db.dict_rows(db.query(
            "SELECT id, url, source, overall, scores, issues, report_path, created_at "
            "FROM audits WHERE lead_id=? ORDER BY id DESC", (lead["id"],)))
        d["messages"] = db.dict_rows(db.query(
            "SELECT id, kind, subject, status, provider, sent_at, created_at, error "
            "FROM messages WHERE lead_id=? ORDER BY id DESC", (lead["id"],)))
        return 200, d

    if path == "/api/messages":
        status = params.get("status", ["DRAFT"])[0]
        return 200, db.dict_rows(db.query(
            """SELECT m.*, l.email, l.contact_name, l.company, l.website, l.score,
                      c.name AS campaign_name
               FROM messages m JOIN leads l ON l.id=m.lead_id
               JOIN campaigns c ON c.id=m.campaign_id
               WHERE m.status=? ORDER BY l.score DESC, m.id LIMIT 200""", (status,)))

    m = re.fullmatch(r"/api/message/(\d+)", path)
    if m:
        msg = db.one("""SELECT m.*, l.email, l.company, l.website FROM messages m
                        JOIN leads l ON l.id=m.lead_id WHERE m.id=?""", (int(m.group(1)),))
        return (200, dict(msg)) if msg else (404, {"error": "not found"})

    if path == "/api/campaigns":
        rows = db.dict_rows(db.query("SELECT * FROM campaigns ORDER BY id"))
        for r in rows:
            r["sent_today"] = safety.sent_today(campaign_id=r["id"])
            r["messages"] = {x["status"]: x["n"] for x in db.query(
                "SELECT status, COUNT(*) AS n FROM messages WHERE campaign_id=? GROUP BY status",
                (r["id"],))}
        return 200, rows

    if path == "/api/suppression":
        return 200, db.dict_rows(db.query("SELECT * FROM suppression ORDER BY id DESC LIMIT 300"))

    if path == "/api/events":
        return 200, db.dict_rows(db.query(
            "SELECT * FROM events ORDER BY id DESC LIMIT 200"))

    if path == "/api/settings":
        return 200, {r["key"]: r["value"] for r in db.query("SELECT * FROM settings")}

    if path == "/api/mailboxes":
        rows = db.dict_rows(db.query("SELECT * FROM mailboxes ORDER BY id"))
        for r in rows:
            r["sent_today"] = safety.sent_today(mail_from=r["email"])
        return 200, rows

    # ---------------- sales engine ----------------

    if path == "/api/pipeline":
        rows = db.query("SELECT status, final_price, suggested FROM quotations")
        closed = ("DECLINED", "EXPIRED", "CANCELLED", "PAID", "PROJECT_READY")
        open_total = sum(float(r["final_price"] if r["final_price"] is not None else r["suggested"])
                         for r in rows if r["status"] not in closed)
        by_status: dict = {}
        for r in rows:
            by_status[r["status"]] = by_status.get(r["status"], 0) + 1
        return 200, {"open_pipeline": round(open_total, 2), "by_status": by_status,
                     "quotes": len(rows)}

    if path == "/api/services":
        return 200, db.dict_rows(db.query("SELECT * FROM services ORDER BY name"))

    if path == "/api/quotes":
        return 200, db.dict_rows(db.query(
            """SELECT q.*, l.email, l.company, l.contact_name, s.name AS service_name
               FROM quotations q JOIN leads l ON l.id=q.lead_id
               JOIN services s ON s.id=q.service_id ORDER BY q.id DESC LIMIT 200"""))

    m = re.fullmatch(r"/api/quote/(\d+)", path)
    if m:
        b = quotations.breakdown(int(m.group(1)))
        return (200, b) if b else (404, {"error": "not found"})

    if path == "/api/contracts":
        return 200, db.dict_rows(db.query(
            """SELECT c.*, q.project_name, l.email, l.company FROM contracts c
               JOIN quotations q ON q.id=c.quotation_id JOIN leads l ON l.id=c.lead_id
               ORDER BY c.id DESC"""))

    if path == "/api/invoices":
        rows = db.dict_rows(db.query(
            """SELECT i.*, q.project_name, l.email, l.company FROM invoices i
               JOIN quotations q ON q.id=i.quotation_id JOIN leads l ON l.id=i.lead_id
               ORDER BY i.id DESC"""))
        for r in rows:
            r["payments"] = db.dict_rows(db.query(
                "SELECT amount, method, received_at FROM payments WHERE invoice_id=?", (r["id"],)))
        return 200, rows

    if path == "/api/projects":
        from . import onboarding
        rows = db.dict_rows(db.query(
            """SELECT p.*, l.email, l.company FROM projects p JOIN leads l ON l.id=p.lead_id
               ORDER BY p.id DESC"""))
        for r in rows:
            r["onboarding"] = onboarding.progress(r["id"])
        return 200, rows

    m = re.fullmatch(r"/api/project/(\d+)/onboarding", path)
    if m:
        from . import onboarding
        return 200, {"items": onboarding.get_checklist(int(m.group(1))),
                     "progress": onboarding.progress(int(m.group(1)))}

    if path == "/api/care-plans":
        from . import retention
        return 200, retention.list_all()

    if path == "/api/suppression-domains":
        return 200, db.dict_rows(db.query(
            "SELECT * FROM domain_suppression ORDER BY id DESC LIMIT 200"))

    return 404, {"error": f"unknown endpoint {path}"}


def api_post(path: str, body: dict, params: dict) -> tuple[int, object]:
    if path == "/api/leads":
        return 200, prospector.add_lead(
            email=body.get("email", ""), contact_name=body.get("contact_name", ""),
            company=body.get("company", ""), website=body.get("website", ""),
            phone=body.get("phone", ""), country=body.get("country", ""),
            industry=body.get("industry", ""), source=body.get("source", "dashboard"),
            notes=body.get("notes", ""))

    if path == "/api/import":
        return 200, prospector.import_csv_text(body.get("csv", ""), source="dashboard-import",
                                               actor="human")

    m = re.fullmatch(r"/api/lead/(\d+)/audit", path)
    if m:
        row = auditor.audit_lead(int(m.group(1)), actor="human")
        return (200, {"ok": True, "audit": dict(row)}) if row else (400, {"ok": False, "error": "no website on lead"})

    m = re.fullmatch(r"/api/lead/(\d+)/demo-audit", path)
    if m:
        row = auditor.demo_audit(int(m.group(1)))
        return (200, {"ok": True, "audit": dict(row)}) if row else (404, {"error": "not found"})

    if path == "/api/leads/rescore":
        return 200, {"ok": True, "rescored": rescore_all()}

    if path == "/api/drafts":
        ref = body.get("campaign") or body.get("campaign_id")
        limit = int(body.get("limit", 10) or 10)
        return 200, outreach.draft_initial(ref, limit=limit,
                                           min_score=int(body.get("min_score", 0) or 0))

    if path == "/api/followups":
        return 200, outreach.draft_followups(limit=int(body.get("limit", 25) or 25))

    m = re.fullmatch(r"/api/messages/(\d+)/(approve|cancel)", path)
    if m:
        fn = outreach.approve if m.group(2) == "approve" else outreach.cancel
        return 200, fn(int(m.group(1)))

    m = re.fullmatch(r"/api/messages/(\d+)/edit", path)
    if m:
        return 200, outreach.edit_draft(int(m.group(1)), body.get("subject", ""),
                                        body.get("body", ""))

    if path == "/api/send":
        return 200, outreach.send_pending(
            limit=int(body.get("limit", 10) or 10),
            campaign_ref=body.get("campaign") or None,
            sender_mode=body.get("sender") or None)

    if path == "/api/campaigns":
        return 200, {"ok": True, "id": outreach.create_campaign(
            body.get("name", "campaign"), int(body.get("daily_cap", 25) or 25),
            body.get("description", ""))}

    m = re.fullmatch(r"/api/campaigns/(\w+)/(pause|resume|stop)", path)
    if m:
        status = {"pause": "PAUSED", "resume": "ACTIVE", "stop": "STOPPED"}[m.group(2)]
        return 200, {"ok": safety.set_campaign_status(m.group(1), status, actor="human")}

    if path == "/api/kill":
        if body.get("paused") in (True, "1", "true", "on"):
            safety.pause_all(actor="human")
        else:
            safety.resume_all(actor="human")
        return 200, {"ok": True, "paused": safety.is_paused()}

    if path == "/api/suppression":
        result = safety.stop_contact(body.get("email", ""), reason=body.get("reason", "manual"),
                                     source="dashboard", actor="human")
        return 200, {"ok": True, **result}

    if path == "/api/replies/mark":
        return 200, inbox.mark(body.get("email", ""), note=body.get("note", ""),
                               actor="human")

    if path == "/api/bounces/mark":
        return 200, {"ok": True, **safety.mark_bounce(
            body.get("email", ""), note=body.get("note", ""), actor="human")}

    if path == "/api/replies/scan":
        return 200, inbox.scan_imap()

    if path == "/api/mailboxes":
        if body.get("action"):
            return 200, {"ok": safety.set_mailbox_status(
                body.get("email", ""), body.get("action", "PAUSED").upper(), actor="human")}
        email = body.get("email", "").strip().lower()
        if not email:
            return 400, {"ok": False, "error": "email required"}
        db.execute("INSERT INTO mailboxes(email, provider, daily_cap, created_at) VALUES (?,?,?,?)"
                   " ON CONFLICT(email) DO UPDATE SET provider=excluded.provider, "
                   "daily_cap=excluded.daily_cap",
                   (email, body.get("provider", "gmail"),
                    int(body.get("daily_cap", 20) or 20), db.now()))
        return 200, {"ok": True}

    if path == "/api/settings":
        allowed = set(db.DEFAULT_SETTINGS)
        for k, v in body.items():
            if k in allowed:
                db.set_setting(k, str(v))
        db.log_event("SETTINGS_UPDATED", detail=json.dumps({k: v for k, v in body.items() if k in allowed}),
                     actor="human")
        return 200, {"ok": True}

    if path == "/api/demo-seed":
        from .demo import seed
        return 200, seed()

    # ---------------- sales engine ----------------

    if path == "/api/quote/preview":
        return 200, pricing.suggest(body.get("service") or body.get("service_id"),
                                    body.get("answers") or {},
                                    float(body.get("add_ons", 0) or 0))

    if path == "/api/quote/create":
        return 200, quotations.create_draft(
            int(body.get("lead_id", 0) or 0), body.get("service") or body.get("service_id"),
            body.get("answers") or {}, float(body.get("add_ons", 0) or 0),
            body.get("project_name", ""))

    m = re.fullmatch(r"/api/quote/(\d+)/(submit|approve|sent|viewed|accept|decline|negotiate|expire|cancel)", path)
    if m:
        qid, action = int(m.group(1)), m.group(2)
        if action == "approve":
            fp = body.get("final_price")
            return 200, quotations.approve(qid, final_price=float(fp) if fp not in (None, "") else None)
        if action in ("decline", "negotiate"):
            return 200, getattr(quotations, action)(qid, note=body.get("note", ""))
        fn = {"submit": quotations.submit, "sent": quotations.mark_sent,
              "viewed": quotations.mark_viewed, "accept": quotations.accept,
              "expire": quotations.expire, "cancel": quotations.cancel}[action]
        return 200, fn(qid)

    m = re.fullmatch(r"/api/service/(\d+)", path)
    if m:
        svc = pricing.get_service(int(m.group(1)))
        if not svc:
            return 404, {"ok": False, "error": "unknown service"}
        for field, key in (("base_price", "base_price"), ("min_price", "min_price"),
                           ("max_price", "max_price"), ("est_hours", "est_hours")):
            if body.get(key) not in (None, ""):
                db.execute(f"UPDATE services SET {field}=? WHERE id=?",
                           (float(body[key]), svc["id"]))
        db.log_event("SERVICE_UPDATED", "service", svc["id"], svc["name"], actor="human")
        return 200, {"ok": True}

    m = re.fullmatch(r"/api/contract/(\d+)/(send|sign)", path)
    if m:
        fn = billing.contract_send if m.group(2) == "send" else billing.contract_sign
        return 200, fn(int(m.group(1)))

    m = re.fullmatch(r"/api/invoice/(\d+)/(approve|sent|expect|paid)", path)
    if m:
        iid, action = int(m.group(1)), m.group(2)
        if action == "approve":
            return 200, billing.invoice_approve(iid)
        if action == "sent":
            return 200, billing.invoice_send(iid)
        if action == "expect":
            return 200, billing.invoice_expect_payment(iid)
        return 200, billing.record_payment(
            iid, amount=float(body["amount"]) if body.get("amount") else None,
            method=body.get("method", ""))

    if path == "/api/invoice/final":
        return 200, billing.create_invoice(int(body.get("quotation_id", 0) or 0), kind="FINAL")

    m = re.fullmatch(r"/api/project/(\d+)/(active|done|hold)", path)
    if m:
        status = {"active": "ACTIVE", "done": "DONE", "hold": "ON_HOLD"}[m.group(2)]
        return 200, billing.set_project_status(
            int(m.group(1)), status, force=bool(body.get("force")), actor="human")

    m = re.fullmatch(r"/api/onboarding-item/(\d+)/(complete|na|reopen)", path)
    if m:
        from . import onboarding
        fn = {"complete": onboarding.complete, "na": onboarding.mark_na,
              "reopen": onboarding.reopen}[m.group(2)]
        return 200, fn(int(m.group(1)), note=body.get("note", ""), actor="human")

    m = re.fullmatch(r"/api/project/(\d+)/packet", path)
    if m:
        from . import onboarding
        path_out = onboarding.write_packet(int(m.group(1)))
        return (200, {"ok": True, "path": path_out}) if path_out \
            else (404, {"ok": False, "error": "project not found"})

    if path == "/api/care-plan/offer":
        from . import retention
        return 200, retention.offer(int(body.get("project_id", 0) or 0),
                                    tier=body.get("tier", "light"),
                                    monthly_price=body.get("monthly_price"), actor="human")

    m = re.fullmatch(r"/api/care-plan/(\d+)/(activate|pause|cancel|review)", path)
    if m:
        from . import retention
        if m.group(2) == "review":
            return 200, retention.complete_review(int(m.group(1)),
                                                  note=body.get("note", ""), actor="human")
        fn = {"activate": retention.activate, "pause": retention.pause,
              "cancel": retention.cancel}[m.group(2)]
        return 200, fn(int(m.group(1)), actor="human")

    if path == "/api/suppress-domain":
        return 200, safety.stop_domain(body.get("domain", ""), source="dashboard", actor="human")

    if path == "/api/mailbox-config":
        email = body.get("email", "").strip().lower()
        if not email:
            return 400, {"ok": False, "error": "email required"}
        db.execute(
            """INSERT INTO mailboxes(email, backend, daily_cap, enabled, provider, created_at)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(email) DO UPDATE SET backend=excluded.backend,
               daily_cap=excluded.daily_cap, provider=excluded.provider""",
            (email, body.get("backend", "outbox"), int(body.get("daily_cap", 20) or 20),
             1 if body.get("enabled", "1") in ("1", 1, True) else 0,
             body.get("provider", "gmail"), db.now()))
        db.log_event("MAILBOX_CONFIGURED", "mailbox", email,
                     f"backend={body.get('backend', 'outbox')}", actor="human")
        return 200, {"ok": True}

    return 404, {"error": f"unknown endpoint {path}"}


# ------------------------------------------------------------------ handler

CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript",
                 ".css": "text/css", ".md": "text/markdown; charset=utf-8",
                 ".json": "application/json", ".ico": "image/x-icon"}


class Handler(BaseHTTPRequestHandler):
    server_version = "SalesOS/0.1"

    def _send_common_headers(self) -> None:
        # Local dashboard: never let the browser serve stale HTML/CSS/JS/API JSON.
        self.send_header("Cache-Control", "no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")

    def _json(self, code: int, payload) -> None:
        raw = json.dumps(payload, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self._send_common_headers()
        self.end_headers()
        self.wfile.write(raw)

    def _file(self, path: Path, allow_outside: bool = False) -> None:
        base = path.parent if allow_outside else STATIC_DIR
        try:
            resolved = path.resolve()
            resolved.relative_to(base.resolve())
        except ValueError:
            return self._json(403, {"error": "forbidden"})
        if not resolved.is_file():
            return self._json(404, {"error": "not found"})
        raw = resolved.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", CONTENT_TYPES.get(resolved.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(raw)))
        self._send_common_headers()
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path, params = parsed.path, parse_qs(parsed.query)
        try:
            if path.startswith("/api/"):
                code, payload = api_get(path, params)
                self._json(code, payload)
            elif path.startswith("/reports/"):
                self._file(REPORTS_DIR / path[len("/reports/"):], allow_outside=True)
            elif path.startswith("/docs/"):
                self._file(db.DATA_DIR / "docs" / path[len("/docs/"):], allow_outside=True)
            elif re.fullmatch(r"/lead-report/\d+", path):
                lead_id = int(path.rsplit("/", 1)[1])
                lead = db.get_lead(lead_id)
                report = None
                if lead and lead["audit_id"]:
                    a = db.one("SELECT report_path FROM audits WHERE id=?", (lead["audit_id"],))
                    report = a["report_path"] if a else None
                if report:
                    self._file(Path(report), allow_outside=True)
                else:
                    self._json(404, {"error": "no audited report for this lead yet"})
            elif path in ("/", "/index.html"):
                self._file(STATIC_DIR / "index.html")
            else:
                self._file(STATIC_DIR / path.lstrip("/"))
        except Exception as exc:  # noqa: BLE001
            self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            code, payload = api_post(parsed.path, _read_body(self), parse_qs(parsed.query))
            self._json(code, payload)
        except Exception as exc:  # noqa: BLE001
            self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def log_message(self, fmt, *args) -> None:
        pass  # quiet; the UI polls instead of spamming the console


def run(host: str = "0.0.0.0", port: int | None = None) -> None:
    db.init_db()
    pricing.seed_catalog()  # idempotent — keeps the service catalog present
    port = port or int(os.environ.get("PORT", "8000"))
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"TRIO OS Command Center → http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    run()