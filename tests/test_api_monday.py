"""Part 4 through the API: Monday push, /sync and the urgent alert."""
import hashlib
import json
import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import config, main, monday, store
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
    assert create["headers"]["Idempotency-Key"] == "create:" + hashlib.sha256(EMAIL["message_id"].encode()).hexdigest()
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


def test_non_ascii_message_id_is_pushed(client, fake_llm, fake_monday):
    fake_llm.script = [ok_result()]
    resp = client.post("/emails/inbound", json={**EMAIL, "message_id": "<réunion-ü@exämple.com>"})
    assert (resp.status_code, resp.json()["monday_item_id"]) == (200, "501")


def test_any_push_error_still_alerts_and_logs_type_only(client, fake_llm, fake_slack, monkeypatch, caplog):
    use_slack(monkeypatch)

    def broken_push(*args):
        raise RuntimeError("text that could hold the email body")

    monkeypatch.setattr(main, "push_ticket", broken_push)
    fake_llm.script = [ok_result(urgency="urgent")]
    resp = client.post("/emails/inbound", json=EMAIL)
    assert (resp.status_code, resp.json()["status"], resp.json()["monday_item_id"]) == (200, "triaged", None)
    assert len(fake_slack.posts) == 1
    assert "ticket_id=1 monday push failed: RuntimeError" in caplog.text
    assert "could hold the email body" not in caplog.text


def test_sync_repairs_a_partial_push(client, fake_llm, fake_monday):
    fake_monday.failing = "create_update"  # the item is created, then the Update fails
    fake_llm.script = [ok_result()]
    ticket_id = client.post("/emails/inbound", json=EMAIL).json()["ticket_id"]
    stored = client.get(f"/emails/{ticket_id}").json()
    assert (stored["monday_item_id"], stored["monday_synced_at"]) == ("501", None)

    fake_monday.failing = None
    fake_monday.requests.clear()
    synced = client.post(f"/emails/{ticket_id}/sync")
    assert (synced.status_code, synced.json()["monday_item_id"]) == (200, "501")
    assert fake_monday.ops("create_item") == []  # the existing item is reused
    assert fake_monday.ops("change_multiple_column_values")[0]["variables"]["item"] == "501"
    assert len(fake_monday.ops("create_update")) == 1
    assert client.get(f"/emails/{ticket_id}").json()["monday_synced_at"] is not None

    fake_monday.requests.clear()
    client.post(f"/emails/{ticket_id}/sync")
    assert fake_monday.requests == []  # complete now, so no further push


def test_retry_with_monday_down_is_pushed_later_by_sync(client, fake_llm, fake_monday):
    fake_llm.script = [LLMError("APITimeoutError"), ok_result()]
    ticket_id = client.post("/emails/inbound", json=EMAIL).json()["ticket_id"]
    assert client.get(f"/emails/{ticket_id}").json()["monday_synced_at"] is not None
    fake_monday.down = True
    client.post(f"/failed/{ticket_id}/retry")
    assert client.get(f"/emails/{ticket_id}").json()["monday_synced_at"] is None  # board shows the old outcome

    fake_monday.down = False
    fake_monday.requests.clear()
    client.post(f"/emails/{ticket_id}/sync")
    values = json.loads(fake_monday.ops("change_multiple_column_values")[0]["variables"]["values"])
    assert values["col_category"] == {"ids": [3]}
    assert client.get(f"/emails/{ticket_id}").json()["monday_synced_at"] is not None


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


def test_retry_keeps_a_status_a_human_set(client, fake_llm, fake_monday):
    fake_llm.script = [LLMError("APITimeoutError"), ok_result()]
    ticket_id = client.post("/emails/inbound", json=EMAIL).json()["ticket_id"]
    fake_monday.status_text = "Rejected"
    client.post(f"/failed/{ticket_id}/retry")
    values = json.loads(fake_monday.ops("change_multiple_column_values")[0]["variables"]["values"])
    assert "col_status" not in values
    assert values["col_category"] == {"ids": [3]}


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


def test_retry_does_not_alert_a_second_time(client, fake_llm, fake_slack, monkeypatch):
    use_slack(monkeypatch)
    fake_llm.script = [LLMError("APITimeoutError"), ok_result()]
    ticket_id = client.post("/emails/inbound", json={**EMAIL, "body": "Please unsubscribe me."}).json()["ticket_id"]
    assert len(fake_slack.posts) == 1
    retried = client.post(f"/failed/{ticket_id}/retry").json()
    assert (retried["status"], retried["flags"]) == ("triaged", ["opt_out"])  # still urgent
    assert len(fake_slack.posts) == 1
    assert client.get(f"/emails/{ticket_id}").json()["alerted_at"] is not None


def test_alert_claim_wins_only_once(tmp_path):
    db = str(tmp_path / "alert.db")
    store.init_db(db)
    ticket_id = store.claim(db, InboundEmail.model_validate(EMAIL), "groq")
    assert store.claim_alert(db, ticket_id) is True
    assert store.claim_alert(db, ticket_id) is False


@pytest.mark.parametrize("name", ["httpx", "httpx2"])
def test_http_loggers_do_not_log_request_urls(name):
    assert logging.getLogger(name).level == logging.WARNING  # INFO lines carry the Slack webhook URL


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
    # The schema as first built in Part 2, without any column added since.
    added = ("claimed_at", "monday_item_id", "monday_synced_at", "alerted_at", "sent_at", "sent_synced_at")
    old_schema = store.SCHEMA
    for name in added:
        old_schema = old_schema.replace(f"    {name} TEXT,\n", "")
    assert not any(name in old_schema for name in added)
    conn = sqlite3.connect(db)
    with conn:
        conn.execute(old_schema)
        conn.execute("INSERT INTO emails (message_id, from_email, subject, body, status, created_at)"
                     " VALUES ('<old@x>', 'a@x.com', 's', 'b', 'triaged', '2026-11-27T00:00:00+00:00')")
    conn.close()
    store.init_db(db)
    store.init_db(db)  # running again is harmless
    record = store.get_by_message_id(db, "<old@x>")
    assert record["status"] == "triaged"
    assert all(record[name] is None for name in added)
    store.set_monday_item_id(db, record["id"], "77")
    assert store.get(db, record["id"])["monday_item_id"] == "77"
    # A new email can be claimed on the migrated database (this failed before claimed_at was added).
    new = InboundEmail(message_id="<new@x>", from_email="a@x.com", subject="s", body="b")
    assert store.claim(db, new, "groq") is not None
