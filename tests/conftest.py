import json
import os

import pytest
from fastapi.testclient import TestClient

from app import config
from app.llm import LLMResult
from app.main import app, get_llm_client

TEST_API_KEY = "test-inbound-key"


def pytest_collection_modifyitems(config, items):
    if os.environ.get("RUN_LIVE") == "1":
        return
    skip = pytest.mark.skip(reason="live test: set RUN_LIVE=1")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


def valid_triage(**overrides) -> dict:
    data = {
        "category": "billing",
        "sub_reason": None,
        "urgency": "medium",
        "sentiment": "neutral",
        "injection_suspected": False,
        "confidence": 0.9,
        "reason": "Asks about an invoice.",
        "summary": "Client asks why the invoice count differs from CRM.",
        "draft_reply": "Hi, thanks for reaching out. We are checking this. Acme Leads",
    }
    data.update(overrides)
    return data


def llm_result(text: str, ok_stop: bool = True, stop_reason: str = "end_turn",
               tokens_in: int = 1000, tokens_out: int = 200, latency_ms: int = 50) -> LLMResult:
    return LLMResult(text, ok_stop, stop_reason, tokens_in, tokens_out, latency_ms)


def ok_result(**overrides) -> LLMResult:
    return llm_result(json.dumps(valid_triage(**overrides)))


class FakeLLMClient:
    """Returns scripted results in order. An Exception in the script is raised; a function is called
    and its return value used, so a test can act while a call is in flight."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls: list[list[dict]] = []
        self.closed = False

    def complete(self, system, messages):
        self.calls.append([dict(m) for m in messages])
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item() if callable(item) else item

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def test_env(request, monkeypatch, tmp_path):
    if "live" in request.keywords:  # live tests need the real keys
        yield
        return
    # Never read the real .env in the normal suite.
    monkeypatch.setattr(config, "load_dotenv", lambda **kwargs: None)
    monkeypatch.setenv("ET_MODEL_PROFILE", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "fake-groq-key")
    monkeypatch.setenv("MOONSHOT_API_KEY", "fake-moonshot-key")
    monkeypatch.setenv("ET_INBOUND_API_KEY", TEST_API_KEY)
    monkeypatch.setenv("ET_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("ET_COMPANY_NAME", "Acme Leads")
    monkeypatch.setenv("ET_ALLOWED_LINK_DOMAINS", "vroommediagroup.com")
    monkeypatch.setenv("ET_TIMEOUT_SECONDS", "5")
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


@pytest.fixture
def fake_llm():
    fake = FakeLLMClient()
    app.dependency_overrides[get_llm_client] = lambda: fake
    yield fake
    app.dependency_overrides.clear()


@pytest.fixture
def client(fake_llm):
    with TestClient(app) as c:
        c.headers["X-API-Key"] = TEST_API_KEY
        yield c
