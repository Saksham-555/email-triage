import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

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
    claimed_at TEXT,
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
    monday_item_id TEXT,
    monday_synced_at TEXT,
    alerted_at TEXT,
    sent_at TEXT,
    sent_synced_at TEXT,
    created_at TEXT NOT NULL
)
"""
EVENTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS webhook_events (
    trigger_uuid TEXT PRIMARY KEY,
    item_id TEXT,
    user_id TEXT,
    created_at TEXT NOT NULL
)
"""
# One row per sent reply; UNIQUE ticket_id is a second guard against a double send.
OUTBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL UNIQUE,
    to_email TEXT NOT NULL,
    subject TEXT NOT NULL,
    in_reply_to TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    delivery_unknown_at TEXT
)
"""
# The Gmail poller's checkpoint (Part 7). The app itself never reads it.
POLL_SCHEMA = """
CREATE TABLE IF NOT EXISTS poll_state (
    mailbox TEXT PRIMARY KEY,
    uidvalidity INTEGER NOT NULL,
    last_uid INTEGER NOT NULL,
    updated_at TEXT NOT NULL
)
"""

# A claimed row is "processing" until its outcome is saved. If the process dies mid-call, the row
# shows in /failed and can be retried once its claim is older than LEASE_SECONDS.
LEASE_SECONDS = 120
PENDING_ERROR = "triage did not complete"
# Columns added after Part 2's first schema.
ADDED_COLUMNS = ("claimed_at", "monday_item_id", "monday_synced_at", "alerted_at", "sent_at", "sent_synced_at")
OUTBOX_ADDED_COLUMNS = ("delivery_unknown_at",)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _lease_cutoff() -> str:
    # ISO strings in UTC compare correctly as text.
    return (datetime.now(timezone.utc) - timedelta(seconds=LEASE_SECONDS)).isoformat()


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: str) -> None:
    with closing(_connect(db_path)) as conn, conn:
        conn.execute(SCHEMA)
        conn.execute(EVENTS_SCHEMA)
        conn.execute(OUTBOX_SCHEMA)
        conn.execute(POLL_SCHEMA)
        # A database made by an earlier part lacks later columns; add them and keep the rows.
        _add_columns(conn, "emails", ADDED_COLUMNS)
        _add_columns(conn, "outbox", OUTBOX_ADDED_COLUMNS)


def _add_columns(conn: sqlite3.Connection, table: str, names: tuple[str, ...]) -> None:
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    for name in names:
        if name not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} TEXT")  # names are constants in this file


def claim(db_path: str, email: InboundEmail, model_profile: str) -> int | None:
    """Insert the email before any LLM call. Returns the new id, or None if message_id already exists."""
    received = email.received_at.isoformat() if email.received_at else None
    now = _now()
    try:
        with closing(_connect(db_path)) as conn, conn:
            cur = conn.execute(
                "INSERT INTO emails (message_id, from_email, from_name, subject, body, thread_id, received_at,"
                " status, claimed_at, error, review_status, model_profile, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'processing', ?, ?, 'Needs human', ?, ?)",
                (email.message_id, email.from_email, email.from_name, email.subject, email.body,
                 email.thread_id, received, now, PENDING_ERROR, model_profile, now))
            return cur.lastrowid
    except sqlite3.IntegrityError:
        return None


def claim_retry(db_path: str, ticket_id: int) -> bool:
    """Claim a failed or stuck row for retry in one UPDATE, so only one caller can win."""
    with closing(_connect(db_path)) as conn, conn:
        cur = conn.execute(
            "UPDATE emails SET status = 'processing', claimed_at = ? WHERE id = ?"
            " AND (status = 'failed' OR (status = 'processing' AND claimed_at < ?))",
            (_now(), ticket_id, _lease_cutoff()))
        return cur.rowcount == 1


def save_outcome(db_path: str, ticket_id: int, outcome: TriageOutcome, review_status: str,
                 flags: list[str], model_profile: str) -> None:
    triage_json = outcome.triage.model_dump_json() if outcome.triage else None
    with closing(_connect(db_path)) as conn, conn:
        conn.execute(
            # Usage columns accumulate so a retry adds to, not hides, the earlier spend.
            # monday_synced_at is cleared: the board does not show this new outcome until it is pushed.
            "UPDATE emails SET status = ?, attempts = attempts + ?, triage_json = ?, review_status = ?,"
            " flags_json = ?, error = ?, tokens_in = tokens_in + ?, tokens_out = tokens_out + ?,"
            " cost_usd = cost_usd + ?, latency_ms = latency_ms + ?, model_profile = ?,"
            " monday_synced_at = NULL WHERE id = ?",
            (outcome.status, outcome.attempts, triage_json, review_status, json.dumps(flags), outcome.error,
             outcome.tokens_in, outcome.tokens_out, outcome.cost_usd, outcome.latency_ms, model_profile,
             ticket_id))


def set_monday_item_id(db_path: str, ticket_id: int, item_id: str) -> None:
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("UPDATE emails SET monday_item_id = ? WHERE id = ?", (item_id, ticket_id))


def claim_alert(db_path: str, ticket_id: int) -> bool:
    """Claim the ticket's one alert in one UPDATE, so a retry or a concurrent call cannot alert again."""
    with closing(_connect(db_path)) as conn, conn:
        cur = conn.execute("UPDATE emails SET alerted_at = ? WHERE id = ? AND alerted_at IS NULL",
                           (_now(), ticket_id))
        return cur.rowcount == 1


def set_monday_synced(db_path: str, ticket_id: int) -> None:
    """Call only after the item's columns and its Update are both written."""
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("UPDATE emails SET monday_synced_at = ? WHERE id = ?", (_now(), ticket_id))


def record_webhook_event(db_path: str, trigger_uuid: str, item_id: str | None, user_id: str | None) -> bool:
    """False if this triggerUuid was seen before (Monday retries for 30 minutes)."""
    try:
        with closing(_connect(db_path)) as conn, conn:
            conn.execute("INSERT INTO webhook_events (trigger_uuid, item_id, user_id, created_at) VALUES (?, ?, ?, ?)",
                         (trigger_uuid, item_id, user_id, _now()))
            return True
    except sqlite3.IntegrityError:
        return False


def claim_send(db_path: str, ticket_id: int) -> bool:
    """Claim the ticket's one send in one UPDATE, so two approvals cannot both send."""
    with closing(_connect(db_path)) as conn, conn:
        cur = conn.execute("UPDATE emails SET sent_at = ? WHERE id = ? AND sent_at IS NULL", (_now(), ticket_id))
        return cur.rowcount == 1


def release_send(db_path: str, ticket_id: int) -> None:
    """Call only when the send itself failed, so the ticket can be approved again."""
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("UPDATE emails SET sent_at = NULL WHERE id = ?", (ticket_id,))


def set_sent_synced(db_path: str, ticket_id: int) -> None:
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("UPDATE emails SET sent_synced_at = ? WHERE id = ?", (_now(), ticket_id))


def add_outbox(db_path: str, ticket_id: int, to_email: str, subject: str, in_reply_to: str, body: str) -> None:
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("INSERT INTO outbox (ticket_id, to_email, subject, in_reply_to, body, created_at)"
                     " VALUES (?, ?, ?, ?, ?, ?)", (ticket_id, to_email, subject, in_reply_to, body, _now()))


def delete_outbox(db_path: str, ticket_id: int) -> None:
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("DELETE FROM outbox WHERE ticket_id = ?", (ticket_id,))


def mark_delivery_unknown(db_path: str, ticket_id: int) -> None:
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("UPDATE outbox SET delivery_unknown_at = ? WHERE ticket_id = ?", (_now(), ticket_id))


def get_outbox(db_path: str, ticket_id: int) -> dict | None:
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT * FROM outbox WHERE ticket_id = ?", (ticket_id,)).fetchone()
    return dict(row) if row else None


def get_poll_state(db_path: str, mailbox: str) -> dict | None:
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT * FROM poll_state WHERE mailbox = ?", (mailbox,)).fetchone()
    return dict(row) if row else None


def set_poll_state(db_path: str, mailbox: str, uidvalidity: int, last_uid: int) -> None:
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("INSERT INTO poll_state (mailbox, uidvalidity, last_uid, updated_at) VALUES (?, ?, ?, ?)"
                     " ON CONFLICT(mailbox) DO UPDATE SET uidvalidity = excluded.uidvalidity,"
                     " last_uid = excluded.last_uid, updated_at = excluded.updated_at",
                     (mailbox, uidvalidity, last_uid, _now()))


def get_by_item_id(db_path: str, item_id: str) -> dict | None:
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT * FROM emails WHERE monday_item_id = ?", (item_id,)).fetchone()
    return _to_dict(row) if row else None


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
        rows = conn.execute(
            "SELECT * FROM emails WHERE status = 'failed' OR (status = 'processing' AND claimed_at < ?)"
            " ORDER BY id", (_lease_cutoff(),)).fetchall()
    return [_to_dict(r) for r in rows]


def _to_dict(row: sqlite3.Row) -> dict:
    record = dict(row)
    record["triage"] = json.loads(record.pop("triage_json")) if record["triage_json"] else None
    record["flags"] = json.loads(record.pop("flags_json"))
    return record
