"""SQLite storage layer — the system's memory.

Everything the automation knows lives here: leads, campaigns, audits,
messages, the global suppression list and an append-only event log.
"""

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DATA_DIR = Path(os.environ.get("SALESOS_DATA", "data"))
DB_PATH = Path(os.environ.get("SALESOS_DB", str(DATA_DIR / "salesos.db")))

LEAD_STATUSES = (
    "PROSPECT", "CONTACTED", "REPLIED", "CALL_BOOKED", "NEGOTIATING",
    "CLIENT", "COMPLETED", "LOST", "DO_NOT_CONTACT",
)
MESSAGE_STATUSES = ("DRAFT", "APPROVED", "SENT", "CANCELED", "FAILED")
CAMPAIGN_STATUSES = ("ACTIVE", "PAUSED", "STOPPED")

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS leads (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    email            TEXT NOT NULL UNIQUE,
    contact_name     TEXT DEFAULT '',
    company          TEXT DEFAULT '',
    website          TEXT DEFAULT '',
    phone            TEXT DEFAULT '',
    source           TEXT DEFAULT 'manual',
    country          TEXT DEFAULT '',
    industry         TEXT DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'PROSPECT',
    campaign_id      INTEGER REFERENCES campaigns(id),
    score            INTEGER DEFAULT 0,
    score_breakdown  TEXT DEFAULT '',
    opportunity      TEXT DEFAULT '',
    service_fit      TEXT DEFAULT '',
    notes            TEXT DEFAULT '',
    follow_up_count  INTEGER DEFAULT 0,
    opted_out        INTEGER DEFAULT 0,
    last_contacted_at TEXT,
    next_follow_up_at TEXT,
    audit_id         INTEGER,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status);

CREATE TABLE IF NOT EXISTS campaigns (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    description TEXT DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'ACTIVE',
    daily_cap   INTEGER NOT NULL DEFAULT 25,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mailboxes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    email      TEXT NOT NULL UNIQUE,
    provider   TEXT DEFAULT '',
    backend    TEXT DEFAULT 'outbox',     -- outbox|smtp|playwright_draft|playwright_send
    enabled    INTEGER DEFAULT 1,          -- explicitly enabled before ANY use
    daily_cap  INTEGER NOT NULL DEFAULT 20,
    status     TEXT NOT NULL DEFAULT 'ACTIVE',
    last_error TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audits (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id     INTEGER NOT NULL REFERENCES leads(id),
    url         TEXT NOT NULL,
    source      TEXT DEFAULT 'live',          -- live | offline-estimate | demo
    http_status INTEGER DEFAULT 0,
    load_ms     INTEGER DEFAULT 0,
    page_bytes  INTEGER DEFAULT 0,
    signals     TEXT DEFAULT '{}',
    scores      TEXT DEFAULT '{}',
    overall     INTEGER DEFAULT 0,
    issues      TEXT DEFAULT '[]',
    report_path TEXT DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audits_lead ON audits(lead_id);

CREATE TABLE IF NOT EXISTS messages (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id      INTEGER NOT NULL REFERENCES leads(id),
    campaign_id  INTEGER NOT NULL REFERENCES campaigns(id),
    kind         TEXT NOT NULL DEFAULT 'INITIAL',   -- INITIAL | FOLLOW_UP_1..n | MANUAL
    subject      TEXT DEFAULT '',
    body         TEXT DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'DRAFT',
    provider     TEXT DEFAULT '',
    mail_from    TEXT DEFAULT '',
    channel      TEXT DEFAULT 'email',
    scheduled_for TEXT,
    sent_at      TEXT,
    approved_at  TEXT,
    draft_path   TEXT DEFAULT '',
    error        TEXT DEFAULT '',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_status ON messages(status);
CREATE INDEX IF NOT EXISTS idx_messages_lead ON messages(lead_id);

-- Duplicate-send guard: at most one live message of a given kind
-- per lead per campaign. CANCELED rows are ignored so re-drafting works.
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_live
    ON messages(lead_id, campaign_id, kind)
    WHERE status IN ('DRAFT', 'APPROVED', 'SENT');

CREATE TABLE IF NOT EXISTS suppression (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    email      TEXT NOT NULL UNIQUE,
    reason     TEXT DEFAULT 'manual',
    source     TEXT DEFAULT 'manual',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT NOT NULL,
    actor     TEXT DEFAULT 'system',
    action    TEXT,
    entity    TEXT DEFAULT '',
    entity_id TEXT DEFAULT '',
    detail    TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);

-- ═══════════════ SALES ENGINE (Phase 4-4.7) ═══════════════

CREATE TABLE IF NOT EXISTS services (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT NOT NULL UNIQUE,
    base_price          REAL NOT NULL,
    min_price           REAL NOT NULL,
    max_price           REAL NOT NULL,
    unit                TEXT DEFAULT 'project',
    default_complexity  TEXT DEFAULT 'LOW',
    est_hours           REAL DEFAULT 10,
    active              INTEGER DEFAULT 1,
    created_at          TEXT NOT NULL
);

-- Pricing as configuration, not code: one row per (service, factor).
-- multiplier rows: complexity_low/medium/high, urgency_rush,
-- scope_page_step, scope_section_step, scope_cap.
CREATE TABLE IF NOT EXISTS pricing_rules (
    service_id  INTEGER NOT NULL REFERENCES services(id),
    factor      TEXT NOT NULL,
    multiplier  REAL NOT NULL DEFAULT 1.0,
    add_on      REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (service_id, factor)
);

CREATE TABLE IF NOT EXISTS quotations (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    number            TEXT UNIQUE,
    lead_id           INTEGER NOT NULL REFERENCES leads(id),
    service_id        INTEGER NOT NULL REFERENCES services(id),
    project_name      TEXT DEFAULT '',
    scope_answers     TEXT DEFAULT '{}',
    scope_lines       TEXT DEFAULT '[]',
    complexity        TEXT DEFAULT 'LOW',
    complexity_points INTEGER DEFAULT 0,
    base_price        REAL DEFAULT 0,
    scope_mult        REAL DEFAULT 1,
    complexity_mult   REAL DEFAULT 1,
    urgency_mult      REAL DEFAULT 1,
    add_ons           REAL DEFAULT 0,
    suggested         REAL DEFAULT 0,
    final_price       REAL,
    min_allowed       REAL DEFAULT 0,
    max_allowed       REAL DEFAULT 0,
    est_hours         REAL DEFAULT 0,
    timeline          TEXT DEFAULT '7-10 business days',
    revisions         INTEGER DEFAULT 2,
    validity_days     INTEGER DEFAULT 14,
    payment_schedule  TEXT DEFAULT '50% upfront, 50% before launch',
    exclusions        TEXT DEFAULT 'Hosting, domain, third-party app subscriptions and content writing are not included.',
    terms             TEXT DEFAULT '',
    status            TEXT NOT NULL DEFAULT 'QUOTATION_DRAFT',
    doc_path          TEXT DEFAULT '',
    approved_at       TEXT, sent_at TEXT, viewed_at TEXT, accepted_at TEXT, closed_at TEXT,
    notes             TEXT DEFAULT '',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_quotes_status ON quotations(status);

CREATE TABLE IF NOT EXISTS contracts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    quotation_id INTEGER NOT NULL REFERENCES quotations(id),
    lead_id      INTEGER NOT NULL REFERENCES leads(id),
    number       TEXT UNIQUE,
    status       TEXT NOT NULL DEFAULT 'DRAFT',   -- DRAFT|SENT|SIGNED|CANCELLED
    doc_path     TEXT DEFAULT '',
    sent_at      TEXT, signed_at TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invoices (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    quotation_id INTEGER NOT NULL REFERENCES quotations(id),
    contract_id  INTEGER REFERENCES contracts(id),
    lead_id      INTEGER NOT NULL REFERENCES leads(id),
    number       TEXT UNIQUE,
    kind         TEXT NOT NULL DEFAULT 'DEPOSIT',  -- DEPOSIT|FINAL|FULL
    amount_total REAL NOT NULL,
    amount_due   REAL NOT NULL,
    status       TEXT NOT NULL DEFAULT 'DRAFT',    -- DRAFT|APPROVED|SENT|PAID|VOID
    doc_path     TEXT DEFAULT '',
    due_days     INTEGER DEFAULT 7,
    approved_at  TEXT, sent_at TEXT, paid_at TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id  INTEGER NOT NULL REFERENCES invoices(id),
    amount      REAL NOT NULL,
    method      TEXT DEFAULT '',
    note        TEXT DEFAULT '',
    received_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    quotation_id INTEGER NOT NULL REFERENCES quotations(id),
    lead_id      INTEGER NOT NULL REFERENCES leads(id),
    name         TEXT DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'READY',    -- READY|ACTIVE|DONE|ON_HOLD
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

-- Company-wide opt-out: "don't contact our company again"
CREATE TABLE IF NOT EXISTS domain_suppression (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    domain     TEXT NOT NULL UNIQUE,
    reason     TEXT DEFAULT 'company opt-out',
    source     TEXT DEFAULT 'manual',
    created_at TEXT NOT NULL
);

-- Sprint 7: failed sends become retry jobs with exponential backoff
CREATE TABLE IF NOT EXISTS sender_jobs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id      INTEGER NOT NULL REFERENCES messages(id),
    mailbox         TEXT DEFAULT '',
    backend         TEXT NOT NULL DEFAULT 'outbox',
    status          TEXT NOT NULL DEFAULT 'PENDING',   -- PENDING|DONE|DEAD
    attempts        INTEGER DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 3,
    next_attempt_at TEXT NOT NULL,
    last_error      TEXT DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sender_jobs_due ON sender_jobs(status, next_attempt_at);

-- Phase 5: client onboarding checklist (auto-seeded when a project is created)
CREATE TABLE IF NOT EXISTS onboarding_items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id   INTEGER NOT NULL REFERENCES projects(id),
    key          TEXT NOT NULL,                -- kickoff_call|questionnaire|access|assets|scope_signoff
    label        TEXT NOT NULL,
    required     INTEGER NOT NULL DEFAULT 1,   -- required items gate project start
    status       TEXT NOT NULL DEFAULT 'PENDING',  -- PENDING|DONE|NA
    note         TEXT DEFAULT '',
    completed_at TEXT,
    updated_at   TEXT NOT NULL,
    UNIQUE(project_id, key)
);
CREATE INDEX IF NOT EXISTS idx_onboarding_project ON onboarding_items(project_id, status);

-- Phase 6: retention — monthly care plans for completed projects
CREATE TABLE IF NOT EXISTS care_plans (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id     INTEGER NOT NULL REFERENCES projects(id),
    lead_id        INTEGER NOT NULL REFERENCES leads(id),
    tier           TEXT NOT NULL DEFAULT 'light',     -- key into settings.care_plan_tiers
    name           TEXT DEFAULT '',
    monthly_price  REAL NOT NULL DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'DRAFT',     -- DRAFT|ACTIVE|PAUSED|CANCELLED
    doc_path       TEXT DEFAULT '',
    next_review_at TEXT,                              -- monthly check-in cadence
    started_at     TEXT,
    ended_at       TEXT,
    note           TEXT DEFAULT '',
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_care_plans_due ON care_plans(status, next_review_at);
"""

DEFAULT_SETTINGS = {
    "global_pause": "0",
    "default_daily_cap": "25",
    "follow_up_delay_days": "3",
    "max_follow_ups": "2",
    "sender_mode": "outbox",          # outbox | smtp
    "max_retry_attempts": "3",
    "copy_mode": "template",          # template | openai | handoff
    "from_name": "Your Name",
    "from_email": "",
    "agency_name": "Your Agency",
    "agency_site": "",
    "booking_link": "",
    # Phase 6: care-plan catalog as data — edit monthly prices without code
    "care_plan_tiers": ("{\"light\": {\"label\": \"Care Light\", \"monthly\": 150, "
                        "\"includes\": \"bug-fix warranty extension, uptime & security checks\"}, "
                        "\"pro\": {\"label\": \"Care Pro\", \"monthly\": 400, "
                        "\"includes\": \"Light + 2h content updates/mo + monthly performance report\"}, "
                        "\"full\": {\"label\": \"Care Full\", \"monthly\": 800, "
                        "\"includes\": \"Pro + priority fixes + 5h dev/mo\"}}"),
}


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_PATH), timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con


def init_db() -> None:
    con = connect()
    with con:
        con.executescript(SCHEMA)
        for k, v in DEFAULT_SETTINGS.items():
            con.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
        _migrate(con)
    con.close()


def _migrate(con) -> None:
    """Idempotent column additions for DBs created before the sales engine."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(mailboxes)")}
    if "backend" not in cols:
        con.execute("ALTER TABLE mailboxes ADD COLUMN backend TEXT DEFAULT 'outbox'")
    if "enabled" not in cols:
        con.execute("ALTER TABLE mailboxes ADD COLUMN enabled INTEGER DEFAULT 1")
    if "last_error" not in cols:
        con.execute("ALTER TABLE mailboxes ADD COLUMN last_error TEXT DEFAULT ''")


def query(sql: str, args=()) -> list[sqlite3.Row]:
    con = connect()
    rows = con.execute(sql, args).fetchall()
    con.close()
    return rows


def one(sql: str, args=()) -> sqlite3.Row | None:
    con = connect()
    row = con.execute(sql, args).fetchone()
    con.close()
    return row


def execute(sql: str, args=()) -> int:
    con = connect()
    with con:
        cur = con.execute(sql, args)
        last_id = cur.lastrowid
    con.close()
    return last_id


def log_event(action: str, entity: str = "", entity_id="", detail: str = "", actor: str = "system") -> None:
    execute(
        "INSERT INTO events(ts, actor, action, entity, entity_id, detail) VALUES (?,?,?,?,?,?)",
        (now(), actor, action, entity, str(entity_id), detail),
    )


def get_setting(key: str, default: str = "") -> str:
    row = one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    execute("INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def get_lead_by_email(email: str):
    return one("SELECT * FROM leads WHERE email=?", (email.strip().lower(),))


def get_lead(lead_id: int):
    return one("SELECT * FROM leads WHERE id=?", (lead_id,))


def get_campaign(ref) -> sqlite3.Row | None:
    """Look up a campaign by id (int) or name (str)."""
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        return one("SELECT * FROM campaigns WHERE id=?", (int(ref),))
    return one("SELECT * FROM campaigns WHERE name=?", (ref,))


def touch(lead_id: int) -> None:
    execute("UPDATE leads SET updated_at=? WHERE id=?", (now(), lead_id))


def dict_rows(rows) -> list[dict]:
    return [dict(r) for r in rows]