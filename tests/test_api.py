import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import config
from app.config import ConfigError
from app.llm import LLMError
from app.main import app
from tests.conftest import TEST_API_KEY, llm_result, ok_result

EMAIL = {"message_id": "<abc@example.com>", "from_email": "client@example.com", "from_name": "Dana",
         "subject": "Invoice", "body": "Why does the invoice show 120 leads?"}


def db_row(ticket_id: int) -> dict:
    conn = sqlite3.connect(config.get_settings().db_path)
    conn.row_factory = sqlite3.Row
    row = dict(conn.execute("SELECT * FROM emails WHERE id = ?", (ticket_id,)).fetchone())
    conn.close()
    return row


def test_health_shows_profile_not_keys(client):
    resp = client.get("/health", headers={"X-API-Key": ""})
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "model_profile": "groq"}
    assert "fake-groq-key" not in resp.text


@pytest.mark.parametrize("method,path", [
    ("post", "/emails/inbound"), ("get", "/emails/1"), ("get", "/failed"), ("post", "/failed/1/retry")])
@pytest.mark.parametrize("key", [None, "wrong-key"])
def test_api_key_enforced(client, fake_llm, method, path, key):
    headers = {"X-API-Key": key} if key else {}
    client.headers.pop("X-API-Key")
    resp = client.request(method, path, json=EMAIL, headers=headers)
    assert resp.status_code == 401
    assert fake_llm.calls == []


def test_bad_body_is_422(client, fake_llm):
    resp = client.post("/emails/inbound", json={**EMAIL, "from_email": "nope"})
    assert resp.status_code == 422
    assert fake_llm.calls == []


def test_happy_path_saves_and_returns_all_fields(client, fake_llm):
    fake_llm.script = [llm_result(ok_result().text, tokens_in=1000, tokens_out=200, latency_ms=321)]
    resp = client.post("/emails/inbound", json=EMAIL)
    assert resp.status_code == 200
    data = resp.json()
    assert set(data) == {"ticket_id", "message_id", "status", "attempts", "triage", "review_status",
                         "flags", "error"}
    assert (data["status"], data["attempts"], data["review_status"], data["flags"], data["error"]) == (
        "triaged", 1, "Needs review", [], None)
    assert data["triage"]["category"] == "billing"
    row = db_row(data["ticket_id"])
    assert (row["tokens_in"], row["tokens_out"], row["latency_ms"], row["model_profile"]) == (
        1000, 200, 321, "groq")
    assert row["cost_usd"] == pytest.approx((1000 * 0.075 + 200 * 0.30) / 1_000_000)
    assert row["body"] == EMAIL["body"]


def test_duplicate_message_id_makes_no_llm_call(client, fake_llm):
    fake_llm.script = [ok_result()]
    first = client.post("/emails/inbound", json=EMAIL).json()
    second = client.post("/emails/inbound", json={**EMAIL, "body": "different body"})
    assert second.status_code == 200
    data = second.json()
    assert data["status"] == "duplicate"
    assert data["ticket_id"] == first["ticket_id"]
    assert data["triage"] == first["triage"]
    assert len(fake_llm.calls) == 1


def test_invalid_output_twice_saved_as_failed(client, fake_llm):
    fake_llm.script = [llm_result("nope"), llm_result("still nope")]
    data = client.post("/emails/inbound", json=EMAIL).json()
    assert (data["status"], data["attempts"], data["triage"], data["review_status"]) == (
        "failed", 2, None, "Needs human")
    assert "invalid output" in data["error"]
    assert db_row(data["ticket_id"])["status"] == "failed"


def test_transport_error_saved_and_service_keeps_working(client, fake_llm):
    fake_llm.script = [LLMError("APITimeoutError"), ok_result()]
    failed = client.post("/emails/inbound", json=EMAIL)
    assert failed.status_code == 200
    assert (failed.json()["status"], failed.json()["error"]) == ("failed", "LLM call failed: APITimeoutError")
    assert db_row(failed.json()["ticket_id"])["status"] == "failed"
    nxt = client.post("/emails/inbound", json={**EMAIL, "message_id": "<next@example.com>"})
    assert nxt.json()["status"] == "triaged"
    assert client.get("/health").status_code == 200


def test_get_email_returns_record(client, fake_llm):
    fake_llm.script = [ok_result()]
    ticket_id = client.post("/emails/inbound", json=EMAIL).json()["ticket_id"]
    record = client.get(f"/emails/{ticket_id}").json()
    assert record["id"] == ticket_id
    assert record["message_id"] == EMAIL["message_id"]
    assert record["triage"]["category"] == "billing"


def test_get_unknown_email_is_404(client):
    assert client.get("/emails/999").status_code == 404


def test_failed_lists_only_failed(client, fake_llm):
    fake_llm.script = [ok_result(), LLMError("APIConnectionError")]
    client.post("/emails/inbound", json=EMAIL)
    bad = client.post("/emails/inbound", json={**EMAIL, "message_id": "<bad@example.com>"}).json()
    failed = client.get("/failed").json()
    assert [r["id"] for r in failed] == [bad["ticket_id"]]


def test_retry_failed_ticket_triages_same_row(client, fake_llm):
    fake_llm.script = [LLMError("APITimeoutError"), llm_result(ok_result().text, tokens_in=700, tokens_out=100)]
    ticket_id = client.post("/emails/inbound", json=EMAIL).json()["ticket_id"]
    resp = client.post(f"/failed/{ticket_id}/retry")
    assert resp.status_code == 200
    data = resp.json()
    assert (data["ticket_id"], data["status"], data["review_status"], data["error"]) == (
        ticket_id, "triaged", "Needs review", None)
    assert data["attempts"] == 2  # 1 failed + 1 on retry
    assert db_row(ticket_id)["tokens_in"] == 700
    assert client.get("/failed").json() == []


def test_retry_triaged_ticket_is_409(client, fake_llm):
    fake_llm.script = [ok_result()]
    ticket_id = client.post("/emails/inbound", json=EMAIL).json()["ticket_id"]
    assert client.post(f"/failed/{ticket_id}/retry").status_code == 409
    assert len(fake_llm.calls) == 1


def test_retry_unknown_ticket_is_404(client):
    assert client.post("/failed/999/retry").status_code == 404


def test_logs_have_no_body_or_address(client, fake_llm, caplog):
    fake_llm.script = [ok_result()]
    client.post("/emails/inbound", json=EMAIL)
    assert "ticket_id=1 status=triaged attempts=1" in caplog.text
    assert EMAIL["body"] not in caplog.text
    assert EMAIL["from_email"] not in caplog.text


def test_startup_fails_without_provider_key(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY")
    with pytest.raises(ConfigError, match="GROQ_API_KEY"):
        with TestClient(app):
            pass
