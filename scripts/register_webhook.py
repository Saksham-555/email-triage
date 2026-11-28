"""Register the Monday webhook for Status changes once and save its id in board_config.json.

The server and the ngrok tunnel must be running: Monday sends a challenge to the URL at registration.
Run from the project folder: .venv\\Scripts\\python -m scripts.register_webhook
"""
import json
import os
import sys
from pathlib import Path
from urllib.parse import quote

from dotenv import load_dotenv

from app import monday
from app.monday import MondayClient

MAX_URL_LENGTH = 255  # Monday's limit for the webhook url


def webhook_url(base_url: str, secret: str) -> str:
    return f"{base_url.strip().rstrip('/')}/webhooks/monday?k={quote(secret, safe='')}"


def main() -> None:
    load_dotenv()
    base_url = os.environ.get("PUBLIC_BASE_URL", "").strip()
    secret = os.environ.get("MONDAY_WEBHOOK_SECRET", "").strip()
    token = os.environ.get("MONDAY_API_TOKEN", "").strip()
    if not base_url or not secret or not token:
        sys.exit("PUBLIC_BASE_URL, MONDAY_WEBHOOK_SECRET and MONDAY_API_TOKEN must be set in .env")
    board = monday.load_board_config()
    if board.webhook_id:
        sys.exit(f"webhook {board.webhook_id} is already registered (see {monday.BOARD_CONFIG_PATH})")
    url = webhook_url(base_url, secret)
    if len(url) > MAX_URL_LENGTH:
        sys.exit(f"webhook URL is {len(url)} characters; Monday allows {MAX_URL_LENGTH}")
    client = MondayClient(token, os.environ.get("MONDAY_API_VERSION", "2026-10"), 30)
    try:
        webhook_id = client.create_webhook(board.board_id, url, board.columns["status"])
    finally:
        client.close()
    path = Path(monday.BOARD_CONFIG_PATH)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["webhook_id"] = webhook_id
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"registered webhook {webhook_id} and saved it in {path}")  # never the URL: it holds the secret


if __name__ == "__main__":
    main()
