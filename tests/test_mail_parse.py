"""Part 7: turning raw Gmail messages into InboundEmail, and the header-only sender filter."""
from datetime import datetime, timedelta, timezone

import pytest

from app.mail_parse import EMPTY_BODY, ParseError, html_to_text, parse_message, skip_reason

OWN = "support@gmail.test"
ALLOWED = ("client.one@example.com", "client2@example.com")


def raw(*header_lines: str, body: bytes = b"Hello, the leads from Tuesday had bad numbers.") -> bytes:
    return "\r\n".join(header_lines).encode() + b"\r\n\r\n" + body


PLAIN = raw("From: Dana Ruiz <Client.One@example.com>", "To: support@gmail.test", "Subject: Bad leads",
            "Date: Thu, 27 Nov 2026 10:00:00 +0530", "Message-ID: <m1@example.com>",
            "Content-Type: text/plain; charset=utf-8")

MULTIPART = raw(
    "From: client2@example.com", "Subject: Invoice", "Message-ID: <m2@example.com>", "MIME-Version: 1.0",
    'Content-Type: multipart/alternative; boundary="XX"',
    body=(b"--XX\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nPlain version.\r\n"
          b"--XX\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p>HTML version.</p>\r\n--XX--\r\n"))

HTML_ONLY = raw(
    "From: client2@example.com", "Subject: Leads", "Message-ID: <m3@example.com>",
    "Content-Type: text/html; charset=utf-8",
    body=(b"<html><head><title>T</title><style>p{color:red}</style></head><body>"
          b"<p>Hi team,</p><p>Leads &amp; calls<br>are down &gt; 50.</p><script>alert(1)</script></body></html>"))


def test_plain_text_email():
    email = parse_message(PLAIN, 9, 301)
    assert email.message_id == "<m1@example.com>"
    assert email.from_email == "client.one@example.com"
    assert email.from_name == "Dana Ruiz"
    assert email.subject == "Bad leads"
    assert email.body == "Hello, the leads from Tuesday had bad numbers."
    assert email.received_at == datetime(2026, 11, 27, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert email.thread_id is None


def test_multipart_prefers_plain_text():
    assert parse_message(MULTIPART, 9, 1).body == "Plain version."


def test_html_only_is_stripped_to_text():
    assert parse_message(HTML_ONLY, 9, 1).body == "Hi team,\nLeads & calls\nare down > 50."


def test_html_to_text_skips_script_style_and_head():
    assert html_to_text("<head><title>x</title></head><style>a{}</style><b>Bold</b> <i>text</i>") == "Bold text"


def test_non_english_encoded_subject_and_name():
    message = raw("From: =?UTF-8?B?w5Fhbg==?= <client2@example.com>", "Subject: =?UTF-8?B?44GT44KT44Gr44Gh44Gv?=",
                  "Message-ID: <m4@example.com>", "Content-Type: text/plain; charset=utf-8",
                  body="नमस्ते, लीड्स खराब हैं".encode())
    email = parse_message(message, 9, 1)
    assert (email.from_name, email.subject) == ("Ñan", "こんにちは")
    assert email.body == "नमस्ते, लीड्स खराब हैं"


def test_latin1_body_is_decoded():
    message = raw("From: client2@example.com", "Message-ID: <m5@example.com>",
                  "Content-Type: text/plain; charset=iso-8859-1", "Content-Transfer-Encoding: 8bit",
                  body=b"Caf\xe9 leads")
    assert parse_message(message, 9, 1).body == "Café leads"


def test_unknown_charset_does_not_crash():
    message = raw("From: client2@example.com", "Message-ID: <m6@example.com>",
                  "Content-Type: text/plain; charset=x-bogus", body=b"Still readable \xff")
    assert parse_message(message, 9, 1).body.startswith("Still readable")


def test_missing_message_id_gets_a_stable_id():
    message = raw("From: client2@example.com", "Subject: Hi", "Content-Type: text/plain")
    first, second = parse_message(message, 9, 301), parse_message(message, 9, 301)
    assert first.message_id == second.message_id == "<uid-9-301@email-triage.local>"
    assert parse_message(message, 10, 301).message_id != first.message_id


@pytest.mark.parametrize("length, kept", [(998, True), (999, False)])
def test_message_id_longer_than_998_gets_the_stable_id(length, kept):
    message_id = "<" + "a" * (length - len("<@example.com>")) + "@example.com>"
    assert len(message_id) == length
    message = raw("From: client2@example.com", f"Message-ID: {message_id}", "Content-Type: text/plain")
    expected = message_id if kept else "<uid-9-301@email-triage.local>"
    assert parse_message(message, 9, 301).message_id == expected


@pytest.mark.parametrize("from_line", ["From: a@[", 'From: "'])
def test_headers_the_email_package_cannot_read_are_skipped(from_line):
    # Python 3.12 raises on these headers ("unreadable"). 3.13 parses them, e.g. "a@[" becomes "a@[]",
    # which would pass inbound_from="*", so an allow list is used and 3.13 skips them as "sender".
    assert skip_reason(headers(from_line), OWN, ("client@example.com",)) in {"unreadable", "sender"}


@pytest.mark.parametrize("date_line", [None, "Date: not a date"])
def test_missing_or_bad_date_is_none(date_line):
    lines = ["From: client2@example.com", "Message-ID: <m7@example.com>", "Content-Type: text/plain"]
    if date_line:
        lines.append(date_line)
    assert parse_message(raw(*lines), 9, 1).received_at is None


def test_long_body_and_subject_are_cut():
    message = raw("From: client2@example.com", "Message-ID: <m8@example.com>", "Subject: " + "s" * 400,
                  "Content-Type: text/plain", body=b"x" * 12000)
    email = parse_message(message, 9, 1)
    assert (len(email.subject), len(email.body)) == (300, 10000)


@pytest.mark.parametrize("body", [b"", b"   \r\n  "])
def test_empty_body_gets_placeholder(body):
    message = raw("From: client2@example.com", "Message-ID: <m9@example.com>", "Content-Type: text/plain", body=body)
    assert parse_message(message, 9, 1).body == EMPTY_BODY


def test_attachment_only_gets_placeholder():
    message = raw("From: client2@example.com", "Message-ID: <m10@example.com>", "MIME-Version: 1.0",
                  'Content-Type: multipart/mixed; boundary="B"',
                  body=(b"--B\r\nContent-Type: image/png\r\nContent-Disposition: attachment; filename=a.png\r\n"
                        b"Content-Transfer-Encoding: base64\r\n\r\niVBORw0KGgo=\r\n--B--\r\n"))
    assert parse_message(message, 9, 1).body == EMPTY_BODY


@pytest.mark.parametrize("from_line", ["From: not an address", "From: a@example.com, b@example.com", None])
def test_unusable_sender_is_a_parse_error_without_details(from_line):
    lines = ["Message-ID: <m11@example.com>", "Content-Type: text/plain"]
    if from_line:
        lines.append(from_line)
    with pytest.raises(ParseError) as info:
        parse_message(raw(*lines, body=b"secret body text"), 9, 1)
    assert "secret body text" not in str(info.value)


# skip_reason sees only the fetched header fields.

def headers(*lines: str) -> bytes:
    return "\r\n".join(lines).encode() + b"\r\n\r\n"


def test_listed_sender_may_be_read():
    assert skip_reason(headers("From: Dana <Client.One@Example.com>"), OWN, ALLOWED) is None


def test_unlisted_sender_is_skipped():
    assert skip_reason(headers("From: friend@personal.test"), OWN, ALLOWED) == "sender"


def test_allowed_address_in_display_name_does_not_count():
    assert skip_reason(headers('From: "client.one@example.com" <attacker@evil.test>'), OWN, ALLOWED) == "sender"


@pytest.mark.parametrize("from_line", ["From: support@gmail.test", "From: Me <SUPPORT@gmail.test>"])
def test_own_mail_is_skipped_even_with_star(from_line):
    assert skip_reason(headers(from_line), OWN, "*") == "self"


@pytest.mark.parametrize("extra", ["Auto-Submitted: auto-replied", "Auto-Submitted: auto-generated",
                                   "Precedence: bulk", "Precedence: List", "Precedence: junk",
                                   "List-Unsubscribe: <mailto:u@list.test>"])
def test_automated_mail_is_skipped_even_from_a_listed_sender(extra):
    assert skip_reason(headers("From: client2@example.com", extra), OWN, ALLOWED) == "automated"
    assert skip_reason(headers("From: anyone@example.com", extra), OWN, "*") == "automated"


def test_auto_submitted_no_is_a_person():
    assert skip_reason(headers("From: client2@example.com", "Auto-Submitted: no"), OWN, ALLOWED) is None


def test_star_accepts_any_person():
    assert skip_reason(headers("From: stranger@anywhere.test"), OWN, "*") is None


@pytest.mark.parametrize("from_line", ["From: a@example.com, b@example.com", "From: nobody", None])
def test_no_single_sender_address_is_skipped_even_with_star(from_line):
    lines = [from_line] if from_line else ["X-Other: 1"]
    assert skip_reason(headers(*lines), OWN, "*") == "sender"
