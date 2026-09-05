"""Lead quality score + opportunity detection.

Score (0-100) decides who deserves your limited, high-quality outreach.
Opportunity detection decides *what to sell them* so the pitch is
"we noticed X, we can fix X" instead of "we offer 10 services".

Weights (from the design discussion):
    Contact quality        15%
    Website quality        20%
    Potential opportunity  25%
    Business size (proxy)  20%
    Service fit            20%
"""

from __future__ import annotations

import json

from . import db

WEIGHTS = {
    "contact_quality": 15,
    "website_quality": 20,
    "opportunity": 25,
    "business_size": 20,
    "service_fit": 20,
}

SERVICES = ("PERFORMANCE", "SEO", "CRO", "META_ADS", "WEB_REDESIGN", "NEW_WEBSITE", "MAINTENANCE")

GENERIC_LOCAL_PARTS = {
    "info", "hello", "contact", "sales", "support", "admin", "office",
    "mail", "team", "help", "enquiries", "inquiries", "hi",
}


def _contact_quality(lead) -> tuple[int, str]:
    score, notes = 30, []
    if lead["contact_name"]:
        score += 30
        notes.append("named contact")
    local, _, domain = lead["email"].partition("@")
    if local not in GENERIC_LOCAL_PARTS:
        score += 20
        notes.append("direct address")
    if lead["website"]:
        site_domain = lead["website"].replace("www.", "")
        if domain and domain.split(".")[-2:] == site_domain.split(".")[-2:]:
            score += 20
            notes.append("email matches site domain")
    return min(100, score), ", ".join(notes) or "no contact details yet"


def _business_size(lead) -> tuple[int, str]:
    score, notes = 40, []
    if lead["company"]:
        score += 15
        notes.append("business identified")
    if lead["phone"]:
        score += 10
        notes.append("has phone")
    if lead["industry"]:
        score += 10
        notes.append("industry known")
    return min(100, score), ", ".join(notes) or "size unknown — defaulting to neutral"


def _website_quality(audit) -> tuple[int, str]:
    if not audit:
        return 45, "no audit yet"
    overall = json.loads(audit["scores"]).get("overall", audit["overall"]) if audit["scores"] else audit["overall"]
    return overall, f"audit overall {overall}/100"


def _opportunity_score(lead, audit) -> tuple[int, str]:
    if not lead["website"]:
        return 80, "no website at all — greenfield"
    if not audit:
        return 50, "audit pending"
    overall = audit["overall"]
    return max(0, 100 - overall), f"site quality gap of {100 - overall} points"


def detect_opportunity(lead, audit) -> tuple[str, int, str]:
    """Returns (service, confidence 0-100, human-readable fit notes)."""

    if not lead["website"]:
        return "NEW_WEBSITE", 70, "No website found — offer a starter build."
    if not audit:
        return "CRO", 40, "Run an audit to determine fit."

    sig = json.loads(audit["signals"] or "{}")
    scores = json.loads(audit["scores"] or "{}")
    perf = scores.get("performance", 60)
    mobile = scores.get("mobile", 60)
    seo = scores.get("seo", 60)
    ux = scores.get("ux", 60)
    overall = audit["overall"]

    fits = []
    if perf < 45 or sig.get("load_ms", 0) > 4000:
        fits.append(f"slow loading ({sig.get('load_ms', '?')}ms)")
    if mobile < 55:
        fits.append("weak mobile experience")
    if seo < 60:
        fits.append("on-page SEO gaps")
    if not sig.get("has_cta", True):
        fits.append("no clear call-to-action")
    if not sig.get("has_analytics", True):
        fits.append("no analytics/pixel detected")

    if perf < 45 or mobile < 55:
        return "PERFORMANCE", 85, "; ".join(fits[:3])
    if seo < 60:
        return "SEO", 80, "; ".join(fits[:3])
    if overall >= 75 and not sig.get("has_pixel", True):
        return "META_ADS", 70, "Strong site + no ad pixel — paid social is the growth lever."
    if overall >= 75:
        return "CRO", 65, "Good traffic fundamentals — better conversion is the win. " + "; ".join(fits[:2])
    if ux < 55:
        return "WEB_REDESIGN", 75, "; ".join(fits[:3]) or "dated UX patterns"
    return "CRO", 55, "; ".join(fits[:3]) or "incremental conversion improvements"


def score_lead(lead, audit) -> dict:
    cq, cq_n = _contact_quality(lead)
    wq, wq_n = _website_quality(audit)
    op, op_n = _opportunity_score(lead, audit)
    bs, bs_n = _business_size(lead)
    service, confidence, fit_notes = detect_opportunity(lead, audit)

    parts = {
        "contact_quality": cq,
        "website_quality": wq,
        "opportunity": op,
        "business_size": bs,
        "service_fit": confidence,
    }
    notes = {
        "contact_quality": cq_n,
        "website_quality": wq_n,
        "opportunity": op_n,
        "business_size": bs_n,
        "service_fit": fit_notes,
    }
    total = round(sum(parts[k] * WEIGHTS[k] for k in WEIGHTS) / 100)
    return {
        "total": total,
        "parts": parts,
        "notes": notes,
        "opportunity": service,
        "fit": fit_notes,
    }


def rescore_lead(lead_id: int) -> dict | None:
    lead = db.get_lead(lead_id)
    if not lead:
        return None
    audit = db.one("SELECT * FROM audits WHERE id=?", (lead["audit_id"],)) if lead["audit_id"] else None
    result = score_lead(lead, audit)
    db.execute(
        "UPDATE leads SET score=?, score_breakdown=?, opportunity=?, service_fit=?, updated_at=? WHERE id=?",
        (result["total"], json.dumps({"parts": result["parts"], "notes": result["notes"]}),
         result["opportunity"], result["fit"], db.now(), lead_id),
    )
    return result


def rescore_all() -> int:
    n = 0
    for row in db.query("SELECT id FROM leads"):
        if rescore_lead(row["id"]):
            n += 1
    return n
