"""Alerts for urgent tickets and failed approvals: a Slack message if a webhook is set, else a WARNING log line."""
import logging

import httpx

log = logging.getLogger("email_triage.alerts")


def is_urgent(record: dict) -> bool:
    return "opt_out" in record["flags"] or (record["triage"] or {}).get("urgency") == "urgent"


def alert_urgent(webhook_url: str | None, http: httpx.Client, record: dict, item_url: str | None) -> None:
    # Ids, category and flags only: no email body, address or model text.
    category = (record["triage"] or {}).get("category", "unknown (triage failed)")
    monday = item_url or record["monday_item_id"] or "not on the board yet"
    text = (f"URGENT ticket_id={record['id']} category={category} "
            f"flags={','.join(record['flags']) or 'none'} monday={monday}")
    _send(webhook_url, http, text)


def alert_approval_failed(webhook_url: str | None, http: httpx.Client, ticket_id: int | None, item_link: str,
                          result: str) -> None:
    # Ticket id, item link and result only.
    _send(webhook_url, http, f"APPROVAL FAILED ticket_id={ticket_id} result={result} monday={item_link}")


def _send(webhook_url: str | None, http: httpx.Client, text: str) -> None:
    if webhook_url is None:
        log.warning(text)
        return
    try:
        http.post(webhook_url, json={"text": text}).raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("slack alert failed (%s); %s", type(exc).__name__, text)
