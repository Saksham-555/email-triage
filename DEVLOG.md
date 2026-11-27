# DEVLOG

One line per change: date, part, what changed, why.

- 2026-11-27 Part 1: project created (git, .venv, packages, review tooling, SPEC, CLAUDE.md, docs). Why: start from the lead-qualifier template so the build follows the same tested pattern.
- 2026-11-27 Part 2: app/config.py with the 4 model profiles and Settings (keys hidden from repr, fail at startup if the profile key is missing). Why: one place for config; every base_url is explicit because the Anthropic SDK otherwise reads ANTHROPIC_BASE_URL from Claude Code's launcher.
- 2026-11-27 Part 2: app/schema.py with InboundEmail, Triage and a strict-mode JSON schema (length/range keywords removed; pydantic still enforces them). Why: providers' strict modes reject those keywords. A sub_reason on a non-lead_quality category is cleared and logged instead of costing a retry (owner's decision).
- 2026-11-27 Part 2: app/prompts.py sends the email JSON-encoded in a labelled untrusted block, with < and > escaped. Why: stops the body faking the closing tag; the sender address is not sent to the model.
- 2026-11-27 Part 2: app/llm.py with one LLMClient interface; Anthropic-format (kimi, claude) and OpenAI-format (groq, grok) adapters, SDK retries off, stop/finish reason checked, transport errors mapped to a short LLMError. Why: retries happen only in triage.py, and error bodies can echo email content.
- 2026-11-27 Part 2: app/triage.py with MAX_ATTEMPTS=2, the validation error fed back on retry (field and message only), and usage summed over attempts. Why: SPEC retry rule; no model output echoed into the DB or logs.
- 2026-11-27 Part 2: app/store.py inserts the row before the LLM call (as failed, "triage did not complete"), then updates it. Why: UNIQUE message_id blocks duplicates even when concurrent, and a crash mid-call leaves the ticket in /failed. Usage columns accumulate across retries.
- 2026-11-27 Part 2: app/main.py with /health, POST /emails/inbound, GET /emails/{id}, GET /failed, POST /failed/{id}/retry and X-API-Key via hmac.compare_digest. Why: SPEC API; review_status is a simple default until the Part 3 policy.
- 2026-11-27 Part 2: scripts/seed.py posts 3 sample emails with fixed message_ids. Why: SPEC criterion; a second run shows dedupe.
- 2026-11-27 Part 2: tests (90, all mocked; the SDK tests use httpx2.MockTransport because both SDKs use httpx2) plus test_live.py for kimi and groq, and the live marker in pytest.ini. Why: prove each Part 2 criterion without network.
- 2026-11-27 Part 2: tests/conftest.py autouse fixture no longer fakes env vars for live tests. Why: live tests were sending the fake keys (load_dotenv(override=False) keeps existing vars) and got 401 from both providers.
