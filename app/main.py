import dataclasses
import hmac
import logging
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request

from app import store
from app.config import Settings, get_settings
from app.llm import LLMClient, make_client
from app.policy import apply_policy
from app.schema import InboundEmail
from app.triage import run_triage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("email_triage")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()  # fails fast on a bad profile or missing key
    store.init_db(settings.db_path)
    # One client for the app's lifetime so its connection pool is reused and closed on shutdown.
    app.state.llm_client = make_client(settings.profile, settings.llm_api_key, settings.timeout_seconds)
    log.info("started with model profile %s", settings.profile.name)
    yield
    app.state.llm_client.close()


app = FastAPI(title="Email Triage", lifespan=lifespan)

SettingsDep = Annotated[Settings, Depends(get_settings)]


def require_api_key(settings: SettingsDep, x_api_key: Annotated[str | None, Header()] = None) -> None:
    if x_api_key is None or not hmac.compare_digest(x_api_key.encode(), settings.inbound_api_key.encode()):
        raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")


def get_llm_client(request: Request) -> LLMClient:
    return request.app.state.llm_client


ClientDep = Annotated[LLMClient, Depends(get_llm_client)]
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
    }


def _triage_and_save(settings: Settings, client: LLMClient, ticket_id: int, email: InboundEmail) -> dict:
    outcome = run_triage(email, client, settings.profile, settings.company_name)
    policy = apply_policy(email, outcome.triage, settings.allowed_link_domains)
    outcome = dataclasses.replace(outcome, triage=policy.triage)  # the opt-out override is what gets saved
    store.save_outcome(settings.db_path, ticket_id, outcome, policy.review_status, policy.flags,
                       settings.profile.name)
    log.info("ticket_id=%s status=%s attempts=%s latency_ms=%s tokens_in=%s tokens_out=%s cost_usd=%.6f",
             ticket_id, outcome.status, outcome.attempts, outcome.latency_ms, outcome.tokens_in,
             outcome.tokens_out, outcome.cost_usd)
    return _response(store.get(settings.db_path, ticket_id))


@app.get("/health")
def health(settings: SettingsDep) -> dict:
    return {"status": "ok", "model_profile": settings.profile.name}


@app.post("/emails/inbound", dependencies=auth)
def inbound(email: InboundEmail, settings: SettingsDep, client: ClientDep) -> dict:
    ticket_id = store.claim(settings.db_path, email, settings.profile.name)
    if ticket_id is None:
        record = store.get_by_message_id(settings.db_path, email.message_id)
        log.info("ticket_id=%s status=duplicate", record["id"])
        return _response(record, status="duplicate")
    return _triage_and_save(settings, client, ticket_id, email)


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
def retry(ticket_id: int, settings: SettingsDep, client: ClientDep) -> dict:
    record = store.get(settings.db_path, ticket_id)
    if record is None:
        raise HTTPException(status_code=404, detail="ticket not found")
    if not store.claim_retry(settings.db_path, ticket_id):
        raise HTTPException(status_code=409, detail="ticket is not failed or is still being processed")
    email = InboundEmail.model_validate(record)
    return _triage_and_save(settings, client, ticket_id, email)
