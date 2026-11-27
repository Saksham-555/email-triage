import logging

import pytest
from pydantic import ValidationError

from app.schema import InboundEmail, Triage, triage_json_schema
from tests.conftest import valid_triage


def email(**overrides) -> dict:
    data = {"message_id": "<m1@example.com>", "from_email": "a@example.com", "subject": "Hi", "body": "Hello"}
    data.update(overrides)
    return data


def test_inbound_email_valid_and_body_stripped():
    parsed = InboundEmail.model_validate(email(body="  Hello there \n"))
    assert parsed.body == "Hello there"
    assert parsed.from_name is None and parsed.thread_id is None and parsed.received_at is None


def test_inbound_email_subject_may_be_empty():
    assert InboundEmail.model_validate(email(subject="")).subject == ""


@pytest.mark.parametrize("overrides", [
    {"from_email": "no-at-sign.example.com"},
    {"body": ""},
    {"body": "   \n\t "},
    {"body": "x" * 10001},
    {"subject": "s" * 301},
    {"message_id": ""},
    {"message_id": "m" * 999},
    {"received_at": "not a date"},
])
def test_inbound_email_rejects_bad_input(overrides):
    with pytest.raises(ValidationError):
        InboundEmail.model_validate(email(**overrides))


def test_triage_lowercases_enums():
    t = Triage.model_validate(valid_triage(category="BILLING", urgency="High", sentiment="NEGATIVE"))
    assert (t.category, t.urgency, t.sentiment) == ("billing", "high", "negative")


@pytest.mark.parametrize("overrides", [
    {"category": "refunds"},
    {"urgency": "critical"},
    {"confidence": 1.5},
    {"confidence": -0.1},
    {"reason": "r" * 201},
    {"summary": "s" * 301},
    {"draft_reply": "d" * 1801},
    {"extra_field": "x"},
])
def test_triage_rejects_bad_output(overrides):
    with pytest.raises(ValidationError):
        Triage.model_validate(valid_triage(**overrides))


def test_triage_requires_every_field():
    data = valid_triage()
    del data["sub_reason"]
    with pytest.raises(ValidationError):
        Triage.model_validate(data)


def test_stray_sub_reason_cleared_and_logged(caplog):
    with caplog.at_level(logging.WARNING, logger="app.schema"):
        t = Triage.model_validate(valid_triage(category="billing", sub_reason="duplicate"))
    assert t.sub_reason is None
    assert "sub_reason cleared" in caplog.text


def test_stray_sub_reason_warning_has_no_model_output(caplog):
    marker = "model_said_this"  # lower case: the validator lowercases the category
    with caplog.at_level(logging.WARNING, logger="app.schema"):
        with pytest.raises(ValidationError):
            Triage.model_validate(valid_triage(category=marker, sub_reason=marker))
    assert "sub_reason cleared" in caplog.text
    assert marker not in caplog.text


def test_stray_sub_reason_with_unknown_value_cleared_too():
    t = Triage.model_validate(valid_triage(category="Appointments", sub_reason="whatever"))
    assert t.sub_reason is None


@pytest.mark.parametrize("sub_reason", [None, "duplicate", "consumer_denies"])
def test_lead_quality_accepts_allowed_sub_reason(sub_reason):
    assert Triage.model_validate(valid_triage(category="lead_quality", sub_reason=sub_reason)).sub_reason == sub_reason


def test_lead_quality_rejects_unknown_sub_reason():
    with pytest.raises(ValidationError):
        Triage.model_validate(valid_triage(category="lead_quality", sub_reason="foo"))


def test_triage_rejects_non_object_json():
    with pytest.raises(ValidationError):
        Triage.model_validate_json("[1, 2]")


def test_strict_json_schema():
    schema = triage_json_schema()
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(Triage.model_fields)
    text = str(schema)
    for keyword in ("maxLength", "minimum", "maximum"):
        assert keyword not in text
