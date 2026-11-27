import json

import httpx
import pytest

from app import monday
from app.monday import MondayClient
from scripts import setup_board

# Ids Monday might return: not in screen order and with gaps.
STATUS_IDS = {"Needs review": 0, "Approved": 1, "Sent": 2, "Rejected": 3, "Escalated": 4, "Needs human": 6,
              "Send failed": 101}


def fake_monday(requests: list):
    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        query, variables = body["query"], body["variables"]
        if "create_board" in query:
            return httpx.Response(200, json={"data": {"create_board": {"id": "9001"}}})
        if "create_group" in query:
            return httpx.Response(200, json={"data": {"create_group": {"id": "topics"}}})
        if "create_status_column" in query:
            names = [label["label"] for label in variables["defaults"]["labels"]]
            ids = STATUS_IDS if variables["title"] == "Status" else {n: 10 + i * 3 for i, n in enumerate(names)}
            settings = {"labels": [{"id": ids[n], "index": i, "label": n} for i, n in enumerate(names)]}
            return httpx.Response(200, json={"data": {"create_status_column": {
                "id": variables["title"].lower(), "settings": settings}}})
        if "create_dropdown_column" in query:
            settings = {"labels": [{"id": 50 + i, "label": label["label"]}
                                   for i, label in enumerate(variables["defaults"]["labels"])]}
            return httpx.Response(200, json={"data": {"create_dropdown_column": {"id": "dropdown_x", "settings": settings}}})
        return httpx.Response(200, json={"data": {"create_column": {"id": f"{variables['type']}_{len(requests)}"}}})
    return handler


def test_build_board_reads_label_ids_from_settings():
    requests = []
    config = setup_board.build_board(MondayClient("t", "2026-10", 5, httpx.MockTransport(fake_monday(requests))))
    assert (config["board_id"], config["group_id"]) == ("9001", "topics")
    assert config["labels"]["status"] == STATUS_IDS
    assert config["labels"]["urgency"] == {"low": 10, "medium": 13, "high": 16, "urgent": 19}
    assert config["labels"]["category"]["lead_quality"] == 50
    assert config["labels"]["category"]["other"] == 57
    assert set(config["columns"]) == {"status", "category", "urgency", "sentiment", "requester", "message_id",
                                      "received", "confidence", "summary", "draft", "flags", "sent_at", "error"}
    assert config["columns"]["category"] == "dropdown_x"
    # The board is private and empty; values are passed as variables.
    assert "board_kind: private" in requests[0]["query"] and "empty: true" in requests[0]["query"]
    assert requests[0]["variables"] == {"name": "Email Triage"}
    status = next(r for r in requests if r["variables"].get("title") == "Status")
    assert [label["index"] for label in status["variables"]["defaults"]["labels"]] == [0, 1, 2, 3, 4, 6, 7]
    types = sorted(r["variables"]["type"] for r in requests if "create_column(" in r["query"])
    assert types == ["date", "date", "email", "long_text", "long_text", "numbers", "text", "text", "text"]
    # Result loads as the app's BoardConfig.
    monday.BoardConfig(**config)


def test_refuses_when_config_exists(tmp_path, monkeypatch):
    existing = tmp_path / "board_config.json"
    existing.write_text("{}")
    monkeypatch.setattr(monday, "BOARD_CONFIG_PATH", str(existing))
    monkeypatch.setattr(setup_board, "MondayClient", lambda *args: pytest.fail("must not call Monday"))
    with pytest.raises(SystemExit, match="already exists"):
        setup_board.main()
    assert existing.read_text() == "{}"
