"""Part 5: the dry-run sender writes an outbox row and outbox/<ticket_id>.txt."""
import pytest

from app import sender, store
from app.sender import DryRunSender, SendError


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
