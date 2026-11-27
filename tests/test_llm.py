"""Real SDK clients with a mocked transport: checks the request we send and how responses map."""
import json

import httpx2
import pytest

from app.config import PROFILES
from app.llm import AnthropicClient, LLMError, OpenAIClient, make_client
from tests.conftest import valid_triage

TRIAGE_TEXT = json.dumps(valid_triage())
MESSAGES = [{"role": "user", "content": "email"}]


class Recorder:
    def __init__(self, respond):
        self.respond = respond
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.respond(request)

    def body(self, i: int = 0) -> dict:
        return json.loads(self.requests[i].content)


def anthropic_response(text=TRIAGE_TEXT, stop_reason="end_turn"):
    return lambda request: httpx2.Response(200, json={
        "id": "msg_1", "type": "message", "role": "assistant", "model": "kimi-k3.1-pro",
        "content": [{"type": "text", "text": text}], "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 1200, "output_tokens": 300}})


def openai_response(text=TRIAGE_TEXT, finish_reason="stop", refusal=None):
    return lambda request: httpx2.Response(200, json={
        "id": "c1", "object": "chat.completion", "created": 0, "model": "openai/gpt-oss-20b",
        "choices": [{"index": 0, "finish_reason": finish_reason,
                     "message": {"role": "assistant", "content": text, "refusal": refusal}}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 250, "total_tokens": 1150}})


def kimi(recorder) -> AnthropicClient:
    return AnthropicClient(PROFILES["kimi"], "k", 5, http_client=httpx2.Client(transport=httpx2.MockTransport(recorder)))


def groq(recorder) -> OpenAIClient:
    return OpenAIClient(PROFILES["groq"], "g", 5, http_client=httpx2.Client(transport=httpx2.MockTransport(recorder)))


def test_kimi_request_shape_and_result():
    rec = Recorder(anthropic_response())
    result = kimi(rec).complete("sys", MESSAGES)
    req = rec.requests[0]
    assert str(req.url) == "https://api.moonshot.ai/anthropic/v1/messages"
    body = rec.body()
    assert body["model"] == "kimi-k3.1-pro"
    assert body["system"] == "sys"
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert body["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert "tools" not in body
    assert (result.text, result.ok_stop, result.tokens_in, result.tokens_out) == (TRIAGE_TEXT, True, 1200, 300)


def test_claude_profile_has_no_effort_and_uses_anthropic_url():
    rec = Recorder(anthropic_response())
    client = AnthropicClient(PROFILES["claude"], "c", 5,
                             http_client=httpx2.Client(transport=httpx2.MockTransport(rec)))
    client.complete("sys", MESSAGES)
    assert str(rec.requests[0].url) == "https://api.anthropic.com/v1/messages"
    assert "effort" not in rec.body()["output_config"]


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal"])
def test_kimi_bad_stop_reason_flagged(stop_reason):
    result = kimi(Recorder(anthropic_response(stop_reason=stop_reason))).complete("sys", MESSAGES)
    assert result.ok_stop is False
    assert result.stop_reason == stop_reason


def test_groq_request_shape_and_result():
    rec = Recorder(openai_response())
    result = groq(rec).complete("sys", MESSAGES)
    assert str(rec.requests[0].url) == "https://api.groq.com/openai/v1/chat/completions"
    body = rec.body()
    assert body["model"] == "openai/gpt-oss-20b"
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["messages"][1] == MESSAGES[0]
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    assert "tools" not in body
    assert (result.text, result.ok_stop, result.tokens_in, result.tokens_out) == (TRIAGE_TEXT, True, 900, 250)


def test_groq_length_cutoff_flagged():
    result = groq(Recorder(openai_response(finish_reason="length"))).complete("sys", MESSAGES)
    assert result.ok_stop is False and result.stop_reason == "length"


def test_groq_refusal_flagged():
    result = groq(Recorder(openai_response(text=None, refusal="I can't help"))).complete("sys", MESSAGES)
    assert result.ok_stop is False and result.stop_reason == "refusal" and result.text == ""


def status(code):
    return lambda request: httpx2.Response(code, json={"error": {"message": "secret body text"}})


def timeout(request):
    raise httpx2.ReadTimeout("timed out", request=request)


@pytest.mark.parametrize("make", [kimi, groq])
@pytest.mark.parametrize("respond", [status(500), status(429), status(503), timeout])
def test_transport_errors_become_llm_error_without_sdk_retry(make, respond):
    rec = Recorder(respond)
    with pytest.raises(LLMError) as info:
        make(rec).complete("sys", MESSAGES)
    assert len(rec.requests) == 1  # max_retries=0: retries happen only in triage.py
    assert "secret body text" not in str(info.value)


def test_make_client_picks_sdk_by_profile():
    assert isinstance(make_client(PROFILES["kimi"], "k", 5), AnthropicClient)
    assert isinstance(make_client(PROFILES["claude"], "k", 5), AnthropicClient)
    assert isinstance(make_client(PROFILES["groq"], "k", 5), OpenAIClient)
    assert isinstance(make_client(PROFILES["grok"], "k", 5), OpenAIClient)
