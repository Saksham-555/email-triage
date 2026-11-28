"""Part 5: the dry-run sender writes an outbox row and outbox/<ticket_id>.txt."""
import logging
import sqlite3
import ssl

import pytest

from app import sender, store
from app.sender import DeliveryUnknown, DryRunSender, SendError, SmtpSender


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "s.db")
    store.init_db(path)
    return path


def test_writes_file_and_row_with_reply_headers(db, tmp_path):
    DryRunSender(db, str(tmp_path / "outbox")).send(7, "client@example.com", "Invoice", "<abc@example.com>",
                                                    "Hi, the edited reply.")
    text = (tmp_path / "outbox" / "7.txt").read_text(encoding="utf-8")
    assert "To: client@example.com\n" in text
    assert "Subject: Re: Invoice\n" in text
    assert "In-Reply-To: <abc@example.com>\n" in text
    assert "References: <abc@example.com>\n" in text
    assert text.rstrip().endswith("Hi, the edited reply.")
    row = store.get_outbox(db, 7)
    assert (row["to_email"], row["subject"], row["in_reply_to"], row["body"]) == (
        "client@example.com", "Re: Invoice", "<abc@example.com>", "Hi, the edited reply.")


def test_file_is_readable_utf8_not_quoted_printable(db, tmp_path):
    body = "We’ll check your leads today. " * 4  # a curly apostrophe and a line over 78 characters
    DryRunSender(db, str(tmp_path / "outbox")).send(7, "client@example.com", "Invoice", "<abc@example.com>", body)
    text = (tmp_path / "outbox" / "7.txt").read_text(encoding="utf-8")
    assert "Content-Transfer-Encoding: 8bit\n" in text
    assert "We’ll check your leads today." in text
    assert body.strip() in text


@pytest.mark.parametrize("subject, expected", [("Re: Invoice", "Re: Invoice"), ("RE: x", "RE: x"),
                                               ("", "Re:"), ("  Leads ", "Re: Leads")])
def test_reply_subject_not_doubled(subject, expected):
    assert sender.reply_subject(subject) == expected


@pytest.mark.parametrize("message_id, expected", [("<a@b>", "<a@b>"), ("a@b", "<a@b>"), (" <a@b> ", "<a@b>")])
def test_message_id_has_angle_brackets(message_id, expected):
    assert sender.angle(message_id) == expected


def test_header_injection_is_a_send_failure_and_leaves_nothing(db, tmp_path):
    with pytest.raises(SendError, match="ValueError"):
        DryRunSender(db, str(tmp_path / "outbox")).send(7, "client@example.com", "Hi\nBcc: evil@example.com",
                                                        "<abc@example.com>", "body")
    assert store.get_outbox(db, 7) is None
    assert not (tmp_path / "outbox" / "7.txt").exists()


def test_second_send_for_same_ticket_fails_and_keeps_first(db, tmp_path):
    s = DryRunSender(db, str(tmp_path / "outbox"))
    s.send(7, "client@example.com", "Invoice", "<abc@example.com>", "first")
    with pytest.raises(SendError, match="IntegrityError"):
        s.send(7, "client@example.com", "Invoice", "<abc@example.com>", "second")
    assert store.get_outbox(db, 7)["body"] == "first"


def test_second_send_does_not_touch_the_first_file(db, tmp_path):
    s = DryRunSender(db, str(tmp_path / "outbox"))
    s.send(7, "client@example.com", "Invoice", "<abc@example.com>", "first")
    with pytest.raises(SendError):
        s.send(7, "client@example.com", "Invoice", "<abc@example.com>", "second")
    assert (tmp_path / "outbox" / "7.txt").read_text(encoding="utf-8").rstrip().endswith("first")


def test_file_failure_removes_the_row(db, tmp_path):
    blocker = tmp_path / "outbox"
    blocker.write_text("a file where the folder should be")
    with pytest.raises(SendError):
        DryRunSender(db, str(blocker)).send(7, "client@example.com", "Invoice", "<a@b>", "body")
    assert store.get_outbox(db, 7) is None


# SmtpSender (Part 7): smtplib.SMTP_SSL is replaced by FakeSMTP, so nothing leaves the machine.

OWN = "support@gmail.test"
PASSWORD = "abcd efgh ijkl mnop"


def smtp_sender(db, tmp_path, allowlist=("client@example.com",)) -> SmtpSender:
    return SmtpSender(db, OWN, PASSWORD, allowlist, 5, str(tmp_path / "outbox"))


def send(s: SmtpSender, ticket_id=7, to="client@example.com", body="We’ll check your leads today."):
    s.send(ticket_id, to, "Invoice", "<abc@example.com>", body)


def test_smtp_sends_the_reply_through_gmail(db, tmp_path, fake_smtp):
    send(smtp_sender(db, tmp_path), to="Client@Example.com")
    assert fake_smtp.connections == [("smtp.gmail.com", 465, 5)]
    assert fake_smtp.logins == [(OWN, PASSWORD)]
    [(msg, options)] = fake_smtp.sent
    assert options == ["BODY=8BITMIME"]
    assert (msg["From"], msg["To"], msg["Subject"]) == (OWN, "Client@Example.com", "Re: Invoice")
    assert msg["In-Reply-To"] == msg["References"] == "<abc@example.com>"
    assert msg["Date"] and msg["Message-ID"].endswith("@gmail.test>")
    assert msg.get_content().strip() == "We’ll check your leads today."
    assert msg["Content-Transfer-Encoding"] == "8bit"
    # The audit copy is the same message, and the row was written.
    text = (tmp_path / "outbox" / "7.txt").read_text(encoding="utf-8")
    assert f"From: {OWN}\n" in text and "We’ll check your leads today." in text
    assert store.get_outbox(db, 7)["to_email"] == "Client@Example.com"


def test_recipient_not_on_allowlist_is_never_contacted(db, tmp_path, fake_smtp):
    with pytest.raises(SendError, match="^recipient not on allowlist$"):
        send(smtp_sender(db, tmp_path), to="real.client@customer.test")
    assert fake_smtp.connections == []
    assert store.get_outbox(db, 7) is None
    assert not (tmp_path / "outbox" / "7.txt").exists()


def test_second_send_for_a_ticket_stops_before_smtp(db, tmp_path, fake_smtp):
    s = smtp_sender(db, tmp_path)
    send(s, body="first")
    with pytest.raises(SendError, match="IntegrityError"):
        send(s, body="second")
    assert len(fake_smtp.connections) == 1 and len(fake_smtp.sent) == 1
    assert store.get_outbox(db, 7)["body"] == "first"


@pytest.mark.parametrize("fail, error", [("connect", "OSError"), ("login", "SMTPAuthenticationError"),
                                         ("refused", "SMTPRecipientsRefused")])
def test_definitely_not_sent_leaves_nothing_and_can_send_again(db, tmp_path, fake_smtp, fail, error):
    s = smtp_sender(db, tmp_path)
    fake_smtp.fail = fail
    with pytest.raises(SendError, match=f"^{error}$"):
        send(s)
    assert store.get_outbox(db, 7) is None
    assert not (tmp_path / "outbox" / "7.txt").exists()
    fake_smtp.fail = None
    send(s)
    assert len(fake_smtp.sent) == 1


def test_smtp_checks_the_gmail_certificate_and_hostname(db, tmp_path, fake_smtp):
    send(smtp_sender(db, tmp_path))
    [context] = fake_smtp.contexts
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is True


def test_old_outbox_table_gains_delivery_unknown_column_and_keeps_rows(tmp_path):
    path = str(tmp_path / "old.db")
    old_schema = store.OUTBOX_SCHEMA.replace(",\n    delivery_unknown_at TEXT", "")
    assert "delivery_unknown_at" not in old_schema
    conn = sqlite3.connect(path)
    with conn:
        conn.execute(old_schema)
        conn.execute("INSERT INTO outbox (ticket_id, to_email, subject, in_reply_to, body, created_at)"
                     " VALUES (3, 'a@x.com', 'Re: s', '<m@x>', 'b', '2026-11-27T00:00:00+00:00')")
    conn.close()
    store.init_db(path)
    store.init_db(path)  # running again is harmless
    assert store.get_outbox(path, 3)["body"] == "b"
    assert store.get_outbox(path, 3)["delivery_unknown_at"] is None
    store.mark_delivery_unknown(path, 3)
    assert store.get_outbox(path, 3)["delivery_unknown_at"] is not None


def test_connection_lost_while_sending_may_have_sent_so_never_sends_again(db, tmp_path, fake_smtp, caplog):
    s = smtp_sender(db, tmp_path)
    fake_smtp.fail = "disconnect"
    with pytest.raises(DeliveryUnknown, match="^delivery unknown, check Gmail Sent before re-sending$"):
        send(s)
    assert store.get_outbox(db, 7)["delivery_unknown_at"] is not None
    assert (tmp_path / "outbox" / "7.txt").exists()
    fake_smtp.fail = None
    with pytest.raises(SendError, match="IntegrityError"):
        send(s)
    assert len(fake_smtp.connections) == 1


def test_failed_quit_after_a_send_is_still_a_send(db, tmp_path, fake_smtp):
    fake_smtp.fail = "quit"
    send(smtp_sender(db, tmp_path))
    assert len(fake_smtp.sent) == 1 and store.get_outbox(db, 7) is not None


@pytest.mark.parametrize("fail", ["login", "disconnect"])
def test_password_and_body_never_in_errors_or_logs(db, tmp_path, fake_smtp, caplog, fail):
    s = smtp_sender(db, tmp_path)
    fake_smtp.fail = fail
    with caplog.at_level(logging.DEBUG), pytest.raises(SendError) as info:
        send(s, body="private reply text")
    for secret in (PASSWORD, "private reply text"):
        assert secret not in str(info.value) and secret not in caplog.text
    assert PASSWORD not in repr(s)
