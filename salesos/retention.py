"""Retention (Phase 6): completed projects become recurring relationships.

A project marked DONE triggers a CARE_PLAN_SUGGESTED event — the *human*
decides to offer, activate or decline (activation is never automatic).
Active plans get a monthly review cadence; due reviews surface in the
Command Center. Tier prices are settings data, like the sales catalog.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from . import db
from .quotations import DOCS_DIR

STATUSES = ("DRAFT", "ACTIVE", "PAUSED", "CANCELLED")


def tiers() -> dict:
    try:
        return json.loads(db.get_setting("care_plan_tiers", "{}") or "{}")
    except json.JSONDecodeError:
        return {}


def get_care_plan(ref: int):
    return db.one("SELECT * FROM care_plans WHERE id=?", (ref,))


def _next_month() -> str:
    return (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")


OFFER_TEMPLATE = """# {label} — Monthly Care Plan

**For:** {client} ({email})
**Project:** {project}
**Prepared:** {date}

## What's included
{includes}

## Price
**${monthly:,.0f} / month** — billed monthly, cancel anytime with 14 days' notice.

## Why now
Your project just wrapped. The web moves fast: dependencies update, browsers
change, content goes stale. A care plan keeps the site healthy — and gives you
a direct line to the person who built it.

---
*This is a service proposal, not a contract. Terms in a separate agreement.*
"""


def offer(project_id: int, tier: str = "light", monthly_price: float | None = None,
          actor: str = "human") -> dict:
    project = db.one(
        "SELECT p.*, l.email, l.contact_name, l.company FROM projects p "
        "JOIN leads l ON l.id=p.lead_id WHERE p.id=?", (project_id,))
    if not project:
        return {"ok": False, "error": f"project {project_id} not found"}
    t = tiers().get(tier)
    if not t:
        return {"ok": False, "error": f"unknown tier '{tier}' — valid: {', '.join(tiers())}"}
    existing = db.one("SELECT id FROM care_plans WHERE project_id=? AND "
                      "status IN ('DRAFT','ACTIVE')", (project_id,))
    if existing:
        return {"ok": False, "error": f"project already has care plan #{existing['id']} "
                                      f"({db.one('SELECT status FROM care_plans WHERE id=?', (existing['id'],))['status']})"}
    price = float(monthly_price) if monthly_price is not None else float(t["monthly"])
    text = OFFER_TEMPLATE.format(
        label=t["label"], client=project["company"] or project["contact_name"],
        email=project["email"], project=project["name"], includes=t["includes"],
        monthly=price, date=db.now()[:10])
    pid = db.execute(
        """INSERT INTO care_plans(project_id, lead_id, tier, name, monthly_price,
                                  created_at, updated_at)
           VALUES (?,?,?,?,?,?,?)""",
        (project_id, project["lead_id"], tier, t["label"], price, db.now(), db.now()))
    from .quotations import _doc_html
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    md = DOCS_DIR / f"care-plan-CP-{pid}.md"
    html = DOCS_DIR / f"care-plan-CP-{pid}.html"
    md.write_text(text)
    html.write_text(_doc_html(t["label"], text))
    db.execute("UPDATE care_plans SET doc_path=? WHERE id=?", (str(html), pid))
    path = html
    db.log_event("CARE_PLAN_OFFERED", "care_plan", pid,
                 f"{t['label']} ${price:,.0f}/mo for '{project['name']}'", actor=actor)
    return {"ok": True, "id": pid, "tier": tier, "monthly": price, "doc": str(path)}


def _transition(ref: int, to_status: str, event: str, actor: str,
                detail: str = "") -> dict:
    plan = get_care_plan(ref)
    if not plan:
        return {"ok": False, "error": f"care plan {ref} not found"}
    allowed = {"DRAFT": {"ACTIVE", "CANCELLED"}, "ACTIVE": {"PAUSED", "CANCELLED"},
               "PAUSED": {"ACTIVE", "CANCELLED"}, "CANCELLED": set()}
    if to_status not in allowed[plan["status"]]:
        return {"ok": False, "error": f"cannot move {plan['status']} → {to_status}"}
    started = db.now() if (to_status == "ACTIVE" and not plan["started_at"]) else plan["started_at"]
    ended = db.now() if to_status == "CANCELLED" else plan["ended_at"]
    review = _next_month() if to_status == "ACTIVE" else plan["next_review_at"]
    db.execute(
        "UPDATE care_plans SET status=?, next_review_at=?, started_at=?, ended_at=?, "
        "updated_at=? WHERE id=?",
        (to_status, review, started, ended, db.now(), ref))
    db.log_event(event, "care_plan", ref, detail or f"→ {to_status}", actor=actor)
    return {"ok": True}


def activate(ref: int, actor: str = "human") -> dict:
    """Human-approved activation — retention is a decision, not automation."""
    return _transition(ref, "ACTIVE", "CARE_PLAN_ACTIVATED", actor)


def pause(ref: int, actor: str = "human") -> dict:
    return _transition(ref, "PAUSED", "CARE_PLAN_PAUSED", actor)


def cancel(ref: int, actor: str = "human") -> dict:
    return _transition(ref, "CANCELLED", "CARE_PLAN_CANCELLED", actor)


def complete_review(ref: int, note: str = "", actor: str = "human") -> dict:
    plan = get_care_plan(ref)
    if not plan or plan["status"] != "ACTIVE":
        return {"ok": False, "error": "reviews apply to ACTIVE care plans"}
    db.execute("UPDATE care_plans SET next_review_at=?, updated_at=? WHERE id=?",
               (_next_month(), db.now(), ref))
    db.log_event("CARE_PLAN_REVIEWED", "care_plan", ref,
                 note[:200] or "monthly check-in done — next in 30 days", actor=actor)
    return {"ok": True, "next_review_at": _next_month()}


def due_reviews(limit: int = 50) -> list[dict]:
    return db.dict_rows(db.query(
        """SELECT cp.*, p.name AS project, l.company, l.email FROM care_plans cp
           JOIN projects p ON p.id=cp.project_id JOIN leads l ON l.id=cp.lead_id
           WHERE cp.status='ACTIVE' AND cp.next_review_at<=? ORDER BY cp.next_review_at
           LIMIT ?""", (db.now(), limit)))


def stats() -> dict:
    n = lambda sql, args=(): db.one(sql, args)["n"]
    mrr = db.one("SELECT COALESCE(SUM(monthly_price),0) AS n FROM care_plans "
                 "WHERE status='ACTIVE'")["n"]
    return {"active": n("SELECT COUNT(*) AS n FROM care_plans WHERE status='ACTIVE'"),
            "draft": n("SELECT COUNT(*) AS n FROM care_plans WHERE status='DRAFT'"),
            "reviews_due": n("SELECT COUNT(*) AS n FROM care_plans WHERE status='ACTIVE' "
                             "AND next_review_at<=?", (db.now(),)),
            "mrr": round(float(mrr), 2)}


def list_all() -> list[dict]:
    return db.dict_rows(db.query(
        """SELECT cp.*, p.name AS project, l.company, l.email FROM care_plans cp
           JOIN projects p ON p.id=cp.project_id JOIN leads l ON l.id=cp.lead_id
           ORDER BY cp.id DESC LIMIT 100"""))