"""Create the triage board on Monday.com once and write board_config.json.

Run from the project folder: .venv\\Scripts\\python -m scripts.setup_board
"""
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from app import monday
from app.monday import MondayClient

BOARD_NAME = "Email Triage"
GROUP_NAME = "Tickets"

# Index 5 is skipped: Monday uses it for the default empty label.
STATUS_INDEXES = [0, 1, 2, 3, 4, 6, 7]
STATUS_COLUMNS = {
    "status": ("Status", [("Needs review", "working_orange"), ("Approved", "done_green"), ("Sent", "grass_green"),
                          ("Rejected", "dark_red"), ("Escalated", "stuck_red"), ("Needs human", "purple"),
                          ("Send failed", "explosive")]),
    "urgency": ("Urgency", [("low", "bright_blue"), ("medium", "egg_yolk"), ("high", "dark_orange"),
                            ("urgent", "stuck_red")]),
    "sentiment": ("Sentiment", [("negative", "stuck_red"), ("neutral", "american_gray"), ("positive", "done_green")]),
}
CATEGORIES = ["lead_quality", "appointments", "billing", "campaign_changes", "account_tech",
              "compliance_consent", "cancellation", "other"]
PLAIN_COLUMNS = {  # key: (title, column type)
    "requester": ("Requester", "email"),
    "message_id": ("Message-ID", "text"),
    "received": ("Received", "date"),
    "confidence": ("AI confidence", "numbers"),
    "summary": ("AI summary", "long_text"),
    "draft": ("AI draft reply", "long_text"),
    "flags": ("Flags", "text"),
    "sent_at": ("Sent at", "date"),
    "error": ("Error", "text"),
}

CREATE_BOARD = """mutation ($name: String!) {
  create_board(board_name: $name, board_kind: private, empty: true) { id } }"""
CREATE_GROUP = """mutation ($board: ID!, $name: String!) { create_group(board_id: $board, group_name: $name) { id } }"""
CREATE_STATUS = """mutation ($board: ID!, $title: String!, $defaults: CreateStatusColumnSettingsInput!) {
  create_status_column(board_id: $board, title: $title, defaults: $defaults) { id settings } }"""
CREATE_DROPDOWN = """mutation ($board: ID!, $title: String!, $defaults: CreateDropdownColumnSettingsInput!) {
  create_dropdown_column(board_id: $board, title: $title, defaults: $defaults) { id settings } }"""
CREATE_COLUMN = """mutation ($board: ID!, $title: String!, $type: ColumnType!) {
  create_column(board_id: $board, title: $title, column_type: $type) { id } }"""


def _label_ids(settings: dict) -> dict[str, int]:
    # Label ids come from the column settings, never from screen order.
    return {label["label"]: label["id"] for label in settings["labels"]}


def build_board(client: MondayClient) -> dict:
    board_id = client.execute(CREATE_BOARD, {"name": BOARD_NAME})[0]["create_board"]["id"]
    group_id = client.execute(CREATE_GROUP, {"board": board_id, "name": GROUP_NAME})[0]["create_group"]["id"]
    columns, labels = {}, {}
    for key, (title, options) in STATUS_COLUMNS.items():
        defaults = {"labels": [{"label": label, "color": color, "index": index}
                               for (label, color), index in zip(options, STATUS_INDEXES)]}
        column = client.execute(CREATE_STATUS, {"board": board_id, "title": title, "defaults": defaults})[0]
        columns[key] = column["create_status_column"]["id"]
        labels[key] = _label_ids(column["create_status_column"]["settings"])
    column = client.execute(CREATE_DROPDOWN, {"board": board_id, "title": "Category",
                                              "defaults": {"labels": [{"label": c} for c in CATEGORIES]}})[0]
    columns["category"] = column["create_dropdown_column"]["id"]
    labels["category"] = _label_ids(column["create_dropdown_column"]["settings"])
    for key, (title, column_type) in PLAIN_COLUMNS.items():
        column = client.execute(CREATE_COLUMN, {"board": board_id, "title": title, "type": column_type})[0]
        columns[key] = column["create_column"]["id"]
    return {"board_id": board_id, "group_id": group_id, "columns": columns, "labels": labels}


def main() -> None:
    path = Path(monday.BOARD_CONFIG_PATH)
    if path.exists():
        sys.exit(f"{path} already exists, so the board was already created. Delete the file only if you "
                 "really want a second board.")
    load_dotenv()
    client = MondayClient(os.environ["MONDAY_API_TOKEN"], os.environ.get("MONDAY_API_VERSION", "2026-10"), 30)
    try:
        config = build_board(client)
    finally:
        client.close()
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    print(f"created board {config['board_id']} and wrote {path}")


if __name__ == "__main__":
    main()
