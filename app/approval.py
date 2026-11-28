"""An approved item: re-check it against Monday, send its reply at most once, then mark the board."""
import logging
from dataclasses import dataclass

import httpx

from app import store
from app.alerts import alert_approval_failed
from app.monday import (BoardConfig, FreshItem, MondayClient, MondayError, is_approved, send_failed_values,
                        sent_values)
from app.sender import DeliveryUnknown, SendError, Sender

log = logging.getLogger("email_triage")

# Results of a background approval that a person must act on (SPEC Part 5 and Part 7).
ALERT_RESULTS = ("monday_error", "send_failed", "board_update_failed", "sent_board_update_failed",
                 "delivery_unknown")
DELIVERY_UNKNOWN_TEXT = "Delivery unknown: check Gmail Sent"


def _write(monday: MondayClient, board: BoardConfig, item_id: str, values: dict,
           idempotency_key: str | None = None) -> bool:
    try:
        monday.change_columns(board.board_id, item_id, values, idempotency_key)
        return True
    except MondayError as exc:
        log.warning("item_id=%s board write failed: %s", item_id, exc)
        return False


def _mark_sent(db_path: str, monday: MondayClient, board: BoardConfig, ticket_id: int, item_id: str,
               idempotency_key: str | None) -> bool:
    sent_time = store.get_outbox(db_path, ticket_id)["created_at"]
    if not _write(monday, board, item_id, sent_values(board, sent_time), idempotency_key):
        return False
    store.set_sent_synced(db_path, ticket_id)
    return True


@dataclass(frozen=True)
class Approval:
    result: str
    ticket_id: int | None = None
    item_url: str | None = None  # from the fresh fetch, so None if that failed

    @property
    def board_updated(self) -> bool:
        return self.result in ("sent", "already_sent")


def _approve(db_path: str, monday: MondayClient, board: BoardConfig, sender: Sender,
             item_id: str) -> Approval:
    record = store.get_by_item_id(db_path, item_id)
    if record is None:
        return Approval("unknown_item")
    ticket_id = record["id"]
    # The webhook payload is not trusted: the item is read again from the Monday API.
    try:
        fresh = monday.fetch_item(item_id, board)
    except MondayError as exc:
        log.warning("ticket_id=%s item fetch failed: %s", ticket_id, exc)
        return Approval("monday_error", ticket_id)
    result = _send_fresh(db_path, monday, board, sender, item_id, record, fresh)
    return Approval(result, ticket_id, fresh.url)


def _send_fresh(db_path: str, monday: MondayClient, board: BoardConfig, sender: Sender, item_id: str,
                record: dict, fresh: FreshItem) -> str:
    ticket_id = record["id"]
    if fresh.board_id != board.board_id:
        return "wrong_board"
    if not is_approved(board, fresh.status_index, fresh.status_text):
        return "not_approved"

    if record["sent_at"]:
        outbox = store.get_outbox(db_path, ticket_id)
        if outbox is None:
            return "in_progress"  # claimed, and the send has not finished
        if outbox["delivery_unknown_at"]:
            # It may have been delivered: never send again, never show it as Sent. A person checks Gmail.
            _write(monday, board, item_id, send_failed_values(board, DELIVERY_UNKNOWN_TEXT))
            return "delivery_unknown"
        # Never send again, but do not leave a sent ticket showing Approved. No Idempotency-Key:
        # reusing sent:<item_id> would replay the first response and change nothing.
        if _mark_sent(db_path, monday, board, ticket_id, item_id, None):
            return "already_sent"
        return "board_update_failed"

    draft = fresh.draft.strip()
    if not draft:
        _write(monday, board, item_id, send_failed_values(board, "Not sent: draft is empty"))
        return "empty_draft"
    if not store.claim_send(db_path, ticket_id):
        return "in_progress"
    try:
        # The reply goes to the stored sender, not the board's Requester column, which anyone can edit.
        sender.send(ticket_id, record["from_email"], record["subject"], record["message_id"], draft)
    except DeliveryUnknown:
        # The send claim is kept: the reply may have reached the client.
        _write(monday, board, item_id, send_failed_values(board, DELIVERY_UNKNOWN_TEXT))
        return "delivery_unknown"
    except SendError as exc:
        store.release_send(db_path, ticket_id)  # nothing was sent, so it can be approved again
        _write(monday, board, item_id, send_failed_values(board, f"Send failed: {exc}"))
        return "send_failed"
    # From here the reply is sent: a failed board write must never lead to a second send.
    if _mark_sent(db_path, monday, board, ticket_id, item_id, f"sent:{item_id}"):
        return "sent"
    return "sent_board_update_failed"


def approve(db_path: str, monday: MondayClient, board: BoardConfig, sender: Sender, item_id: str,
            user_id: str) -> Approval:
    approval = _approve(db_path, monday, board, sender, item_id)
    log.info("approval ticket_id=%s item_id=%s user_id=%s result=%s", approval.ticket_id, item_id, user_id,
             approval.result)
    return approval


def approve_in_background(db_path: str, monday: MondayClient, board: BoardConfig, sender: Sender,
                          item_id: str, user_id: str, slack_webhook_url: str | None, alert_http: httpx.Client) -> None:
    """The webhook path: nobody waits for the result, so a failure must reach a person."""
    approval = approve(db_path, monday, board, sender, item_id, user_id)
    if approval.result in ALERT_RESULTS:
        log.error("approval failed ticket_id=%s item_id=%s result=%s; retry with POST /items/%s/approve",
                  approval.ticket_id, item_id, approval.result, item_id)
        alert_approval_failed(slack_webhook_url, alert_http, approval.ticket_id, approval.item_url or item_id,
                              approval.result)
