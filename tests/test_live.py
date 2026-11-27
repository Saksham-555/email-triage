"""Live smoke tests: real API calls. Run only with RUN_LIVE=1 and -m live."""
import os
import uuid
from pathlib import Path

import pytest
from dotenv import load_dotenv

from app import monday
from app.config import PROFILES
from app.llm import make_client
from app.schema import InboundEmail
from app.triage import run_triage

EMAIL = InboundEmail(message_id="live-1", from_email="a@example.com", subject="Leads",
                     body="Three of yesterday's leads had disconnected phone numbers. Can you check them?")


@pytest.mark.live
@pytest.mark.parametrize("name", ["kimi", "groq"])
def test_live_triage(name, monkeypatch):
    load_dotenv(override=False)
    profile = PROFILES[name]
    key = os.environ.get(profile.key_env)
    if not key:
        pytest.skip(f"{profile.key_env} not set")
    out = run_triage(EMAIL, make_client(profile, key, 60), profile, "Acme Leads")
    assert out.status == "triaged", out.error
    assert out.tokens_in > 0 and out.tokens_out > 0
    assert out.latency_ms > 0


@pytest.mark.live
def test_live_monday_creates_item_with_all_columns_then_deletes_it():
    """Creates one item on the real board, reads its columns back, then deletes only that item."""
    load_dotenv(override=False)
    token = os.environ.get("MONDAY_API_TOKEN")
    if not token or not Path(monday.BOARD_CONFIG_PATH).exists():
        pytest.skip("MONDAY_API_TOKEN or board_config.json missing")
    board = monday.load_board_config()
    client = monday.MondayClient(token, os.environ.get("MONDAY_API_VERSION", "2026-10"), 30)
    message_id = f"live-{uuid.uuid4()}"
    record = {
        "id": 0, "message_id": message_id, "from_email": "live-test@example.com", "from_name": "Live Test",
        "subject": "Live smoke test", "received_at": "2026-11-27T09:30:00+00:00",
        "created_at": "2026-11-27T09:30:00+00:00", "status": "triaged", "review_status": "Escalated",
        "flags": ["opt_out"], "error": "none (live test)", "model_profile": "groq", "monday_item_id": None,
        "triage": {"category": "compliance_consent", "sub_reason": None, "urgency": "urgent",
                   "sentiment": "neutral", "injection_suspected": False, "confidence": 0.9,
                   "reason": "Live test <b>reason</b>.", "summary": "Live test summary.",
                   "draft_reply": "Live test draft."},
    }
    saved = []
    item_id = None
    try:
        item_id, url = monday.push_ticket(client, board, record, saved.append)
        assert saved == [item_id] and url
        data, _ = client.execute(LIVE_READ, {"item": item_id})
        item = data["items"][0]
        assert item["name"] == "Live smoke test"
        texts = {c["id"]: c["text"] for c in item["column_values"]}
        expected = {"status": "Escalated", "category": "compliance_consent", "urgency": "urgent",
                    "sentiment": "neutral", "message_id": message_id, "confidence": "0.9",
                    "summary": "Live test summary.", "draft": "Live test draft.", "flags": "opt_out",
                    "error": "none (live test)"}
        for key, text in expected.items():
            assert texts[board.columns[key]] == text, key
        assert "live-test@example.com" in texts[board.columns["requester"]]
        assert texts[board.columns["received"]].startswith("2026-11-27")
        assert len(item["updates"]) == 1
        print("update body as stored:", item["updates"][0]["body"])
    finally:
        if item_id:
            client.delete_item(item_id)
        client.close()


LIVE_READ = """query ($item: ID!) { items(ids: [$item]) {
  name column_values { id text } updates { body } } }"""
