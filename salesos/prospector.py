"""Engine 1 — PROSPECTOR.

Lead intake and validation. Turns raw CSV rows / manual entries into
approved, de-duplicated, scored leads.

Pipeline per lead:
    raw → email syntax check → disposable/dead-domain check →
    duplicate check (DB) → suppression check → normalize website →
    insert as PROSPECT → initial score
"""

from __future__ import annotations

import csv
import io
import re
from urllib.parse import urlparse

from . import db, safety
from .scoring import rescore_lead

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\'-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

DISPOSABLE_DOMAINS = {
    "mailinator.com", "tempmail.com", "10minutemail.com", "guerrillamail.com",
    "yopmail.com", "sharklasers.com", "trashmail.com",
}

HEADER_ALIASES = {
    "email": "email", "e-mail": "email", "mail": "email",
    "name": "contact_name", "contact": "contact_name", "contact name": "contact_name",
    "first name": "contact_name", "owner": "contact_name",
    "company": "company", "business": "company", "business name": "company",
    "website": "website", "site": "website", "url": "website", "web": "website", "domain": "website",
    "phone": "phone", "tel": "phone", "telephone": "phone",
    "country": "country", "region": "country",
    "industry": "industry", "niche": "industry", "category": "industry",
    "source": "source",
    "notes": "notes", "note": "notes",
}


def validate_email(addr: str) -> tuple[bool, str]:
    addr = (addr or "").strip().lower()
    if not addr:
        return False, "missing email"
    if not EMAIL_RE.match(addr):
        return False, "invalid syntax"
    domain = addr.partition("@")[2]
    if domain in DISPOSABLE_DOMAINS:
        return False, "disposable domain"
    return True, "ok"


def normalize_website(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    if "@" in raw and not raw.startswith("http"):
        return ""  # someone pasted an email into the website column
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    try:
        netloc = urlparse(raw).netloc.lower()
    except ValueError:
        return ""
    return netloc


def add_lead(email: str, contact_name: str = "", company: str = "", website: str = "",
             phone: str = "", source: str = "manual", country: str = "",
             industry: str = "", notes: str = "") -> dict:
    ok, reason = validate_email(email)
    if not ok:
        return {"ok": False, "error": reason}
    email = email.strip().lower()
    if safety.is_suppressed(email):
        return {"ok": False, "error": "on global suppression list"}
    if safety.is_domain_suppressed(email):
        return {"ok": False, "error": "company domain is suppressed"}
    if db.get_lead_by_email(email):
        return {"ok": False, "error": "duplicate", "duplicate": True}

    site = normalize_website(website)
    if site and safety.is_domain_suppressed(site):
        return {"ok": False, "error": "company domain is suppressed"}
    now = db.now()
    lead_id = db.execute(
        """INSERT INTO leads(email, contact_name, company, website, phone, source,
                             country, industry, notes, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (email, contact_name.strip(), company.strip(), site, phone.strip(),
         source.strip() or "manual", country.strip(), industry.strip(), notes.strip(), now, now),
    )
    rescore_lead(lead_id)
    db.log_event("LEAD_ADDED", "lead", lead_id, f"{email} via {source}", actor="prospector")
    return {"ok": True, "id": lead_id}


def _map_headers(fieldnames) -> dict:
    mapped = {}
    for f in fieldnames or []:
        key = f.strip().lower()
        if key in HEADER_ALIASES:
            mapped[f] = HEADER_ALIASES[key]
    return mapped


def import_csv_text(text: str, source: str = "csv", actor: str = "prospector") -> dict:
    # Excel prepends a UTF-8 BOM to CSVs; it would poison the first header name.
    text = (text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    reader = csv.DictReader(io.StringIO(text))
    mapping = _map_headers(reader.fieldnames)
    if "email" not in mapping.values():
        return {"ok": False, "error": "CSV needs an email column"}

    added = dupes = invalid = suppressed = 0
    errors = []
    for raw in reader:
        row = {}
        for k, v in raw.items():
            if k in mapping and v is not None:
                row[mapping[k]] = v
        row.setdefault("source", source)
        result = add_lead(**{k: row.get(k, "") for k in
                             ("email", "contact_name", "company", "website", "phone",
                              "source", "country", "industry", "notes")})
        if result["ok"]:
            added += 1
        elif result.get("duplicate"):
            dupes += 1
        elif "suppression" in result.get("error", ""):
            suppressed += 1
        else:
            invalid += 1
            if len(errors) < 25:
                errors.append(f"{row.get('email', '?')}: {result['error']}")
    db.log_event("CSV_IMPORT", detail=f"+{added} added, {dupes} dupes, "
                                      f"{invalid} invalid, {suppressed} suppressed", actor=actor)
    return {"ok": True, "added": added, "dupes": dupes, "invalid": invalid,
            "suppressed": suppressed, "errors": errors}


def import_csv_file(path: str, source: str = "csv") -> dict:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return import_csv_text(fh.read(), source=source)