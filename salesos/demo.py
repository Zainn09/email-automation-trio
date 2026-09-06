"""Demo seed — realistic sample data so the dashboard is alive immediately.

All demo audits are clearly labelled source='demo'. Fictional companies.
"""

from __future__ import annotations

from . import auditor, db, outreach, pricing, prospector

DEMO_LEADS = [
    {"email": "amina@bloomskincare.pk", "contact_name": "Amina Raza",
     "company": "Bloom Skincare", "website": "bloomskincare.pk",
     "industry": "ecommerce / beauty", "country": "PK", "source": "google-maps"},
    {"email": "hello@ridgeroasters.com", "contact_name": "",
     "company": "Ridge Roasters", "website": "ridgeroasters.com",
     "industry": "coffee subscription", "country": "US", "source": "instagram"},
    {"email": "tom@hartleyplumbing.co.uk", "contact_name": "Tom Hartley",
     "company": "Hartley Plumbing", "website": "hartleyplumbing.co.uk",
     "industry": "local services", "country": "UK", "source": "google-maps"},
    {"email": "sara@loomandthread.shop", "contact_name": "Sara Chen",
     "company": "Loom & Thread", "website": "loomandthread.shop",
     "industry": "fashion / shopify", "country": "CA", "source": "directory"},
    {"email": "info@atlasfitstudio.com", "contact_name": "",
     "company": "Atlas Fit Studio", "website": "atlasfitstudio.com",
     "industry": "fitness", "country": "US", "source": "google-maps"},
    {"email": "omar@cedarandeems.ae", "contact_name": "Omar Khalil",
     "company": "Cedar & Eems", "website": "cedarandeems.ae",
     "industry": "home goods", "country": "AE", "source": "referral"},
]


def seed(actor: str = "demo") -> dict:
    db.init_db()
    pricing.seed_catalog()
    added = 0
    ids = []
    for spec in DEMO_LEADS:
        result = prospector.add_lead(**spec)
        if result["ok"]:
            added += 1
            ids.append(result["id"])

    for lid in ids:
        auditor.demo_audit(lid)

    campaign_id = outreach.create_campaign(
        "Website Audit Outreach", daily_cap=15,
        description="Free 1-page website check → call")

    outreach.draft_initial(campaign_id, limit=4)

    db.log_event("DEMO_SEEDED", detail=f"{added} demo leads + audits + drafts", actor=actor)
    return {"ok": True, "leads": added, "campaign_id": campaign_id,
            "drafts": db.one("SELECT COUNT(*) AS n FROM messages WHERE status='DRAFT'")["n"]}