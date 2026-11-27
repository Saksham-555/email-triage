import pytest

from app.config import PROFILES
from app.llm import LLMError
from app.schema import InboundEmail
from app.triage import MAX_ATTEMPTS, run_triage
from tests.conftest import FakeLLMClient, llm_result, ok_result

EMAIL = InboundEmail(message_id="m1", from_email="a@example.com", subject="Invoice", body="Why 120 leads?")
GROQ = PROFILES["groq"]


def triage(fake):
    return run_triage(EMAIL, fake, GROQ, "Acme Leads")


def test_max_attempts_is_two():
    assert MAX_ATTEMPTS == 2


def test_valid_first_try():
    fake = FakeLLMClient(ok_result())
    out = triage(fake)
    assert (out.status, out.attempts, out.error) == ("triaged", 1, None)
    assert out.triage.category == "billing"
    assert len(fake.calls) == 1


def test_invalid_json_then_valid_retries_with_error_text():
    fake = FakeLLMClient(llm_result("not json at all"), ok_result())
    out = triage(fake)
    assert (out.status, out.attempts) == ("triaged", 2)
    second = fake.calls[1]
    assert second[1] == {"role": "assistant", "content": "not json at all"}
    assert "Invalid JSON" in second[2]["content"]


def test_schema_error_fed_back_on_retry():
    fake = FakeLLMClient(ok_result(category="refunds"), ok_result())
    out = triage(fake)
    assert out.status == "triaged"
    assert "category" in fake.calls[1][2]["content"]
    assert "Input should be" in fake.calls[1][2]["content"]


def test_two_invalid_outputs_fail_with_reason():
    fake = FakeLLMClient(llm_result("{}"), ok_result(confidence=7))
    out = triage(fake)
    assert (out.status, out.attempts, out.triage) == ("failed", 2, None)
    assert "invalid output after 2 attempts" in out.error
    assert "confidence" in out.error
    assert len(fake.calls) == 2


def test_cut_off_output_counts_as_invalid():
    truncated = llm_result('{"category": "bill', ok_stop=False, stop_reason="length")
    fake = FakeLLMClient(truncated, ok_result())
    out = triage(fake)
    assert (out.status, out.attempts) == ("triaged", 2)
    assert "stop reason: length" in fake.calls[1][2]["content"]


def test_transport_error_fails_without_retry():
    fake = FakeLLMClient(LLMError("RateLimitError (HTTP 429)"))
    out = triage(fake)
    assert (out.status, out.attempts, out.triage) == ("failed", 1, None)
    assert out.error == "LLM call failed: RateLimitError (HTTP 429)"
    assert len(fake.calls) == 1


def test_transport_error_on_retry_keeps_first_attempt_usage():
    fake = FakeLLMClient(llm_result("bad", tokens_in=500, tokens_out=100), LLMError("APITimeoutError"))
    out = triage(fake)
    assert (out.status, out.attempts) == ("failed", 2)
    assert (out.tokens_in, out.tokens_out) == (500, 100)


def test_usage_summed_over_attempts():
    fake = FakeLLMClient(llm_result("bad", tokens_in=1000, tokens_out=200, latency_ms=300),
                         llm_result(ok_result().text, tokens_in=1500, tokens_out=250, latency_ms=400))
    out = triage(fake)
    assert (out.tokens_in, out.tokens_out, out.latency_ms) == (2500, 450, 700)
    assert out.cost_usd == pytest.approx((2500 * 0.075 + 450 * 0.30) / 1_000_000)
