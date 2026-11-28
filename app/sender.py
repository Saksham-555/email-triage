"""Reply sending. Only a dry run exists: the reply is written to the outbox table and outbox/<ticket_id>.txt."""
import sqlite3
from email.message import EmailMessage
from pathlib import Path

from app import store

OUTBOX_DIR = "outbox"


class SendError(Exception):
    """The reply was not sent. The message holds only the error type: details may hold email text."""


def reply_subject(subject: str) -> str:
    subject = subject.strip()
    return subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()


def angle(message_id: str) -> str:
    message_id = message_id.strip()
    return message_id if message_id.startswith("<") else f"<{message_id.strip('<>')}>"


class DryRunSender:
    def __init__(self, db_path: str, outbox_dir: str = OUTBOX_DIR):
        self.db_path = db_path
        self.outbox_dir = Path(outbox_dir)

    def send(self, ticket_id: int, to: str, subject: str, message_id: str, body: str) -> None:
        try:
            msg = EmailMessage()  # rejects a CR or LF in a header, so a header cannot be injected
            msg["To"] = to
            msg["Subject"] = reply_subject(subject)
            msg["In-Reply-To"] = angle(message_id)
            msg["References"] = angle(message_id)
            msg.set_content(body, cte="8bit")  # readable UTF-8, not quoted-printable
        except ValueError as exc:
            raise SendError(type(exc).__name__) from exc
        # The row comes first: its UNIQUE ticket_id stops a second send before any file is touched.
        try:
            store.add_outbox(self.db_path, ticket_id, to, str(msg["Subject"]), str(msg["In-Reply-To"]), body)
        except sqlite3.Error as exc:
            raise SendError(type(exc).__name__) from exc
        try:
            self.outbox_dir.mkdir(exist_ok=True)
            # as_bytes: as_string would re-encode an 8bit UTF-8 body as base64.
            (self.outbox_dir / f"{ticket_id}.txt").write_bytes(msg.as_bytes())
        except OSError as exc:
            store.delete_outbox(self.db_path, ticket_id)  # no file means not sent
            raise SendError(type(exc).__name__) from exc
