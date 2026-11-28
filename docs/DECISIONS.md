# Decision log

Each entry: what we chose, what else we considered, why, and the trade-off. Newest at the bottom.

## D1. Build AI email support triage into Monday.com (27 Nov)
- Considered: speed-to-lead engine on a CRM, a lead quality gate, an appointment reply handler, a weekly report writer.
- Why: Garrett named two of his three 90-day goals on the screening call: an AI system for email support tickets and a Monday.com integration. One demo covers both.
- Trade-off: more new code to learn than extending lead-qualifier, in about three days.

## D2. Categories come from how lead vendors work, not from Vroom's real inbox (27 Nov)
- Considered: generic helpdesk categories (bug, feature, question).
- Why: Vroom sells exclusive leads and booked appointments to insurance agents and financial advisors. In that industry, support is mostly about bad-lead replacements, no-shows, billing and campaign changes. Vroom's site publishes no return policy, so these come from industry patterns (EverQuote, MediaAlpha, Hometown Quotes return policies).
- Trade-off: they are a guess. Ask Garrett in the interview whether they match his inbox. Categories are one list in code, so changing them is easy.

## D3. Demo inbox is a JSON POST endpoint, not a real mailbox (27 Nov)
- Considered: Gmail API (push or polling), IMAP, Postmark, Mailgun, Cloudflare Email Workers, an n8n Gmail trigger.
- Why: every real option needs OAuth or DNS and adds ways for a live demo to break. SendGrid's free plan has ended and Postmark inbound needs a paid plan. A JSON endpoint is a clean seam: any of those sources can post to it later.
- Trade-off: the demo does not show a real inbox. Production path: Gmail API if the inbox is Google Workspace.

## D4. Models chosen by profile in .env: kimi and groq for now (27 Nov)
- Considered: Claude and Grok only, OpenRouter free models.
- Why: the job targets Claude and Grok, but there is no API credit for either. Kimi uses the Anthropic API format, so the same code runs on Claude with a profile change. Groq gpt-oss-20b supports strict JSON, is very fast and cheap. No free Grok has been live on OpenRouter since July 2026, and its free tier allows only 50 requests a day.
- Trade-off: the demo does not show a real Claude or Grok run. Say so honestly and show that the switch is one line.

## D5. One LLM call with one combined schema (27 Nov)
- Considered: a cheap model classifies, then a stronger model drafts.
- Why: for one email the split saves little and adds a round trip. Start simple, measure with evals, split only if drafts are weak.
- Trade-off: the draft quality is limited to the one model.

## D6. SQLite is the system of record, Monday is the screen (27 Nov)
- Considered: Monday as the only store.
- Why: every email, including failures, must be saved even if Monday or the LLM is down. SQLite gives a UNIQUE constraint on message_id for dedupe, which Monday cannot guarantee.
- Trade-off: two places hold ticket data; Monday is synced from SQLite.

## D7. A human approves every reply (27 Nov)
- Considered: auto-send low-risk replies.
- Why: replies go to financial-services clients. A wrong promise (refund, credit, results) costs money or breaks compliance. Prompt injection cannot be fully prevented, so the approval gate is the real safety control.
- Trade-off: slower replies. Later, very safe categories could be auto-sent once evals prove it.

## D8. Policy rules live in code, not only in the prompt (27 Nov)
- Considered: trusting the prompt alone.
- Why: prompts are followed most of the time, not always. Simple code checks (opt-out words, promise words, unknown links) are predictable and testable.
- Trade-off: rule lists need maintenance.

## D9. Triage runs inside the request (27 Nov)
- Considered: a background task or a job queue.
- Why: the demo shows the JSON result straight away, and tests stay simple.
- Trade-off: a slow model slows the request. Production change: queue plus workers.

## D10. Monday webhook security: URL secret plus re-fetch (27 Nov)
- Considered: trusting the webhook payload.
- Why: webhooks created with a personal token are not signed. So the URL carries a secret, and the code re-reads the item from the Monday API before sending. A conditional database update makes sure a reply is sent at most once, even though Monday retries webhooks for 30 minutes.
- Trade-off: the secret is in the URL. Production: a monday app with a signed JWT.

## D11. Every model profile sets its own base URL (27 Nov)
- Found by: Claude Code during Part 2.
- Why: the Anthropic SDK falls back to the ANTHROPIC_BASE_URL environment variable, which the Kimi launcher sets for Claude Code. Without an explicit address, the claude profile could silently send requests and keys to Moonshot.
- Trade-off: none worth noting.

## D12. The AI never sees the sender's address, and failed outputs are not stored (27 Nov)
- Considered: sending the whole email record; saving the raw invalid output for debugging.
- Why: the address is not needed to classify the email, so it stays out of the prompt (less personal data sent to a third party). Error records keep only the field and the problem, so customer text does not spread into logs.
- Trade-off: debugging a bad output needs a re-run rather than reading the saved text.

## D13. A processing lease instead of "save as failed first" (27 Nov, from the Opus review)
- Found by: Opus review finding 1. We had also noted it when reading the plan.
- Problem: a new email was saved as "failed" before the AI call, so a retry could start while the first call was still running, paying twice.
- Chosen: rows start as "processing" with a claim time. A retry may take a row only if it is "failed", or "processing" for more than 120 seconds (which means the first attempt crashed). One conditional database update does the claim, so two retries cannot both win.
- Considered: a plain "processing" status (a crash would leave the row stuck forever), or ignoring it (fine for a demo, weak in an interview).
- Trade-off: one more column and a time limit to choose. 120 seconds is four times the AI timeout.

## D14. Review findings we chose not to fix (27 Nov)
- 4 (httpx2 not in the stack list): not a code problem. It is installed with both SDKs and used for test transports. SPEC now says so.
- 5 (a malformed provider response gives HTTP 500): the reviewer could not show any provider doing this. With the lease, the email is still saved and shows up in /failed after 120 seconds. Adding handling for unproven cases is the defensive code our standards forbid.
- 6 (a bad ET_TIMEOUT_SECONDS gives an unclear error): it fails at startup, which is what we want; the message is just less friendly. Not worth code.
- 7 (docs edited): those edits were made by the planner, not by Claude Code, which is allowed. A good example of why review findings need checking.

## D15. Cautious policy rules, accepting false positives (27 Nov)
- Considered: smarter rules or asking a second AI to judge the draft.
- Why: simple phrase rules are predictable, fast, free and testable. A false alarm costs a human a minute; a missed promise or opt-out costs money or breaks compliance.
- Trade-off: some safe drafts are escalated ("no results are guaranteed" contains "guaranteed"). Evals in Part 6 will show how often.

## D16. Board created by a script, label IDs read from Monday (27 Nov)
- Considered: building the board by hand in the browser.
- Why: repeatable in one command, and Monday's label IDs do not follow screen order (on the real board Escalated = 2, Sent = 6, Rejected = 11). Reading them once avoids writing the wrong status.
- Trade-off: board_config.json is per account, so it is gitignored and each person runs the script once.

## D17. Save the Monday item ID immediately, and refresh rather than recreate (27 Nov)
- Why: if a later step fails, a retry must not create a second item. An existing item is updated in place, and the draft column is only written when empty, so a human's edit is never overwritten.

## D18. Message-ID shown without angle brackets on the board (27 Nov)
- Found by: a live probe in Part 4. Monday stores an empty value for text that looks like an HTML tag.
- Why: the board needs a readable ID; SQLite keeps the exact original, which is what dedupe uses.

## D19. Review of Parts 3 and 4: what we fixed (27 Nov)
- Fixed: an unexpected error during the Monday push could skip the urgent alert (now the alert always runs, the Idempotency-Key is a hash so odd characters cannot break it, and a deleted board item gives a clean error); alerts are now sent at most once per ticket; a half-finished push can be repaired by /sync; more opt-out phrasings are caught ("don't contact", "unsubscribed", "take me off your list", "STOP" above a phone signature); more promise phrasings are flagged ("we'll refund", "credit will be applied", "we will replace those leads"); a retry no longer overwrites a Status a human set on the board.
- Why: the opt-out gaps are a compliance risk, and the others either lose alerts or overwrite human work.

## D20. Review findings we chose not to fix (27 Nov)
- Bare domains without http (for example "evil.com/claim") are not flagged. Detecting them reliably also catches ordinary text and email addresses, and a human approves every draft, which is the real control. The eval set will include a case.
- setup_board.py is not all-or-nothing. It runs once per account; if it fails halfway, delete the half-built board by hand and run it again.

## D21. The reply goes to the stored sender, not the board's Requester column (28 Nov)
- Found by: Claude Code's Part 5 planning question.
- Why: anyone with board access can edit the Requester column and redirect a client's reply. The address in our database came from the original email and cannot be changed from the board.
- Trade-off: if the client asks to reply to a different address, that has to be a code or data change, not a board edit.

## D22. Answer the webhook at once, do the work in the background (28 Nov)
- Why: Monday should never wait on our API calls. The handler only checks the secret, records the event and returns 200; the approval runs right after.
- Trade-off: if Monday's API is down at that moment, the approval does not happen and the board still says Approved. The manual approve endpoint is the fallback; production would use a queue with retries.

## D23. "Sent" and "the board shows Sent" are two separate facts (28 Nov)
- Why: a failed send must be retryable, but a reply that was sent must never be sent again just because the board update failed.

## D24. Sending is at-most-once; a stuck send waits for a person (28 Nov, from the Part 5 review)
- Found by: Opus review finding 1 (a crash between claiming and sending leaves the ticket claimed for good).
- Considered: letting the claim expire after a few minutes, like the triage lease.
- Why not: with a real email sender, the crash could happen after the email went out but before we recorded it. An expiring claim would then send it a second time. For client email, a duplicate is worse than a short wait for a person, so we chose at-most-once. The triage lease can expire because re-running the AI is harmless; re-sending an email is not.
- Trade-off: a rare stuck ticket needs a human check.

## D25. A failed background approval is never silent (28 Nov, from the Part 5 review)
- Found by: Opus review finding 2. The webhook is answered before the approval runs, so if Monday's API fails at that moment the board just stays on Approved.
- Chosen: any failed approval is logged at ERROR and sends an alert with the item link, telling a person to use the manual approve endpoint.

## D26. A human approval overrides the opt-out flag (28 Nov)
- Found by: Opus review finding 6.
- Why: the flag exists to make sure a human looks first, not to block every reply. A client who relays a lead's STOP should get a confirmation. The person on the board makes that call, and the approval is logged with their user ID.

## D27. Groq gpt-oss-20b as the default triage model (28 Nov, from the evals)
- Measured on 30 labelled emails, full pipeline: both Groq gpt-oss-20b and Kimi k3.1-pro scored 29/30 on category (95% CI about 83% to 99%), caught 6/6 urgent emails and produced valid JSON 30/30 on the first try. Groq: about 1 s and $0.00023 per email. Kimi: about 8 s and $0.0033.
- Why: accuracy first, then latency and cost. Accuracy was tied within the noise of a 30-email set, so the faster, cheaper model wins.
- Trade-off: 30 emails cannot show small differences. A bigger eval set, built from real (anonymised) emails, would be the next step, and Claude Haiku and Grok should be run on the same set once paid keys exist.

## D28. Groq free tier: pace by tokens, not requests (28 Nov)
- Found in the first eval run: 15 of 30 calls got HTTP 429. The binding limit was 8,000 tokens per minute (about 5 emails), not 30 requests per minute.
- Chosen: a --delay option (25 s for Groq's free tier). Production would use a paid tier or a token-aware rate limiter.

## D29. Real Gmail as a safe add-on (28 Nov)
- Chosen: IMAP to read and SMTP to send, with a Gmail App Password, using only the Python standard library. The reader is a separate poller process that posts into the existing endpoint; real sending only happens with ET_DRY_RUN=false.
- Safety: a git tag (v1-dryrun) marks the last version without Gmail. Sending requires an allowlist of our own test addresses. The poller only touches emails from the test client addresses that arrive after it starts, because the support inbox is a real account with hundreds of unread personal emails that must never be read, sent to an AI provider or marked as read.
- Considered: Gmail API with OAuth and push notifications. That is the production path, but it needs a Google Cloud project and a consent screen, which is several hours and more ways to break before a demo.

## D30. The poller uses a checkpoint, not read/unread, and a required sender filter (28 Nov)
- Considered: processing every UNSEEN message and marking it read.
- Why not: in a real support team, people open emails in the same inbox, which marks them read, so an unread-based poller silently misses mail; and an automation should never change the mailbox state that humans rely on. Instead the poller remembers the last IMAP UID it handled (plus UIDVALIDITY) in the database. On first start that is the newest existing email, so only new mail is processed; after a restart it continues where it stopped, with no gaps and no repeats. It opens the mailbox read-only.
- Sender filter: GMAIL_INBOUND_FROM is required. For the demo it lists our two test client accounts, because the support inbox is a personal account. In production, with a dedicated support mailbox, it is set to * (everyone), and automated mail (auto-replies, newsletters, bounces) is always skipped by header.

## D31. Part 7 review: what we fixed and what we left (28 Nov)
- Fixed: TLS certificate and hostname checks on SMTP and IMAP (Python's default for these classes checks neither, so a fake Wi-Fi hotspot could have captured the app password); an honest "delivery unknown" state that is never re-sent and never shown as Sent; a poller that survives a bad reply or a locked database; small checks (FETCH UID must match, over-long Message-ID, poll interval of at least 5 seconds, an allowlist that parses to nothing).
- Left, on purpose: checking DMARC on the sender. The From header can be forged, but a forged email can only create a ticket: replies go to the stored address, a person must approve, and sending is allowlisted. Reading Authentication-Results correctly (only Gmail's own header, not one the sender added) is easy to get wrong, so it is a named next step rather than a rushed change three days before the interview.
- Left: parse-failure counts in memory (a restart allows one extra attempt), and the "*" value for GMAIL_INBOUND_FROM (config already rejects mixing it with addresses).
