"""Part 7: decide from a few headers whether a Gmail message may be read, and turn a raw message
into an InboundEmail. Pure functions, no network."""
import email
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

from app.schema import InboundEmail

# The only headers fetched before the sender filter; subject and body are never among them.
HEADER_FIELDS = "FROM AUTO-SUBMITTED PRECEDENCE LIST-UNSUBSCRIBE"
MAX_BODY = 10000
MAX_SUBJECT = 300
MAX_MESSAGE_ID = 998  # the InboundEmail limit
EMPTY_BODY = "(no text content)"
AUTOMATED_PRECEDENCE = ("bulk", "list", "junk")


class ParseError(Exception):
    """Holds only the error type: details may hold email text."""


def _sender(msg: EmailMessage) -> tuple[str, str]:
    """(display name, lower-cased address), or empty strings unless From holds exactly one full address.
    Both the filter and the parser use this, so they always agree on who the sender is."""
    header = msg["From"]
    addresses = header.addresses if header is not None else ()
    address = addresses[0].addr_spec.strip().lower() if len(addresses) == 1 else ""
    if "@" not in address:
        return "", ""
    return addresses[0].display_name, address


def skip_reason(header_bytes: bytes, own_address: str, inbound_from: tuple[str, ...] | str) -> str | None:
    """Why a message must not be read past these headers, or None if it may be read."""
    try:
        headers = email.message_from_bytes(header_bytes, policy=policy.default)
        _, address = _sender(headers)
        auto = str(headers.get("Auto-Submitted", "no")).strip().lower()
        precedence = str(headers.get("Precedence", "")).strip().lower()
        unsubscribe = headers.get("List-Unsubscribe") is not None
    except Exception:  # the email package can raise many types on malformed headers
        return "unreadable"
    if address == own_address:
        return "self"
    if auto != "no" or precedence in AUTOMATED_PRECEDENCE or unsubscribe:
        return "automated"
    if not address or (inbound_from != "*" and address not in inbound_from):
        return "sender"
    return None


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "head"}
    BREAKS = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)  # entities such as &amp; become text
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in self.BREAKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    lines = (" ".join(line.split()) for line in "".join(extractor.parts).splitlines())
    return "\n".join(line for line in lines if line)


def _content(part: EmailMessage) -> str:
    try:
        return part.get_content()
    except LookupError:  # an unknown charset name
        return (part.get_payload(decode=True) or b"").decode("utf-8", errors="replace")


def _body_text(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain",))
    if part is not None:
        return _content(part)
    part = msg.get_body(preferencelist=("html",))
    return html_to_text(_content(part)) if part is not None else ""


def _date(msg: EmailMessage) -> datetime | None:
    value = msg.get("Date")
    try:
        return parsedate_to_datetime(str(value)) if value else None
    except (TypeError, ValueError):
        return None


def parse_message(raw: bytes, uidvalidity: int, uid: int) -> InboundEmail:
    try:
        msg = email.message_from_bytes(raw, policy=policy.default)  # decodes RFC 2047 headers
        name, address = _sender(msg)
        # A stable stand-in keeps the app's Message-ID dedupe working across restarts.
        message_id = str(msg.get("Message-ID") or "").strip()
        if not message_id or len(message_id) > MAX_MESSAGE_ID:
            message_id = f"<uid-{uidvalidity}-{uid}@email-triage.local>"
        return InboundEmail(
            message_id=message_id,
            from_email=address,
            from_name=name or None,
            subject=str(msg.get("Subject") or "").strip()[:MAX_SUBJECT],
            body=(_body_text(msg).strip() or EMPTY_BODY)[:MAX_BODY],
            received_at=_date(msg),
        )
    except Exception as exc:  # one bad message must never stop the poller; the type alone is safe to log
        raise ParseError(type(exc).__name__) from exc
