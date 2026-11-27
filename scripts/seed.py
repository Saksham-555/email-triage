"""Post 3 sample emails to the running server. Fixed message_ids: a second run shows "duplicate"."""
import os

import httpx
from dotenv import load_dotenv

BASE_URL = "http://127.0.0.1:8000"

SAMPLES = [
    {
        "message_id": "<seed-001@example.com>",
        "from_email": "dana.agent@example.com",
        "from_name": "Dana Ruiz",
        "subject": "Bad leads again",
        "body": "Hi, 4 of the 10 final expense leads you sent yesterday had disconnected numbers. "
                "Two more said they never filled out any form. Can these be looked at?",
    },
    {
        "message_id": "<seed-002@example.com>",
        "from_email": "billing@advisorgroup.example.com",
        "from_name": "Mark Chen",
        "subject": "Invoice question",
        "body": "Our November invoice shows 120 leads but our CRM only received 104. "
                "Can you explain the difference before we pay?",
    },
    {
        "message_id": "<seed-003@example.com>",
        "from_email": "sam.loans@example.com",
        "from_name": "Sam Patel",
        "subject": "",
        "body": "One of your leads replied to my text saying STOP and asked us to never contact him again. "
                "His number is on the lead from Tuesday. Please remove him.",
    },
]


def main() -> None:
    load_dotenv()
    headers = {"X-API-Key": os.environ["ET_INBOUND_API_KEY"]}
    with httpx.Client(base_url=BASE_URL, headers=headers, timeout=120) as client:
        for email in SAMPLES:
            resp = client.post("/emails/inbound", json=email)
            resp.raise_for_status()
            data = resp.json()
            triage = data["triage"] or {}
            print(f"ticket_id={data['ticket_id']} status={data['status']} attempts={data['attempts']} "
                  f"category={triage.get('category')} urgency={triage.get('urgency')} "
                  f"review_status={data['review_status']}")


if __name__ == "__main__":
    main()
