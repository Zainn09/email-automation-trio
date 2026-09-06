"""Quotation engine (Plan, Sprint 2) + acceptance state machine (Phase 4.5).

Full pipeline state on the quotation row (single source of truth):

  QUOTATION_DRAFT → PENDING_APPROVAL → SENT → VIEWED → ACCEPTED
    → CONTRACT_PENDING → CONTRACT_SIGNED → INVOICE_PENDING → INVOICE_SENT
    → PAYMENT_PENDING → PAID → PROJECT_READY

  side states: NEGOTIATION, DECLINED, EXPIRED, CANCELLED (terminal)

Approval semantics: the human reviews the breakdown and approves a final
price (within min/max guardrails). Only an approved quote may be sent.
"""

from __future__ import annotations

import html
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db, pricing

DOCS_DIR = db.DATA_DIR / "docs"

STATUSES = (
    "QUOTATION_DRAFT", "PENDING_APPROVAL", "SENT", "VIEWED", "ACCEPTED",
    "CONTRACT_PENDING", "CONTRACT_SIGNED", "INVOICE_PENDING", "INVOICE_SENT",
    "PAYMENT_PENDING", "PAID", "PROJECT_READY",
    "NEGOTIATION", "DECLINED", "EXPIRED", "CANCELLED",
)
TERMINAL = ("DECLINED", "EXPIRED", "CANCELLED", "PROJECT_READY")

TRANSITIONS = {
    "QUOTATION_DRAFT": {"PENDING_APPROVAL", "CANCELLED"},
    "PENDING_APPROVAL": {"SENT", "QUOTATION_DRAFT", "CANCELLED"},
    "SENT": {"VIEWED", "ACCEPTED", "NEGOTIATION", "DECLINED", "EXPIRED"},
    "VIEWED": {"ACCEPTED", "NEGOTIATION", "DECLINED", "EXPIRED"},
    "NEGOTIATION": {"ACCEPTED", "DECLINED", "EXPIRED", "CANCELLED"},
    "ACCEPTED": {"CONTRACT_PENDING"},
    "CONTRACT_PENDING": {"CONTRACT_SIGNED"},
    "CONTRACT_SIGNED": {"INVOICE_PENDING"},
    "INVOICE_PENDING": {"INVOICE_SENT"},
    "INVOICE_SENT": {"PAYMENT_PENDING", "PAID"},
    "PAYMENT_PENDING": {"PAID"},
    "PAID": {"PROJECT_READY"},
}


def _next_number(prefix: str, table: str) -> str:
    year = datetime.now(timezone.utc).year
    count = db.one(
        f"SELECT COUNT(*) AS n FROM {table} WHERE number LIKE ?", (f"{prefix}-{year}-%",))["n"]
    return f"{prefix}-{year}-{count + 1:04d}"


def get_quote(ref):
    if isinstance(ref, int) or (isinstance(ref, str) and str(ref).isdigit()):
        return db.one("SELECT * FROM quotations WHERE id=?", (int(ref),))
    return db.one("SELECT * FROM quotations WHERE number=?", (ref,))


def _set_status(quote, new_status: str, actor: str, extra: str = "") -> dict:
    allowed = TRANSITIONS.get(quote["status"], set())
    if new_status not in allowed:
        return {"ok": False, "error": f"{quote['status']} → {new_status} is not allowed "
                                      f"(allowed: {', '.join(sorted(allowed)) or 'none — terminal'})"}
    db.execute("UPDATE quotations SET status=?, updated_at=? WHERE id=?",
               (new_status, db.now(), quote["id"]))
    db.log_event(f"QUOTE_{new_status}", "quotation", quote["number"],
                 extra or f"{quote['status']} → {new_status}", actor=actor)
    return {"ok": True, "status": new_status}


# ------------------------------------------------------------------ creation

def create_draft(lead_ref, service_ref, answers: dict | None = None,
                 add_ons: float = 0.0, project_name: str = "", actor: str = "human") -> dict:
    lead = db.get_lead(lead_ref) if isinstance(lead_ref, int) else db.get_lead_by_email(str(lead_ref))
    if not lead:
        return {"ok": False, "error": "unknown lead"}
    svc = pricing.get_service(service_ref)
    if not svc:
        return {"ok": False, "error": "unknown service"}
    answers = dict(answers or {})
    breakdown = pricing.suggest(svc["id"], answers, add_ons)
    scope_lines = pricing.build_scope_lines(svc["name"], answers)
    number = _next_number("Q", "quotations")
    name = project_name or f"{svc['name']} — {lead['company'] or lead['website'] or lead['email']}"
    now = db.now()

    qid = db.execute(
        """INSERT INTO quotations(number, lead_id, service_id, project_name, scope_answers,
               scope_lines, complexity, complexity_points, base_price, scope_mult,
               complexity_mult, urgency_mult, add_ons, suggested, min_allowed, max_allowed,
               est_hours, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (number, lead["id"], svc["id"], name, json.dumps(answers), json.dumps(scope_lines),
         breakdown["complexity"], breakdown["complexity_points"], breakdown["base_price"],
         breakdown["scope_mult"], breakdown["complexity_mult"], breakdown["urgency_mult"],
         breakdown["add_ons"], breakdown["suggested"], breakdown["min_allowed"],
         breakdown["max_allowed"], breakdown["est_hours"], now, now))
    _write_doc(get_quote(qid))
    db.log_event("QUOTE_CREATED", "quotation", number,
                 f"{lead['email']} · {svc['name']} · suggested {pricing.money(breakdown['suggested'])}",
                 actor=actor)
    return {"ok": True, "id": qid, "number": number, "breakdown": breakdown}


# ------------------------------------------------------------------ document

def render_markdown(q, lead, svc) -> str:
    valid_until = (datetime.now(timezone.utc)
                   + timedelta(days=q["validity_days"])).strftime("%Y-%m-%d")
    scope = json.loads(q["scope_lines"] or "[]")
    price = q["final_price"] if q["final_price"] is not None else q["suggested"]
    agency = db.get_setting("agency_name", "Our Studio")
    lines = [
        f"# Quotation {q['number']}",
        "",
        f"**{agency}**" + (f" · {db.get_setting('agency_site')}" if db.get_setting("agency_site") else ""),
        f"Prepared for: **{lead['company'] or lead['email']}**"
        + (f" ({lead['contact_name']})" if lead["contact_name"] else ""),
        f"Date: {q['created_at'][:10]} · Valid until: {valid_until}",
        "",
        f"## Project\n{q['project_name']}",
        "",
        "## Scope",
        *[f"- {s}" for s in scope],
        "",
        f"## Timeline\n{q['timeline']}",
        "",
        "## Investment",
        f"**{pricing.money(price)}** ({svc['unit']})",
        "",
        f"## Payment\n{q['payment_schedule']}",
        "",
        f"## Revisions\n{q['revisions']} revision rounds included",
        "",
        f"## Exclusions\n{q['exclusions']}",
    ]
    if q["terms"]:
        lines += ["", f"## Terms\n{q['terms']}"]
    lines += ["", "## Next step",
              "Reply to this email to accept — we'll send the contract the same day."]
    return "\n".join(lines)


def _doc_html(title: str, body_md: str) -> str:
    """Minimal, print-friendly document shell (light by design — it's emailed)."""
    esc = html.escape
    body = []
    for line in body_md.split("\n"):
        if line.startswith("# "):
            body.append(f"<h1>{esc(line[2:])}</h1>")
        elif line.startswith("## "):
            body.append(f"<h2>{esc(line[3:])}</h2>")
        elif line.startswith("- "):
            body.append(f"<li>{esc(line[2:])}</li>")
        elif not line.strip():
            body.append("")
        else:
            t = esc(line).replace("**", "")
            body.append(f"<p>{t}</p>")
    body_html = "\n".join(body).replace("<li>", "<ul style='margin:4px 0'><li>", 1)
    # wrap consecutive <li> runs in <ul> — simple: leave as styled li without ul
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{esc(title)}</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
 body{{font-family:-apple-system,"Segoe UI",Roboto,"Helvetica Neue",sans-serif;max-width:700px;margin:40px auto;padding:0 24px;color:#17202e;line-height:1.55}}
 h1{{font-size:24px;margin-bottom:4px}}
 h2{{font-size:15px;margin-top:26px;color:#2563eb;text-transform:uppercase;letter-spacing:.06em}}
 li{{display:list-item;list-style:disc;margin-left:20px}}
 p{{margin:4px 0}}
 .footer{{margin-top:40px;padding-top:14px;border-top:1px solid #e3e6eb;color:#667085;font-size:12px}}
 @media print{{body{{margin:0}}}}
</style></head><body>
{chr(10).join(body)}
<div class="footer">{esc(title)} · generated by TRIO OS · templates are starting points, not legal advice</div>
</body></html>"""


def _write_doc(quote_id_or_row) -> str:
    q = quote_id_or_row if hasattr(quote_id_or_row, "keys") else get_quote(quote_id_or_row)
    lead = db.get_lead(q["lead_id"])
    svc = db.one("SELECT * FROM services WHERE id=?", (q["service_id"],))
    md = render_markdown(q, lead, svc)
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    path = DOCS_DIR / f"{q['number']}.html"
    path.write_text(_doc_html(f"Quotation {q['number']}", md), encoding="utf-8")
    (DOCS_DIR / f"{q['number']}.md").write_text(md, encoding="utf-8")
    db.execute("UPDATE quotations SET doc_path=? WHERE id=?", (str(path), q["id"]))
    return str(path)


# ------------------------------------------------------------------ approval

def submit(qref, actor: str = "human") -> dict:
    q = get_quote(qref)
    if not q:
        return {"ok": False, "error": "quote not found"}
    return _set_status(q, "PENDING_APPROVAL", actor)


def approve(qref, final_price: float | None = None, actor: str = "human") -> dict:
    q = get_quote(qref)
    if not q:
        return {"ok": False, "error": "quote not found"}
    if q["status"] != "PENDING_APPROVAL":
        return {"ok": False, "error": f"quote is {q['status']}, not awaiting approval"}
    price = float(final_price) if final_price is not None else q["suggested"]
    if not (q["min_allowed"] <= price <= q["max_allowed"]):
        return {"ok": False, "error": f"price {pricing.money(price)} outside guardrails "
                                      f"[{pricing.money(q['min_allowed'])} – {pricing.money(q['max_allowed'])}]"}
    db.execute("UPDATE quotations SET final_price=?, approved_at=?, updated_at=? WHERE id=?",
               (price, db.now(), db.now(), q["id"]))
    _write_doc(get_quote(q["id"]))  # regenerate with final price
    db.log_event("QUOTE_APPROVED", "quotation", q["number"],
                 f"final price {pricing.money(price)}", actor=actor)
    return {"ok": True, "final_price": price}


def breakdown(qref) -> dict | None:
    q = get_quote(qref)
    if not q:
        return None
    svc = db.one("SELECT * FROM services WHERE id=?", (q["service_id"],))
    lead = db.get_lead(q["lead_id"])
    return {"quote": dict(q), "service": dict(svc), "lead": dict(lead),
            "answers": json.loads(q["scope_answers"] or "{}"),
            "scope_lines": json.loads(q["scope_lines"] or "[]")}


# ------------------------------------------------------------------ pipeline

def mark_sent(qref, actor: str = "human") -> dict:
    q = get_quote(qref)
    if not q:
        return {"ok": False, "error": "quote not found"}
    if not q["approved_at"]:
        return {"ok": False, "error": "quote must be approved before sending"}
    result = _set_status(q, "SENT", actor)
    if result["ok"]:
        db.execute("UPDATE quotations SET sent_at=? WHERE id=?", (db.now(), q["id"]))
    return result


def mark_viewed(qref, actor: str = "human") -> dict:
    q = get_quote(qref)
    r = _set_status(q, "VIEWED", actor)
    if r["ok"]:
        db.execute("UPDATE quotations SET viewed_at=? WHERE id=?", (db.now(), q["id"]))
    return r


def negotiate(qref, note: str = "", actor: str = "human") -> dict:
    return _set_status(get_quote(qref), "NEGOTIATION", actor, note)


def decline(qref, note: str = "", actor: str = "human") -> dict:
    q = get_quote(qref)
    r = _set_status(q, "DECLINED", actor, note)
    if r["ok"]:
        db.execute("UPDATE quotations SET closed_at=? WHERE id=?", (db.now(), q["id"]))
        lead = db.get_lead(q["lead_id"])
        if lead and lead["status"] in ("NEGOTIATING", "CALL_BOOKED"):
            db.execute("UPDATE leads SET status='LOST', updated_at=? WHERE id=?",
                       (db.now(), lead["id"]))
    return r


def expire(qref, actor: str = "system") -> dict:
    q = get_quote(qref)
    r = _set_status(q, "EXPIRED", actor)
    if r["ok"]:
        db.execute("UPDATE quotations SET closed_at=? WHERE id=?", (db.now(), q["id"]))
    return r


def cancel(qref, actor: str = "human") -> dict:
    return _set_status(get_quote(qref), "CANCELLED", actor)


def accept(qref, actor: str = "human") -> dict:
    """Client said yes → advance and auto-generate the contract (Phase 4.6)."""
    q = get_quote(qref)
    if not q:
        return {"ok": False, "error": "quote not found"}
    r = _set_status(q, "ACCEPTED", actor)
    if not r["ok"]:
        return r
    db.execute("UPDATE quotations SET accepted_at=? WHERE id=?", (db.now(), q["id"]))
    lead = db.get_lead(q["lead_id"])
    if lead and lead["status"] in ("PROSPECT", "CONTACTED", "REPLIED", "CALL_BOOKED"):
        db.execute("UPDATE leads SET status='NEGOTIATING', updated_at=? WHERE id=?",
                   (db.now(), lead["id"]))
    from . import billing  # circular-safe: billing imports quotations lazily too
    contract = billing.generate_contract(q["id"], actor=actor)
    if contract.get("ok"):
        q = get_quote(q["id"])
        _set_status(q, "CONTRACT_PENDING", actor, f"contract {contract['number']} drafted")
    return {"ok": True, "contract": contract}


def expire_stale(actor: str = "system") -> int:
    """Cron-friendly: expire approved quotes past their validity date."""
    cutoff = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    n = 0
    for q in db.query("SELECT * FROM quotations WHERE status IN ('SENT','VIEWED','NEGOTIATION')"):
        sent = datetime.fromisoformat((q["sent_at"] or q["created_at"]).replace("Z", "+00:00"))
        if (datetime.now(timezone.utc) - sent).days >= q["validity_days"]:
            expire(q["id"], actor=actor)
            n += 1
    return n