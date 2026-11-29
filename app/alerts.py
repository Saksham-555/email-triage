"""Alerts for urgent tickets and failed approvals: a Slack message if a webhook is set, else a WARNING log line."""
import logging

import httpx

log = logging.getLogger("email_triage.alerts")

CATEGORY_LABELS = {
    "lead_quality": "Lead quality",
    "appointments": "Appointments",
    "billing": "Billing",
    "campaign_changes": "Campaign changes",
    "account_tech": "Account / tech",
    "compliance_consent": "Compliance / consent",
    "cancellation": "Cancellation",
    "other": "Other",
}
UNKNOWN_CATEGORY = "unknown (triage failed)"


def is_urgent(record: dict) -> bool:
    return "opt_out" in record["flags"] or (record["triage"] or {}).get("urgency") == "urgent"


def alert_urgent(webhook_url: str | None, http: httpx.Client, record: dict, item_url: str | None) -> None:
    # Ids, category and flags only: no email body, address or model text.
    category = (record["triage"] or {}).get("category")
    item_id = record["monday_item_id"]
    monday = item_url or item_id or "not on the board yet"
    text = (f"URGENT ticket_id={record['id']} category={category or UNKNOWN_CATEGORY} "
            f"flags={','.join(record['flags']) or 'none'} monday={monday}")
    blocks = _blocks(f"Urgent support ticket #{record['id']}", {
        "Category": CATEGORY_LABELS[category] if category else UNKNOWN_CATEGORY,
        "Reason": "opt-out request" if "opt_out" in record["flags"] else "urgent",
        "Flags": ", ".join(record["flags"]) or "none",
    }, item_url, item_id)
    _send(webhook_url, http, text, blocks)


def alert_approval_failed(webhook_url: str | None, http: httpx.Client, ticket_id: int | None, item_id: str,
                          item_url: str | None, result: str) -> None:
    # Ticket id, item link and result only.
    text = f"APPROVAL FAILED ticket_id={ticket_id} result={result} monday={item_url or item_id}"
    blocks = _blocks(f"Approval failed: ticket #{ticket_id}", {"Result": result}, item_url, item_id)
    _send(webhook_url, http, text, blocks)


def _blocks(title: str, fields: dict[str, str], item_url: str | None, item_id: str | None) -> list[dict]:
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": title}},
        {"type": "section", "fields": [{"type": "mrkdwn", "text": f"*{name}*\n{value}"}
                                       for name, value in fields.items()]},
    ]
    if item_url:
        blocks.append({"type": "actions", "elements": [
            {"type": "button", "text": {"type": "plain_text", "text": "Open in Monday"},
             "url": item_url, "style": "primary"}]})
    else:
        line = f"Monday item {item_id} (no link available)" if item_id else "Not on the board yet"
        blocks.append({"type": "context", "elements": [{"type": "plain_text", "text": line}]})
    return blocks


def _send(webhook_url: str | None, http: httpx.Client, text: str, blocks: list[dict]) -> None:
    if webhook_url is None:
        log.warning(text)
        return
    try:
        # Slack shows "text" in notifications and the blocks in the channel.
        http.post(webhook_url, json={"text": text, "blocks": blocks}).raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("slack alert failed (%s); %s", type(exc).__name__, text)
