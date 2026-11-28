"""Monday.com GraphQL client and the mapping from a stored ticket to board columns."""
import hashlib
import html
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import httpx

from app.config import ConfigError

API_URL = "https://api.monday.com/v2"
BOARD_CONFIG_PATH = "board_config.json"
# Requests are synchronous, so a longer wait fails fast and the ticket is pushed later with /sync.
MAX_WAIT_SECONDS = 10

CREATE_ITEM = """mutation ($board: ID!, $group: String!, $name: String!, $values: JSON!) {
  create_item(board_id: $board, group_id: $group, item_name: $name, column_values: $values,
              create_labels_if_missing: false) { id url } }"""
CHANGE_COLUMNS = """mutation ($board: ID!, $item: ID!, $values: JSON!) {
  change_multiple_column_values(board_id: $board, item_id: $item, column_values: $values,
                                create_labels_if_missing: false) { id } }"""
COLUMN_TEXTS = """query ($item: ID!, $columns: [String!]) {
  items(ids: [$item]) { column_values(ids: $columns) { id text } } }"""
CREATE_UPDATE = """mutation ($item: ID!, $body: String!) { create_update(item_id: $item, body: $body) { id } }"""
DELETE_ITEM = """mutation ($item: ID!) { delete_item(item_id: $item) { id } }"""
FETCH_ITEM = """query ($item: ID!, $columns: [String!]) {
  items(ids: [$item]) { url board { id } column_values(ids: $columns) { id text ... on StatusValue { index } } } }"""
CREATE_WEBHOOK = """mutation ($board: ID!, $url: String!, $config: JSON!) {
  create_webhook(board_id: $board, url: $url, event: change_status_column_value, config: $config) { id } }"""
APPROVED = "Approved"


class MondayError(Exception):
    """A failed Monday call. The message holds only the HTTP status or error codes: Monday's
    error messages can echo the values we sent."""


def _body(resp: httpx.Response) -> dict:
    try:
        return resp.json()
    except ValueError:  # e.g. an HTML page from a proxy during an outage
        return {}


def _wait_seconds(resp: httpx.Response, errors: list[dict]) -> float | None:
    for error in errors:
        seconds = (error.get("extensions") or {}).get("retry_in_seconds")
        if seconds is not None:
            return float(seconds)
    if resp.status_code in (409, 429):  # 409 is IDEMPOTENCY_CONFLICT: the same key is in flight
        try:
            return float(resp.headers["Retry-After"])
        except (KeyError, ValueError):
            return None
    return None


def _describe(resp: httpx.Response, errors: list[dict]) -> str:
    codes = sorted({str((e.get("extensions") or {}).get("code", "unknown")) for e in errors})
    return f"HTTP {resp.status_code}" + (f": {', '.join(codes)}" if codes else "")


class MondayClient:
    def __init__(self, token: str, api_version: str, timeout: float,
                 transport: httpx.BaseTransport | None = None):
        self.http = httpx.Client(headers={"Authorization": token, "API-Version": api_version},
                                 timeout=timeout, transport=transport)

    def _post(self, payload: dict, headers: dict) -> tuple[httpx.Response, dict, list[dict]]:
        try:
            resp = self.http.post(API_URL, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise MondayError(type(exc).__name__) from exc
        body = _body(resp)
        return resp, body, body.get("errors") or []

    def execute(self, query: str, variables: dict, idempotency_key: str | None = None) -> tuple[dict, bool]:
        """Returns (data, replayed). Retries once after a rate limit if the wait is short."""
        payload = {"query": query, "variables": variables}
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
        resp, body, errors = self._post(payload, headers)
        wait = _wait_seconds(resp, errors)
        if wait is not None and wait <= MAX_WAIT_SECONDS:
            time.sleep(wait)
            resp, body, errors = self._post(payload, headers)
        # Errors arrive with HTTP 200 too, so errors[] is checked on every response.
        if resp.status_code >= 400 or errors or "data" not in body:
            raise MondayError(_describe(resp, errors))
        return body["data"], resp.headers.get("Idempotency-Replayed") == "true"

    def create_item(self, board_id: str, group_id: str, name: str, values: dict,
                    idempotency_key: str) -> tuple[str, str, bool]:
        data, replayed = self.execute(CREATE_ITEM, {"board": board_id, "group": group_id, "name": name,
                                                    "values": json.dumps(values)}, idempotency_key)
        return data["create_item"]["id"], data["create_item"]["url"], replayed

    def change_columns(self, board_id: str, item_id: str, values: dict, idempotency_key: str | None = None) -> None:
        self.execute(CHANGE_COLUMNS, {"board": board_id, "item": item_id, "values": json.dumps(values)},
                     idempotency_key)

    def fetch_item(self, item_id: str, board: "BoardConfig") -> "FreshItem":
        status_col, draft_col = board.columns["status"], board.columns["draft"]
        data, _ = self.execute(FETCH_ITEM, {"item": item_id, "columns": [status_col, draft_col]})
        if not data["items"]:
            raise MondayError("item not found")
        item = data["items"][0]
        columns = {c["id"]: c for c in item["column_values"]}
        if status_col not in columns or draft_col not in columns:  # a column was deleted on the board
            raise MondayError("status or draft column missing")
        status = columns[status_col]
        return FreshItem(str(item["board"]["id"]), status.get("index"), status["text"] or "",
                         columns[draft_col]["text"] or "", item["url"])

    def create_webhook(self, board_id: str, url: str, column_id: str) -> str:
        config = {"columnId": column_id, "columnValue": {"$any$": True}}
        data, _ = self.execute(CREATE_WEBHOOK, {"board": board_id, "url": url, "config": json.dumps(config)})
        return str(data["create_webhook"]["id"])

    def column_texts(self, item_id: str, column_ids: list[str]) -> dict[str, str]:
        data, _ = self.execute(COLUMN_TEXTS, {"item": item_id, "columns": column_ids})
        if not data["items"]:  # a human deleted the item on the board
            raise MondayError("item not found")
        return {c["id"]: c["text"] or "" for c in data["items"][0]["column_values"]}

    def create_update(self, item_id: str, body: str) -> None:
        self.execute(CREATE_UPDATE, {"item": item_id, "body": body})

    def delete_item(self, item_id: str) -> None:
        self.execute(DELETE_ITEM, {"item": item_id})

    def close(self) -> None:
        self.http.close()


@dataclass(frozen=True)
class BoardConfig:
    board_id: str
    group_id: str
    columns: dict[str, str]  # our key -> Monday column id
    labels: dict[str, dict[str, int]]  # column key -> label text -> label id
    webhook_id: str | None = None  # saved by scripts/register_webhook.py


@dataclass(frozen=True)
class FreshItem:
    board_id: str
    status_index: int | None
    status_text: str
    draft: str
    url: str | None = None


def is_approved(board: BoardConfig, label_id: int | None, label_text: str | None) -> bool:
    """Compare by label id; only if Monday sent no id, by the label text."""
    if label_id is not None:
        return label_id == board.labels["status"][APPROVED]
    return label_text == APPROVED


def load_board_config() -> BoardConfig:
    try:
        data = json.loads(Path(BOARD_CONFIG_PATH).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"{BOARD_CONFIG_PATH} not found: run scripts/setup_board.py first") from None
    return BoardConfig(**data)


def _date(iso: str) -> dict:
    moment = datetime.fromisoformat(iso)
    if moment.tzinfo is None:  # received_at may arrive without a zone; treat it as UTC
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(timezone.utc)
    return {"date": moment.strftime("%Y-%m-%d"), "time": moment.strftime("%H:%M:%S")}


def item_name(record: dict) -> str:
    name = record["subject"].strip()
    if not name:
        summary = (record["triage"] or {}).get("summary", "")
        name = f"(no subject) {summary[:60]}".strip()
    return name[:255]


def column_values(record: dict, board: BoardConfig, include_draft: bool = True,
                  include_status: bool = True) -> dict:
    """All columns except Sent at (Part 5). Status and dropdown values use label ids."""
    col, labels = board.columns, board.labels
    triage = record["triage"]
    flags = record["flags"]
    values = {
        col["requester"]: {"email": record["from_email"], "text": record["from_name"] or record["from_email"]},
        # Monday silently empties text that looks like an HTML tag, such as <id@host>.
        col["message_id"]: record["message_id"].strip("<>"),
        col["received"]: _date(record["received_at"] or record["created_at"]),
        col["flags"]: ", ".join(flags) or None,
        col["error"]: record["error"],
    }
    if include_status:
        values[col["status"]] = {"index": labels["status"][record["review_status"]]}
    urgency = triage["urgency"] if triage else ("urgent" if "opt_out" in flags else None)
    if urgency:
        values[col["urgency"]] = {"index": labels["urgency"][urgency]}
    if triage:
        values[col["category"]] = {"ids": [labels["category"][triage["category"]]]}
        values[col["sentiment"]] = {"index": labels["sentiment"][triage["sentiment"]]}
        values[col["confidence"]] = str(triage["confidence"])
        values[col["summary"]] = {"text": triage["summary"]}
        if include_draft:
            values[col["draft"]] = {"text": triage["draft_reply"]}
    return values


def sent_values(board: BoardConfig, now: str) -> dict:
    return {board.columns["status"]: {"index": board.labels["status"]["Sent"]}, board.columns["sent_at"]: _date(now)}


def send_failed_values(board: BoardConfig, error: str) -> dict:
    return {board.columns["status"]: {"index": board.labels["status"]["Send failed"]}, board.columns["error"]: error}


def update_body(record: dict) -> str:
    triage = record["triage"]
    first = f"AI reason: {triage['reason']}" if triage else f"Triage failed: {record['error']}"
    lines = [first, f"Flags: {', '.join(record['flags']) or 'none'}", f"Model profile: {record['model_profile']}"]
    # Model text is escaped in case Monday renders the body as HTML.
    return "<br>".join(html.escape(line) for line in lines)


def create_key(message_id: str) -> str:
    # Header values must be ASCII, and a Message-ID may not be.
    return "create:" + hashlib.sha256(message_id.encode()).hexdigest()


def push_ticket(client: MondayClient, board: BoardConfig, record: dict,
                save_item_id: Callable[[str], None]) -> tuple[str, str | None]:
    """Create or refresh the ticket's item and post an Update. Returns (item_id, url or None)."""
    item_id, url, created_now = record["monday_item_id"], None, False
    if item_id is None:
        item_id, url, replayed = client.create_item(board.board_id, board.group_id, item_name(record),
                                                    column_values(record, board), create_key(record["message_id"]))
        save_item_id(item_id)  # saved at once, so a later failure cannot lead to a second item
        created_now = not replayed
    if not created_now:
        # The item already existed (a retry, or a replayed create): refresh it, but keep a draft a
        # human typed and a Status a human set.
        draft_col, status_col = board.columns["draft"], board.columns["status"]
        texts = client.column_texts(item_id, [draft_col, status_col])
        keep_draft = bool(texts[draft_col].strip())
        keep_status = texts[status_col] not in ("", "Needs human")
        client.change_columns(board.board_id, item_id, column_values(
            record, board, include_draft=not keep_draft, include_status=not keep_status))
    client.create_update(item_id, update_body(record))
    return item_id, url
