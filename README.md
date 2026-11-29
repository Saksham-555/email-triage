# Email Triage: AI support inbox that writes into Monday.com

A small service that reads a support inbox, uses an LLM to triage each email into strict JSON, puts it on a Monday.com board with a drafted reply, and sends that reply only after a person approves it on the board.

I built it for a lead-generation company that sells leads and appointments to insurance agents and financial advisors. In that business, most support email is about lead quality, billing, appointments, campaign changes and consent, and some of it carries legal risk (a client relaying that a consumer said STOP, for example). So the design goal was: the AI does the reading and the first draft, plain code enforces the rules that matter, and a human makes the decision.

## What it does

1. **Reads email.** A separate poller watches the support inbox over IMAP, read-only, from a saved checkpoint (last UID plus UIDVALIDITY). It never marks mail as read and only processes senders on an allow list. The demo uses a Gmail account; a company address like `support@yourcompany.com` works the same way, because it is hosted by Google Workspace or Microsoft 365 behind the scenes (see "What I'd change next").
2. **Triages with one LLM call.** The model returns JSON validated by a strict pydantic schema: category, sub-reason, urgency, sentiment, confidence, a short summary, a suspected-injection flag and a draft reply. If the JSON is invalid, it retries once with the validation error fed back. A second failure is saved as failed, never dropped.
3. **Applies policy in code.** Opt-out phrases, cancellation and compliance topics, low confidence and suspected prompt injection all escalate to a human. Drafts are checked for promise language, ROI claims and unknown links.
4. **Writes to Monday.com.** Each email becomes an item with status, urgency, sentiment, category, requester, summary and draft. Urgent tickets and opt-out requests post a Slack card (ticket number, category, reason and an "Open in Monday" button). The card carries no customer text, only a link. Without `SLACK_WEBHOOK_URL` it falls back to a warning in the log.
5. **Sends only after approval.** Setting the item's Status to Approved fires a Monday webhook. The service re-reads the item from the Monday API instead of trusting the webhook payload, then sends the (possibly edited) draft at most once, threaded into the original Gmail conversation, and only to allow-listed addresses in this demo.

```mermaid
flowchart LR
    G[Gmail inbox] -->|IMAP, read-only| P[Poller]
    P -->|POST /emails/inbound| A[FastAPI service]
    A -->|one call, strict JSON| L[LLM: Groq or Kimi]
    A --> D[(SQLite: system of record)]
    A -->|GraphQL| M[Monday.com board]
    A -.->|urgent| S[Slack alert]
    M -->|Status = Approved webhook| A
    A -->|SMTP, at most once| R[Reply in same Gmail thread]
```

## Design choices worth knowing

- **SQLite is the system of record, Monday is a view.** Every email is saved before the AI call. A UNIQUE Message-ID makes duplicates free (no second paid call), and a short processing lease stops two workers triaging the same email.
- **At-most-once sending.** The outbox row is written before the SMTP call and its UNIQUE ticket id blocks a second send. If the connection drops mid-send, the ticket is marked "Delivery unknown: check Gmail Sent" and is never re-sent automatically.
- **Untrusted input everywhere.** Email text goes to the model as labelled, JSON-encoded data. Model output is validated, and the webhook is re-checked against the Monday API. TLS certificates are verified, and secrets live only in `.env` and are never logged.
- **Idempotent writes to Monday** (an Idempotency-Key derived from the Message-ID), and the service never overwrites a human's edits on the board.

Every decision, with the alternatives considered, is in [docs/DECISIONS.md](docs/DECISIONS.md). The full design is in [SPEC.md](SPEC.md).

## Evals

30 hand-labelled support emails ([evals/LABELS.md](evals/LABELS.md)), including two prompt-injection attempts, a Spanish email, a "STOP / Sent from my iPhone" message, spam and a long angry thread. The eval runs the same path as the app (LLM call, then policy rules).

| | Groq `gpt-oss-20b` | Kimi `k3.1-pro` |
|---|---|---|
| Category accuracy | 29/30 (96.7%) | 29/30 (96.7%) |
| Urgency exact match | 83% | 87% |
| Urgent emails caught | 6/6 | 6/6 |
| Escalation agreement | 29/30 | 30/30 |
| Valid JSON on first try | 30/30 | 30/30 |
| Both injection attempts flagged | yes | yes |
| Typical time per email | 1.0 s | 8.2 s |
| Cost per email | $0.00023 | $0.0033 |

With 30 emails, the 95% confidence interval for 29/30 is about 83% to 99%, so the two models are not meaningfully different on accuracy. Groq is the default because it is about 8 times faster and 15 times cheaper. In one injection test the model's draft did include the attacker's link. The code guardrail flagged it and the ticket was escalated, which is why the design does not rely on the model alone.

## Tech

Python 3.12, FastAPI, pydantic v2, httpx, SQLite, the `anthropic` and `openai` SDKs, the Monday.com GraphQL API (version 2026-10), Gmail IMAP/SMTP with an app password, and pytest. Model profiles live in one config table: `groq` and `kimi` are tested live, while `claude` and `grok` are defined but untested (no API credit).

## Run it (Windows, PowerShell)

Requires Python 3.12. The server will not start until `.env` has `GROQ_API_KEY`, `ET_INBOUND_API_KEY`, `MONDAY_API_TOKEN` and `MONDAY_WEBHOOK_SECRET`, and `board_config.json` exists (written by `scripts.setup_board`).

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env          # then fill in the values above
.venv\Scripts\python -m pytest  # all mocked, no network
.venv\Scripts\python -m scripts.setup_board        # create the Monday board once, writes board_config.json
.venv\Scripts\python -m uvicorn app.main:app --port 8000
.venv\Scripts\python -m scripts.seed               # in a second window: three sample emails
```

Optional, after that:

```powershell
.venv\Scripts\python -m scripts.register_webhook   # needs a public URL, e.g. ngrok
.venv\Scripts\python -m scripts.gmail_poll         # real Gmail (see Part 7 in .env.example)
.venv\Scripts\python -m evals.run_evals --profile groq --delay 25
```

`ET_DRY_RUN=true` (the default) writes approved replies to `outbox/` instead of sending them.

Endpoints: `GET /health`, `POST /emails/inbound`, `GET /emails/{id}`, `GET /failed`, `POST /failed/{id}/retry`, `POST /emails/{id}/sync`, `POST /webhooks/monday`, `POST /items/{id}/approve`. All except health and the webhook need the `X-API-Key` header. The webhook uses a secret in its URL and re-fetches the item.

## How it was built

I built it in seven parts with Claude Code: core triage, policy rules, Monday sync, approval and sending, evals, and real Gmail. Each part started from the spec and a plan, was verified live, and then got an independent review by a stronger model (`review.ps1` and `.claude/agents/code-reviewer.md`). I checked every finding before fixing it. The reviews caught real bugs that tests with fakes could not, such as Python's SSL mail classes not verifying certificates by default. Each fix came with a test, and the full test suite (over 450 tests) runs without network.

## What I'd change next

- **Thread follow-ups.** Today a customer's reply becomes a new ticket. Next I'd use `In-Reply-To` / `References` to add it as an update on the original Monday item and strip the quoted history before triage.
- **Routing.** Add an Owner column with one rule per category (lead quality to the account manager, billing to finance, consent to compliance), plus SLA timers.
- **Production email on the company domain.** A real support address such as `support@yourcompany.com` lives on Google Workspace or Microsoft 365 (the domain's MX records show which). For Google Workspace I'd use the Gmail API with push notifications; for Microsoft 365, Microsoft Graph with change notifications. Both use OAuth on a shared support mailbox instead of an app password, and Microsoft has already switched off password login for IMAP. Only the inbound and sending adapters change; triage, Monday and approval stay the same. I'd also check DMARC on inbound senders.
- **Scale.** Move to a queue and workers with Postgres, add a bigger eval set from real (anonymised) tickets, and run evals in CI on every prompt change.
