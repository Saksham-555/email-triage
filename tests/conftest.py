import json
import os
import smtplib

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, monday
from app.llm import LLMResult
from app.main import Integrations, app, get_integrations, get_llm_client
from app.monday import BoardConfig, MondayClient
from app.sender import DryRunSender

TEST_API_KEY = "test-inbound-key"
TEST_MONDAY_TOKEN = "fake-monday-token"
TEST_WEBHOOK_SECRET = "test-webhook-secret"
SLACK_URL = "https://hooks.slack.test/services/secret-path"

COLUMN_KEYS = ["status", "category", "urgency", "sentiment", "requester", "message_id", "received",
               "confidence", "summary", "draft", "flags", "sent_at", "error"]
# Non-sequential label ids, as Monday may return them; code must never rely on order.
TEST_BOARD = BoardConfig(
    board_id="111", group_id="topics",
    columns={key: f"col_{key}" for key in COLUMN_KEYS},
    labels={
        "status": {"Needs review": 0, "Approved": 1, "Sent": 2, "Rejected": 3, "Escalated": 4,
                   "Needs human": 6, "Send failed": 101},
        "urgency": {"low": 0, "medium": 1, "high": 2, "urgent": 7},
        "sentiment": {"negative": 0, "neutral": 1, "positive": 3},
        "category": {c: i + 1 for i, c in enumerate(
            ["lead_quality", "appointments", "billing", "campaign_changes", "account_tech",
             "compliance_consent", "cancellation", "other"])},
    })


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
    monkeypatch.setenv("MONDAY_API_TOKEN", TEST_MONDAY_TOKEN)
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    monkeypatch.setenv("MONDAY_WEBHOOK_SECRET", TEST_WEBHOOK_SECRET)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("ET_DRY_RUN", raising=False)
    for name in ("GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "GMAIL_INBOUND_FROM", "GMAIL_POLL_SECONDS",
                 "ET_SEND_ALLOWLIST"):
        monkeypatch.delenv(name, raising=False)
    board_file = tmp_path / "board_config.json"
    board_file.write_text(json.dumps(TEST_BOARD.__dict__))
    monkeypatch.setattr(monday, "BOARD_CONFIG_PATH", str(board_file))
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


@pytest.fixture
def fake_llm():
    fake = FakeLLMClient()
    app.dependency_overrides[get_llm_client] = lambda: fake
    yield fake
    app.dependency_overrides.clear()


class FakeMonday:
    """Monday API behind httpx.MockTransport. Records every request; `down` makes calls fail."""

    def __init__(self):
        self.requests: list[dict] = []
        self.down = False
        self.failing: str | None = None  # one operation that fails, e.g. "create_update"
        self.draft_text = ""  # what the item's draft column holds when read back
        self.status_text = ""  # the item's Status label as a human may have set it
        self.next_id = 500
        # What a fresh fetch of an item returns (Part 5): Approved on our board, with a human-edited draft.
        self.fresh_board_id = "111"
        self.fresh_status_index: int | None = 1
        self.fresh_status_text = "Approved"
        self.fresh_draft = "Edited by a human. Acme Leads"
        self.fresh_found = True
        self.fresh_missing_column: str | None = None  # a column id the fresh fetch leaves out

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append({"headers": request.headers, "query": body["query"], "variables": body["variables"]})
        if self.down or (self.failing and self.failing in body["query"]):
            raise httpx.ConnectError("monday is down")
        query = body["query"]
        if "create_item" in query:
            self.next_id += 1
            item = {"id": str(self.next_id), "url": f"https://acme.monday.com/boards/111/pulses/{self.next_id}"}
            return httpx.Response(200, json={"data": {"create_item": item}})
        if "board { id }" in query:  # monday.FETCH_ITEM
            columns = [{"id": "col_status", "text": self.fresh_status_text, "index": self.fresh_status_index},
                       {"id": "col_draft", "text": self.fresh_draft}]
            columns = [c for c in columns if c["id"] != self.fresh_missing_column]
            item = {"url": "https://acme.monday.com/boards/111/pulses/501", "board": {"id": self.fresh_board_id},
                    "column_values": columns}
            items = [item] if self.fresh_found else []
            return httpx.Response(200, json={"data": {"items": items}})
        if "create_webhook" in query:
            return httpx.Response(200, json={"data": {"create_webhook": {"id": "777"}}})
        if "items(" in query:
            columns = [{"id": "col_draft", "text": self.draft_text}, {"id": "col_status", "text": self.status_text}]
            return httpx.Response(200, json={"data": {"items": [{"column_values": columns}]}})
        name = next(op for op in ("change_multiple_column_values", "create_update", "delete_item") if op in query)
        return httpx.Response(200, json={"data": {name: {"id": "1"}}})

    def ops(self, name: str) -> list[dict]:
        return [r for r in self.requests if name in r["query"]]


class FakeSlack:
    def __init__(self):
        self.posts: list[dict] = []
        self.status = 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.posts.append({"url": str(request.url), "json": json.loads(request.content)})
        return httpx.Response(self.status)


class FakeSMTP:
    """Stands in for smtplib.SMTP_SSL. `fail` picks one failure: connect, login, refused, disconnect, quit."""

    def __init__(self):
        self.connections: list[tuple] = []
        self.logins: list[tuple] = []
        self.sent: list[tuple] = []  # (EmailMessage, mail_options)
        self.fail: str | None = None
        self.contexts: list = []  # the ssl context passed with each connection

    def factory(self, host, port, timeout=None, context=None):
        self.connections.append((host, port, timeout))
        self.contexts.append(context)
        if self.fail == "connect":
            raise OSError("network unreachable")
        return _FakeSMTPConnection(self)


class _FakeSMTPConnection:
    def __init__(self, fake: FakeSMTP):
        self.fake = fake

    def login(self, user, password):
        if self.fake.fail == "login":
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")
        self.fake.logins.append((user, password))

    def send_message(self, msg, mail_options=()):
        if self.fake.fail == "refused":
            raise smtplib.SMTPRecipientsRefused({str(msg["To"]): (550, b"no such user")})
        if self.fake.fail == "disconnect":
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        self.fake.sent.append((msg, list(mail_options)))

    def quit(self):
        if self.fake.fail in ("quit", "disconnect"):
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    def close(self):
        pass


@pytest.fixture
def fake_smtp(monkeypatch) -> FakeSMTP:
    fake = FakeSMTP()
    monkeypatch.setattr(smtplib, "SMTP_SSL", fake.factory)
    return fake


@pytest.fixture
def fake_monday():
    return FakeMonday()


@pytest.fixture
def fake_slack():
    return FakeSlack()


@pytest.fixture
def client(fake_llm, fake_monday, fake_slack, tmp_path):
    integ = Integrations(MondayClient(TEST_MONDAY_TOKEN, "2026-10", 5, httpx.MockTransport(fake_monday.handler)),
                         TEST_BOARD, httpx.Client(transport=httpx.MockTransport(fake_slack.handler)),
                         DryRunSender(str(tmp_path / "test.db"), str(tmp_path / "outbox")))
    app.dependency_overrides[get_integrations] = lambda: integ
    with TestClient(app) as c:
        c.headers["X-API-Key"] = TEST_API_KEY
        yield c
