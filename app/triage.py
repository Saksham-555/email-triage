from dataclasses import dataclass

from pydantic import ValidationError

from app.config import Profile
from app.llm import LLMClient, LLMError
from app.prompts import retry_message, system_prompt, user_message
from app.schema import InboundEmail, Triage

MAX_ATTEMPTS = 2


@dataclass
class TriageOutcome:
    status: str  # "triaged" or "failed"
    attempts: int
    triage: Triage | None
    error: str | None
    tokens_in: int
    tokens_out: int
    cost_usd: float
    latency_ms: int


def _field(loc: tuple) -> str:
    # An unknown key in loc was chosen by the model (extra_forbidden), so it is not echoed.
    return str(loc[0]) if loc and loc[0] in Triage.model_fields else "output"


def _describe(exc: ValidationError) -> str:
    # Field and message only; the input values would echo model output into logs and the DB.
    return "; ".join(f"{_field(e['loc'])}: {e['msg']}" for e in exc.errors())


def run_triage(email: InboundEmail, client: LLMClient, profile: Profile, company: str) -> TriageOutcome:
    system = system_prompt(company)
    messages = [{"role": "user", "content": user_message(email)}]
    tokens_in = tokens_out = latency_ms = 0
    error = ""

    def outcome(status: str, attempts: int, triage: Triage | None, err: str | None) -> TriageOutcome:
        return TriageOutcome(status, attempts, triage, err, tokens_in, tokens_out,
                             profile.cost(tokens_in, tokens_out), latency_ms)

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            result = client.complete(system, messages)
        except LLMError as exc:
            return outcome("failed", attempt, None, f"LLM call failed: {exc}")
        tokens_in += result.tokens_in
        tokens_out += result.tokens_out
        latency_ms += result.latency_ms

        if not result.ok_stop:
            error = f"output stopped early (stop reason: {result.stop_reason})"
        else:
            try:
                return outcome("triaged", attempt, Triage.model_validate_json(result.text), None)
            except ValidationError as exc:
                error = _describe(exc)

        messages += [{"role": "assistant", "content": result.text or "(empty)"},
                     {"role": "user", "content": retry_message(error)}]

    return outcome("failed", MAX_ATTEMPTS, None, f"invalid output after {MAX_ATTEMPTS} attempts: {error}")
