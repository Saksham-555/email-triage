import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import config, main, store
from app.config import ConfigError
from app.llm import LLMError
from app.main import app
from tests.conftest import TEST_API_KEY, FakeLLMClient, llm_result, ok_result, valid_triage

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
    ("post", "/emails/inbound"), ("get", "/emails/1"), ("get", "/failed"), ("post", "/failed/1/retry"),
    ("post", "/emails/1/sync")])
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
                         "flags", "error", "monday_item_id"}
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


def test_opt_out_override_saved_and_escalated(client, fake_llm):
    fake_llm.script = [ok_result(category="lead_quality", sub_reason="duplicate", urgency="low")]
    data = client.post("/emails/inbound", json={**EMAIL, "body": "STOP"}).json()
    assert (data["status"], data["review_status"], data["flags"]) == ("triaged", "Escalated", ["opt_out"])
    stored = client.get(f"/emails/{data['ticket_id']}").json()
    assert (stored["triage"]["category"], stored["triage"]["urgency"]) == ("compliance_consent", "urgent")
    assert (stored["review_status"], stored["flags"]) == ("Escalated", ["opt_out"])


def test_draft_flags_saved_and_draft_unchanged(client, fake_llm):
    draft = "We guarantee 10 more leads: https://evil.com/claim"
    fake_llm.script = [ok_result(draft_reply=draft)]
    data = client.post("/emails/inbound", json=EMAIL).json()
    assert (data["review_status"], data["flags"]) == ("Escalated", ["promise_language", "unknown_link"])
    assert data["triage"]["draft_reply"] == draft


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


def test_two_retries_on_same_ticket_run_triage_once(client, fake_llm):
    fake_llm.script = [LLMError("APITimeoutError")]
    ticket_id = client.post("/emails/inbound", json=EMAIL).json()["ticket_id"]
    second = {}

    def second_retry_while_first_in_flight():
        second["resp"] = client.post(f"/failed/{ticket_id}/retry")
        return ok_result()

    fake_llm.script = [second_retry_while_first_in_flight, ok_result()]
    first = client.post(f"/failed/{ticket_id}/retry")
    assert (first.status_code, first.json()["status"]) == (200, "triaged")
    assert second["resp"].status_code == 409
    assert len(fake_llm.calls) == 2  # inbound + one retry
    assert db_row(ticket_id)["attempts"] == 2


def crash_mid_call(client, fake_llm) -> int:
    """Simulates the process dying during the LLM call: the row is left as it was claimed."""
    fake_llm.script = [RuntimeError("crash")]
    with pytest.raises(RuntimeError):
        client.post("/emails/inbound", json=EMAIL)
    return store.get_by_message_id(config.get_settings().db_path, EMAIL["message_id"])["id"]


def backdate_claim(ticket_id: int, seconds: int) -> None:
    claimed = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
    conn = sqlite3.connect(config.get_settings().db_path)
    with conn:
        conn.execute("UPDATE emails SET claimed_at = ? WHERE id = ?", (claimed, ticket_id))
    conn.close()


def test_stuck_processing_row_listed_in_failed_and_retryable(client, fake_llm):
    ticket_id = crash_mid_call(client, fake_llm)
    assert db_row(ticket_id)["status"] == "processing"
    backdate_claim(ticket_id, store.LEASE_SECONDS + 1)
    assert [r["id"] for r in client.get("/failed").json()] == [ticket_id]
    fake_llm.script = [ok_result()]
    resp = client.post(f"/failed/{ticket_id}/retry")
    assert (resp.status_code, resp.json()["status"]) == (200, "triaged")
    assert client.get("/failed").json() == []


def test_fresh_processing_row_cannot_be_retried(client, fake_llm):
    ticket_id = crash_mid_call(client, fake_llm)
    backdate_claim(ticket_id, store.LEASE_SECONDS - 10)
    assert client.get("/failed").json() == []
    assert client.post(f"/failed/{ticket_id}/retry").status_code == 409
    assert len(fake_llm.calls) == 1
    assert db_row(ticket_id)["status"] == "processing"


def test_no_model_output_in_saved_error_or_logs(client, fake_llm, caplog):
    marker = "model_said_this"  # lower case: the schema lowercases enum values
    fake_llm.script = [llm_result(f"{marker} {{"),
                       llm_result(json.dumps({**valid_triage(category=marker, sub_reason=marker), marker: 1}))]
    data = client.post("/emails/inbound", json=EMAIL).json()
    assert data["status"] == "failed"
    assert marker not in data["error"]
    assert marker not in db_row(data["ticket_id"])["error"]
    assert marker not in caplog.text


def test_llm_client_built_once_and_closed_on_shutdown(monkeypatch):
    built = []

    def fake_make_client(*args):
        built.append(FakeLLMClient(ok_result(), ok_result()))
        return built[-1]

    monkeypatch.setattr(main, "make_client", fake_make_client)
    with TestClient(app) as c:
        c.headers["X-API-Key"] = TEST_API_KEY
        c.post("/emails/inbound", json=EMAIL)
        c.post("/emails/inbound", json={**EMAIL, "message_id": "<two@example.com>"})
        assert len(built) == 1
        assert len(built[0].calls) == 2
        assert not built[0].closed
    assert built[0].closed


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
