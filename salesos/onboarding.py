"""Client onboarding (Phase 5): a kickoff checklist is auto-seeded the moment
a deposit lands and the project is created — work only starts when the team
has actually collected what the job needs.

Gate rule: project READY → ACTIVE requires every *required* item DONE or NA.
A human ticks each item; nothing auto-completes.
"""

from __future__ import annotations

from . import db
from .quotations import DOCS_DIR

# (key, label, required) — standard kickoff checklist for a web/design job
CHECKLIST = [
    ("kickoff_call", "Kickoff call scheduled & held", 1),
    ("questionnaire", "Client questionnaire completed (goals, audience, brand voice)", 1),
    ("access", "Access details received (hosting, domain/DNS, analytics)", 1),
    ("assets", "Brand & content assets received (logo, copy, photos)", 1),
    ("scope_signoff", "Final scope & timeline signed off", 1),
]

STATUS_OK = ("DONE", "NA")


def seed_checklist(project_id: int, actor: str = "system") -> dict:
    """Idempotent — UNIQUE(project_id, key) makes re-seeding a no-op."""
    created = 0
    if not db.one("SELECT id FROM onboarding_items WHERE project_id=? LIMIT 1", (project_id,)):
        for key, label, required in CHECKLIST:
            db.execute(
                "INSERT OR IGNORE INTO onboarding_items(project_id, key, label, required, "
                "updated_at) VALUES (?,?,?,?,?)",
                (project_id, key, label, required, db.now()))
            created += 1
        db.log_event("ONBOARDING_SEEDED", "project", project_id,
                     f"{created} checklist items", actor=actor)
    return {"ok": True, "created": created}


def get_checklist(project_id: int) -> list[dict]:
    return db.dict_rows(db.query(
        "SELECT * FROM onboarding_items WHERE project_id=? ORDER BY id", (project_id,)))


def progress(project_id: int) -> dict:
    items = get_checklist(project_id)
    required = [i for i in items if i["required"]]
    req_done = [i for i in required if i["status"] in STATUS_OK]
    return {"total": len(items), "done": len([i for i in items if i["status"] == "DONE"]),
            "required_total": len(required), "required_done": len(req_done),
            "complete": len(req_done) == len(required) and len(required) > 0}


def _set_item(item_id: int, status: str, note: str, actor: str) -> dict:
    item = db.one("SELECT * FROM onboarding_items WHERE id=?", (item_id,))
    if not item:
        return {"ok": False, "error": f"onboarding item {item_id} not found"}
    if item["status"] == status:
        return {"ok": True, "unchanged": True}
    db.execute(
        "UPDATE onboarding_items SET status=?, note=?, completed_at=?, updated_at=? WHERE id=?",
        (status, note[:300] or item["note"],
         db.now() if status in STATUS_OK else None, db.now(), item_id))
    db.log_event(f"ONBOARDING_{status}", "onboarding_item", item_id,
                 f"{item['key']} — {note[:150]}" if note else item["key"], actor=actor)
    prog = progress(item["project_id"])
    if prog["complete"]:
        db.log_event("ONBOARDING_COMPLETE", "project", item["project_id"],
                     "all required items done — work may start", actor=actor)
    return {"ok": True, "progress": prog}


def complete(item_id: int, note: str = "", actor: str = "human") -> dict:
    return _set_item(item_id, "DONE", note, actor)


def mark_na(item_id: int, note: str = "", actor: str = "human") -> dict:
    return _set_item(item_id, "NA", note, actor)


def reopen(item_id: int, note: str = "", actor: str = "human") -> dict:
    return _set_item(item_id, "PENDING", note, actor)


def can_start(project_id: int) -> tuple[bool, list[str]]:
    items = get_checklist(project_id)
    if not items:  # legacy project pre-dating onboarding — don't hard-block
        return True, []
    prog = progress(project_id)
    if prog["complete"]:
        return True, []
    missing = [i["key"] for i in items if i["required"] and i["status"] not in STATUS_OK]
    return False, [f"onboarding incomplete: still needed {', '.join(missing)}"]


QUESTIONNAIRE = """# {project} — Client Onboarding Packet

**Client:** {client} ({email})  ·  **Project:** {project}  ·  **Date:** {date}
**Status:** this packet is completed together with the client before work starts.

## 1. Kickoff questionnaire

1. What should visitors *do* on this site — the one action that matters most?
2. Who is the primary audience, and what do they care about?
3. Three words that should describe how the brand feels.
4. Competitors or sites you admire (links + why).
5. What does success look like 90 days after launch?
6. Who approves designs and how quickly can we get decisions?

## 2. Access checklist

- [ ] Hosting / store admin invited ({site})
- [ ] Domain / DNS registrar access (or a contact who can make changes)
- [ ] Analytics (GA4 / Search Console) access
- [ ] Any existing brand guidelines, fonts, licenses

## 3. Assets

- [ ] Logo files (SVG/PNG)
- [ ] Page copy / product descriptions
- [ ] Photos or product imagery
- [ ] Legal pages (privacy policy, terms)

## 4. Scope sign-off

Final scope as quoted is confirmed, timeline starts on receipt of the above.

**Client signature / email confirmation:** ____________________

**Internal checklist**
{checklist}
"""


def write_packet(project_id: int) -> str:
    """Render the onboarding packet (questionnaire + checklist) to data/docs/."""
    project = db.one(
        "SELECT p.*, l.email, l.contact_name, l.company, l.website FROM projects p "
        "JOIN leads l ON l.id=p.lead_id WHERE p.id=?", (project_id,))
    if not project:
        return ""
    checklist = "\n".join(
        f"- [{'x' if i['status'] in STATUS_OK else ' '}] {i['label']}"
        for i in get_checklist(project_id))
    text = QUESTIONNAIRE.format(
        project=project["name"] or "Project", client=project["company"] or project["contact_name"],
        email=project["email"], site=project["website"] or "—",
        date=db.now()[:10], checklist=checklist)
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    path = DOCS_DIR / f"onboarding-PRJ-{project_id}.md"
    path.write_text(text)
    db.log_event("ONBOARDING_PACKET", "project", project_id, str(path), actor="system")
    return str(path)