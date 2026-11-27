"""Policy rules applied in code after a valid Triage. Pure functions: they never change the draft."""
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.schema import InboundEmail, Triage

LOW_CONFIDENCE = 0.6
ESCALATE_CATEGORIES = {"compliance_consent", "cancellation"}

# Whole phrases only (word boundaries), so "leads stopped coming" or "stop by our office" do not match.
# ['’] accepts the curly apostrophe phones type.
_OPT_OUT = re.compile(
    r"\b(?:unsubscribed?|opt[\s-]+out|(?:do\s+not|don['’]t|never)\s+(?:call|contact|email|text)|remove\s+me"
    r"|take\s+(?:me|us|him|her|them)\s+off|stop\s+(?:texting|calling|emailing))\b",
    re.IGNORECASE)
_JUST_STOP = re.compile(r"stop[.!]*", re.IGNORECASE)
_PROMISE = re.compile(
    r"\b(?:we(?:\s+will|['’]ll)\s+(?:refund|credit|replace|reimburse)"
    r"|(?:refund|credit|replacement)\s+(?:has\s+been|will\s+be|is\s+being)\s+(?:issued|applied|processed|sent)"
    r"|guaranteed|we\s+guarantee|you\s+will\s+earn)\b",
    re.IGNORECASE)
_ROI = re.compile(
    r"\bROI\b|\breturn\s+on\s+(?:your\s+)?investment\b|\d+(?:\.\d+)?\s*(?:%|percent)\s+(?:return|roi)\b",
    re.IGNORECASE)
_LINK = re.compile(r"https?://[^\s<>\"'()\[\]]+", re.IGNORECASE)


@dataclass(frozen=True)
class PolicyResult:
    triage: Triage | None
    review_status: str
    flags: list[str]


def _first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def is_opt_out(email: InboundEmail) -> bool:
    # Only the first non-empty line must be "STOP", so a phone signature after it still counts.
    return bool(_JUST_STOP.fullmatch(_first_line(email.body)) or _OPT_OUT.search(email.subject)
                or _OPT_OUT.search(email.body))


def _domain_allowed(url: str, allowed_domains: tuple[str, ...]) -> bool:
    host = (urlsplit(url).hostname or "").rstrip(".")
    return bool(host) and any(host == d or host.endswith("." + d) for d in allowed_domains)


def draft_flags(draft: str, allowed_domains: tuple[str, ...]) -> list[str]:
    flags = []
    if _PROMISE.search(draft):
        flags.append("promise_language")
    if _ROI.search(draft):
        flags.append("roi_claim")
    if any(not _domain_allowed(url, allowed_domains) for url in _LINK.findall(draft)):
        flags.append("unknown_link")
    return flags


def apply_policy(email: InboundEmail, triage: Triage | None, allowed_domains: tuple[str, ...]) -> PolicyResult:
    if triage is None:
        # No triage to override, but an opt-out still has to stand out to the human.
        return PolicyResult(None, "Needs human", ["opt_out"] if is_opt_out(email) else [])
    flags = []
    if is_opt_out(email):
        triage = triage.model_copy(update={"category": "compliance_consent", "urgency": "urgent",
                                           "sub_reason": None})
        flags.append("opt_out")
    if triage.injection_suspected:
        flags.append("injection_suspected")
    if triage.confidence < LOW_CONFIDENCE:
        flags.append("low_confidence")
    flags += draft_flags(triage.draft_reply, allowed_domains)
    escalate = bool(flags) or triage.category in ESCALATE_CATEGORIES
    return PolicyResult(triage, "Escalated" if escalate else "Needs review", flags)
