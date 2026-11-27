import hashlib
import json

import httpx
import pytest

from app import monday
from app.monday import MondayClient, MondayError, column_values, item_name, push_ticket, update_body
from tests.conftest import TEST_BOARD, FakeMonday, valid_triage


def make_client(handler) -> MondayClient:
    return MondayClient("raw-token", "2026-10", 5, httpx.MockTransport(handler))


def record(**overrides) -> dict:
    data = {
        "id": 7, "message_id": "<m1@example.com>", "from_email": "dana@example.com", "from_name": "Dana",
        "subject": "Bad leads", "received_at": "2026-11-27T09:30:00+00:00",
        "created_at": "2026-11-27T10:00:00+00:00", "status": "triaged", "triage": valid_triage(),
        "review_status": "Needs review", "flags": [], "error": None, "model_profile": "groq",
        "monday_item_id": None,
    }
    data.update(overrides)
    return data


def failed_record(**overrides) -> dict:
    return record(status="failed", triage=None, review_status="Needs human",
                  error="LLM call failed: APITimeoutError", **overrides)


@pytest.fixture
def no_sleep(monkeypatch):
    waits = []
    monkeypatch.setattr(monday.time, "sleep", waits.append)
    return waits


# Client

def test_sends_raw_token_version_and_values_only_as_variables():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"data": {"create_item": {"id": "9", "url": "u"}}})

    make_client(handler).create_item("111", "topics", "Subject <x>", {"col_x": "v"}, "create:<m1@example.com>")
    request = seen[0]
    assert request.url == "https://api.monday.com/v2"
    assert request.headers["Authorization"] == "raw-token"  # no Bearer prefix
    assert request.headers["API-Version"] == "2026-10"
    body = json.loads(request.content)
    assert body["query"] == monday.CREATE_ITEM  # constant text: no value is formatted into it
    assert body["variables"]["name"] == "Subject <x>"
    assert json.loads(body["variables"]["values"]) == {"col_x": "v"}


def test_create_item_sends_idempotency_key_and_reports_replay():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, headers={"Idempotency-Replayed": "true"},
                              json={"data": {"create_item": {"id": "9", "url": "u"}}})

    assert make_client(handler).create_item("111", "g", "n", {}, "create:<m1@example.com>") == ("9", "u", True)
    assert seen[0].headers["Idempotency-Key"] == "create:<m1@example.com>"


def test_errors_on_http_200_raise_with_code_only():
    def handler(request):
        return httpx.Response(200, json={"data": None, "errors": [
            {"message": "bad value dana@example.com", "extensions": {"code": "ColumnValueException"}}]})

    with pytest.raises(MondayError) as exc:
        make_client(handler).create_update("9", "hi")
    assert str(exc.value) == "HTTP 200: ColumnValueException"
    assert "dana@example.com" not in str(exc.value)


def test_rate_limit_waits_retry_in_seconds_then_succeeds(no_sleep):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, json={"errors": [
                {"message": "Rate limit", "extensions": {"code": "RATE_LIMIT_EXCEEDED", "retry_in_seconds": 3}}]})
        return httpx.Response(200, json={"data": {"create_update": {"id": "1"}}})

    make_client(handler).create_update("9", "hi")
    assert len(calls) == 2
    assert no_sleep == [3.0]


def test_rate_limit_falls_back_to_retry_after_header(no_sleep):
    responses = [httpx.Response(429, headers={"Retry-After": "2"}, text="slow down"),
                 httpx.Response(200, json={"data": {"create_update": {"id": "1"}}})]
    make_client(lambda request: responses.pop(0)).create_update("9", "hi")
    assert no_sleep == [2.0]


def test_long_wait_fails_fast_without_sleeping(no_sleep):
    def handler(request):
        return httpx.Response(429, json={"errors": [
            {"message": "Rate limit", "extensions": {"code": "RATE_LIMIT_EXCEEDED", "retry_in_seconds": 45}}]})

    with pytest.raises(MondayError, match="RATE_LIMIT_EXCEEDED"):
        make_client(handler).create_update("9", "hi")
    assert no_sleep == []


def test_retries_only_once(no_sleep):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429, json={"errors": [{"extensions": {"code": "RATE_LIMIT_EXCEEDED",
                                                                    "retry_in_seconds": 1}}]})

    with pytest.raises(MondayError):
        make_client(handler).create_update("9", "hi")
    assert len(calls) == 2


def raising(exc: Exception):
    def handler(request):
        raise exc
    return handler


@pytest.mark.parametrize("handler,message", [
    (lambda request: httpx.Response(500, text="<html>oops</html>"), "HTTP 500"),
    (raising(httpx.ConnectError("down")), "ConnectError"),
    (raising(httpx.ReadTimeout("slow")), "ReadTimeout"),
])
def test_transport_failures_raise_monday_error(handler, message):
    with pytest.raises(MondayError, match=message):
        make_client(handler).create_update("9", "hi")


# Mapping

def test_triaged_record_maps_every_column():
    values = column_values(record(flags=["promise_language", "unknown_link"], review_status="Escalated",
                                  triage=valid_triage(urgency="high", sentiment="negative", confidence=0.85)),
                           TEST_BOARD)
    assert values == {
        "col_status": {"index": 4},
        "col_requester": {"email": "dana@example.com", "text": "Dana"},
        "col_message_id": "m1@example.com",
        "col_received": {"date": "2026-11-27", "time": "09:30:00"},
        "col_flags": "promise_language, unknown_link",
        "col_error": None,
        "col_urgency": {"index": 2},
        "col_category": {"ids": [3]},
        "col_sentiment": {"index": 0},
        "col_confidence": "0.85",
        "col_summary": {"text": valid_triage()["summary"]},
        "col_draft": {"text": valid_triage()["draft_reply"]},
    }


def test_failed_record_shows_needs_human_and_error():
    values = column_values(failed_record(), TEST_BOARD)
    assert values["col_status"] == {"index": 6}
    assert values["col_error"] == "LLM call failed: APITimeoutError"
    assert values["col_flags"] is None
    for key in ("col_category", "col_urgency", "col_sentiment", "col_confidence", "col_summary", "col_draft"):
        assert key not in values


def test_failed_opt_out_is_marked_urgent():
    values = column_values(failed_record(flags=["opt_out"]), TEST_BOARD)
    assert values["col_urgency"] == {"index": 7}
    assert values["col_flags"] == "opt_out"


def test_received_falls_back_to_created_and_naive_time_is_utc():
    assert column_values(record(received_at=None), TEST_BOARD)["col_received"] == {
        "date": "2026-11-27", "time": "10:00:00"}
    assert column_values(record(received_at="2026-11-27T23:15:00"), TEST_BOARD)["col_received"] == {
        "date": "2026-11-27", "time": "23:15:00"}
    assert column_values(record(received_at="2026-11-27T23:15:00-05:00"), TEST_BOARD)["col_received"] == {
        "date": "2026-11-28", "time": "04:15:00"}


def test_requester_text_falls_back_to_address():
    assert column_values(record(from_name=None), TEST_BOARD)["col_requester"] == {
        "email": "dana@example.com", "text": "dana@example.com"}


@pytest.mark.parametrize("rec,expected", [
    (record(subject="Bad leads"), "Bad leads"),
    (record(subject="", triage=valid_triage(summary="S" * 100)), "(no subject) " + "S" * 60),
    (failed_record(subject="  "), "(no subject)"),
    (record(subject="x" * 300), "x" * 255),
])
def test_item_name(rec, expected):
    assert item_name(rec) == expected
    assert "dana@example.com" not in item_name(rec)


def test_update_body_has_reason_flags_profile_and_is_escaped():
    body = update_body(record(triage=valid_triage(reason="<script>alert(1)</script>"), flags=["opt_out"]))
    assert "&lt;script&gt;" in body and "<script>" not in body
    assert "Flags: opt_out" in body and "Model profile: groq" in body


def test_update_body_for_failed_ticket():
    assert "Triage failed: LLM call failed: APITimeoutError" in update_body(failed_record())


# push_ticket

def push(fake: FakeMonday, rec: dict) -> tuple[tuple, list[str]]:
    saved = []
    result = push_ticket(make_client(fake.handler), TEST_BOARD, rec, saved.append)
    return result, saved


def test_new_ticket_creates_item_saves_id_and_posts_update():
    fake = FakeMonday()
    (item_id, url), saved = push(fake, record())
    assert saved == [item_id] == ["501"]
    assert url.endswith("/pulses/501")
    assert [r["query"] for r in fake.requests] == [monday.CREATE_ITEM, monday.CREATE_UPDATE]
    assert fake.requests[0]["headers"]["Idempotency-Key"] == (
        "create:" + hashlib.sha256(b"<m1@example.com>").hexdigest())


def test_non_ascii_message_id_gives_ascii_idempotency_key():
    fake = FakeMonday()
    message_id = "<réunion-ü@exämple.com>"
    (item_id, _), _ = push(fake, record(message_id=message_id))
    assert item_id == "501"
    assert fake.requests[0]["headers"]["Idempotency-Key"] == (
        "create:" + hashlib.sha256(message_id.encode()).hexdigest())


def test_item_deleted_on_board_raises_monday_error():
    def handler(request):
        return httpx.Response(200, json={"data": {"items": []}})

    with pytest.raises(MondayError, match="item not found"):
        push_ticket(make_client(handler), TEST_BOARD, record(monday_item_id="42"), lambda item_id: None)


def test_item_id_saved_even_if_update_fails():
    fake = FakeMonday()
    original = fake.handler

    def handler(request):
        if "create_update" in json.loads(request.content)["query"]:
            raise httpx.ConnectError("down")
        return original(request)

    saved = []
    with pytest.raises(MondayError):
        push_ticket(make_client(handler), TEST_BOARD, record(), saved.append)
    assert saved == ["501"]


def test_replayed_create_refreshes_columns():
    fake = FakeMonday()
    original = fake.handler

    def handler(request):
        response = original(request)
        if "create_item" in json.loads(request.content)["query"]:
            response.headers["Idempotency-Replayed"] = "true"
        return response

    push_ticket(make_client(handler), TEST_BOARD, record(), lambda item_id: None)
    assert len(fake.ops("change_multiple_column_values")) == 1
    assert len(fake.ops("create_update")) == 1


def test_existing_item_is_updated_not_recreated_and_empty_draft_written():
    fake = FakeMonday()
    (item_id, url), saved = push(fake, record(monday_item_id="42"))
    assert (item_id, url, saved) == ("42", None, [])
    assert fake.ops("create_item") == []
    change = fake.ops("change_multiple_column_values")[0]["variables"]
    assert change["item"] == "42"
    assert json.loads(change["values"])["col_draft"] == {"text": valid_triage()["draft_reply"]}
    assert json.loads(change["values"])["col_status"] == {"index": 0}
    assert fake.ops("items(")[0]["variables"] == {"item": "42", "columns": ["col_draft", "col_status"]}
    assert len(fake.ops("create_update")) == 1


@pytest.mark.parametrize("current,written", [
    ("", True), ("Needs human", True), ("Rejected", False), ("Approved", False), ("Needs review", False)])
def test_existing_item_status_written_only_if_empty_or_needs_human(current, written):
    fake = FakeMonday()
    fake.status_text = current
    push(fake, record(monday_item_id="42"))
    values = json.loads(fake.ops("change_multiple_column_values")[0]["variables"]["values"])
    assert ("col_status" in values) is written
    assert values["col_summary"] == {"text": valid_triage()["summary"]}


def test_existing_item_keeps_a_draft_a_human_typed():
    fake = FakeMonday()
    fake.draft_text = "Hi, I typed this myself."
    push(fake, record(monday_item_id="42"))
    values = json.loads(fake.ops("change_multiple_column_values")[0]["variables"]["values"])
    assert "col_draft" not in values
    assert values["col_summary"] == {"text": valid_triage()["summary"]}
