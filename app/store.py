import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from app.schema import InboundEmail
from app.triage import TriageOutcome

SCHEMA = """
CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL UNIQUE,
    from_email TEXT NOT NULL,
    from_name TEXT,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    thread_id TEXT,
    received_at TEXT,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    triage_json TEXT,
    review_status TEXT,
    flags_json TEXT NOT NULL DEFAULT '[]',
    error TEXT,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    model_profile TEXT,
    created_at TEXT NOT NULL
)
"""

# A claimed row starts as failed, so a crash during the LLM call leaves it in /failed for retry.
PENDING_ERROR = "triage did not complete"


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: str) -> None:
    with closing(_connect(db_path)) as conn, conn:
        conn.execute(SCHEMA)


def claim(db_path: str, email: InboundEmail, model_profile: str) -> int | None:
    """Insert the email before any LLM call. Returns the new id, or None if message_id already exists."""
    received = email.received_at.isoformat() if email.received_at else None
    try:
        with closing(_connect(db_path)) as conn, conn:
            cur = conn.execute(
                "INSERT INTO emails (message_id, from_email, from_name, subject, body, thread_id, received_at,"
                " status, error, review_status, model_profile, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'failed', ?, 'Needs human', ?, ?)",
                (email.message_id, email.from_email, email.from_name, email.subject, email.body,
                 email.thread_id, received, PENDING_ERROR, model_profile,
                 datetime.now(timezone.utc).isoformat()))
            return cur.lastrowid
    except sqlite3.IntegrityError:
        return None


def save_outcome(db_path: str, ticket_id: int, outcome: TriageOutcome, review_status: str,
                 flags: list[str], model_profile: str) -> None:
    triage_json = outcome.triage.model_dump_json() if outcome.triage else None
    with closing(_connect(db_path)) as conn, conn:
        conn.execute(
            # Usage columns accumulate so a retry adds to, not hides, the earlier spend.
            "UPDATE emails SET status = ?, attempts = attempts + ?, triage_json = ?, review_status = ?,"
            " flags_json = ?, error = ?, tokens_in = tokens_in + ?, tokens_out = tokens_out + ?,"
            " cost_usd = cost_usd + ?, latency_ms = latency_ms + ?, model_profile = ? WHERE id = ?",
            (outcome.status, outcome.attempts, triage_json, review_status, json.dumps(flags), outcome.error,
             outcome.tokens_in, outcome.tokens_out, outcome.cost_usd, outcome.latency_ms, model_profile,
             ticket_id))


def get(db_path: str, ticket_id: int) -> dict | None:
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT * FROM emails WHERE id = ?", (ticket_id,)).fetchone()
    return _to_dict(row) if row else None


def get_by_message_id(db_path: str, message_id: str) -> dict | None:
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT * FROM emails WHERE message_id = ?", (message_id,)).fetchone()
    return _to_dict(row) if row else None


def list_failed(db_path: str) -> list[dict]:
    with closing(_connect(db_path)) as conn:
        rows = conn.execute("SELECT * FROM emails WHERE status = 'failed' ORDER BY id").fetchall()
    return [_to_dict(r) for r in rows]


def _to_dict(row: sqlite3.Row) -> dict:
    record = dict(row)
    record["triage"] = json.loads(record.pop("triage_json")) if record["triage_json"] else None
    record["flags"] = json.loads(record.pop("flags_json"))
    return record
