"""Part 5: scripts/register_webhook.py registers the Status webhook once and saves its id."""
import json

import httpx
import pytest

from app import monday
from scripts import register_webhook
from tests.conftest import TEST_WEBHOOK_SECRET, FakeMonday

BASE_URL = "https://demo.ngrok-free.dev/"


@pytest.fixture
def fake(monkeypatch):
    fake = FakeMonday()
    real_client = monday.MondayClient

    def client(token, version, timeout):
        return real_client(token, version, timeout, httpx.MockTransport(fake.handler))

    monkeypatch.setattr(register_webhook, "MondayClient", client)
    monkeypatch.setattr(register_webhook, "load_dotenv", lambda: None)
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE_URL)
    return fake


def test_registers_status_webhook_and_saves_id(fake, capsys):
    register_webhook.main()
    [request] = fake.requests
    assert "event: change_status_column_value" in request["query"]
    variables = request["variables"]
    assert variables["board"] == "111"
    assert variables["url"] == f"https://demo.ngrok-free.dev/webhooks/monday?k={TEST_WEBHOOK_SECRET}"
    assert json.loads(variables["config"]) == {"columnId": "col_status", "columnValue": {"$any$": True}}
    assert monday.load_board_config().webhook_id == "777"  # the app still loads the file
    out = capsys.readouterr().out
    assert "777" in out and TEST_WEBHOOK_SECRET not in out


def test_refuses_when_already_registered(fake, capsys):
    register_webhook.main()
    fake.requests.clear()
    with pytest.raises(SystemExit, match="already registered"):
        register_webhook.main()
    assert fake.requests == []


def test_refuses_a_url_over_255_characters(fake, monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://" + "a" * 240 + ".dev")
    with pytest.raises(SystemExit, match="Monday allows 255"):
        register_webhook.main()
    assert fake.requests == []


def test_secret_is_url_encoded(fake, monkeypatch):
    monkeypatch.setenv("MONDAY_WEBHOOK_SECRET", "a&b#c+d%e f")
    register_webhook.main()
    [request] = fake.requests
    assert request["variables"]["url"] == "https://demo.ngrok-free.dev/webhooks/monday?k=a%26b%23c%2Bd%25e%20f"


@pytest.mark.parametrize("name", ["PUBLIC_BASE_URL", "MONDAY_WEBHOOK_SECRET", "MONDAY_API_TOKEN"])
def test_refuses_without_base_url_secret_or_token(fake, monkeypatch, name):
    monkeypatch.delenv(name)
    with pytest.raises(SystemExit, match="must be set"):
        register_webhook.main()
    assert fake.requests == []


def test_monday_error_saves_nothing_and_hides_the_url(fake):
    fake.down = True
    with pytest.raises(monday.MondayError) as exc:
        register_webhook.main()
    assert TEST_WEBHOOK_SECRET not in str(exc.value)
    assert monday.load_board_config().webhook_id is None
