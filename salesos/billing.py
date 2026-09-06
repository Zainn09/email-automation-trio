"""Contract + invoice generators (Phases 4.6 / 4.7), payment tracking.

Flow per the plan:
    Quote ACCEPTED → contract auto-drafted (human reviews) → SENT → SIGNED
    → deposit invoice auto-drafted → human approves → sent → payment
    → PAID → project auto-created → lead becomes CLIENT.

Templates are configurable starting points. Have them reviewed by a
qualified legal professional for the jurisdictions you operate in —
they are NOT legal advice.
"""

from __future__ import annotations

import json

from . import db, pricing
from .quotations import TRANSITIONS, _doc_html, _next_number, _set_status, get_quote, DOCS_DIR


def get_contract(ref):
    if isinstance(ref, int) or (isinstance(ref, str) and str(ref).isdigit()):
        return db.one("SELECT * FROM contracts WHERE id=?", (int(ref),))
    return db.one("SELECT * FROM contracts WHERE number=?", (ref,))


def get_invoice(ref):
    if isinstance(ref, int) or (isinstance(ref, str) and str(ref).isdigit()):
        return db.one("SELECT * FROM invoices WHERE id=?", (int(ref),))
    return db.one("SELECT * FROM invoices WHERE number=?", (ref,))


# ------------------------------------------------------------------ contract

CONTRACT_TEMPLATE = """# Service Agreement {number}

**Between:** {agency} ("Provider")
**And:** {client} ("Client")
**Date:** {date}
**Reference:** Quotation {quote_number}

## 1. Project
{project}

## 2. Scope of Work
{scope}

## 3. Timeline
{timeline} from receipt of the deposit and all required materials.

## 4. Investment & Payment
Total: **{price}**
{payment_schedule}

## 5. Revisions
{revisions} revision rounds are included. Additional rounds are billed at the Provider's standard hourly rate with the Client's prior approval.

## 6. Ownership
Full ownership of deliverables transfers to the Client upon receipt of final payment. The Provider may display the work in portfolios unless the Client objects in writing.

## 7. Confidentiality
Both parties keep non-public business information confidential during and after the engagement.

## 8. Cancellation
Either party may cancel with 7 days' written notice. Work completed to date is billed pro-rata; the deposit is non-refundable once work has begun.

## 9. Warranty & Maintenance
14 days of bug-fix warranty after launch. Ongoing updates and support are available under a separate Maintenance agreement.

## 10. Governing Law
[Jurisdiction to be confirmed — have this template reviewed by qualified legal counsel for the regions you operate in.]

**Provider signature:** ______________________
**Client signature:** ______________________
"""


def generate_contract(quotation_id: int, actor: str = "human") -> dict:
    q = get_quote(quotation_id)
    if not q:
        return {"ok": False, "error": "quote not found"}
    existing = db.one("SELECT * FROM contracts WHERE quotation_id=? AND status<>'CANCELLED'",
                      (quotation_id,))
    if existing:
        return {"ok": True, "id": existing["id"], "number": existing["number"], "already": True}
    lead = db.get_lead(q["lead_id"])
    price = q["final_price"] if q["final_price"] is not None else q["suggested"]
    scope = "\n".join(f"- {s}" for s in json.loads(q["scope_lines"] or "[]"))
    number = _next_number("C", "contracts")
    md = CONTRACT_TEMPLATE.format(
        number=number, agency=db.get_setting("agency_name", "The Provider"),
        client=lead["company"] or lead["contact_name"] or lead["email"],
        date=db.now()[:10], quote_number=q["number"], project=q["project_name"],
        scope=scope, timeline=q["timeline"], price=pricing.money(price),
        payment_schedule=q["payment_schedule"], revisions=q["revisions"])
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    path = DOCS_DIR / f"{number}.html"
    path.write_text(_doc_html(f"Service Agreement {number}", md), encoding="utf-8")
    (DOCS_DIR / f"{number}.md").write_text(md, encoding="utf-8")
    cid = db.execute(
        """INSERT INTO contracts(quotation_id, lead_id, number, doc_path, created_at, updated_at)
           VALUES (?,?,?,?,?,?)""",
        (quotation_id, lead["id"], number, str(path), db.now(), db.now()))
    db.log_event("CONTRACT_DRAFTED", "contract", number, f"for {q['number']}", actor=actor)
    return {"ok": True, "id": cid, "number": number}


def contract_send(cref, actor: str = "human") -> dict:
    c = get_contract(cref)
    if not c or c["status"] != "DRAFT":
        return {"ok": False, "error": f"contract is {c['status'] if c else 'missing'}, not DRAFT"}
    db.execute("UPDATE contracts SET status='SENT', sent_at=?, updated_at=? WHERE id=?",
               (db.now(), db.now(), c["id"]))
    db.log_event("CONTRACT_SENT", "contract", c["number"], actor=actor)
    return {"ok": True}


def contract_sign(cref, actor: str = "human") -> dict:
    """Client signed → quote CONTRACT_SIGNED → deposit invoice auto-drafted."""
    c = get_contract(cref)
    if not c or c["status"] not in ("DRAFT", "SENT"):
        return {"ok": False, "error": f"contract is {c['status'] if c else 'missing'}"}
    db.execute("UPDATE contracts SET status='SIGNED', signed_at=?, updated_at=? WHERE id=?",
               (db.now(), db.now(), c["id"]))
    db.log_event("CONTRACT_SIGNED", "contract", c["number"], actor=actor)
    q = get_quote(c["quotation_id"])
    r = _set_status(q, "CONTRACT_SIGNED", actor, f"contract {c['number']}")
    invoice = create_invoice(q["id"], kind="DEPOSIT", actor=actor) if r["ok"] else None
    return {"ok": True, "invoice": invoice}


# ------------------------------------------------------------------ invoice

def create_invoice(quotation_id: int, kind: str = "DEPOSIT", actor: str = "human") -> dict:
    q = get_quote(quotation_id)
    if not q:
        return {"ok": False, "error": "quote not found"}
    price = float(q["final_price"] if q["final_price"] is not None else q["suggested"])
    contract = db.one("SELECT * FROM contracts WHERE quotation_id=? ORDER BY id DESC LIMIT 1",
                      (quotation_id,))
    paid_so_far = db.one(
        """SELECT COALESCE(SUM(p.amount),0) AS s FROM payments p
           JOIN invoices i ON i.id=p.invoice_id WHERE i.quotation_id=?""", (quotation_id,))["s"]

    if kind == "DEPOSIT":
        amount = round(price / 2, 2)
    elif kind == "FINAL":
        amount = round(price - paid_so_far, 2)
    else:  # FULL
        amount = round(price, 2)
    if amount <= 0:
        return {"ok": False, "error": "nothing left to invoice"}

    lead = db.get_lead(q["lead_id"])
    number = _next_number("INV", "invoices")
    md = f"""# Invoice {number}

**From:** {db.get_setting('agency_name', 'Provider')}
**To:** {lead['company'] or lead['contact_name'] or lead['email']}
**Date:** {db.now()[:10]} · **Due:** within {7} days
**Project:** {q['project_name']} · **Reference:** {q['number']}

## Items
- {kind.title()} payment — {q['project_name']}: {pricing.money(amount)}

## Total due
**{pricing.money(amount)}**

Project total: {pricing.money(price)} · Already received: {pricing.money(paid_so_far)}
"""
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    path = DOCS_DIR / f"{number}.html"
    path.write_text(_doc_html(f"Invoice {number}", md), encoding="utf-8")
    (DOCS_DIR / f"{number}.md").write_text(md, encoding="utf-8")
    iid = db.execute(
        """INSERT INTO invoices(quotation_id, contract_id, lead_id, number, kind,
                                amount_total, amount_due, doc_path, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (quotation_id, contract["id"] if contract else None, lead["id"], number, kind,
         amount, amount, str(path), db.now(), db.now()))
    db.log_event("INVOICE_DRAFTED", "invoice", number,
                 f"{kind} {pricing.money(amount)} for {q['number']}", actor=actor)
    return {"ok": True, "id": iid, "number": number, "amount": amount}


def invoice_approve(iref, actor: str = "human") -> dict:
    inv = get_invoice(iref)
    if not inv or inv["status"] != "DRAFT":
        return {"ok": False, "error": f"invoice is {inv['status'] if inv else 'missing'}"}
    db.execute("UPDATE invoices SET status='APPROVED', approved_at=?, updated_at=? WHERE id=?",
               (db.now(), db.now(), inv["id"]))
    q = get_quote(inv["quotation_id"])
    _set_status(q, "INVOICE_PENDING", actor, f"invoice {inv['number']} approved")
    db.log_event("INVOICE_APPROVED", "invoice", inv["number"], actor=actor)
    return {"ok": True}


def invoice_send(iref, actor: str = "human") -> dict:
    inv = get_invoice(iref)
    if not inv or inv["status"] != "APPROVED":
        return {"ok": False, "error": "invoice must be APPROVED before sending"}
    db.execute("UPDATE invoices SET status='SENT', sent_at=?, updated_at=? WHERE id=?",
               (db.now(), db.now(), inv["id"]))
    q = get_quote(inv["quotation_id"])
    _set_status(q, "INVOICE_SENT", actor, f"invoice {inv['number']} sent")
    db.log_event("INVOICE_SENT", "invoice", inv["number"], actor=actor)
    return {"ok": True}


def invoice_expect_payment(iref, actor: str = "human") -> dict:
    inv = get_invoice(iref)
    if not inv or inv["status"] != "SENT":
        return {"ok": False, "error": "invoice is not SENT"}
    q = get_quote(inv["quotation_id"])
    return _set_status(q, "PAYMENT_PENDING", actor, f"awaiting {inv['number']}")


def record_payment(iref, amount: float | None = None, method: str = "",
                   note: str = "", actor: str = "human") -> dict:
    """Payment received → invoice PAID → quote PAID → project auto-created."""
    inv = get_invoice(iref)
    if not inv or inv["status"] not in ("SENT", "APPROVED"):
        return {"ok": False, "error": f"invoice is {inv['status'] if inv else 'missing'}"}
    amount = float(amount) if amount is not None else inv["amount_due"]
    db.execute("INSERT INTO payments(invoice_id, amount, method, note, received_at) "
               "VALUES (?,?,?,?,?)", (inv["id"], amount, method, note, db.now()))
    remaining = round(inv["amount_due"] - amount, 2)
    now = db.now()
    if remaining <= 0.005:
        db.execute("UPDATE invoices SET status='PAID', amount_due=0, paid_at=?, updated_at=? "
                   "WHERE id=?", (now, now, inv["id"]))
    else:
        db.execute("UPDATE invoices SET amount_due=?, updated_at=? WHERE id=?",
                   (remaining, now, inv["id"]))
        db.log_event("PAYMENT_PARTIAL", "invoice", inv["number"],
                     f"{pricing.money(amount)} received, {pricing.money(remaining)} due",
                     actor=actor)
        return {"ok": True, "partial": True, "remaining": remaining}

    q = get_quote(inv["quotation_id"])
    r = _set_status(q, "PAID", actor, f"invoice {inv['number']} paid")
    project = None
    if r["ok"]:
        project = _create_project(q, actor)
    db.log_event("PAYMENT_RECEIVED", "invoice", inv["number"],
                 f"{pricing.money(amount)} ({method or 'method n/a'})", actor=actor)
    return {"ok": True, "project": project}


def _create_project(q, actor: str) -> dict:
    from . import onboarding

    existing = db.one("SELECT id FROM projects WHERE quotation_id=?", (q["id"],))
    if not existing:
        pid = db.execute(
            "INSERT INTO projects(quotation_id, lead_id, name, created_at, updated_at) "
            "VALUES (?,?,?,?,?)",
            (q["id"], q["lead_id"], q["project_name"], db.now(), db.now()))
        onboarding.seed_checklist(pid, actor=actor)
        onboarding.write_packet(pid)
    db.execute("UPDATE leads SET status='CLIENT', updated_at=? WHERE id=? AND status<>'CLIENT'",
               (db.now(), q["lead_id"]))
    _set_status(get_quote(q["id"]), "PROJECT_READY", actor,
                "deposit paid — project auto-created")
    db.log_event("PROJECT_CREATED", "project", q["number"], q["project_name"], actor=actor)
    return {"ok": True, "name": q["project_name"]}


PROJECT_STATUSES = ("READY", "ACTIVE", "DONE", "ON_HOLD")


def set_project_status(project_id: int, status: str, force: bool = False,
                       actor: str = "human") -> dict:
    """Single gate for project transitions (Phase 5): READY→ACTIVE requires
    onboarding completion unless a human explicitly overrides (logged)."""
    from . import onboarding

    project = db.one("SELECT * FROM projects WHERE id=?", (project_id,))
    if not project:
        return {"ok": False, "error": f"project {project_id} not found"}
    if status not in PROJECT_STATUSES:
        return {"ok": False, "error": f"unknown status '{status}'"}
    if status == "ACTIVE":
        ok, reasons = onboarding.can_start(project_id)
        if not ok and not force:
            return {"ok": False, "error": "; ".join(reasons),
                    "blocked_by_onboarding": True}
        if not ok:
            db.log_event("ONBOARDING_OVERRIDE", "project", project_id,
                         "project started before onboarding completed", actor=actor)
    db.execute("UPDATE projects SET status=?, updated_at=? WHERE id=?",
               (status, db.now(), project_id))
    db.log_event(f"PROJECT_{status}", "project", project_id, actor=actor)
    if status == "DONE" and not db.one(
            "SELECT id FROM care_plans WHERE project_id=? AND status<>'CANCELLED'",
            (project_id,)):
        db.log_event("CARE_PLAN_SUGGESTED", "project", project_id,
                     "project finished — consider offering a monthly care plan",
                     actor="system")
    return {"ok": True}