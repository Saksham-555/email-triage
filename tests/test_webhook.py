"""Part 5: the Monday approval webhook, the send, and the manual approve fallback."""
import json
import logging

import pytest
from fastapi.testclient import TestClient

from app import config, main, store
from app.llm import LLMError
from app.schema import InboundEmail
from app.sender import DryRunSender, SmtpSender
from tests.conftest import SLACK_URL, TEST_WEBHOOK_SECRET, ok_result

EMAIL = {"message_id": "<abc@example.com>", "from_email": "client@example.com", "from_name": "Dana",
         "subject": "Invoice", "body": "Why does the invoice show 120 leads?"}
AI_DRAFT = "Hi, thanks for reaching out. We are checking this. Acme Leads"
SENT, SEND_FAILED = 2, 101  # TEST_BOARD status label ids


def event(trigger="t-1", item=501, board=111, column="col_status", label=None, user=42) -> dict:
    """The shape Monday sends for change_status_column_value (ids as numbers, as Monday sends them)."""
    label = {"index": 1, "text": "Approved"} if label is None else label
    return {"event": {"userId": user, "originalTriggerUuid": None, "boardId": board, "pulseId": item,
                      "columnId": column, "columnType": "color", "value": {"label": label, "post_id": None},
                      "previousValue": None, "triggerUuid": trigger}}


def hook(client, payload, k=TEST_WEBHOOK_SECRET):
    params = {} if k is None else {"k": k}
    return client.post("/webhooks/monday", params=params, json=payload)


def db() -> str:
    return config.get_settings().db_path


@pytest.fixture
def ticket(client, fake_llm, fake_monday) -> int:
    """A triaged ticket linked to Monday item 501; the Monday calls of its push are cleared."""
    fake_llm.script = [ok_result()]
    ticket_id = client.post("/emails/inbound", json=EMAIL).json()["ticket_id"]
    fake_monday.requests.clear()
    return ticket_id


def board_writes(fake_monday) -> list[dict]:
    return [{"key": r["headers"].get("Idempotency-Key"), "values": json.loads(r["variables"]["values"])}
            for r in fake_monday.ops("change_multiple_column_values")]


def test_bad_or_missing_secret_is_401(client, ticket, fake_monday):
    assert hook(client, {"challenge": "abc"}, k="wrong").status_code == 401
    assert hook(client, event(), k=None).status_code == 401
    assert hook(client, event(), k="").status_code == 401
    assert fake_monday.requests == []
    assert store.get_outbox(db(), ticket) is None


def test_challenge_is_echoed(client, fake_monday):
    resp = hook(client, {"challenge": "3eZbrw1aBm2rZgRNFdxV2595E9CY3gmdALWMmHkvFXO7tYXAYM8P"})
    assert resp.status_code == 200
    assert resp.json() == {"challenge": "3eZbrw1aBm2rZgRNFdxV2595E9CY3gmdALWMmHkvFXO7tYXAYM8P"}
    assert fake_monday.requests == []


def test_approval_sends_the_edited_draft_once_and_marks_sent(client, ticket, fake_monday, tmp_path, caplog):
    with caplog.at_level(logging.INFO):
        resp = hook(client, event())
    assert (resp.status_code, resp.json()) == (200, {})
    # The item was fetched again from Monday before sending.
    assert fake_monday.ops("board { id }")[0]["variables"] == {"item": "501", "columns": ["col_status", "col_draft"]}

    text = (tmp_path / "outbox" / f"{ticket}.txt").read_text(encoding="utf-8")
    assert "To: client@example.com\n" in text and "Subject: Re: Invoice\n" in text
    assert "In-Reply-To: <abc@example.com>\n" in text and "References: <abc@example.com>\n" in text
    assert fake_monday.fresh_draft in text and AI_DRAFT not in text
    assert store.get_outbox(db(), ticket)["body"] == fake_monday.fresh_draft

    [write] = board_writes(fake_monday)
    assert write["key"] == "sent:501"
    assert write["values"]["col_status"] == {"index": SENT}
    assert set(write["values"]["col_sent_at"]) == {"date", "time"}
    record = client.get(f"/emails/{ticket}").json()
    assert record["sent_at"] and record["sent_synced_at"]

    assert f"approval ticket_id={ticket} item_id=501 user_id=42 result=sent" in caplog.text
    assert EMAIL["from_email"] not in caplog.text and fake_monday.fresh_draft not in caplog.text


def test_replayed_trigger_is_ignored(client, ticket, fake_monday, caplog):
    hook(client, event(trigger="t-1"))
    with caplog.at_level(logging.INFO):
        assert hook(client, event(trigger="t-1")).status_code == 200
    assert len(fake_monday.ops("board { id }")) == 1
    assert "webhook ignored reason=repeat trigger=t-1" in caplog.text


@pytest.mark.parametrize("overrides, reason", [
    ({"column": "col_urgency"}, "other column"),
    ({"board": 999}, "other board"),
    ({"label": {"index": SENT, "text": "Sent"}}, "not Approved"),  # our own write after a send
    ({"label": {"index": SEND_FAILED, "text": "Send failed"}}, "not Approved"),
    ({"label": {"index": 0, "text": "Approved"}}, "not Approved"),  # the id decides, not the text
    ({"label": {"text": "Sent"}}, "not Approved"),
])
def test_non_approved_events_are_ignored_and_logged(client, ticket, fake_monday, caplog, overrides, reason):
    with caplog.at_level(logging.INFO):
        assert hook(client, event(**overrides)).status_code == 200
    assert fake_monday.requests == []
    assert store.get_outbox(db(), ticket) is None
    lines = [r.getMessage() for r in caplog.records if "webhook ignored" in r.getMessage()]
    assert len(lines) == 1 and f"reason={reason} trigger=t-1 board=" in lines[0]
    assert "column=" in lines[0] and "label=" in lines[0]


def test_event_without_trigger_is_ignored(client, ticket, fake_monday, caplog):
    payload = event()
    del payload["event"]["triggerUuid"]
    with caplog.at_level(logging.INFO):
        assert hook(client, payload).status_code == 200
    assert fake_monday.requests == []
    assert "reason=no triggerUuid" in caplog.text


def test_label_without_id_falls_back_to_text(client, ticket):
    hook(client, event(label={"text": "Approved"}))
    assert store.get_outbox(db(), ticket) is not None


def test_payload_says_approved_but_fresh_status_does_not(client, ticket, fake_monday):
    fake_monday.fresh_status_index, fake_monday.fresh_status_text = 0, "Needs review"
    hook(client, event())
    assert store.get_outbox(db(), ticket) is None
    assert board_writes(fake_monday) == []


def test_fresh_status_text_used_only_without_an_id(client, ticket, fake_monday):
    fake_monday.fresh_status_index, fake_monday.fresh_status_text = None, "Approved"
    hook(client, event())
    assert store.get_outbox(db(), ticket) is not None


def test_fresh_item_on_another_board_is_not_sent(client, ticket, fake_monday):
    fake_monday.fresh_board_id = "999"
    hook(client, event())
    assert store.get_outbox(db(), ticket) is None
    assert board_writes(fake_monday) == []


def test_unknown_item_does_nothing(client, ticket, fake_monday, caplog):
    with caplog.at_level(logging.INFO):
        hook(client, event(item=999))
    assert fake_monday.requests == []
    assert "item_id=999 user_id=42 result=unknown_item" in caplog.text


def test_empty_draft_is_not_sent_and_board_says_why(client, ticket, fake_monday):
    fake_monday.fresh_draft = "  \n "
    hook(client, event())
    assert store.get_outbox(db(), ticket) is None
    assert client.get(f"/emails/{ticket}").json()["sent_at"] is None
    [write] = board_writes(fake_monday)
    assert write["values"] == {"col_status": {"index": SEND_FAILED}, "col_error": "Not sent: draft is empty"}


def test_approving_again_never_sends_twice_and_writes_sent_back(client, ticket, fake_monday, caplog):
    hook(client, event(trigger="t-1"))
    first = store.get_outbox(db(), ticket)
    fake_monday.requests.clear()
    fake_monday.fresh_draft = "A later edit"
    with caplog.at_level(logging.INFO):
        hook(client, event(trigger="t-2"))  # a human set Approved again
    assert store.get_outbox(db(), ticket) == first
    [write] = board_writes(fake_monday)
    assert write["key"] is None  # sent:501 would replay the first write and change nothing
    assert write["values"]["col_status"] == {"index": SENT}
    assert "result=already_sent" in caplog.text


def test_send_error_marks_send_failed_and_can_be_approved_again(client, ticket, fake_monday, tmp_path):
    blocker = tmp_path / "outbox"
    blocker.write_text("a file where the folder should be")  # the send fails with a real OSError
    hook(client, event(trigger="t-1"))
    assert store.get_outbox(db(), ticket) is None
    assert client.get(f"/emails/{ticket}").json()["sent_at"] is None
    [write] = board_writes(fake_monday)
    assert write["values"]["col_status"] == {"index": SEND_FAILED}
    assert write["values"]["col_error"].startswith("Send failed: ")

    blocker.unlink()
    fake_monday.requests.clear()
    hook(client, event(trigger="t-2"))
    assert store.get_outbox(db(), ticket) is not None
    assert board_writes(fake_monday)[0]["values"]["col_status"] == {"index": SENT}


def test_sent_but_board_write_failed_never_sends_again(client, ticket, fake_monday, caplog):
    fake_monday.failing = "change_multiple_column_values"
    with caplog.at_level(logging.INFO):
        hook(client, event(trigger="t-1"))
    assert "result=sent_board_update_failed" in caplog.text
    assert store.get_outbox(db(), ticket) is not None
    record = client.get(f"/emails/{ticket}").json()
    assert record["sent_at"] is not None and record["sent_synced_at"] is None

    fake_monday.failing = None
    fake_monday.requests.clear()
    resp = client.post("/items/501/approve")  # the manual fallback repairs the board
    assert (resp.status_code, resp.json()["result"], resp.json()["board_updated"]) == (200, "already_sent", True)
    assert board_writes(fake_monday)[0]["values"]["col_status"] == {"index": SENT}
    assert client.get(f"/emails/{ticket}").json()["sent_synced_at"] is not None
    assert len(fake_monday.ops("board { id }")) == 1


def test_claimed_send_in_flight_is_not_sent_again(client, ticket, fake_monday):
    assert store.claim_send(db(), ticket)
    resp = client.post("/items/501/approve")
    assert (resp.status_code, resp.json()["detail"]) == (409, "in_progress")
    assert store.get_outbox(db(), ticket) is None
    assert board_writes(fake_monday) == []


def test_failed_triage_with_a_typed_draft_can_be_sent(client, fake_llm, fake_monday):
    fake_llm.script = [LLMError("APITimeoutError")]
    ticket_id = client.post("/emails/inbound", json=EMAIL).json()["ticket_id"]
    fake_monday.fresh_draft = "Typed by a human. Acme Leads"
    hook(client, event())
    assert store.get_outbox(db(), ticket_id)["body"] == "Typed by a human. Acme Leads"


def test_monday_down_still_returns_200_and_sends_nothing(client, ticket, fake_monday, caplog):
    fake_monday.down = True
    with caplog.at_level(logging.INFO):
        assert hook(client, event()).status_code == 200
    assert store.get_outbox(db(), ticket) is None
    assert "item fetch failed: ConnectError" in caplog.text and "result=monday_error" in caplog.text


def _break_board_write_after_first_send(client, fake_monday, tmp_path):
    hook(client, event(trigger="t-0"))
    fake_monday.failing = "change_multiple_column_values"


FAILED_APPROVALS = [
    (lambda c, m, p: setattr(m, "down", True), "monday_error", "monday=501"),
    (lambda c, m, p: (p / "outbox").write_text("a file where the folder should be"), "send_failed",
     "monday=https://acme.monday.com/boards/111/pulses/501"),
    (_break_board_write_after_first_send, "board_update_failed",
     "monday=https://acme.monday.com/boards/111/pulses/501"),
    (lambda c, m, p: setattr(m, "failing", "change_multiple_column_values"), "sent_board_update_failed",
     "monday=https://acme.monday.com/boards/111/pulses/501"),
]


@pytest.mark.parametrize("setup, result, link", FAILED_APPROVALS)
def test_failed_background_approval_logs_error_and_alerts(client, ticket, fake_monday, tmp_path, caplog,
                                                          setup, result, link):
    setup(client, fake_monday, tmp_path)
    with caplog.at_level(logging.INFO):
        assert hook(client, event()).status_code == 200
    [error] = [r for r in caplog.records if r.levelname == "ERROR"]
    assert f"ticket_id={ticket}" in error.getMessage() and f"result={result}" in error.getMessage()
    [alert] = [r.getMessage() for r in caplog.records if r.levelname == "WARNING" and "APPROVAL FAILED" in r.getMessage()]
    assert alert == f"APPROVAL FAILED ticket_id={ticket} result={result} {link}"
    assert EMAIL["from_email"] not in caplog.text and fake_monday.fresh_draft not in caplog.text


def test_failed_background_approval_posts_to_slack(client, ticket, fake_monday, fake_slack, monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", SLACK_URL)
    config.get_settings.cache_clear()
    fake_monday.failing = "change_multiple_column_values"
    hook(client, event())
    [post] = fake_slack.posts
    assert post["json"]["text"] == (f"APPROVAL FAILED ticket_id={ticket} result=sent_board_update_failed "
                                    "monday=https://acme.monday.com/boards/111/pulses/501")
    assert post["json"]["blocks"][0]["text"]["text"] == f"Approval failed: ticket #{ticket}"


@pytest.mark.parametrize("setup", [lambda m: None, lambda m: setattr(m, "fresh_status_index", 0)])
def test_successful_or_ignored_approval_does_not_alert(client, ticket, fake_monday, caplog, setup):
    setup(fake_monday)
    with caplog.at_level(logging.INFO):
        hook(client, event())
    assert "APPROVAL FAILED" not in caplog.text
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


def test_manual_approve_failure_is_returned_not_alerted(client, ticket, fake_monday, caplog):
    fake_monday.down = True
    with caplog.at_level(logging.INFO):
        assert client.post("/items/501/approve").status_code == 502
    assert "APPROVAL FAILED" not in caplog.text


def test_access_log_hides_the_webhook_secret():
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1:5000", "POST", f"/webhooks/monday?k={TEST_WEBHOOK_SECRET}&x=1", "1.1",
                                200), None)
    assert any(isinstance(f, main.HideWebhookSecret) for f in logging.getLogger("uvicorn.access").filters)
    main.HideWebhookSecret().filter(record)
    message = record.getMessage()
    assert TEST_WEBHOOK_SECRET not in message
    assert "/webhooks/monday?k=***&x=1" in message
    assert len(record.args) == 5  # uvicorn's access formatter unpacks five values


# Manual fallback: POST /items/{item_id}/approve


def test_manual_approve_needs_api_key(client, ticket, fake_monday):
    assert client.post("/items/501/approve", headers={"X-API-Key": "wrong"}).status_code == 401
    assert fake_monday.requests == []


def test_manual_approve_sends_once(client, ticket, fake_monday, caplog):
    with caplog.at_level(logging.INFO):
        resp = client.post("/items/501/approve")
    assert (resp.status_code, resp.json()) == (200, {"ticket_id": ticket, "item_id": "501", "result": "sent",
                                                     "board_updated": True})
    assert store.get_outbox(db(), ticket)["body"] == fake_monday.fresh_draft
    assert "user_id=manual result=sent" in caplog.text
    again = client.post("/items/501/approve")
    assert (again.status_code, again.json()["result"]) == (200, "already_sent")
    assert store.get_outbox(db(), ticket)["body"] == fake_monday.fresh_draft


@pytest.mark.parametrize("setup, status, detail", [
    (lambda m: setattr(m, "fresh_status_index", 0), 409, "not_approved"),
    (lambda m: setattr(m, "fresh_draft", ""), 409, "empty_draft"),
    (lambda m: setattr(m, "fresh_board_id", "999"), 409, "wrong_board"),
    (lambda m: setattr(m, "fresh_found", False), 502, "monday_error"),
    (lambda m: setattr(m, "down", True), 502, "monday_error"),
    (lambda m: setattr(m, "fresh_missing_column", "col_draft"), 502, "monday_error"),
    (lambda m: setattr(m, "fresh_missing_column", "col_status"), 502, "monday_error"),
])
def test_manual_approve_runs_the_same_checks(client, ticket, fake_monday, setup, status, detail):
    setup(fake_monday)
    resp = client.post("/items/501/approve")
    assert (resp.status_code, resp.json()["detail"]) == (status, detail)
    assert store.get_outbox(db(), ticket) is None


@pytest.mark.parametrize("first_send", [True, False])
def test_manual_approve_says_when_the_board_was_not_updated(client, ticket, fake_monday, first_send):
    if not first_send:
        client.post("/items/501/approve")
    fake_monday.failing = "change_multiple_column_values"
    resp = client.post("/items/501/approve")
    expected = "sent_board_update_failed" if first_send else "board_update_failed"
    assert (resp.status_code, resp.json()["result"], resp.json()["board_updated"]) == (200, expected, False)


def test_manual_approve_unknown_item_is_404(client, ticket):
    assert client.post("/items/999/approve").status_code == 404


def test_manual_send_failure_is_502(client, ticket, tmp_path):
    (tmp_path / "outbox").write_text("a file where the folder should be")
    resp = client.post("/items/501/approve")
    assert (resp.status_code, resp.json()["detail"]) == (502, "send_failed")


def test_send_claim_wins_only_once(tmp_path):
    path = str(tmp_path / "claim.db")
    store.init_db(path)
    ticket_id = store.claim(path, InboundEmail.model_validate(EMAIL), "groq")
    assert store.claim_send(path, ticket_id) is True
    assert store.claim_send(path, ticket_id) is False
    store.release_send(path, ticket_id)
    assert store.claim_send(path, ticket_id) is True


def test_webhook_event_recorded_once(tmp_path):
    path = str(tmp_path / "events.db")
    store.init_db(path)
    assert store.record_webhook_event(path, "t-1", "501", "42") is True
    assert store.record_webhook_event(path, "t-1", "501", "42") is False


def test_url_encoded_secret_from_register_script_is_accepted(client, monkeypatch):
    from scripts.register_webhook import webhook_url
    secret = "a&b#c+d%e f"
    monkeypatch.setenv("MONDAY_WEBHOOK_SECRET", secret)
    config.get_settings.cache_clear()
    path = webhook_url("http://testserver", secret).removeprefix("http://testserver")
    assert client.post(path, json={"challenge": "x"}).json() == {"challenge": "x"}
    assert client.post("/webhooks/monday?k=a&b#c+d%e f", json={"challenge": "x"}).status_code == 401


# Part 7: the same approval path with the real Gmail sender (SMTP faked).

@pytest.fixture
def smtp_integ(client, fake_smtp, tmp_path):
    integ = main.app.dependency_overrides[main.get_integrations]()
    integ.sender = SmtpSender(db(), "support@gmail.test", "app-password", ("client@example.com",), 5,
                              str(tmp_path / "outbox"))
    return integ


def test_smtp_approval_sends_the_edited_draft_exactly_once(client, ticket, fake_monday, fake_smtp, smtp_integ):
    hook(client, event(trigger="t-1"))
    hook(client, event(trigger="t-2"))  # approved again
    client.post("/items/501/approve")  # and by hand
    [(msg, _)] = fake_smtp.sent
    assert msg["To"] == "client@example.com" and msg["Subject"] == "Re: Invoice"
    assert msg.get_content().strip() == fake_monday.fresh_draft
    assert len(fake_smtp.connections) == 1
    assert board_writes(fake_monday)[0]["values"]["col_status"] == {"index": SENT}


def test_smtp_recipient_not_on_allowlist_is_send_failed(client, ticket, fake_monday, fake_smtp, smtp_integ):
    smtp_integ.sender.allowlist = ("someone.else@example.com",)
    hook(client, event())
    assert fake_smtp.connections == []
    assert store.get_outbox(db(), ticket) is None
    assert client.get(f"/emails/{ticket}").json()["sent_at"] is None
    [write] = board_writes(fake_monday)
    assert write["values"]["col_status"] == {"index": SEND_FAILED}
    assert write["values"]["col_error"] == "Send failed: recipient not on allowlist"


def assert_delivery_unknown_on_board(fake_monday):
    [write] = board_writes(fake_monday)
    assert write["values"]["col_status"] == {"index": SEND_FAILED}
    assert write["values"]["col_error"] == "Delivery unknown: check Gmail Sent"


def test_smtp_delivery_unknown_keeps_the_claim_and_never_sends_again(client, ticket, fake_monday, fake_smtp,
                                                                       smtp_integ):
    fake_smtp.fail = "disconnect"  # the connection breaks after the message was handed over
    resp = client.post("/items/501/approve")
    assert (resp.status_code, resp.json()["detail"]) == (502, "delivery_unknown")
    assert_delivery_unknown_on_board(fake_monday)
    record = client.get(f"/emails/{ticket}").json()
    assert record["sent_at"] is not None and record["sent_synced_at"] is None
    assert store.get_outbox(db(), ticket)["delivery_unknown_at"] is not None
    assert len(fake_smtp.connections) == 1

    # Approving again (by hand and from the board) never sends and never marks the ticket Sent.
    fake_smtp.fail = None
    for again in (lambda: client.post("/items/501/approve"), lambda: hook(client, event(trigger="t-2"))):
        fake_monday.requests.clear()
        resp = again()
        assert_delivery_unknown_on_board(fake_monday)
    assert len(fake_smtp.connections) == 1 and fake_smtp.sent == []
    assert client.get(f"/emails/{ticket}").json()["sent_synced_at"] is None
    resp = client.post("/items/501/approve")
    assert (resp.status_code, resp.json()["detail"]) == (502, "delivery_unknown")


def test_smtp_delivery_unknown_from_the_board_logs_error_and_alerts(client, ticket, fake_monday, fake_smtp,
                                                                    smtp_integ, caplog):
    fake_smtp.fail = "disconnect"
    with caplog.at_level(logging.INFO):
        hook(client, event())
    [error] = [r for r in caplog.records if r.levelname == "ERROR"]
    assert "result=delivery_unknown" in error.getMessage()
    assert (f"APPROVAL FAILED ticket_id={ticket} result=delivery_unknown "
            "monday=https://acme.monday.com/boards/111/pulses/501") in caplog.text
    assert fake_monday.fresh_draft not in caplog.text


def test_dry_run_is_the_default_sender(fake_smtp):
    with TestClient(main.app):
        assert type(main.app.state.integrations.sender) is DryRunSender
    assert fake_smtp.connections == []


def test_dry_run_false_uses_the_smtp_sender(monkeypatch):
    for name, value in {"ET_DRY_RUN": "false", "GMAIL_ADDRESS": "support@gmail.test",
                        "GMAIL_APP_PASSWORD": "app-password", "ET_SEND_ALLOWLIST": "client@example.com"}.items():
        monkeypatch.setenv(name, value)
    sender = main.make_sender(config.load_settings())
    assert type(sender) is SmtpSender
    assert (sender.address, sender.allowlist) == ("support@gmail.test", ("client@example.com",))
