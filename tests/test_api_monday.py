"""Part 4 through the API: Monday push, /sync and the urgent alert."""
import json
import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import config, monday, store
from app.config import ConfigError
from app.llm import LLMError
from app.main import app
from app.schema import InboundEmail
from tests.conftest import SLACK_URL, ok_result

EMAIL = {"message_id": "<abc@example.com>", "from_email": "client@example.com", "from_name": "Dana",
         "subject": "Invoice", "body": "Why does the invoice show 120 leads?"}


def use_slack(monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", SLACK_URL)
    config.get_settings.cache_clear()


def test_triaged_post_creates_item_and_update(client, fake_llm, fake_monday):
    fake_llm.script = [ok_result()]
    data = client.post("/emails/inbound", json=EMAIL).json()
    assert data["monday_item_id"] == "501"
    assert client.get(f"/emails/{data['ticket_id']}").json()["monday_item_id"] == "501"
    assert [r["query"] for r in fake_monday.requests] == [monday.CREATE_ITEM, monday.CREATE_UPDATE]
    create = fake_monday.requests[0]
    assert create["headers"]["Idempotency-Key"] == f"create:{EMAIL['message_id']}"
    assert create["variables"]["name"] == "Invoice"
    assert json.loads(create["variables"]["values"])["col_status"] == {"index": 0}  # Needs review


def test_failed_triage_still_creates_item(client, fake_llm, fake_monday):
    fake_llm.script = [LLMError("APITimeoutError")]
    data = client.post("/emails/inbound", json=EMAIL).json()
    assert (data["status"], data["monday_item_id"]) == ("failed", "501")
    values = json.loads(fake_monday.ops("create_item")[0]["variables"]["values"])
    assert values["col_status"] == {"index": 6}  # Needs human
    assert values["col_error"] == "LLM call failed: APITimeoutError"


def test_duplicate_post_creates_no_second_item(client, fake_llm, fake_monday):
    fake_llm.script = [ok_result()]
    first = client.post("/emails/inbound", json=EMAIL).json()
    second = client.post("/emails/inbound", json=EMAIL).json()
    assert second["status"] == "duplicate"
    assert second["monday_item_id"] == first["monday_item_id"] == "501"
    assert len(fake_monday.ops("create_item")) == 1
    assert len(fake_monday.requests) == 2  # the create and its Update only


def test_monday_down_keeps_email_saved_then_sync_pushes_it(client, fake_llm, fake_monday, caplog):
    fake_monday.down = True
    fake_llm.script = [ok_result()]
    resp = client.post("/emails/inbound", json=EMAIL)
    assert resp.status_code == 200
    data = resp.json()
    assert (data["status"], data["monday_item_id"]) == ("triaged", None)
    stored = client.get(f"/emails/{data['ticket_id']}").json()
    assert (stored["status"], stored["monday_item_id"]) == ("triaged", None)
    assert "monday push failed: ConnectError" in caplog.text

    assert client.post(f"/emails/{data['ticket_id']}/sync").status_code == 502  # still down
    assert client.get(f"/emails/{data['ticket_id']}").json()["monday_item_id"] is None

    fake_monday.down = False
    fake_monday.requests.clear()
    synced = client.post(f"/emails/{data['ticket_id']}/sync")
    assert (synced.status_code, synced.json()["monday_item_id"]) == (200, "501")
    assert client.get(f"/emails/{data['ticket_id']}").json()["monday_item_id"] == "501"
    assert len(fake_monday.ops("create_item")) == 1

    again = client.post(f"/emails/{data['ticket_id']}/sync")
    assert (again.status_code, again.json()["monday_item_id"]) == (200, "501")
    assert len(fake_monday.requests) == 2  # second sync made no Monday call


def test_sync_unknown_ticket_is_404(client):
    assert client.post("/emails/999/sync").status_code == 404


def test_sync_processing_ticket_is_409(client, fake_monday):
    email = InboundEmail.model_validate(EMAIL)
    ticket_id = store.claim(config.get_settings().db_path, email, "groq")
    assert client.post(f"/emails/{ticket_id}/sync").status_code == 409
    assert fake_monday.requests == []


def test_sync_sends_no_alert(client, fake_llm, fake_monday, fake_slack, monkeypatch):
    use_slack(monkeypatch)
    fake_monday.down = True
    fake_llm.script = [ok_result(urgency="urgent")]
    ticket_id = client.post("/emails/inbound", json=EMAIL).json()["ticket_id"]
    assert len(fake_slack.posts) == 1
    fake_monday.down = False
    client.post(f"/emails/{ticket_id}/sync")
    assert len(fake_slack.posts) == 1


def test_retry_updates_existing_item_without_overwriting_typed_draft(client, fake_llm, fake_monday):
    fake_llm.script = [LLMError("APITimeoutError"), ok_result()]
    ticket_id = client.post("/emails/inbound", json=EMAIL).json()["ticket_id"]
    fake_monday.draft_text = "Draft a human typed"
    data = client.post(f"/failed/{ticket_id}/retry").json()
    assert (data["status"], data["monday_item_id"]) == ("triaged", "501")
    assert len(fake_monday.ops("create_item")) == 1
    change = fake_monday.ops("change_multiple_column_values")[0]["variables"]
    values = json.loads(change["values"])
    assert change["item"] == "501"
    assert values["col_status"] == {"index": 0}
    assert values["col_category"] == {"ids": [3]}
    assert values["col_error"] is None
    assert "col_draft" not in values
    assert len(fake_monday.ops("create_update")) == 2


def test_urgent_without_slack_logs_warning(client, fake_llm, fake_slack, caplog):
    fake_llm.script = [ok_result()]
    with caplog.at_level(logging.WARNING):
        data = client.post("/emails/inbound", json={**EMAIL, "body": "STOP"}).json()
    lines = [r for r in caplog.records if r.levelname == "WARNING" and "URGENT" in r.getMessage()]
    assert len(lines) == 1
    assert f"ticket_id={data['ticket_id']} category=compliance_consent flags=opt_out" in lines[0].getMessage()
    assert "pulses/501" in lines[0].getMessage()
    assert fake_slack.posts == []
    assert EMAIL["from_email"] not in caplog.text


def test_urgent_with_slack_posts_once_without_body_or_address(client, fake_llm, fake_slack, monkeypatch, caplog):
    use_slack(monkeypatch)
    fake_llm.script = [ok_result(urgency="urgent")]
    body = "Our campaign is down and every lead since 9am bounced."
    client.post("/emails/inbound", json={**EMAIL, "body": body})
    assert len(fake_slack.posts) == 1
    text = fake_slack.posts[0]["json"]["text"]
    assert text.startswith("URGENT ticket_id=1 category=billing")
    assert body not in text and EMAIL["from_email"] not in text
    assert "secret-path" not in caplog.text  # the webhook URL is never logged


def test_slack_failure_still_returns_200(client, fake_llm, fake_slack, monkeypatch, caplog):
    use_slack(monkeypatch)
    fake_slack.status = 500
    fake_llm.script = [ok_result(urgency="urgent")]
    resp = client.post("/emails/inbound", json=EMAIL)
    assert (resp.status_code, resp.json()["status"]) == (200, "triaged")
    assert "slack alert failed" in caplog.text


def test_non_urgent_sends_no_alert(client, fake_llm, fake_slack, monkeypatch, caplog):
    use_slack(monkeypatch)
    fake_llm.script = [ok_result(urgency="high")]
    client.post("/emails/inbound", json=EMAIL)
    assert fake_slack.posts == []
    assert "URGENT" not in caplog.text


def test_failed_opt_out_alerts_and_is_flagged(client, fake_llm, fake_slack, fake_monday, monkeypatch):
    use_slack(monkeypatch)
    fake_llm.script = [LLMError("APITimeoutError")]
    data = client.post("/emails/inbound", json={**EMAIL, "body": "Please unsubscribe me."}).json()
    assert (data["status"], data["review_status"], data["flags"]) == ("failed", "Needs human", ["opt_out"])
    assert len(fake_slack.posts) == 1
    assert "flags=opt_out" in fake_slack.posts[0]["json"]["text"]
    values = json.loads(fake_monday.ops("create_item")[0]["variables"]["values"])
    assert values["col_urgency"] == {"index": 7}


def test_startup_fails_without_board_config(monkeypatch, tmp_path):
    monkeypatch.setattr(monday, "BOARD_CONFIG_PATH", str(tmp_path / "missing.json"))
    with pytest.raises(ConfigError, match="run scripts/setup_board.py first"):
        with TestClient(app):
            pass


def test_startup_fails_without_monday_token(monkeypatch):
    monkeypatch.delenv("MONDAY_API_TOKEN")
    with pytest.raises(ConfigError, match="MONDAY_API_TOKEN"):
        with TestClient(app):
            pass


def test_old_database_gains_monday_column_and_keeps_rows(tmp_path):
    db = str(tmp_path / "old.db")
    # The schema as first built in Part 2: no claimed_at, no monday_item_id.
    old_schema = store.SCHEMA.replace("    monday_item_id TEXT,\n", "").replace("    claimed_at TEXT,\n", "")
    assert "monday_item_id" not in old_schema and "claimed_at" not in old_schema
    conn = sqlite3.connect(db)
    with conn:
        conn.execute(old_schema)
        conn.execute("INSERT INTO emails (message_id, from_email, subject, body, status, created_at)"
                     " VALUES ('<old@x>', 'a@x.com', 's', 'b', 'triaged', '2026-11-27T00:00:00+00:00')")
    conn.close()
    store.init_db(db)
    store.init_db(db)  # running again is harmless
    record = store.get_by_message_id(db, "<old@x>")
    assert (record["status"], record["monday_item_id"]) == ("triaged", None)
    store.set_monday_item_id(db, record["id"], "77")
    assert store.get(db, record["id"])["monday_item_id"] == "77"
    # A new email can be claimed on the migrated database (this failed before claimed_at was added).
    new = InboundEmail(message_id="<new@x>", from_email="a@x.com", subject="s", body="b")
    assert store.claim(db, new, "groq") is not None
