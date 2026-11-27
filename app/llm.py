import time
from dataclasses import dataclass
from typing import Protocol

import anthropic
import httpx2
import openai

from app.config import Profile
from app.schema import triage_json_schema

MAX_OUTPUT_TOKENS = 2000


class LLMError(Exception):
    """Transport failure: timeout, connection error, 429 or other non-2xx status."""


@dataclass
class LLMResult:
    text: str
    ok_stop: bool  # False when the output was cut off or refused
    stop_reason: str
    tokens_in: int
    tokens_out: int
    latency_ms: int


class LLMClient(Protocol):
    def complete(self, system: str, messages: list[dict]) -> LLMResult: ...

    def close(self) -> None: ...


def _short_error(exc: Exception) -> str:
    # Status code and class only: provider error bodies can echo the request content.
    status = getattr(exc, "status_code", None)
    return f"{type(exc).__name__} (HTTP {status})" if status else type(exc).__name__


class AnthropicClient:
    def __init__(self, profile: Profile, api_key: str, timeout: float,
                 http_client: httpx2.Client | None = None):
        self.profile = profile
        self.client = anthropic.Anthropic(api_key=api_key, base_url=profile.base_url, timeout=timeout,
                                          max_retries=0, http_client=http_client)

    def complete(self, system: str, messages: list[dict]) -> LLMResult:
        output_config = {"format": {"type": "json_schema", "schema": triage_json_schema()}}
        if self.profile.effort:
            output_config["effort"] = self.profile.effort
        start = time.perf_counter()
        try:
            resp = self.client.messages.create(model=self.profile.model, max_tokens=MAX_OUTPUT_TOKENS,
                                               system=system, messages=messages, output_config=output_config)
        except anthropic.APIError as exc:
            raise LLMError(_short_error(exc)) from exc
        latency_ms = int((time.perf_counter() - start) * 1000)
        text = "".join(block.text for block in resp.content if block.type == "text")
        return LLMResult(text=text, ok_stop=resp.stop_reason == "end_turn", stop_reason=str(resp.stop_reason),
                         tokens_in=resp.usage.input_tokens, tokens_out=resp.usage.output_tokens,
                         latency_ms=latency_ms)

    def close(self) -> None:
        self.client.close()


class OpenAIClient:
    def __init__(self, profile: Profile, api_key: str, timeout: float,
                 http_client: httpx2.Client | None = None):
        self.profile = profile
        self.client = openai.OpenAI(api_key=api_key, base_url=profile.base_url, timeout=timeout,
                                    max_retries=0, http_client=http_client)

    def complete(self, system: str, messages: list[dict]) -> LLMResult:
        response_format = {"type": "json_schema",
                           "json_schema": {"name": "triage", "strict": True, "schema": triage_json_schema()}}
        start = time.perf_counter()
        try:
            resp = self.client.chat.completions.create(
                model=self.profile.model, max_completion_tokens=MAX_OUTPUT_TOKENS,
                messages=[{"role": "system", "content": system}, *messages],
                response_format=response_format)
        except openai.APIError as exc:
            raise LLMError(_short_error(exc)) from exc
        latency_ms = int((time.perf_counter() - start) * 1000)
        choice = resp.choices[0]
        refused = bool(choice.message.refusal)
        return LLMResult(text=choice.message.content or "",
                         ok_stop=choice.finish_reason == "stop" and not refused,
                         stop_reason="refusal" if refused else choice.finish_reason,
                         tokens_in=resp.usage.prompt_tokens, tokens_out=resp.usage.completion_tokens,
                         latency_ms=latency_ms)

    def close(self) -> None:
        self.client.close()


def make_client(profile: Profile, api_key: str, timeout: float) -> LLMClient:
    cls = AnthropicClient if profile.sdk == "anthropic" else OpenAIClient
    return cls(profile, api_key, timeout)
