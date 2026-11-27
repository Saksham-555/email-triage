"""Live smoke tests: real API calls. Run only with RUN_LIVE=1 and -m live."""
import os

import pytest
from dotenv import load_dotenv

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
