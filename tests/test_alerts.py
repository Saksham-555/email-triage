import logging

import httpx
import pytest

from app.alerts import alert_urgent, is_urgent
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
