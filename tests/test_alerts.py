import logging

import httpx
import pytest

from app.alerts import alert_approval_failed, alert_urgent, is_urgent
from tests.conftest import SLACK_URL, FakeSlack, valid_triage


def record(**overrides) -> dict:
    data = {"id": 7, "triage": valid_triage(urgency="urgent", category="compliance_consent"),
            "flags": ["opt_out"], "monday_item_id": "501"}
    data.update(overrides)
    return data


@pytest.mark.parametrize("rec,expected", [
    (record(), True),
    (record(flags=[]), True),  # urgency urgent alone
    (record(triage=None, flags=["opt_out"]), True),  # failed opt-out
    (record(triage=valid_triage(urgency="high"), flags=["promise_language"]), False),
    (record(triage=None, flags=[]), False),
])
def test_is_urgent(rec, expected):
    assert is_urgent(rec) is expected


def test_no_webhook_logs_warning(caplog):
    with caplog.at_level(logging.WARNING):
        alert_urgent(None, httpx.Client(), record(), "https://acme.monday.com/boards/111/pulses/501")
    assert caplog.records[0].levelname == "WARNING"
    assert "URGENT ticket_id=7 category=compliance_consent flags=opt_out" in caplog.text
    assert "pulses/501" in caplog.text


def test_webhook_posts_one_message():
    slack = FakeSlack()
    alert_urgent(SLACK_URL, httpx.Client(transport=httpx.MockTransport(slack.handler)),
                 record(triage=None, monday_item_id=None), None)
    assert len(slack.posts) == 1
    assert slack.posts[0]["url"] == SLACK_URL
    assert slack.posts[0]["json"]["text"] == (
        "URGENT ticket_id=7 category=unknown (triage failed) flags=opt_out monday=not on the board yet")


def test_slack_failure_logs_warning_without_url(caplog):
    slack = FakeSlack()
    slack.status = 500
    with caplog.at_level(logging.WARNING):
        alert_urgent(SLACK_URL, httpx.Client(transport=httpx.MockTransport(slack.handler)), record(), None)
    assert "slack alert failed (HTTPStatusError)" in caplog.text
    assert "URGENT ticket_id=7" in caplog.text
    assert "secret-path" not in caplog.text


URL = "https://acme.monday.com/boards/111/pulses/501"
BUTTON = {"type": "actions", "elements": [{"type": "button", "text": {"type": "plain_text", "text": "Open in Monday"},
                                           "url": URL, "style": "primary"}]}


def post_one(send) -> dict:
    slack = FakeSlack()
    send(SLACK_URL, httpx.Client(transport=httpx.MockTransport(slack.handler)))
    [post] = slack.posts
    return post["json"]


def fields(payload: dict) -> list[str]:
    return [f["text"] for f in payload["blocks"][1]["fields"]]


def test_urgent_payload_has_header_fields_and_button():
    payload = post_one(lambda url, http: alert_urgent(
        url, http, record(triage=valid_triage(urgency="urgent", category="account_tech"),
                          flags=["opt_out", "promise_language"]), URL))
    assert payload["text"] == f"URGENT ticket_id=7 category=account_tech flags=opt_out,promise_language monday={URL}"
    assert payload["blocks"] == [
        {"type": "header", "text": {"type": "plain_text", "text": "Urgent support ticket #7"}},
        {"type": "section", "fields": [
            {"type": "mrkdwn", "text": "*Category*\nAccount / tech"},
            {"type": "mrkdwn", "text": "*Reason*\nopt-out request"},
            {"type": "mrkdwn", "text": "*Flags*\nopt_out, promise_language"}]},
        BUTTON,
    ]


def test_urgent_payload_for_urgency_without_flags():
    payload = post_one(lambda url, http: alert_urgent(url, http, record(flags=[]), URL))
    assert fields(payload) == ["*Category*\nCompliance / consent", "*Reason*\nurgent", "*Flags*\nnone"]


def test_urgent_payload_for_failed_triage():
    payload = post_one(lambda url, http: alert_urgent(url, http, record(triage=None), URL))
    assert fields(payload)[0] == "*Category*\nunknown (triage failed)"


def test_urgent_payload_not_on_board_has_no_button():
    payload = post_one(lambda url, http: alert_urgent(url, http, record(monday_item_id=None), None))
    assert payload["text"].endswith("monday=not on the board yet")
    assert payload["blocks"][-1] == {"type": "context",
                                     "elements": [{"type": "plain_text", "text": "Not on the board yet"}]}
    assert all(b["type"] != "actions" for b in payload["blocks"])


def test_urgent_payload_with_item_id_but_no_url():
    payload = post_one(lambda url, http: alert_urgent(url, http, record(), None))
    assert payload["text"].endswith("monday=501")
    assert payload["blocks"][-1]["elements"][0]["text"] == "Monday item 501 (no link available)"
    assert all(b["type"] != "actions" for b in payload["blocks"])


def test_approval_failed_payload_has_header_result_and_button():
    payload = post_one(lambda url, http: alert_approval_failed(url, http, 7, "501", URL, "send_failed"))
    assert payload == {
        "text": f"APPROVAL FAILED ticket_id=7 result=send_failed monday={URL}",
        "blocks": [
            {"type": "header", "text": {"type": "plain_text", "text": "Approval failed: ticket #7"}},
            {"type": "section", "fields": [{"type": "mrkdwn", "text": "*Result*\nsend_failed"}]},
            BUTTON,
        ],
    }


def test_approval_failed_payload_without_url():
    payload = post_one(lambda url, http: alert_approval_failed(url, http, 7, "501", None, "monday_error"))
    assert payload["text"] == "APPROVAL FAILED ticket_id=7 result=monday_error monday=501"
    assert payload["blocks"][-1]["elements"][0]["text"] == "Monday item 501 (no link available)"
    assert all(b["type"] != "actions" for b in payload["blocks"])


def test_approval_failed_no_webhook_logs_same_text(caplog):
    with caplog.at_level(logging.WARNING):
        alert_approval_failed(None, httpx.Client(), 7, "501", URL, "send_failed")
    assert [r.getMessage() for r in caplog.records] == [f"APPROVAL FAILED ticket_id=7 result=send_failed monday={URL}"]


def test_payloads_hold_no_email_or_model_text():
    triage = valid_triage(urgency="urgent")
    email = {"from_email": "jane@client.test", "from_name": "Jane Client", "subject": "Invoice question",
             "body": "Please check the invoice count."}
    payload = str(post_one(lambda url, http: alert_urgent(url, http, record(triage=triage, **email), URL)))
    for secret in (*email.values(), triage["summary"], triage["draft_reply"], triage["reason"]):
        assert secret not in payload
