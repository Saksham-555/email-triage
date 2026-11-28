import dataclasses
import hmac
import logging
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request

from app import store
from app.alerts import alert_urgent, is_urgent
from app.approval import approve, approve_in_background
from app.config import Settings, get_settings
from app.llm import LLMClient, make_client
from app.monday import BoardConfig, MondayClient, MondayError, is_approved, load_board_config, push_ticket
from app.policy import apply_policy
from app.schema import InboundEmail
from app.sender import DryRunSender, Sender, SmtpSender
from app.triage import run_triage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx and httpx2 (used by the LLM SDKs) log every request URL at INFO; the Slack webhook URL is a secret.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)
log = logging.getLogger("email_triage")

SECRET_IN_URL = re.compile(r"([?&]k=)[^&\s]*")


class HideWebhookSecret(logging.Filter):
    """uvicorn's access log prints the full path, and the webhook secret is in its query string."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.args = tuple(SECRET_IN_URL.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args)
        return True


logging.getLogger("uvicorn.access").addFilter(HideWebhookSecret())

ALERT_TIMEOUT_SECONDS = 5


@dataclass
class Integrations:
    monday: MondayClient
    board: BoardConfig
    alert_http: httpx.Client
    sender: Sender

    def close(self) -> None:
        self.monday.close()
        self.alert_http.close()


def make_sender(settings: Settings) -> Sender:
    if settings.dry_run:
        return DryRunSender(settings.db_path)
    return SmtpSender(settings.db_path, settings.gmail_address, settings.gmail_app_password,
                      settings.send_allowlist, settings.timeout_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()  # fails fast on a bad profile or missing key
    board = load_board_config()  # fails fast if setup_board.py has not been run
    store.init_db(settings.db_path)
    # One client each for the app's lifetime so connection pools are reused and closed on shutdown.
    app.state.llm_client = make_client(settings.profile, settings.llm_api_key, settings.timeout_seconds)
    app.state.integrations = Integrations(
        MondayClient(settings.monday_api_token, settings.monday_api_version, settings.timeout_seconds),
        board, httpx.Client(timeout=ALERT_TIMEOUT_SECONDS), make_sender(settings))
    log.info("started with model profile %s sender=%s", settings.profile.name,
             "dry-run" if settings.dry_run else "smtp")
    yield
    app.state.llm_client.close()
    app.state.integrations.close()


app = FastAPI(title="Email Triage", lifespan=lifespan)

SettingsDep = Annotated[Settings, Depends(get_settings)]


def require_api_key(settings: SettingsDep, x_api_key: Annotated[str | None, Header()] = None) -> None:
    if x_api_key is None or not hmac.compare_digest(x_api_key.encode(), settings.inbound_api_key.encode()):
        raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")


def get_llm_client(request: Request) -> LLMClient:
    return request.app.state.llm_client


def get_integrations(request: Request) -> Integrations:
    return request.app.state.integrations


ClientDep = Annotated[LLMClient, Depends(get_llm_client)]
IntegrationsDep = Annotated[Integrations, Depends(get_integrations)]
auth = [Depends(require_api_key)]


def _response(record: dict, status: str | None = None) -> dict:
    return {
        "ticket_id": record["id"],
        "message_id": record["message_id"],
        "status": status or record["status"],
        "attempts": record["attempts"],
        "triage": record["triage"],
        "review_status": record["review_status"],
        "flags": record["flags"],
        "error": record["error"],
        "monday_item_id": record["monday_item_id"],
    }


def _push(settings: Settings, integ: Integrations, record: dict) -> tuple[str, str | None]:
    def save(item_id: str) -> None:
        store.set_monday_item_id(settings.db_path, record["id"], item_id)

    item_id, url = push_ticket(integ.monday, integ.board, record, save)
    store.set_monday_synced(settings.db_path, record["id"])
    log.info("ticket_id=%s monday_item_id=%s", record["id"], item_id)
    return item_id, url


def _triage_and_save(settings: Settings, client: LLMClient, integ: Integrations, ticket_id: int,
                     email: InboundEmail) -> dict:
    outcome = run_triage(email, client, settings.profile, settings.company_name)
    policy = apply_policy(email, outcome.triage, settings.allowed_link_domains)
    outcome = dataclasses.replace(outcome, triage=policy.triage)  # the opt-out override is what gets saved
    store.save_outcome(settings.db_path, ticket_id, outcome, policy.review_status, policy.flags,
                       settings.profile.name)
    log.info("ticket_id=%s status=%s attempts=%s latency_ms=%s tokens_in=%s tokens_out=%s cost_usd=%.6f",
             ticket_id, outcome.status, outcome.attempts, outcome.latency_ms, outcome.tokens_in,
             outcome.tokens_out, outcome.cost_usd)
    # The ticket is already saved, so a Monday failure loses nothing: /sync pushes it later.
    item_url = None
    try:
        _, item_url = _push(settings, integ, store.get(settings.db_path, ticket_id))
    except MondayError as exc:  # the message holds only the HTTP status or error codes
        log.warning("ticket_id=%s monday push failed: %s", ticket_id, exc)
    except Exception as exc:  # any other failure must not stop the alert; its message may hold email text
        log.warning("ticket_id=%s monday push failed: %s", ticket_id, type(exc).__name__)
    record = store.get(settings.db_path, ticket_id)
    if is_urgent(record) and store.claim_alert(settings.db_path, ticket_id):
        alert_urgent(settings.slack_webhook_url, integ.alert_http, record, item_url)
    return _response(record)


@app.get("/health")
def health(settings: SettingsDep) -> dict:
    return {"status": "ok", "model_profile": settings.profile.name}


@app.post("/emails/inbound", dependencies=auth)
def inbound(email: InboundEmail, settings: SettingsDep, client: ClientDep, integ: IntegrationsDep) -> dict:
    ticket_id = store.claim(settings.db_path, email, settings.profile.name)
    if ticket_id is None:
        record = store.get_by_message_id(settings.db_path, email.message_id)
        log.info("ticket_id=%s status=duplicate", record["id"])
        return _response(record, status="duplicate")
    return _triage_and_save(settings, client, integ, ticket_id, email)


@app.get("/emails/{ticket_id}", dependencies=auth)
def get_email(ticket_id: int, settings: SettingsDep) -> dict:
    record = store.get(settings.db_path, ticket_id)
    if record is None:
        raise HTTPException(status_code=404, detail="ticket not found")
    return record


@app.get("/failed", dependencies=auth)
def failed(settings: SettingsDep) -> list[dict]:
    return store.list_failed(settings.db_path)


@app.post("/failed/{ticket_id}/retry", dependencies=auth)
def retry(ticket_id: int, settings: SettingsDep, client: ClientDep, integ: IntegrationsDep) -> dict:
    record = store.get(settings.db_path, ticket_id)
    if record is None:
        raise HTTPException(status_code=404, detail="ticket not found")
    if not store.claim_retry(settings.db_path, ticket_id):
        raise HTTPException(status_code=409, detail="ticket is not failed or is still being processed")
    email = InboundEmail.model_validate(record)
    return _triage_and_save(settings, client, integ, ticket_id, email)


@app.post("/emails/{ticket_id}/sync", dependencies=auth)
def sync(ticket_id: int, settings: SettingsDep, integ: IntegrationsDep) -> dict:
    """Push a saved ticket whose last push did not complete, reusing its item if it has one.
    Never sends an alert."""
    record = store.get(settings.db_path, ticket_id)
    if record is None:
        raise HTTPException(status_code=404, detail="ticket not found")
    if record["status"] == "processing":
        raise HTTPException(status_code=409, detail="ticket is still being processed")
    if record["monday_synced_at"] is None:
        try:
            _push(settings, integ, record)
        except MondayError as exc:
            log.warning("ticket_id=%s monday sync failed: %s", ticket_id, exc)
            raise HTTPException(status_code=502, detail=f"Monday push failed: {exc}") from exc
    return _response(store.get(settings.db_path, ticket_id))


@app.post("/webhooks/monday")
def monday_webhook(payload: dict, background: BackgroundTasks, settings: SettingsDep, integ: IntegrationsDep,
                   k: str = "") -> dict:
    """Checks the secret, answers the challenge, records the event and returns at once; the approval
    runs after the response, so Monday never waits on our API calls."""
    if not hmac.compare_digest(k.encode(), settings.monday_webhook_secret.encode()):
        raise HTTPException(status_code=401, detail="invalid webhook secret")
    if "challenge" in payload:
        return {"challenge": payload["challenge"]}
    event = payload.get("event") or {}
    label = (event.get("value") or {}).get("label") or {}
    trigger, board_id, column = event.get("triggerUuid"), str(event.get("boardId")), event.get("columnId")
    item_id, user_id = str(event.get("pulseId")), str(event.get("userId"))
    board = integ.board
    if not trigger:
        reason = "no triggerUuid"
    elif not store.record_webhook_event(settings.db_path, trigger, item_id, user_id):
        reason = "repeat"
    elif board_id != board.board_id:
        reason = "other board"
    elif column != board.columns["status"]:
        reason = "other column"
    elif not is_approved(board, label.get("index"), label.get("text")):
        reason = "not Approved"  # includes our own Sent and Send failed writes
    else:
        background.add_task(approve_in_background, settings.db_path, integ.monday, board, integ.sender, item_id,
                            user_id, settings.slack_webhook_url, integ.alert_http)
        return {}
    log.info("webhook ignored reason=%s trigger=%s board=%s column=%s label=%s", reason, trigger, board_id,
             column, label.get("index"))
    return {}


APPROVE_STATUS = {"sent": 200, "already_sent": 200, "sent_board_update_failed": 200, "board_update_failed": 200,
                  "unknown_item": 404, "wrong_board": 409, "not_approved": 409, "empty_draft": 409,
                  "in_progress": 409, "monday_error": 502, "send_failed": 502, "delivery_unknown": 502}


@app.post("/items/{item_id}/approve", dependencies=auth)
def approve_item(item_id: str, settings: SettingsDep, integ: IntegrationsDep) -> dict:
    """Manual fallback for when the tunnel is down: the same checks and send as the webhook."""
    approval = approve(settings.db_path, integ.monday, integ.board, integ.sender, item_id, "manual")
    if APPROVE_STATUS[approval.result] != 200:
        raise HTTPException(status_code=APPROVE_STATUS[approval.result], detail=approval.result)
    return {"ticket_id": approval.ticket_id, "item_id": item_id, "result": approval.result,
            "board_updated": approval.board_updated}
