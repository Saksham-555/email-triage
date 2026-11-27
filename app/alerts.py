"""Urgent-ticket alert: a Slack message if a webhook is set, else a WARNING log line."""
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
    if webhook_url is None:
        log.warning(text)
        return
    try:
        http.post(webhook_url, json={"text": text}).raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("slack alert failed (%s); %s", type(exc).__name__, text)
