"""Part 7: the Gmail poller, a separate process. Run: .venv\\Scripts\\python -m scripts.gmail_poll

It opens INBOX read-only (EXAMINE) and fetches only with BODY.PEEK, so it never sets or clears a flag.
It keeps a checkpoint (last UID + UIDVALIDITY) in SQLite instead of using read/unread state. On the
first start the checkpoint is the newest UID already there, so existing mail is never read. Each new
message is read up to a few headers only, and past them only if its sender passes GMAIL_INBOUND_FROM.
The app does not import this file and works the same without it."""
import imaplib
import logging
import re
import sqlite3
import ssl
import time
from collections.abc import Callable

import httpx

from app import store
from app.config import ConfigError, PollerSettings, load_poller_settings
from app.mail_parse import HEADER_FIELDS, ParseError, parse_message, skip_reason
from app.schema import InboundEmail

log = logging.getLogger("gmail_poll")

IMAP_HOST = "imap.gmail.com"
MAILBOX = "INBOX"
APP_URL = "http://127.0.0.1:8000"
POST_TIMEOUT_SECONDS = 120  # the app triages synchronously: up to two LLM calls plus Monday
MAX_PARSE_FAILURES = 2


class PollError(Exception):
    """An IMAP reply we cannot use; the round stops and the connection is opened again."""


def _literal(data: list, uid: int) -> bytes | None:
    """The message bytes from an imaplib FETCH reply, or None if the message no longer exists."""
    for item in data:
        if isinstance(item, tuple):  # imaplib returns (header, literal) tuples mixed with bytes
            match = re.search(rb"\bUID (\d+)", item[0])
            if match is None or int(match[1]) != uid:
                raise PollError("fetch reply for another message")
            return item[1]
    return None


class Poller:
    def __init__(self, connect: Callable[[], imaplib.IMAP4], http: httpx.Client, settings: PollerSettings):
        self.connect = connect
        self.http = http
        self.settings = settings
        self.imap: imaplib.IMAP4 | None = None
        self.parse_failures: dict[int, int] = {}

    def poll_once(self) -> None:
        if self.imap is None:
            self.imap = self.connect()
        typ, _ = self.imap.select(MAILBOX, readonly=True)  # EXAMINE: the server changes no flag
        if typ != "OK":
            raise PollError("select failed")
        uidvalidity, uidnext = self._code("UIDVALIDITY"), self._code("UIDNEXT")
        db = self.settings.db_path
        state = store.get_poll_state(db, MAILBOX)
        if state is None or state["uidvalidity"] != uidvalidity:
            # Start after the newest message already there; nothing existing is searched or fetched.
            store.set_poll_state(db, MAILBOX, uidvalidity, uidnext - 1)
            if state is None:
                log.info("first start: checkpoint set to uid %s; existing mail is not read", uidnext - 1)
            else:
                log.warning("UIDVALIDITY changed: checkpoint reset to uid %s; earlier mail is not processed",
                            uidnext - 1)
            return
        log.debug("continuing from uid %s", state["last_uid"])
        for uid in self._new_uids(state["last_uid"]):
            if not self._handle(uid, uidvalidity):
                return  # try this message again next round
            store.set_poll_state(db, MAILBOX, uidvalidity, uid)

    def disconnect(self) -> None:
        if self.imap is not None:
            try:
                self.imap.logout()
            except (imaplib.IMAP4.error, OSError):
                pass  # the connection is being dropped anyway
            self.imap = None

    def run(self, sleep: Callable[[float], None] = time.sleep) -> None:
        while True:
            try:
                self.poll_once()
            except (imaplib.IMAP4.error, OSError, PollError, sqlite3.Error) as exc:
                log.warning("poll round failed: %s; reconnecting next round", type(exc).__name__)
                self.disconnect()
            sleep(self.settings.poll_seconds)

    def _code(self, name: str) -> int:
        _, data = self.imap.response(name)
        if not data or data[-1] is None:
            raise PollError(f"{name} missing")
        return int(data[-1])

    def _new_uids(self, last_uid: int) -> list[int]:
        typ, data = self.imap.uid("SEARCH", "UID", f"{last_uid + 1}:*")
        if typ != "OK":
            raise PollError("search failed")
        uids = b" ".join(d for d in data if d).split()
        # "n:*" always matches the newest message, even when its UID is below n.
        return sorted(u for u in map(int, uids) if u > last_uid)

    def _fetch(self, uid: int, item: str) -> bytes | None:
        typ, data = self.imap.uid("FETCH", str(uid), f"({item})")
        if typ != "OK":
            raise PollError("fetch failed")
        return _literal(data, uid)

    def _handle(self, uid: int, uidvalidity: int) -> bool:
        """True when the checkpoint may move past this message."""
        headers = self._fetch(uid, f"BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})]")
        if headers is None:
            log.info("uid=%s skipped reason=gone", uid)
            return True
        reason = skip_reason(headers, self.settings.gmail_address, self.settings.inbound_from)
        if reason:
            log.info("uid=%s skipped reason=%s", uid, reason)
            return True
        raw = self._fetch(uid, "BODY.PEEK[]")
        if raw is None:
            log.info("uid=%s skipped reason=gone", uid)
            return True
        try:
            email = parse_message(raw, uidvalidity, uid)
        except ParseError as exc:
            failures = self.parse_failures.get(uid, 0) + 1
            self.parse_failures[uid] = failures
            if failures < MAX_PARSE_FAILURES:
                log.warning("uid=%s parse failed (%s); trying again next round", uid, exc)
                return False
            log.warning("uid=%s parse failed %s times (%s); skipped", uid, failures, exc)
            return True
        return self._post(uid, email)

    def _post(self, uid: int, email: InboundEmail) -> bool:
        try:
            resp = self.http.post("/emails/inbound", json=email.model_dump(mode="json"))
        except httpx.HTTPError as exc:
            log.warning("uid=%s post failed: %s; trying again next round", uid, type(exc).__name__)
            return False
        if resp.status_code != 200:
            log.warning("uid=%s post failed: HTTP %s; trying again next round", uid, resp.status_code)
            return False
        try:
            data = resp.json()  # triaged, failed and duplicate are all saved by the app
            ticket_id, status = data["ticket_id"], data["status"]
        except (ValueError, KeyError, TypeError) as exc:  # dedupe makes posting again safe
            log.warning("uid=%s post failed: bad reply (%s); trying again next round", uid, type(exc).__name__)
            return False
        log.info("uid=%s posted ticket_id=%s status=%s", uid, ticket_id, status)
        return True


def imap_connect(settings: PollerSettings) -> imaplib.IMAP4:
    # A verifying context: the certificate and hostname are checked before the password is sent.
    imap = imaplib.IMAP4_SSL(IMAP_HOST, ssl_context=ssl.create_default_context(), timeout=settings.timeout_seconds)
    imap.login(settings.gmail_address, settings.gmail_app_password)
    return imap


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        settings = load_poller_settings()
    except ConfigError as exc:
        raise SystemExit(str(exc)) from exc
    store.init_db(settings.db_path)
    with httpx.Client(base_url=APP_URL, headers={"X-API-Key": settings.inbound_api_key},
                      timeout=POST_TIMEOUT_SECONDS) as http:
        poller = Poller(lambda: imap_connect(settings), http, settings)
        try:
            poller.imap = poller.connect()
        except (imaplib.IMAP4.error, OSError) as exc:
            raise SystemExit(f"IMAP login failed ({type(exc).__name__}): check GMAIL_ADDRESS and "
                             "GMAIL_APP_PASSWORD") from exc
        log.info("polling %s every %ss", MAILBOX, settings.poll_seconds)
        try:
            poller.run()
        except KeyboardInterrupt:
            log.info("stopped")
        finally:
            poller.disconnect()


if __name__ == "__main__":
    main()
