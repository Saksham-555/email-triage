"""Part 7: the Gmail poller. A fake IMAP server that behaves like a real one; no network."""
import email
import imaplib
import json
import logging
import re
import sqlite3
import ssl
import subprocess
import sys
from email import policy
from pathlib import Path

import httpx
import pytest

from app import store
from app.config import PollerSettings
from scripts import gmail_poll
from scripts.gmail_poll import MAILBOX, Poller

OWN = "support@gmail.test"
PASSWORD = "abcd efgh ijkl mnop"
CLIENT = "client.one@example.com"
ALLOWED_COMMANDS = {"LOGIN", "EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT"}


def message(sender: str, subject: str = "Leads", body: str = "Body text", extra: tuple[str, ...] = (),
            message_id: str | None = None) -> bytes:
    lines = [f"From: {sender}", f"To: {OWN}", f"Subject: {subject}", "Content-Type: text/plain; charset=utf-8",
             *extra]
    if message_id:
        lines.append(f"Message-ID: {message_id}")
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body.encode()


class FakeIMAP:
    """A mailbox as a real IMAP server keeps it. A BODY fetch without PEEK on a mailbox opened
    read-write sets \\Seen, as Gmail does, so the tests prove the poller avoids it."""

    def __init__(self, uidvalidity: int = 1000):
        self.uidvalidity = uidvalidity
        self.uidnext = 1
        self.messages: dict[int, bytes] = {}
        self.flags: dict[int, set[str]] = {}
        self.commands: list[tuple[str, tuple]] = []
        self.readonly: bool | None = None
        self.untagged: dict[str, list] = {}
        self.fail_next: str | None = None  # a command name that raises abort once
        self.reply_uid_shift = 0  # non-zero: FETCH replies name another message's UID

    def add(self, raw: bytes, seen: bool = False) -> int:
        uid = self.uidnext
        self.uidnext += 1
        self.messages[uid] = raw
        self.flags[uid] = {"\\Seen"} if seen else set()
        return uid

    def _record(self, name: str, args: tuple) -> None:
        self.commands.append((name, args))
        if self.fail_next == name:
            self.fail_next = None
            raise imaplib.IMAP4.abort("connection lost")

    def login(self, user, password):
        self._record("LOGIN", (user,))
        return "OK", [b"logged in"]

    def select(self, mailbox="INBOX", readonly=False):
        self._record("EXAMINE" if readonly else "SELECT", (mailbox,))
        self.readonly = readonly
        self.untagged = {"UIDVALIDITY": [str(self.uidvalidity).encode()], "UIDNEXT": [str(self.uidnext).encode()]}
        return "OK", [str(len(self.messages)).encode()]

    def response(self, code):
        return code, self.untagged.pop(code, [None])

    def uid(self, command, *args):
        command = command.upper()
        self._record(f"UID {command}", args)
        if command == "SEARCH":
            return self._search(*args)
        if command == "FETCH":
            return self._fetch(*args)
        if command == "STORE":
            self.flags[int(args[0])].add("\\Seen")
            return "OK", [None]
        raise NotImplementedError(command)

    def _search(self, criterion, uid_range):
        assert criterion == "UID"
        start = int(uid_range.split(":")[0])
        uids = [u for u in sorted(self.messages) if u >= start]
        if not uids and self.messages:
            uids = [max(self.messages)]  # "n:*" always matches the newest message
        return "OK", [" ".join(map(str, uids)).encode()]

    def _fetch(self, uid_text, items):
        uid = int(uid_text)
        if uid not in self.messages:
            return "OK", [None]
        peek, section = re.fullmatch(r"\(BODY(\.PEEK)?\[(.*)\]\)", items).groups()
        raw = self.messages[uid]
        if section.startswith("HEADER.FIELDS"):
            names = section[len("HEADER.FIELDS ("):-1].upper().split()
            parsed = email.message_from_bytes(raw, policy=policy.compat32)
            data = b"".join(f"{k}: {v}\r\n".encode() for k, v in parsed.items() if k.upper() in names) + b"\r\n"
        else:
            assert section == ""
            data = raw
        if not peek and not self.readonly:
            self.flags[uid].add("\\Seen")
        reply_uid = uid + self.reply_uid_shift
        return "OK", [(f"1 (UID {reply_uid} BODY[{section}] {{{len(data)}}}".encode(), data), b")"]

    def store(self, *args):
        self._record("STORE", args)
        return "OK", [None]

    def expunge(self):
        self._record("EXPUNGE", ())
        return "OK", [None]

    def logout(self):
        self._record("LOGOUT", ())
        return "BYE", [b"bye"]

    def full_fetches(self) -> list[int]:
        return [int(args[0]) for name, args in self.commands if name == "UID FETCH" and args[1] == "(BODY.PEEK[])"]

    def names(self) -> set[str]:
        return {name for name, _ in self.commands}


class FakeApp:
    def __init__(self):
        self.posts: list[dict] = []
        self.headers: list[httpx.Headers] = []
        self.statuses: list[int] = []  # scripted status codes, 200 when empty
        self.bad_replies: list[bytes] = []  # scripted 200 bodies that are not a full ticket reply
        self.down = False
        self.next_ticket = 1

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("app is down")
        status = self.statuses.pop(0) if self.statuses else 200
        if status != 200:
            return httpx.Response(status, json={"detail": "error"})
        if self.bad_replies:
            return httpx.Response(200, content=self.bad_replies.pop(0))
        body = json.loads(request.content)
        self.posts.append(body)
        self.headers.append(request.headers)
        self.next_ticket += 1
        dup = any(p["message_id"] == body["message_id"] for p in self.posts[:-1])
        return httpx.Response(200, json={"ticket_id": self.next_ticket, "status": "duplicate" if dup else "triaged"})


@pytest.fixture
def db(tmp_path) -> str:
    path = str(tmp_path / "poll.db")
    store.init_db(path)
    return path


@pytest.fixture
def imap() -> FakeIMAP:
    return FakeIMAP()


@pytest.fixture
def app_http():
    fake = FakeApp()
    http = httpx.Client(base_url="http://test", headers={"X-API-Key": "test-inbound-key"},
                        transport=httpx.MockTransport(fake.handler))
    yield fake, http
    http.close()


def settings(db: str, inbound_from=(CLIENT,)) -> PollerSettings:
    return PollerSettings(gmail_address=OWN, gmail_app_password=PASSWORD, inbound_from=inbound_from,
                          poll_seconds=20, inbound_api_key="test-inbound-key", db_path=db, timeout_seconds=5)


def make_poller(db, imap, app_http, inbound_from=(CLIENT,)) -> Poller:
    return Poller(lambda: imap, app_http[1], settings(db, inbound_from))


def checkpoint(db) -> int:
    return store.get_poll_state(db, MAILBOX)["last_uid"]


def assert_mailbox_untouched(imap: FakeIMAP, flags_before: dict[int, set[str]]) -> None:
    assert imap.readonly is True
    assert imap.names() <= ALLOWED_COMMANDS
    for name, args in imap.commands:
        if name == "UID FETCH":
            assert args[1].startswith("(BODY.PEEK[")
    assert imap.flags == flags_before


def existing_inbox(imap: FakeIMAP, count: int = 300) -> None:
    """A personal inbox: unread and read mail, some of it from an allowed sender."""
    for i in range(count):
        sender = CLIENT if i % 7 == 0 else f"friend{i}@personal.test"
        imap.add(message(sender, body=f"private {i}"), seen=i % 2 == 0)


def snapshot(imap: FakeIMAP) -> dict[int, set[str]]:
    return {uid: set(flags) for uid, flags in imap.flags.items()}


def test_first_start_reads_nothing_already_in_the_inbox(db, imap, app_http):
    existing_inbox(imap)
    before = snapshot(imap)
    make_poller(db, imap, app_http).poll_once()
    assert checkpoint(db) == 300
    assert store.get_poll_state(db, MAILBOX)["uidvalidity"] == 1000
    assert not imap.names() & {"UID SEARCH", "UID FETCH"}
    assert app_http[0].posts == []
    assert_mailbox_untouched(imap, before)


def test_new_mail_from_a_listed_sender_is_posted_once(db, imap, app_http):
    existing_inbox(imap)
    poller = make_poller(db, imap, app_http)
    poller.poll_once()
    uid = imap.add(message(f"Dana <{CLIENT}>", subject="Bad leads", body="Two numbers were wrong.",
                           message_id="<new-1@example.com>"))
    before = snapshot(imap)
    poller.poll_once()
    poller.poll_once()  # nothing new: nothing posted again
    [post] = app_http[0].posts
    assert post == {"message_id": "<new-1@example.com>", "from_email": CLIENT, "from_name": "Dana",
                    "subject": "Bad leads", "body": "Two numbers were wrong.", "thread_id": None,
                    "received_at": None}
    assert app_http[0].headers[0]["X-API-Key"] == "test-inbound-key"
    assert checkpoint(db) == uid
    assert imap.full_fetches() == [uid]
    assert_mailbox_untouched(imap, before)


def test_restart_continues_from_the_checkpoint(db, imap, app_http):
    existing_inbox(imap, 5)
    poller = make_poller(db, imap, app_http)
    poller.poll_once()
    first = imap.add(message(CLIENT, message_id="<a@example.com>"))
    poller.poll_once()
    # The poller stops; two emails arrive while it is down.
    second = imap.add(message(CLIENT, message_id="<b@example.com>"))
    third = imap.add(message(CLIENT, message_id="<c@example.com>"))
    make_poller(db, imap, app_http).poll_once()
    assert [p["message_id"] for p in app_http[0].posts] == ["<a@example.com>", "<b@example.com>", "<c@example.com>"]
    assert imap.full_fetches() == [first, second, third]
    assert checkpoint(db) == third


@pytest.mark.parametrize("sender, extra", [
    ("friend@personal.test", ()),
    (f'"{CLIENT}" <attacker@evil.test>', ()),
    (OWN, ()),
    (CLIENT, ("Auto-Submitted: auto-replied",)),
    (CLIENT, ("Precedence: bulk",)),
    (CLIENT, ("List-Unsubscribe: <mailto:u@list.test>",)),
])
def test_other_senders_and_automated_mail_are_read_only_to_their_headers(db, imap, app_http, sender, extra, caplog):
    poller = make_poller(db, imap, app_http)
    poller.poll_once()
    uid = imap.add(message(sender, subject="Private subject", body="Private body", extra=extra))
    before = snapshot(imap)
    with caplog.at_level(logging.INFO):
        poller.poll_once()
    assert app_http[0].posts == []
    assert imap.full_fetches() == []
    [(_, args)] = [c for c in imap.commands if c[0] == "UID FETCH"]
    assert args == (str(uid), "(BODY.PEEK[HEADER.FIELDS (FROM AUTO-SUBMITTED PRECEDENCE LIST-UNSUBSCRIBE)])")
    assert checkpoint(db) == uid
    assert f"uid={uid} skipped reason=" in caplog.text
    assert "Private" not in caplog.text and "personal.test" not in caplog.text
    assert_mailbox_untouched(imap, before)


def test_star_posts_mail_from_anyone_but_still_skips_automated(db, imap, app_http):
    poller = make_poller(db, imap, app_http, inbound_from="*")
    poller.poll_once()
    imap.add(message("stranger@anywhere.test", message_id="<s@example.com>"))
    imap.add(message("news@shop.test", extra=("List-Unsubscribe: <mailto:u@shop.test>",)))
    poller.poll_once()
    assert [p["message_id"] for p in app_http[0].posts] == ["<s@example.com>"]


@pytest.mark.parametrize("failure", ["http_500", "app_down"])
def test_failed_post_keeps_the_checkpoint_and_stops_the_round(db, imap, app_http, failure, caplog):
    fake, _ = app_http
    poller = make_poller(db, imap, app_http)
    poller.poll_once()
    start = checkpoint(db)
    imap.add(message(CLIENT, message_id="<1@example.com>"))
    imap.add(message(CLIENT, message_id="<2@example.com>"))
    if failure == "http_500":
        fake.statuses = [500]
    else:
        fake.down = True
    with caplog.at_level(logging.WARNING):
        poller.poll_once()
    assert checkpoint(db) == start
    assert fake.posts == []
    assert len(imap.full_fetches()) == 1  # the second message was not touched
    assert "post failed" in caplog.text
    fake.down = False
    poller.poll_once()
    assert [p["message_id"] for p in fake.posts] == ["<1@example.com>", "<2@example.com>"]


@pytest.mark.parametrize("reply", [b"<html>Internal error</html>", b"[]", b'{"status": "triaged"}',
                                   b'{"ticket_id": 5}'])
def test_bad_200_reply_counts_as_a_failed_post(db, imap, app_http, reply, caplog):
    fake, _ = app_http
    poller = make_poller(db, imap, app_http)
    poller.poll_once()
    start = checkpoint(db)
    uid = imap.add(message(CLIENT, message_id="<1@example.com>"))
    fake.bad_replies = [reply]
    with caplog.at_level(logging.WARNING):
        poller.poll_once()
    assert checkpoint(db) == start
    assert f"uid={uid} post failed: bad reply (" in caplog.text
    poller.poll_once()  # the next round posts it again; the app's dedupe makes that safe
    assert [p["message_id"] for p in fake.posts] == ["<1@example.com>"]
    assert checkpoint(db) == uid


def test_database_error_ends_the_round_and_the_poller_keeps_running(db, app_http, monkeypatch, caplog):
    servers = [FakeIMAP(), FakeIMAP()]
    connections = iter(servers)
    poller = Poller(lambda: next(connections), app_http[1], settings(db))
    original = store.get_poll_state
    calls = []

    def locked(db_path, mailbox):
        calls.append(mailbox)
        if len(calls) == 1:
            raise sqlite3.OperationalError(f"database is locked: {db_path}")
        return original(db_path, mailbox)

    monkeypatch.setattr(store, "get_poll_state", locked)
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    with caplog.at_level(logging.WARNING), pytest.raises(KeyboardInterrupt):
        poller.run(sleep)
    assert "poll round failed: OperationalError; reconnecting next round" in caplog.text
    assert "locked" not in caplog.text and db not in caplog.text
    assert servers[0].names() == {"EXAMINE", "LOGOUT"}
    assert "EXAMINE" in servers[1].names()
    assert store.get_poll_state(db, MAILBOX) is not None  # the second round set the checkpoint


def test_fetch_reply_for_another_uid_stops_the_round(db, imap, app_http):
    poller = make_poller(db, imap, app_http)
    poller.poll_once()
    start = checkpoint(db)
    imap.add(message(CLIENT, message_id="<1@example.com>"))
    imap.reply_uid_shift = 1
    with pytest.raises(gmail_poll.PollError, match="fetch reply for another message"):
        poller.poll_once()
    assert checkpoint(db) == start
    assert app_http[0].posts == [] and imap.full_fetches() == []


def test_unreadable_headers_are_skipped_without_reading_further(db, imap, app_http, caplog):
    # 3.12 raises on this From ("unreadable"). 3.13 parses it to "a@[]", which inbound_from="*" would
    # accept, so an allow list is used and 3.13 skips it as "sender".
    poller = make_poller(db, imap, app_http, inbound_from=(CLIENT,))
    poller.poll_once()
    uid = imap.add(message("a@[", body="Private body"))
    with caplog.at_level(logging.INFO):
        poller.poll_once()
    assert re.search(rf"uid={uid} skipped reason=(unreadable|sender)\b", caplog.text)
    assert imap.full_fetches() == [] and app_http[0].posts == []
    assert checkpoint(db) == uid


def test_imap_connection_checks_the_gmail_certificate_and_hostname(monkeypatch, db):
    calls = []

    class Recorder:
        def __init__(self, host, port=993, *, ssl_context=None, timeout=None):
            calls.append((host, ssl_context, timeout))

        def login(self, user, password):
            calls.append(("login", user))

    monkeypatch.setattr(imaplib, "IMAP4_SSL", Recorder)
    gmail_poll.imap_connect(settings(db))
    [(host, context, timeout), login] = calls
    assert (host, timeout, login) == ("imap.gmail.com", 5, ("login", OWN))
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is True


def test_duplicate_response_moves_the_checkpoint(db, imap, app_http):
    poller = make_poller(db, imap, app_http)
    poller.poll_once()
    imap.add(message(CLIENT, message_id="<same@example.com>"))
    last = imap.add(message(CLIENT, message_id="<same@example.com>"))
    poller.poll_once()
    assert len(app_http[0].posts) == 2
    assert checkpoint(db) == last


def test_message_that_fails_to_parse_twice_is_skipped(db, imap, app_http, caplog):
    poller = make_poller(db, imap, app_http)
    poller.poll_once()
    start = checkpoint(db)
    # The parser falls back on most bad input, so it is made to fail for one UID here.
    bad = imap.add(message(CLIENT, body="secret words"))
    good = imap.add(message(CLIENT, message_id="<good@example.com>"))
    original = gmail_poll.parse_message

    def parse(raw, uidvalidity, uid):
        if uid == bad:
            raise gmail_poll.ParseError("ValueError")
        return original(raw, uidvalidity, uid)

    with caplog.at_level(logging.WARNING), pytest.MonkeyPatch.context() as mp:
        mp.setattr(gmail_poll, "parse_message", parse)
        poller.poll_once()
        assert checkpoint(db) == start and app_http[0].posts == []
        poller.poll_once()
    assert f"uid={bad} parse failed (ValueError); trying again" in caplog.text
    assert f"uid={bad} parse failed 2 times (ValueError); skipped" in caplog.text
    assert "secret words" not in caplog.text
    assert [p["message_id"] for p in app_http[0].posts] == ["<good@example.com>"]
    assert checkpoint(db) == good


def test_uidvalidity_change_resets_the_checkpoint_and_posts_nothing_old(db, imap, app_http, caplog):
    poller = make_poller(db, imap, app_http)
    poller.poll_once()
    imap.add(message(CLIENT, message_id="<x@example.com>"))
    imap.uidvalidity = 2000  # the server renumbered the mailbox
    with caplog.at_level(logging.WARNING):
        poller.poll_once()
    assert "UIDVALIDITY changed" in caplog.text
    assert store.get_poll_state(db, MAILBOX) | {"updated_at": None} == {
        "mailbox": MAILBOX, "uidvalidity": 2000, "last_uid": imap.uidnext - 1, "updated_at": None}
    assert app_http[0].posts == [] and imap.full_fetches() == []


def test_search_star_quirk_does_not_reprocess_the_last_message(db, imap, app_http):
    poller = make_poller(db, imap, app_http)
    poller.poll_once()
    imap.add(message(CLIENT, message_id="<only@example.com>"))
    poller.poll_once()
    poller.poll_once()  # SEARCH UID n+1:* returns the old last UID here
    assert len(app_http[0].posts) == 1
    assert len([c for c in imap.commands if c[0] == "UID SEARCH"]) == 2
    assert len(imap.full_fetches()) == 1


def test_message_gone_between_search_and_fetch_is_skipped(db, imap, app_http):
    poller = make_poller(db, imap, app_http)
    poller.poll_once()
    uid = imap.add(message(CLIENT))
    original = imap._search
    imap._search = lambda *a: (original(*a), imap.messages.pop(uid))[0]
    poller.poll_once()
    assert checkpoint(db) == uid and app_http[0].posts == []


def test_logs_never_hold_the_password_or_email_text(db, imap, app_http, caplog):
    with caplog.at_level(logging.DEBUG):
        poller = make_poller(db, imap, app_http)
        poller.poll_once()
        imap.add(message(f"Dana <{CLIENT}>", subject="Private subject", body="Private body"))
        imap.add(message("friend@personal.test", body="Private body two"))
        poller.poll_once()
    assert "posted ticket_id=" in caplog.text
    for secret in (PASSWORD, "Private", CLIENT, "personal.test", "Dana"):
        assert secret not in caplog.text


def test_lost_connection_reconnects_next_round(db, app_http, caplog):
    servers = [FakeIMAP(), FakeIMAP()]
    connections = iter(servers)
    poller = Poller(lambda: next(connections), app_http[1], settings(db))
    servers[0].fail_next = "EXAMINE"
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    with caplog.at_level(logging.WARNING), pytest.raises(KeyboardInterrupt):
        poller.run(sleep)
    assert "poll round failed: abort; reconnecting next round" in caplog.text
    assert servers[0].names() == {"EXAMINE", "LOGOUT"}
    assert "EXAMINE" in servers[1].names()
    assert sleeps == [20, 20]


def test_fake_server_would_mark_a_non_peek_fetch_as_read():
    """Guards the guard: the fake really sets \\Seen when a client does it the unsafe way."""
    imap = FakeIMAP()
    uid = imap.add(message(CLIENT))
    imap.select("INBOX")
    imap.uid("FETCH", str(uid), "(BODY[])")
    assert imap.flags[uid] == {"\\Seen"}


def test_app_does_not_import_the_poller_or_imaplib():
    code = "import sys, app.main; print(sorted(m for m in ('imaplib', 'scripts.gmail_poll') if m in sys.modules))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=Path(__file__).resolve().parents[1])
    assert out.stdout.strip() == "[]"
