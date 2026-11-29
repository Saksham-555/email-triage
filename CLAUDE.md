# Project: email-triage

## Goal
AI triage for support emails at a lead-generation agency: an LLM returns strict JSON, code validates it and applies policy rules, tickets go to a Monday.com board, and a human approves every reply before it is sent.

## Read when needed
- SPEC.md: the full technical spec, stack, config names, schemas, rules, and the success criteria for each part. Read it before planning any part.
- DEVLOG.md: history of changes and why.
- docs/DECISIONS.md and docs/LEARN.md are for the human. Do not edit them.

## Strategy
- Work on ONE part at a time, only the part I name. Do not start the next part.
- Plan first: list the files you will create or change and the tests you will write, then wait for my approval.
- After building, run the tests, start the server, check the routes yourself, stop the server, then report.
- Done means every success criterion for that part in SPEC.md is ticked, with the file and test that proves it.
- When something breaks: reproduce it, prove the root cause with evidence, fix it, prove it is fixed. Do not guess.

## How to run and test
- Tests: `.venv\Scripts\python -m pytest`
- Server: `.venv\Scripts\python -m uvicorn app.main:app --port 8000` (stop with Ctrl+C)
- Live smoke tests: `$env:RUN_LIVE = "1"; .venv\Scripts\python -m pytest -m live` (only when I ask)
- Install a package only if SPEC.md allows it, then refresh pins: `.venv\Scripts\python -m pip freeze | Out-File -Encoding ascii requirements.txt`

## Lessons learned
- .env is gitignored and has never been committed. Do not report it as exposed without running `git ls-files .env`.
- Never use ANTHROPIC_* names for app config; they clash with Claude Code's own variables.
- Pasting several lines into PowerShell 5.1 can run them out of order. Give commands one per line.
- The owner runs the real server on port 8000 and the Gmail poller alongside it. For your own checks, start a server on port 8001 and stop only that one. Never stop or restart a process you did not start.

## Coding standards
- Keep it simple. Smallest change that meets SPEC.md. No extra features.
- Latest library versions and idiomatic code.
- IMPORTANT: no emojis in code, output, logs or docs.
- Comments only where the reason is not obvious. Short, focused modules.
- IMPORTANT: handle exceptions only where a real failure is expected. No isinstance checks for defensive purposes.
- Tests check behaviour and mock every external call. No real API calls in the normal suite.
- Treat model output as untrusted: validate it, pass it to other APIs as variables, never via string formatting.
- Secrets only in .env. Never print or log keys or email bodies.
- Add one line to DEVLOG.md per change: what and why.
- Do not commit. I commit after reviewing.
- Keep replies concise.
