"""Parser for evals/LABELS.md, the single source of truth for the eval labels."""
import re
from dataclasses import dataclass
from typing import get_args

from app.schema import Category, SubReason, Urgency

_HEADING = re.compile(r"^###\s+(e\d+)(?:\s*\((.*)\))?\s*$")
_FIELD = re.compile(r"^- (\w+):[ \t]?(.*)$")
_FROM = re.compile(r"^(.*?)\s*<([^<>\s]+@[^<>\s]+)>$")
FIELDS = ("from", "subject", "body", "category", "sub_reason", "urgency", "escalate")
NO_SUBJECT = "(no subject)"


@dataclass(frozen=True)
class EvalEmail:
    id: str
    note: str
    from_name: str
    from_email: str
    subject: str
    body: str
    category: str
    sub_reason: str | None
    urgency: str
    escalate: bool


def _choice(email_id: str, name: str, value: str, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise ValueError(f"{email_id}: {name} must be one of {', '.join(allowed)}")
    return value


def _build(email_id: str, note: str, raw: dict[str, list[str]]) -> EvalEmail:
    fields = {name: "\n".join(lines).strip() for name, lines in raw.items()}
    missing = [name for name in FIELDS if name not in fields]
    if missing:
        raise ValueError(f"{email_id}: missing {', '.join(missing)}")
    sender = _FROM.match(fields["from"])
    if not sender:
        raise ValueError(f"{email_id}: from must look like Name <address>")
    sub_reason = fields["sub_reason"]
    return EvalEmail(
        id=email_id,
        note=note,
        from_name=sender.group(1),
        from_email=sender.group(2),
        # The app receives an empty subject in this case, which is what the eval should test.
        subject="" if fields["subject"] == NO_SUBJECT else fields["subject"],
        body=fields["body"],
        category=_choice(email_id, "category", fields["category"], get_args(Category)),
        sub_reason=None if sub_reason == "none" else _choice(email_id, "sub_reason", sub_reason,
                                                             get_args(SubReason)),
        urgency=_choice(email_id, "urgency", fields["urgency"], get_args(Urgency)),
        escalate=_choice(email_id, "escalate", fields["escalate"], ("yes", "no")) == "yes",
    )


def parse_labels(text: str) -> list[EvalEmail]:
    """Each email is a '### eNN' heading followed by '- name: value' lines.
    Indented or blank lines continue the previous field (multi-line bodies)."""
    emails: list[EvalEmail] = []
    current: tuple[str, str] | None = None
    raw: dict[str, list[str]] = {}
    field = None

    def flush() -> None:
        if current:
            emails.append(_build(*current, raw))

    for line in text.splitlines():
        heading = _HEADING.match(line)
        if heading:
            flush()
            current, raw, field = (heading.group(1), heading.group(2) or ""), {}, None
            continue
        if current is None:
            continue  # intro text before the first email
        match = _FIELD.match(line)
        if match:
            field = match.group(1)
            if field not in FIELDS or field in raw:
                raise ValueError(f"{current[0]}: unexpected or repeated field {field}")
            raw[field] = [match.group(2)]
        elif field and (not line.strip() or line[0] in " \t"):
            raw[field].append(line.strip())
        else:
            raise ValueError(f"{current[0]}: unexpected line")
    flush()

    ids = [e.id for e in emails]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate email id")
    return emails
