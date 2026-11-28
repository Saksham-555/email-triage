"""Reply sending. DryRunSender only records the reply; SmtpSender also sends it through Gmail.
Both write the outbox table row and outbox/<ticket_id>.txt."""
import logging
import smtplib
import sqlite3
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Protocol

from app import store

log = logging.getLogger("email_triage")

OUTBOX_DIR = "outbox"
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
# The server explicitly refused the message, so it was not sent.
REFUSED = (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError)
DELIVERY_UNKNOWN = "delivery unknown, check Gmail Sent before re-sending"


class SendError(Exception):
    """The reply was not sent (or may not have been). The message never holds email text or secrets."""


class DeliveryUnknown(SendError):
    """The connection broke after the message was handed to Gmail: it may have been delivered."""


class Sender(Protocol):
    def send(self, ticket_id: int, to: str, subject: str, message_id: str, body: str) -> None: ...


def reply_subject(subject: str) -> str:
    subject = subject.strip()
    return subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()


def angle(message_id: str) -> str:
    message_id = message_id.strip()
    return message_id if message_id.startswith("<") else f"<{message_id.strip('<>')}>"


def _build_message(to: str, subject: str, message_id: str, body: str, sender: str | None = None) -> EmailMessage:
    try:
        msg = EmailMessage()  # rejects a CR or LF in a header, so a header cannot be injected
        if sender:
            msg["From"] = sender
            msg["Date"] = formatdate()
            msg["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2])
        msg["To"] = to
        msg["Subject"] = reply_subject(subject)
        msg["In-Reply-To"] = angle(message_id)
        msg["References"] = angle(message_id)
        msg.set_content(body, cte="8bit")  # readable UTF-8, not quoted-printable
    except ValueError as exc:
        raise SendError(type(exc).__name__) from exc
    return msg


def _record(db_path: str, outbox_dir: Path, ticket_id: int, msg: EmailMessage, body: str) -> None:
    # The row comes first: its UNIQUE ticket_id stops a second send before any file is touched.
    try:
        store.add_outbox(db_path, ticket_id, str(msg["To"]), str(msg["Subject"]), str(msg["In-Reply-To"]), body)
    except sqlite3.Error as exc:
        raise SendError(type(exc).__name__) from exc
    try:
        outbox_dir.mkdir(exist_ok=True)
        # as_bytes: as_string would re-encode an 8bit UTF-8 body as base64.
        (outbox_dir / f"{ticket_id}.txt").write_bytes(msg.as_bytes())
    except OSError as exc:
        store.delete_outbox(db_path, ticket_id)  # no file means not sent
        raise SendError(type(exc).__name__) from exc


class DryRunSender:
    def __init__(self, db_path: str, outbox_dir: str = OUTBOX_DIR):
        self.db_path = db_path
        self.outbox_dir = Path(outbox_dir)

    def send(self, ticket_id: int, to: str, subject: str, message_id: str, body: str) -> None:
        msg = _build_message(to, subject, message_id, body)
        _record(self.db_path, self.outbox_dir, ticket_id, msg, body)


class SmtpSender:
    """Sends through Gmail SMTP with an app password, only to allowlisted addresses."""

    def __init__(self, db_path: str, address: str, password: str, allowlist: tuple[str, ...],
                 timeout_seconds: float, outbox_dir: str = OUTBOX_DIR):
        self.db_path = db_path
        self.address = address
        self.password = password
        self.allowlist = allowlist
        self.timeout_seconds = timeout_seconds
        self.outbox_dir = Path(outbox_dir)

    def __repr__(self) -> str:
        return "SmtpSender()"  # never show the password

    def send(self, ticket_id: int, to: str, subject: str, message_id: str, body: str) -> None:
        if to.strip().lower() not in self.allowlist:
            raise SendError("recipient not on allowlist")
        msg = _build_message(to, subject, message_id, body, sender=self.address)
        # Recorded before sending: the UNIQUE outbox row is what stops a second send.
        _record(self.db_path, self.outbox_dir, ticket_id, msg, body)
        try:
            # A verifying context: the certificate and hostname are checked before the password is sent.
            smtp = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=self.timeout_seconds,
                                    context=ssl.create_default_context())
        except OSError as exc:
            self._not_sent(ticket_id)
            raise SendError(type(exc).__name__) from exc
        try:
            self._deliver(smtp, ticket_id, msg)
        finally:
            try:
                smtp.quit()
            except (smtplib.SMTPException, OSError):
                smtp.close()  # the outcome is already decided; a failed QUIT changes nothing

    def _deliver(self, smtp: smtplib.SMTP, ticket_id: int, msg: EmailMessage) -> None:
        try:
            smtp.login(self.address, self.password)
        except (smtplib.SMTPException, OSError) as exc:  # nothing was sent yet
            self._not_sent(ticket_id)
            raise SendError(type(exc).__name__) from exc
        try:
            smtp.send_message(msg, mail_options=["BODY=8BITMIME"])
        except REFUSED as exc:
            self._not_sent(ticket_id)
            raise SendError(type(exc).__name__) from exc
        except (smtplib.SMTPException, OSError) as exc:
            # The connection broke while sending: Gmail may have delivered it. Keep the outbox row so
            # it can never be sent again, and mark it so approving again never shows it as Sent.
            store.mark_delivery_unknown(self.db_path, ticket_id)
            log.warning("ticket_id=%s smtp %s: %s", ticket_id, DELIVERY_UNKNOWN, type(exc).__name__)
            raise DeliveryUnknown(DELIVERY_UNKNOWN) from exc

    def _not_sent(self, ticket_id: int) -> None:
        store.delete_outbox(self.db_path, ticket_id)
        (self.outbox_dir / f"{ticket_id}.txt").unlink(missing_ok=True)
