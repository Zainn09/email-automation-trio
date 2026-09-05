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
    daily_cap  INTEGER NOT NULL DEFAULT 20,
    status     TEXT NOT NULL DEFAULT 'ACTIVE',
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
"""

DEFAULT_SETTINGS = {
    "global_pause": "0",
    "default_daily_cap": "25",
    "follow_up_delay_days": "3",
    "max_follow_ups": "2",
    "sender_mode": "outbox",          # outbox | smtp
    "copy_mode": "template",          # template | openai | handoff
    "from_name": "Your Name",
    "from_email": "",
    "agency_name": "Your Agency",
    "agency_site": "",
    "booking_link": "",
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
    con.close()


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
