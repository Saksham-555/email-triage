"""An approved item: re-check it against Monday, send its reply at most once, then mark the board."""
import logging

from app import store
from app.monday import (BoardConfig, MondayClient, MondayError, is_approved, send_failed_values,
                        sent_values)
from app.sender import DryRunSender, SendError

log = logging.getLogger("email_triage")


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


def _approve(db_path: str, monday: MondayClient, board: BoardConfig, sender: DryRunSender,
             item_id: str) -> tuple[str, int | None]:
    record = store.get_by_item_id(db_path, item_id)
    if record is None:
        return "unknown_item", None
    ticket_id = record["id"]
    # The webhook payload is not trusted: the item is read again from the Monday API.
    try:
        fresh = monday.fetch_item(item_id, board)
    except MondayError as exc:
        log.warning("ticket_id=%s item fetch failed: %s", ticket_id, exc)
        return "monday_error", ticket_id
    if fresh.board_id != board.board_id:
        return "wrong_board", ticket_id
    if not is_approved(board, fresh.status_index, fresh.status_text):
        return "not_approved", ticket_id

    if record["sent_at"]:
        if store.get_outbox(db_path, ticket_id) is None:
            return "in_progress", ticket_id  # claimed, and the send has not finished
        # Never send again, but do not leave a sent ticket showing Approved. No Idempotency-Key:
        # reusing sent:<item_id> would replay the first response and change nothing.
        if _mark_sent(db_path, monday, board, ticket_id, item_id, None):
            return "already_sent", ticket_id
        return "board_update_failed", ticket_id

    draft = fresh.draft.strip()
    if not draft:
        _write(monday, board, item_id, send_failed_values(board, "Not sent: draft is empty"))
        return "empty_draft", ticket_id
    if not store.claim_send(db_path, ticket_id):
        return "in_progress", ticket_id
    try:
        # The reply goes to the stored sender, not the board's Requester column, which anyone can edit.
        sender.send(ticket_id, record["from_email"], record["subject"], record["message_id"], draft)
    except SendError as exc:
        store.release_send(db_path, ticket_id)  # nothing was sent, so it can be approved again
        _write(monday, board, item_id, send_failed_values(board, f"Send failed: {exc}"))
        return "send_failed", ticket_id
    # From here the reply is sent: a failed board write must never lead to a second send.
    if _mark_sent(db_path, monday, board, ticket_id, item_id, f"sent:{item_id}"):
        return "sent", ticket_id
    return "sent_board_update_failed", ticket_id


def approve(db_path: str, monday: MondayClient, board: BoardConfig, sender: DryRunSender, item_id: str,
            user_id: str) -> tuple[str, int | None]:
    """Returns (result, ticket_id)."""
    result, ticket_id = _approve(db_path, monday, board, sender, item_id)
    log.info("approval ticket_id=%s item_id=%s user_id=%s result=%s", ticket_id, item_id, user_id, result)
    return result, ticket_id
