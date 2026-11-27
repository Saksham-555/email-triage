import logging
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

log = logging.getLogger(__name__)

Category = Literal["lead_quality", "appointments", "billing", "campaign_changes",
                   "account_tech", "compliance_consent", "cancellation", "other"]
SubReason = Literal["invalid_contact", "duplicate", "out_of_criteria",
                    "consumer_denies", "language", "general_complaint"]
Urgency = Literal["low", "medium", "high", "urgent"]
Sentiment = Literal["negative", "neutral", "positive"]


class InboundEmail(BaseModel):
    message_id: str = Field(min_length=1, max_length=998)
    from_email: str
    from_name: str | None = None
    subject: str = Field(default="", max_length=300)
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10000)]
    thread_id: str | None = None
    received_at: datetime | None = None

    @field_validator("from_email")
    @classmethod
    def _has_at(cls, value: str) -> str:
        if "@" not in value:
            raise ValueError("from_email must contain '@'")
        return value


class Triage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Category
    sub_reason: SubReason | None
    urgency: Urgency
    sentiment: Sentiment
    injection_suspected: bool
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=200)
    summary: str = Field(max_length=300)
    draft_reply: str = Field(max_length=1800)

    @model_validator(mode="before")
    @classmethod
    def _clear_stray_sub_reason(cls, data: Any) -> Any:
        # Model output can be any JSON value; non-objects are left for pydantic to reject.
        if not isinstance(data, dict):
            return data
        category = str(data.get("category", "")).lower()
        if category != "lead_quality" and data.get("sub_reason") is not None:
            # No values here: category and sub_reason are model output.
            log.warning("sub_reason cleared because category is not lead_quality")
            data = {**data, "sub_reason": None}
        return data

    @field_validator("category", "urgency", "sentiment", mode="before")
    @classmethod
    def _lower(cls, value: Any) -> Any:
        return value.lower() if isinstance(value, str) else value


# Strict-mode JSON schema (Groq strict, Anthropic output_config) rejects length and range
# keywords, so they are removed here; pydantic still enforces them after the call.
_UNSUPPORTED_KEYWORDS = {"minLength", "maxLength", "minimum", "maximum", "title", "default"}


def _strip(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _strip(v) for k, v in node.items() if k not in _UNSUPPORTED_KEYWORDS}
    if isinstance(node, list):
        return [_strip(v) for v in node]
    return node


def triage_json_schema() -> dict:
    schema = _strip(Triage.model_json_schema())
    schema["required"] = list(schema["properties"])
    schema["additionalProperties"] = False
    return schema
