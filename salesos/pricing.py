"""Pricing engine (Plan, Sprint 1).

    Suggested Price = Base Service Price × Scope Multiplier
                      × Complexity Multiplier × Urgency Multiplier + Add-ons

Everything numeric lives in the services / pricing_rules tables — change
prices without changing code. The engine suggests within min/max guardrails;
a human always approves (see quotations.py).

Complexity levels (initial): LOW / MEDIUM / HIGH.
"""

from __future__ import annotations

import json

from . import db

# Service catalog from the implementation plan (starting prices — editable
# from the dashboard/CLI; they are rows, not code).
CATALOG = [
    # name, base, min, max, unit, default_complexity, est_hours
    ("Shopify Development",       500, 350, 2500, "project", "MEDIUM", 24),
    ("Shopify Plus",             1200, 900, 4000, "project", "HIGH",   40),
    ("Shopify Landing Page",      400, 300,  800, "page",    "LOW",    10),
    ("Custom Development",        800, 500, 5000, "project", "MEDIUM", 32),
    ("Figma → Shopify",           450, 300, 1800, "page",    "MEDIUM", 16),
    ("QA Testing",                200, 150,  800, "project", "LOW",     8),
    ("Website Audit",             150, 100,  400, "report",  "LOW",     4),
    ("SEO",                       300, 200, 1200, "month",   "LOW",    12),
    ("Performance Optimization",  400, 250, 1500, "project", "MEDIUM", 14),
    ("CRO",                       500, 300, 2000, "month",   "MEDIUM", 16),
    ("Meta Ads",                  400, 250, 2000, "month",   "MEDIUM", 12),
    ("Google Ads",                400, 250, 2000, "month",   "MEDIUM", 12),
    ("Marketing",                 350, 250, 1500, "month",   "LOW",    10),
    ("Video Editing",             250, 150, 1000, "video",   "LOW",     8),
    ("Maintenance",               200, 150,  600, "month",   "LOW",     6),
]

# Default factor rows seeded for every service (editable per service).
DEFAULT_FACTORS = {
    "complexity_low":      (1.00, 0),
    "complexity_medium":   (1.35, 0),
    "complexity_high":     (1.75, 0),
    "urgency_rush":        (1.25, 0),
    "scope_page_step":     (1.08, 0),   # ^(pages-1)
    "scope_section_step":  (1.03, 0),   # ^max(0, sections-6)
    "scope_cap":           (2.00, 0),
}

COMPLEXITY_LEVELS = ("LOW", "MEDIUM", "HIGH")


def seed_catalog() -> int:
    n = 0
    for name, base, mn, mx, unit, dc, hours in CATALOG:
        db.execute(
            """INSERT INTO services(name, base_price, min_price, max_price, unit,
                                    default_complexity, est_hours, created_at)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(name) DO NOTHING""",
            (name, base, mn, mx, unit, dc, hours, db.now()))
        svc = db.one("SELECT id FROM services WHERE name=?", (name,))
        for factor, (mult, addon) in DEFAULT_FACTORS.items():
            db.execute(
                "INSERT INTO pricing_rules(service_id, factor, multiplier, add_on) "
                "VALUES (?,?,?,?) ON CONFLICT(service_id, factor) DO NOTHING",
                (svc["id"], factor, mult, addon))
        n += 1
    db.log_event("PRICING_CATALOG_SEEDED", detail=f"{n} services", actor="pricing")
    return n


def get_service(ref):
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        return db.one("SELECT * FROM services WHERE id=?", (int(ref),))
    return db.one("SELECT * FROM services WHERE name=?", (ref,))


def get_factors(service_id: int) -> dict:
    rows = db.query("SELECT factor, multiplier, add_on FROM pricing_rules WHERE service_id=?",
                    (service_id,))
    out = {k: list(v) for k, v in DEFAULT_FACTORS.items()}
    for r in rows:
        out[r["factor"]] = [r["multiplier"], r["add_on"]]
    return out


# ------------------------------------------------------------- complexity

def compute_complexity(answers: dict) -> tuple[str, int, list[str]]:
    """Structured scope answers → LOW/MEDIUM/HIGH with auditable reasons."""
    points, reasons = 0, []

    def add(label, pts):
        nonlocal points
        if pts:
            points += pts
            reasons.append(f"{label} (+{pts})")

    pages = int(answers.get("pages", 1) or 1)
    sections = int(answers.get("sections", 6) or 0)
    customs = int(answers.get("custom_functionality", 0) or 0)
    integrations = int(answers.get("integrations", 0) or 0)
    revisions = int(answers.get("revision_rounds", 2) or 2)

    add("pages beyond 1", 2 * max(0, pages - 1))
    add("sections beyond 6", max(0, sections - 6))
    add("custom functionality", 6 * customs)
    add("third-party integrations", 4 * integrations)
    add("animations", 3 if answers.get("animations") else 0)
    add("custom theme", 8 if answers.get("custom_theme") else 0)
    add("Shopify Plus features", 4 if answers.get("shopify_plus") else 0)
    add("migration", 6 if answers.get("migration") else 0)
    add("extra revision rounds", 2 * max(0, revisions - 2))
    add("rush delivery", 3 if answers.get("urgent") else 0)

    level = "LOW" if points < 12 else ("MEDIUM" if points < 26 else "HIGH")
    return level, points, reasons


def scope_multiplier(factors: dict, answers: dict) -> tuple[float, list[str]]:
    pages = max(1, int(answers.get("pages", 1) or 1))
    sections = int(answers.get("sections", 6) or 0)
    mult = (factors["scope_page_step"][0] ** max(0, pages - 1)
            * factors["scope_section_step"][0] ** max(0, sections - 6))
    cap = factors["scope_cap"][0]
    notes = []
    if mult > 1.0:
        notes.append(f"pages {pages}, sections {sections} → ×{min(mult, cap):.2f}")
    return round(min(mult, cap), 3), notes


def suggest(service_ref, answers: dict | None = None, add_ons: float = 0.0) -> dict:
    """The full pricing breakdown. Suggests; never decides."""
    svc = get_service(service_ref)
    if not svc:
        return {"ok": False, "error": "unknown service"}
    answers = dict(answers or {})
    factors = get_factors(svc["id"])

    level, points, reasons = compute_complexity(answers)
    s_mult, s_notes = scope_multiplier(factors, answers)
    c_mult = factors[f"complexity_{level.lower()}"][0]
    u_mult = factors["urgency_rush"][0] if answers.get("urgent") else 1.0

    raw = svc["base_price"] * s_mult * c_mult * u_mult + float(add_ons or 0)
    suggested = round(raw / 10) * 10  # tidy numbers
    clamped = None
    if suggested < svc["min_price"]:
        suggested, clamped = svc["min_price"], "raised to minimum"
    elif suggested > svc["max_price"]:
        suggested, clamped = svc["max_price"], "capped at maximum"

    est_hours = round(svc["est_hours"] * s_mult * (1.4 if level == "HIGH"
                     else 1.2 if level == "MEDIUM" else 1.0))
    return {
        "ok": True,
        "service": svc["name"],
        "base_price": svc["base_price"],
        "scope_mult": s_mult,
        "complexity": level,
        "complexity_points": points,
        "complexity_reasons": reasons or ["standard scope"],
        "scope_notes": s_notes,
        "complexity_mult": c_mult,
        "urgency_mult": u_mult,
        "add_ons": float(add_ons or 0),
        "suggested": float(suggested),
        "min_allowed": svc["min_price"],
        "max_allowed": svc["max_price"],
        "clamped": clamped,
        "est_hours": est_hours,
    }


def build_scope_lines(service_name: str, answers: dict) -> list[str]:
    """Turn structured answers into client-facing deliverable bullets."""
    lines = []
    pages = int(answers.get("pages", 1) or 1)
    sections = int(answers.get("sections", 0) or 0)
    if pages:
        lines.append(f"{pages} page{'s' if pages != 1 else ''} "
                     f"({service_name.lower()})")
    if sections:
        lines.append(f"{sections} custom sections")
    for item in (answers.get("custom_functionality_list") or []):
        lines.append(f"Custom functionality: {item}")
    int_count = int(answers.get("integrations", 0) or 0)
    names = answers.get("integration_names") or []
    if names:
        lines.append("Integrations: " + ", ".join(names))
    elif int_count:
        lines.append(f"{int_count} third-party integration{'s' if int_count != 1 else ''}")
    if answers.get("animations"):
        lines.append("Custom animations / micro-interactions")
    if answers.get("custom_theme"):
        lines.append("Fully custom theme (no pre-built theme)")
    if answers.get("shopify_plus"):
        lines.append("Shopify Plus features")
    if answers.get("migration"):
        lines.append("Data / content migration")
    if answers.get("responsive", True):
        lines.append("Responsive implementation (mobile, tablet, desktop)")
    if answers.get("urgent"):
        lines.append("Priority / rush delivery")
    return lines


def money(v) -> str:
    return f"${float(v):,.0f}" if float(v) == int(float(v)) else f"${float(v):,.2f}"